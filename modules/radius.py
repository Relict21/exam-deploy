"""RADIUS: централизованная аутентификация на BR-SRV (FreeRADIUS).

Модуль закрывает пункт задания «RADIUS»:
  * сервер FreeRADIUS на BR-SRV (cfg['radius']['server']);
  * клиенты — роутеры HQ-RTR и BR-RTR (cfg['radius']['clients']): secret и
    сеть клиента из cfg['net'][<net>]['cidr'], файл /etc/raddb/clients.conf;
  * пользователи read (только чтение / privilege 1) и sysadmin
    (максимальные привилегии / privilege 15) — файл users.authorize/mods-config;
  * для read и sysadmin в Access-Accept отдаём Cisco-AVPair = "priv-lvl=N" —
    именно этот атрибут ESR превращает в уровень привилегии на оборудовании;
  * проверка radclient -x (freeradius-utils).

ВАЖНО (привязка привилегий): уровень доступа выдаёт не сам RADIUS-сервер, а
NAS (ESR). RADIUS лишь возвращает priv-lvl в Access-Accept; настройка
aaa authentication login ... group radius, aaa authorization и назначение
уровней делается на самом ESR (см. platforms/eltex.py). Поле priv-lvl в
Cisco-AVPair — стандартный способ передать уровень 1 или 15 на Cisco-like NAS.
"""
from __future__ import annotations

import shlex

from core import config as C
from core.errors import StepError

NAME = "radius"
STEP = NAME                       # движок может искать любое из этих имён
TITLE = "RADIUS: FreeRADIUS на BR-SRV, клиенты HQ-RTR/BR-RTR, read/sysadmin"

_HEAD = "#!/bin/bash\nset -euo pipefail\n\n"

_RADDB_CANDIDATES = ("/etc/raddb", "/etc/freeradius", "/etc/freeradius/3.0",
                     "/usr/local/etc/raddb")
_SVC_CANDIDATES = ("radiusd", "freeradius", "freeradius-server")
_LOCAL_SECRET_FALLBACK = "testing123"


# --------------------------------------------------------------- helpers

def _q(value):
    return shlex.quote(str(value))


def _dq(value):
    """Двойные кавычки для значений внутри конфигов FreeRADIUS."""
    return '"' + str(value).replace('"', "") + '"'


def _dry(ctx):
    return bool(getattr(ctx, "dry", False))


def _script(lines):
    return _HEAD + "\n".join(lines) + "\n"


def _facts(out):
    res = {}
    for line in (out or "").splitlines():
        line = line.strip()
        if line.startswith("FACT:"):
            parts = line.split(":", 2)
            if len(parts) == 3:
                res[parts[1]] = parts[2].strip()
    return res


def _run(ctx, host, script, name, timeout=300):
    res = ctx.run(host, script, name=name, timeout=timeout)
    if res is not None and getattr(res, "rc", 0) != 0:
        raise StepError("[" + host + "] шаг " + name + " упал (rc=" +
                        str(getattr(res, "rc", "?")) + "): " +
                        str(getattr(res, "out", ""))[-1500:])
    return res


def _put(ctx, host, path, content, mode=0o644):
    res = ctx.put(host, path, content, mode=mode)
    if res is not None and getattr(res, "rc", 0) != 0:
        raise StepError("[" + host + "] не удалось записать " + path + ": " +
                        str(getattr(res, "out", ""))[-500:])
    return res


def _report(ctx, step_id, title, lines):
    rep = getattr(ctx, "report", None)
    if rep is None:
        return
    try:
        rep.add(step_id, title, [str(x) for x in lines])
    except AttributeError:
        pass


def _emit(ctx, name, ok, detail=""):
    try:
        ctx.check(name, bool(ok), str(detail))
    except AttributeError:
        pass
    return (name, bool(ok), str(detail))


# --------------------------------------------------------------- параметры

def _clients(cfg):
    """Клиенты из cfg['radius']['clients'] -> [(имя, secret, cidr)]."""
    out = []
    raw = C.get(cfg, "radius.clients", None) or {}
    if isinstance(raw, dict):
        for name, spec in raw.items():
            spec = spec or {}
            net_name = str(spec.get("net", "") or "")
            cidr = str(C.get(cfg, "net." + net_name + ".cidr", "") or "")
            if not cidr:
                cidr = str(C.get(cfg, "net.hq_mgmt.cidr", "") or "")
            out.append((str(name), str(spec.get("secret", "") or ""), cidr))
    return out


def _users(cfg):
    """Пользователи из cfg['radius']['users'] -> [(имя, пароль, привилегия, описание)]."""
    out = []
    raw = C.get(cfg, "radius.users", None) or {}
    if isinstance(raw, dict):
        for name, spec in raw.items():
            spec = spec or {}
            priv = str(spec.get("privilege", "") or "")
            out.append((str(name), str(spec.get("password", "") or ""),
                        priv, str(spec.get("desc", "") or "")))
    return out


def _local_secret(cfg):
    clients = _clients(cfg)
    if clients and clients[0][1]:
        return clients[0][1]
    return _LOCAL_SECRET_FALLBACK


def _check_values(cfg):
    """Значения не должны ломать синтаксис конфигов (без пробелов и кавычек)."""
    for cli in _clients(cfg):
        for val in (cli[1], cli[2]):
            if not val:
                raise StepError("radius: у клиента " + cli[0] + " не задан secret/сеть")
            if any(ch in val for ch in " \t\"'"):
                raise StepError("radius: значение " + val + " содержит недопустимые символы")
    for usr in _users(cfg):
        if not usr[0] or not usr[1]:
            raise StepError("radius: у пользователя не задан логин/пароль")
        for val in (usr[0], usr[1]):
            if any(ch in val for ch in " \t\"'"):
                raise StepError("radius: значение " + val + " содержит недопустимые символы")


def _server(cfg):
    return str(C.get(cfg, "radius.server", "br-srv") or "br-srv")


# --------------------------------------------------------------- файлы

def _clients_conf(ctx):
    cfg = ctx.cfg
    lines = [
        "# Сгенерировано модулем radius (exam-deploy).",
        "# Клиенты RADIUS: роутеры HQ-RTR и BR-RTR (cfg['radius']['clients']).",
        "# Сеть клиента берём из cfg['radius']['clients'][<host>]['net'] -> net.<net>.cidr,",
        "# чтобы клиенту хватало любого адреса из той же сети.",
        "",
    ]
    for name, secret, cidr in _clients(cfg):
        lines += [
            "client " + name + " {",
            "    ipaddr = " + cidr,
            "    secret = " + secret,
            "    shortname = " + name,
            "    nastype = cisco",
            "}",
            "",
        ]
    lines += [
        "# Локальный клиент: только для проверки radclient с самого BR-SRV.",
        "client localhost {",
        "    ipaddr = 127.0.0.1",
        "    secret = " + _local_secret(cfg),
        "    shortname = localhost",
        "    nastype = other",
        "}",
        "",
    ]
    return "\n".join(lines) + "\n"


def _reply_for(priv):
    """Reply-Message по уровню привилегии (см. docstring модуля)."""
    return "Read-only access" if str(priv) == "1" else "Full administrative access"


def _users_conf(ctx):
    cfg = ctx.cfg
    lines = [
        "# Сгенерировано модулем radius (exam-deploy).",
        "# Пользователи RADIUS: read (только чтение / privilege 1) и",
        "# sysadmin (максимальные привилегии / privilege 15).",
        "#",
        "# ПРИВЯЗКА ПРИВИЛЕГИЙ НАСТРАИВАЕТСЯ НА САМОМ ESR: сервер лишь возвращает",
        "# в Access-Accept атрибут Cisco-AVPair = \"priv-lvl=N\", а NAS (ESR)",
        "# выдаёт уровень доступа по этому атрибуту (priv-lvl=1 — только show,",
        "# priv-lvl=15 — полный доступ). На ESR это AAA:",
        "#   aaa authentication login default group radius local",
        "#   aaa authorization ...",
        "# Формат записи: <логин> Cleartext-Password := \"<пароль>\", <атрибут> = \"<значение>\"",
        "",
    ]
    for name, password, priv, desc in _users(cfg):
        lines += [
            "# " + name + " — " + desc + " (privilege " + priv + ")",
            name + " Cleartext-Password := " + _dq(password) + ",",
            "        Cisco-AVPair = \"priv-lvl=" + priv + "\",",
            "        Reply-Message = \"" + _reply_for(priv) + "\"",
            "",
        ]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------- скрипты

def _probe_script():
    """Ищем каталог raddb, службу, бинарник, users-файл."""
    return _script([
        "have() { command -v \"$1\" >/dev/null 2>&1 || [ -x \"/usr/sbin/$1\" ] || [ -x \"/sbin/$1\" ]; }",
        "RADDB=\"\"",
        "for d in " + " ".join(_RADDB_CANDIDATES) + "; do",
        "  if [ -d \"$d\" ]; then RADDB=\"$d\"; break; fi",
        "done",
        "SVC=\"\"",
        "for s in " + " ".join(_SVC_CANDIDATES) + "; do",
        "  if systemctl list-unit-files \"$s.service\" 2>/dev/null | grep -q .; then SVC=\"$s\"; break; fi",
        "done",
        "BIN=\"\"",
        "for b in radiusd freeradius; do",
        "  if have \"$b\"; then BIN=\"$(command -v \"$b\" 2>/dev/null || echo /usr/sbin/$b)\"; break; fi",
        "done",
        "USERS=\"\"",
        "if [ -n \"$RADDB\" ]; then",
        "  for f in \"$RADDB/mods-config/files/authorize\" \"$RADDB/users\"; do",
        "    if [ -e \"$f\" ]; then USERS=\"$f\"; break; fi",
        "  done",
        "fi",
        "echo \"FACT:raddb:$RADDB\"",
        "echo \"FACT:service:$SVC\"",
        "echo \"FACT:bin:$BIN\"",
        "echo \"FACT:users_file:$USERS\"",
        "echo \"FACT:radclient:$(have radclient && echo 1 || echo 0)\"",
        "echo \"FACT:active:$(systemctl is-active \"$SVC\" 2>/dev/null || true)\"",
        "echo \"FACT:listen:$(ss -tlnp 2>/dev/null | tr '\\n' ';' || true)\"",
    ])


def _apply_script(raddb, svc, rbin, users_paths):
    lines = [
        "# ---- утилиты",
        "have() { command -v \"$1\" >/dev/null 2>&1 || [ -x \"/usr/sbin/$1\" ] || [ -x \"/sbin/$1\" ]; }",
        "",
        "RADDB=" + _q(raddb),
        "SVC=" + _q(svc),
        "RBIN=" + _q(rbin),
        "",
        "# ---- 0. каталог конфигов (пакет мог быть не установлен)",
        "if [ ! -d \"$RADDB\" ]; then",
        "  for d in " + " ".join(_RADDB_CANDIDATES) + "; do",
        "    if [ -d \"$d\" ]; then RADDB=\"$d\"; break; fi",
        "  done",
        "fi",
        "mkdir -p \"$RADDB\"",
        "",
        "# ---- 1. модуль files и сайт default должны быть включены",
        "#        (иначе наш users-файл никто не читает)",
        "if [ -d \"$RADDB/mods-enabled\" ] && [ -e \"$RADDB/mods-available/files\" ]; then",
        "  ln -sfn ../mods-available/files \"$RADDB/mods-enabled/files\" 2>/dev/null || true",
        "fi",
        "if [ -d \"$RADDB/sites-enabled\" ] && [ -e \"$RADDB/sites-available/default\" ]; then",
        "  ln -sfn ../sites-available/default \"$RADDB/sites-enabled/default\" 2>/dev/null || true",
        "fi",
        "",
        "# ---- 2. проверка конфигурации до перезапуска (несколько вариантов ключей)",
        "if [ -x \"$RBIN\" ] || have \"$(basename \"$RBIN\")\"; then",
        "  cfg_ok=0",
        "  if \"$RBIN\" -C -d \"$RADDB\" >/tmp/radiusd-C.log 2>&1; then cfg_ok=1; fi",
        "  if [ \"$cfg_ok\" = \"0\" ] && \"$RBIN\" -C >/tmp/radiusd-C.log 2>&1; then cfg_ok=1; fi",
        "  if [ \"$cfg_ok\" = \"0\" ] && \"$RBIN\" -Cx -d \"$RADDB\" >/tmp/radiusd-C.log 2>&1; then cfg_ok=1; fi",
        "  if [ \"$cfg_ok\" = \"0\" ]; then",
        "    echo \"ERROR: конфигурация FreeRADIUS невалидна:\" >&2",
        "    tail -n 20 /tmp/radiusd-C.log >&2 || true",
        "    exit 1",
        "  fi",
        "else",
        "  echo \"WARN: бинарник radiusd не найден, проверку конфигурации пропускаю\" >&2",
        "fi",
        "",
        "# ---- 3.enable + restart",
        "if have systemctl && [ -d /run/systemd/system ]; then",
        "  systemctl enable \"$SVC\" >/dev/null 2>&1 || true",
        "  systemctl restart \"$SVC\" >/dev/null 2>&1 || true",
        "fi",
        "if ! systemctl is-active \"$SVC\" >/dev/null 2>&1; then",
        "  service \"$SVC\" restart >/dev/null 2>&1 || true",
        "fi",
        "",
        "# ---- 4. факты",
        "echo \"FACT:raddb_now:$RADDB\"",
        "echo \"FACT:active:$(systemctl is-active \"$SVC\" 2>/dev/null || true)\"",
        "echo \"FACT:listen:$(ss -tlnp 2>/dev/null | tr '\\n' ';' || true)\"",
    ]
    for path in users_paths:
        lines.append("echo \"FACT:users_lines:" + _q(str(path)).strip("'") + ":" +
                     "$(grep -c priv-lvl " + _q(path) + " 2>/dev/null || echo 0)\"")
    return _script(lines)


# --------------------------------------------------------------- API

def apply(ctx):
    """Устанавливает и настраивает FreeRADIUS. Возвращает факты."""
    cfg = ctx.cfg
    if not C.get(cfg, "radius.enabled", False):
        ctx.log.warn("radius: cfg['radius']['enabled'] = false — шаг пропущен")
        return {"skipped": True}
    _check_values(cfg)
    host = _server(cfg)
    osname = str(C.get(cfg, "os." + host, "") or "")
    if not osname.startswith("alt"):
        raise StepError("radius: сервер " + host + " (" + osname +
                        ") — не Linux, FreeRADIUS туда не ставим")

    ctx.step_msg("radius " + host + ": clients=" +
                 ", ".join(c[0] for c in _clients(cfg)) + "; users=" +
                 ", ".join(u[0] for u in _users(cfg)))

    # 1. пакеты: freeradius + freeradius-utils (radclient)
    try:
        res = ctx.pkg_install(host, ["freeradius", "freeradius-utils"])
        if res is not None and getattr(res, "rc", 0) != 0:
            raise StepError("radius: не поставились пакеты: " +
                            str(getattr(res, "out", ""))[-500:])
    except AttributeError:
        raise StepError("radius: движок не умеет pkg_install — нужен freeradius пакет")

    # 2. discover: каталог raddb, служба, users-файл
    probe = _facts(_run(ctx, host, _probe_script(), NAME + "-probe", timeout=120).out)
    raddb = probe.get("raddb") or _RADDB_CANDIDATES[0]
    svc = probe.get("service") or _SVC_CANDIDATES[0]
    rbin = probe.get("bin") or "/usr/sbin/radiusd"
    users_paths = [p for p in [probe.get("users_file")] if p]
    if not users_paths:
        users_paths = [raddb + "/mods-config/files/authorize", raddb + "/users"]

    # 3. файлы конфигурации
    _put(ctx, host, raddb + "/clients.conf", _clients_conf(ctx), mode=0o644)
    for path in users_paths:
        _put(ctx, host, path, _users_conf(ctx), mode=0o644)

    # 4. применение (enable/restart + проверка radiusd -C)
    if ctx.done(NAME):
        ctx.log.info("[" + host + "] radius уже применён — только читаю факты")
    else:
        _run(ctx, host, _apply_script(raddb, svc, rbin, users_paths), NAME, timeout=300)
        if not _dry(ctx):
            ctx.mark(NAME)

    # 5. факты
    probe2 = _facts(_run(ctx, host, _probe_script(), NAME + "-probe", timeout=120).out)
    auth = _radclient(ctx, host, _local_secret(cfg))
    facts = {
        "server": host,
        "raddb": raddb,
        "service": svc,
        "bin": rbin,
        "users_file": users_paths[0],
        "clients": [{"name": c[0], "secret": c[1], "net": c[2]} for c in _clients(cfg)],
        "users": [{"name": u[0], "privilege": u[2], "desc": u[3]} for u in _users(cfg)],
        "active": probe2.get("active", ""),
        "listen": probe2.get("listen", ""),
        "radclient_auth_read": auth.get("ok", ""),
        "radclient_output": auth.get("detail", ""),
    }
    _report(ctx, NAME, TITLE + " — " + host, [
        "raddb: " + raddb + ", служба: " + svc,
        "клиенты: " + ", ".join(c[0] + " (" + c[2] + ")" for c in _clients(cfg)),
        "пользователи: " + ", ".join(u[0] + " (priv " + u[2] + ")" for u in _users(cfg)),
        "users-файл: " + users_paths[0],
        "radclient(read)=" + str(facts["radclient_auth_read"]),
    ])
    return facts


def _radclient(ctx, host, secret):
    """Проверка радиуса с самого сервера: radclient -x (read/sysadmin)."""
    cfg = ctx.cfg
    users = _users(cfg)
    picked = None
    for usr in users:                       # предпочитаем read — «только чтение»
        if usr[0] == "read":
            picked = usr
            break
    if picked is None and users:
        picked = users[0]
    first = picked[0] if picked else "read"
    pwd = picked[1] if picked else "read"
    script = _script([
        "have() { command -v \"$1\" >/dev/null 2>&1 || [ -x \"/usr/sbin/$1\" ] || [ -x \"/sbin/$1\" ]; }",
        "if ! have radclient; then echo \"FACT:radclient:no\"; exit 0; fi",
        "USER=" + _q(first),
        "PASS=" + _q(pwd),
        "SECRET=" + _q(secret),
        "PORT=" + _q(str(C.get(cfg, "radius.auth_port", 1812) or 1812)),
        "out=\"$(printf 'User-Name=%s,User-Password=%s\\n' \"$USER\" \"$PASS\" | "
        "radclient -x 127.0.0.1:\"$PORT\" auth \"$SECRET\" 2>&1 || true)\"",
        "printf '%s\\n' \"$out\" | tail -n 3 >&2",
        "if printf '%s\\n' \"$out\" | grep -q 'Access-Accept'; then",
        "  echo \"FACT:radclient:ok\"",
        "else",
        "  echo \"FACT:radclient:fail\"",
        "fi",
    ])
    try:
        res = _run(ctx, host, script, NAME + "-radclient", timeout=120)
    except StepError as exc:
        return {"ok": "fail", "detail": str(exc)}
    f = _facts(getattr(res, "out", ""))
    return {"ok": f.get("radclient", "fail"), "detail": str(getattr(res, "out", ""))[-400:]}


def check(ctx):
    cfg = ctx.cfg
    if not C.get(cfg, "radius.enabled", False):
        return [("radius: выключен в конфиге", True, "cfg['radius']['enabled'] = false")]
    _check_values(cfg)
    host = _server(cfg)
    out = []
    probe = _facts(_run(ctx, host, _probe_script(), NAME + "-check", timeout=120).out)
    raddb = probe.get("raddb") or _RADDB_CANDIDATES[0]
    port = str(C.get(cfg, "radius.auth_port", 1812) or 1812)

    out.append(_emit(ctx, host + ": каталог конфигов " + raddb,
                     bool(probe.get("raddb")), "найдено: " + str(probe.get("raddb", "—"))))
    out.append(_emit(ctx, host + ": служба " + (probe.get("service") or "radiusd") + " активна",
                     str(probe.get("active", "")) == "active",
                     "systemctl is-active: " + str(probe.get("active", "—"))))
    out.append(_emit(ctx, host + ": порт " + port + " слушается",
                     ":" + port + " " in (probe.get("listen", "") or ""),
                     "ss -tlnp: " + str(probe.get("listen", "—"))))
    out.append(_emit(ctx, host + ": freeradius-utils (radclient) установлен",
                     probe.get("radclient") == "1",
                     "radclient: " + str(probe.get("radclient"))))

    # clients.conf
    conf = ctx.get(host, raddb + "/clients.conf") if hasattr(ctx, "get") else ""
    for name, secret, cidr in _clients(cfg):
        out.append(_emit(ctx, host + ": клиент " + name + " (" + cidr + ")",
                         ("client " + name) in (conf or "") and
                         ("ipaddr = " + cidr) in (conf or "") and
                         ("secret = " + secret) in (conf or ""),
                         raddb + "/clients.conf"))
    # users-файл
    users_paths = [p for p in [probe.get("users_file")] if p] or \
                  [raddb + "/mods-config/files/authorize", raddb + "/users"]
    for name, password, priv, desc in _users(cfg):
        utext = ""
        for path in users_paths:
            utext += (ctx.get(host, path) if hasattr(ctx, "get") else "") or ""
        ok = (name + " Cleartext-Password := " + _dq(password)) in utext
        ok = ok and ("Cisco-AVPair = \"priv-lvl=" + priv + "\"") in utext
        ok = ok and ("Reply-Message = \"" + _reply_for(priv) + "\"") in utext
        out.append(_emit(ctx, host + ": пользователь " + name + " (privilege " + priv + ")",
                         bool(ok),
                         "Cisco-AVPair = \"priv-lvl=" + priv + "\", " + users_paths[0]))

    # живая проверка radclient
    auth = _radclient(ctx, host, _local_secret(cfg))
    out.append(_emit(ctx, host + ": radclient -x Access-Accept",
                     auth.get("ok") == "ok",
                     auth.get("detail", "")[-200:]))
    return out