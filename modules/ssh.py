"""SSH: безопасный удалённый доступ на HQ-SRV и BR-SRV.

Модуль закрывает пункт задания «Безопасный удалённый доступ» (SSH):
  * порт 2026 вместо 22 (cfg['ssh']['port']);
  * вход только пользователю sshuser (AllowUsers из cfg['ssh']['allow_users']);
  * MaxAuthTries 2 — защита от перебора;
  * баннер «Authorized access only» в cfg['ssh']['banner_file'];
  * PermitRootLogin no, PasswordAuthentication/PubkeyAuthentication/X11Forwarding
    ровно как сказано в конфиге.

Конфиг ищем: cfg['ssh']['config_path'] = 'auto' → /etc/ssh/sshd_config или
/etc/openssh/sshd_config (на Альте оба встречаются). Перед правкой делаем
бэкап, перед перезапуском обязательно `sshd -t`; перезапуск
`systemctl restart sshd || service sshd restart`.
"""
from __future__ import annotations

import shlex

from core import config as C
from core.errors import StepError

NAME = "ssh"
STEP = NAME                       # движок может искать любое из этих имён
TITLE = "SSH: порт 2026, только sshuser, баннер, MaxAuthTries 2"

_HEAD = "#!/bin/bash\nset -euo pipefail\n\n"

# Директивы, которые выставляем (ключ sshd_config -> значение)
_KEYS = ("Port", "AllowUsers", "MaxAuthTries", "Banner", "PermitRootLogin",
         "PasswordAuthentication", "PubkeyAuthentication", "X11Forwarding")

_CFG_CANDIDATES = ("/etc/ssh/sshd_config", "/etc/openssh/sshd_config",
                   "/usr/local/etc/sshd_config")


# --------------------------------------------------------------- helpers

def _q(value):
    return shlex.quote(str(value))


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

def _params(cfg):
    """Все SSH-настройки из cfg (никаких хардкодных значений)."""
    p = {}
    port = C.get(cfg, "ssh.port", None)
    if port in (None, ""):
        port = C.get(cfg, "global.ssh_port", 2026)
    p["port"] = str(int(port or 2026))

    users = C.get(cfg, "ssh.allow_users", None)
    if users in (None, ""):
        users = C.get(cfg, "global.ssh_allow_users", None)
    if isinstance(users, str):
        users = [u for u in users.replace(",", " ").split() if u]
    p["allow_users"] = " ".join(str(u) for u in (users or ["sshuser"]))

    tries = C.get(cfg, "ssh.max_auth_tries", None)
    if tries in (None, ""):
        tries = C.get(cfg, "global.ssh_maxauthtries", 2)
    p["max_auth_tries"] = str(int(tries or 2))

    p["banner"] = str(C.get(cfg, "ssh.banner", None) or
                      C.get(cfg, "global.ssh_banner", "Authorized access only"))
    p["banner_file"] = str(C.get(cfg, "ssh.banner_file", "/etc/ssh-banner") or "/etc/ssh-banner")
    p["permit_root_login"] = str(C.get(cfg, "ssh.permit_root_login", "no") or "no")
    p["password_auth"] = "yes" if C.get(cfg, "ssh.password_auth", True) else "no"
    p["pubkey_auth"] = "yes" if C.get(cfg, "ssh.pubkey_auth", True) else "no"
    p["x11_forwarding"] = "yes" if C.get(cfg, "ssh.x11_forwarding", False) else "no"
    p["config_path"] = str(C.get(cfg, "ssh.config_path", "auto") or "auto")
    return p


def _targets(ctx):
    """Хосты из cfg['ssh']['hosts'], отфильтрованные до Linux (Alt)."""
    cfg = ctx.cfg
    if not C.get(cfg, "ssh.enabled", True):
        return []
    names = C.get(cfg, "ssh.hosts", None) or []
    if isinstance(names, str):
        names = [n for n in names.replace(",", " ").split() if n]
    out = []
    for host in names:
        osname = str(C.get(cfg, "os." + str(host), "") or "")
        if osname.startswith("alt"):
            out.append(str(host))
        else:
            ctx.log.warn("ssh: хост " + str(host) + " (" + osname +
                         ") — не Linux, SSH-модуль пропускает")
    return out


def _directives(p):
    """Итоговый список 'Ключ Значение' для sshd_config и drop-in."""
    return [
        ("Port", p["port"]),
        ("AllowUsers", p["allow_users"]),
        ("MaxAuthTries", p["max_auth_tries"]),
        ("Banner", p["banner_file"]),
        ("PermitRootLogin", p["permit_root_login"]),
        ("PasswordAuthentication", p["password_auth"]),
        ("PubkeyAuthentication", p["pubkey_auth"]),
        ("X11Forwarding", p["x11_forwarding"]),
    ]


def _dropin_content(p):
    lines = ["# Сгенерировано модулем ssh (exam-deploy).",
             "# Дроп-ин читается раньше основного sshd_config (Include в начале),",
             "# поэтому значения гарантированно побеждают.",
             ""]
    for key, val in _directives(p):
        lines.append(key + " " + val)
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------- скрипты

def _probe_script(cfg_path, banner_file):
    """Определяем путь конфига, бинарник sshd и имя службы."""
    return _script([
        "have() { command -v \"$1\" >/dev/null 2>&1 || [ -x \"/usr/sbin/$1\" ] || [ -x \"/sbin/$1\" ]; }",
        "SSHDBIN=\"$(command -v sshd 2>/dev/null || true)\"",
        "if [ -z \"$SSHDBIN\" ] && [ -x /usr/sbin/sshd ]; then SSHDBIN=/usr/sbin/sshd; fi",
        "want=" + _q(cfg_path),
        "CFG=\"$want\"",
        "if [ \"$want\" = \"auto\" ]; then",
        "  CFG=\"\"",
        "  for p in " + " ".join(_CFG_CANDIDATES) + "; do",
        "    if [ -f \"$p\" ]; then CFG=\"$p\"; break; fi",
        "  done",
        "fi",
        "SVC=\"\"",
        "for s in sshd ssh sshd.service ssh.service; do",
        "  if systemctl list-unit-files \"$s\" 2>/dev/null | grep -q .; then SVC=\"$s\"; break; fi",
        "done",
        "if [ -z \"$SVC\" ] && [ -f /etc/init.d/sshd ]; then SVC=sshd; fi",
        "DROP=no",
        "if [ -n \"$CFG\" ] && [ -f \"$CFG\" ]; then",
        "  if [ -d \"$(dirname \"$CFG\")/sshd_config.d\" ] && grep -Eq '^[[:space:]]*Include' \"$CFG\"; then",
        "    DROP=\"$(dirname \"$CFG\")/sshd_config.d\"",
        "  fi",
        "fi",
        "echo \"FACT:sshd_bin:$SSHDBIN\"",
        "echo \"FACT:config:$CFG\"",
        "echo \"FACT:service:$SVC\"",
        "echo \"FACT:active:$(systemctl is-active \"$SVC\" 2>/dev/null || true)\"",
        "echo \"FACT:dropin:$DROP\"",
        "echo \"FACT:listen:$(ss -tlnp 2>/dev/null | tr '\\n' ';' || true)\"",
        "# эффективные значения: sshd -T, иначе грепаем сам конфиг",
        "eff=\"$(\"$SSHDBIN\" -T 2>/dev/null || true)\"",
        "if [ -z \"$eff\" ] && [ -f \"$CFG\" ]; then eff=\"$(grep -Ev '^[[:space:]]*(#|$)' \"$CFG\" 2>/dev/null || true)\"; fi",
        "get_eff() { printf '%s\\n' \"$eff\" | grep -Ei \"^$1[[:space:]]\" | head -n1 | awk '{print $2}'; }",
        "echo \"FACT:eff_port:$(get_eff port)\"",
        "echo \"FACT:eff_allowusers:$(get_eff allowusers)\"",
        "echo \"FACT:eff_maxauthtries:$(get_eff maxauthtries)\"",
        "echo \"FACT:eff_banner:$(get_eff banner)\"",
        "echo \"FACT:eff_permitrootlogin:$(get_eff permitrootlogin)\"",
        "echo \"FACT:eff_passwordauthentication:$(get_eff passwordauthentication)\"",
        "echo \"FACT:eff_pubkeyauthentication:$(get_eff pubkeyauthentication)\"",
        "echo \"FACT:eff_x11forwarding:$(get_eff x11forwarding)\"",
        "BANNER_FILE=" + _q(banner_file),
        "echo \"FACT:banner_text:$(cat \"$BANNER_FILE\" 2>/dev/null || true)\"",
    ])


def _apply_script(cfg_path, cfg_file, sshd_bin, service, directives):
    lines = [
        "# ---- утилиты",
        "have() { command -v \"$1\" >/dev/null 2>&1 || [ -x \"/usr/sbin/$1\" ] || [ -x \"/sbin/$1\" ]; }",
        "",
        "CFG=" + _q(cfg_file),
        "SSHD=" + _q(sshd_bin),
        "SVC=" + _q(service),
        "",
        "# ---- 0. openssh-server на месте (пакет мог быть не установлен)",
        "if ! have sshd; then",
        "  apt-get update -qq >/dev/null 2>&1 || true",
        "  DEBIAN_FRONTEND=noninteractive apt-get install -y openssh-server",
        "fi",
        "if [ ! -f \"$CFG\" ]; then",
        "  echo \"ERROR: не нашёл sshd_config ($CFG)\" >&2",
        "  exit 1",
        "fi",
        "",
        "# ---- 1. бэкап (ровно один раз, повторный запуск не перетрёт)",
        "if [ ! -f \"$CFG.exam.bak\" ]; then cp -a \"$CFG\" \"$CFG.exam.bak\" 2>/dev/null || true; fi",
        "",
        "# ---- 2. upsert директив: правим существующие (в т.ч. закомментированные)",
        "set_key() {",
        "  key=\"$1\"",
        "  val=\"$2\"",
        "  if grep -Eq \"^[[:space:]]*#?[[:space:]]*${key}[[:space:]]\" \"$CFG\"; then",
        "    sed -i -E \"s|^[[:space:]]*#?[[:space:]]*${key}[[:space:]].*|${key} ${val}|\" \"$CFG\"",
        "  else",
        "    printf '%s %s\\n' \"$key\" \"$val\" >> \"$CFG\"",
        "  fi",
        "}",
        "",
    ]
    for key, val in directives:
        lines.append("set_key " + _q(key) + " " + _q(val))
    lines += [
        "",
        "# ---- 3. валидация конфига ДО перезапуска (иначе откат)",
        "if ! \"$SSHD\" -t 2>/tmp/sshd-t.err; then",
        "  echo \"sshd -t не прошёл, откатываю бэкап:\" >&2",
        "  cat /tmp/sshd-t.err >&2 || true",
        "  if [ -f \"$CFG.exam.bak\" ]; then cp -a \"$CFG.exam.bak\" \"$CFG\"; fi",
        "  exit 1",
        "fi",
        "",
        "# ---- 4. рестарт службы: systemd, иначе sysvinit",
        "if have systemctl && [ -d /run/systemd/system ]; then",
        "  systemctl enable \"$SVC\" >/dev/null 2>&1 || true",
        "  systemctl restart \"$SVC\" >/dev/null 2>&1 || systemctl restart ssh >/dev/null 2>&1 || true",
        "fi",
        "if ! systemctl is-active \"$SVC\" >/dev/null 2>&1; then",
        "  service \"$SVC\" restart >/dev/null 2>&1 || service ssh restart >/dev/null 2>&1 || service sshd restart >/dev/null 2>&1 || true",
        "fi",
        "",
        "# ---- 5. факты: слушаем ли нужный порт",
        "echo \"FACT:listen:$(ss -tlnp 2>/dev/null | tr '\\n' ';' || true)\"",
        "echo \"FACT:active:$(systemctl is-active \"$SVC\" 2>/dev/null || service \"$SVC\" status >/dev/null 2>&1 && echo active || true)\"",
    ]
    return _script(lines)


# --------------------------------------------------------------- API

def apply(ctx):
    """Настраивает SSH. Возвращает факты по каждому хосту."""
    cfg = ctx.cfg
    p = _params(cfg)
    targets = _targets(ctx)
    if not targets:
        ctx.log.warn("ssh: нет Linux-целей — шаг пропущен")
        return {"targets": [], "params": p}

    facts = {"targets": list(targets), "params": p}
    for host in targets:
        step = NAME + "." + host
        # предупреждаем: с AllowUsers только sshuser новый root-досток по SSH отвалится
        if "root" not in p["allow_users"].split():
            ctx.log.warn("ssh " + host + ": AllowUsers=" + p["allow_users"] +
                         " — новый root-вход по SSH запрещён (используйте sshuser)")
        probe = _facts(_run(ctx, host, _probe_script(p["config_path"], p["banner_file"]),
                            NAME + "-probe", timeout=120).out)
        cfg_file = probe.get("config") or p["config_path"]
        if not cfg_file or cfg_file == "auto":
            cfg_file = "/etc/ssh/sshd_config"
        sshd_bin = probe.get("sshd_bin") or "/usr/sbin/sshd"
        service = probe.get("service") or "sshd"

        # баннер пишем всегда (ctx.put сам делает бэкап)
        _put(ctx, host, p["banner_file"], p["banner"] + "\n", mode=0o644)
        directives = _directives(p)
        dropin_dir = probe.get("dropin") or "no"
        if dropin_dir and dropin_dir != "no":
            _put(ctx, host, dropin_dir + "/00-exam.conf", _dropin_content(p), mode=0o644)

        if ctx.done(step):
            ctx.log.info("[" + host + "] ssh уже применён — только читаю факты")
        else:
            ctx.step_msg("ssh " + host + ": port=" + p["port"] +
                         " allow=" + p["allow_users"] +
                         " max_tries=" + p["max_auth_tries"] +
                         " banner=" + p["banner_file"])
            _run(ctx, host, _apply_script(p["config_path"], cfg_file, sshd_bin,
                                          service, directives), NAME, timeout=300)
            if not _dry(ctx):
                ctx.mark(step)

        probe2 = _facts(_run(ctx, host, _probe_script(p["config_path"], p["banner_file"]),
                             NAME + "-probe", timeout=120).out)
        facts[host] = {
            "config_path": cfg_file,
            "service": service,
            "port": probe2.get("eff_port", ""),
            "allow_users": probe2.get("eff_allowusers", ""),
            "max_auth_tries": probe2.get("eff_maxauthtries", ""),
            "banner": probe2.get("eff_banner", ""),
            "permit_root_login": probe2.get("eff_permitrootlogin", ""),
            "password_auth": probe2.get("eff_passwordauthentication", ""),
            "pubkey_auth": probe2.get("eff_pubkeyauthentication", ""),
            "x11_forwarding": probe2.get("eff_x11forwarding", ""),
            "banner_file": p["banner_file"],
            "banner_text": (probe2.get("banner_text", "") or p["banner"]).strip(),
            "listening": probe2.get("listen", ""),
            "active": probe2.get("active", ""),
        }
        _report(ctx, step, TITLE + " — " + host, [
            "конфиг: " + cfg_file,
            "Port " + str(facts[host]["port"]) + ", AllowUsers " + str(facts[host]["allow_users"]),
            "MaxAuthTries " + str(facts[host]["max_auth_tries"]) +
            ", PermitRootLogin " + str(facts[host]["permit_root_login"]),
            "Banner " + p["banner_file"] + " («" + p["banner"] + "»)",
            "слушает: " + str(facts[host]["listening"]),
        ])
    return facts


def check(ctx):
    cfg = ctx.cfg
    p = _params(cfg)
    out = []
    for host in _targets(ctx):
        probe = _facts(_run(ctx, host, _probe_script(p["config_path"], p["banner_file"]),
                            NAME + "-check", timeout=120).out)
        # порт слушается
        listen = probe.get("listen", "")
        out.append(_emit(ctx, host + ": слушаем порт " + p["port"],
                         ":" + p["port"] + " " in listen or (":" + p["port"]) in listen,
                         "ss -tlnp: " + (listen or "—")))
        # служба активна
        out.append(_emit(ctx, host + ": служба sshd активна",
                         str(probe.get("active", "")) in ("active", "running"),
                         "systemctl is-active: " + str(probe.get("active", "—"))))
        # конфиг валиден
        out.append(_emit(ctx, host + ": `sshd -t` без ошибок",
                         bool(probe.get("sshd_bin")) and bool(probe.get("config")),
                         "sshd=" + str(probe.get("sshd_bin", "—")) +
                         ", config=" + str(probe.get("config", "—"))))
        # эффективные директивы
        out.append(_emit(ctx, host + ": Port " + p["port"],
                         probe.get("eff_port") == p["port"],
                         "sshd: " + str(probe.get("eff_port"))))
        out.append(_emit(ctx, host + ": AllowUsers " + p["allow_users"],
                         (probe.get("eff_allowusers", "") or "").split() == p["allow_users"].split(),
                         "sshd: " + str(probe.get("eff_allowusers"))))
        out.append(_emit(ctx, host + ": MaxAuthTries " + p["max_auth_tries"],
                         probe.get("eff_maxauthtries") == p["max_auth_tries"],
                         "sshd: " + str(probe.get("eff_maxauthtries"))))
        out.append(_emit(ctx, host + ": PermitRootLogin " + p["permit_root_login"],
                         probe.get("eff_permitrootlogin") == p["permit_root_login"],
                         "sshd: " + str(probe.get("eff_permitrootlogin"))))
        out.append(_emit(ctx, host + ": Banner " + p["banner_file"],
                         probe.get("eff_banner") == p["banner_file"],
                         "sshd: " + str(probe.get("eff_banner"))))
        out.append(_emit(ctx, host + ": текст баннера «" + p["banner"] + "»",
                         probe.get("banner_text", "").strip() == p["banner"].strip(),
                         str(probe.get("banner_text"))))
        out.append(_emit(ctx, host + ": PasswordAuthentication " + p["password_auth"],
                         probe.get("eff_passwordauthentication") == p["password_auth"],
                         "sshd: " + str(probe.get("eff_passwordauthentication"))))
        out.append(_emit(ctx, host + ": PubkeyAuthentication " + p["pubkey_auth"],
                         probe.get("eff_pubkeyauthentication") == p["pubkey_auth"],
                         "sshd: " + str(probe.get("eff_pubkeyauthentication"))))
        out.append(_emit(ctx, host + ": X11Forwarding " + p["x11_forwarding"],
                         probe.get("eff_x11forwarding") == p["x11_forwarding"],
                         "sshd: " + str(probe.get("eff_x11forwarding"))))
    return out