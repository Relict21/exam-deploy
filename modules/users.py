"""Пользователи: sshuser на серверах и net_admin на роутерах.

Модуль закрывает пункт задания «Управление пользователями»:
  * sshuser (uid из cfg['users']['sshuser']['uid'] = 2026, пароль
    P@ssw0rd из cfg['global']['password_sshuser'], членство в wheel,
    sudo без пароля) — на HQ-SRV и BR-SRV (cfg['users']['sshuser']['on']);
  * net_admin (uid 2027, пароль из cfg['global']['password_netadmin'],
    максимальные привилегии: wheel/sudo + группы управления, sudo NOPASSWD)
    — на HQ-RTR и BR-RTR (cfg['users']['net_admin']['on']).

Пароль задаём через `openssl passwd -6` (SHA-512) и `usermod -p`;
sudo-файл кладём в /etc/sudoers.d с режимом 0440 и проверяем `visudo -c`.
Пользователи создаём через useradd/groupadd с фолбэками (система без
useradd — тогда только getent-проверки, без падения).
Модуль применяется только к Linux-бренчам: для Eltex ESR (вариант 2)
учётные записи заводского типа создаёт platforms/eltex.py.
"""
from __future__ import annotations

import shlex

from core import config as C
from core.errors import StepError

NAME = "users"
STEP = NAME                       # движок может искать любое из этих имён
TITLE = "Пользователи: sshuser (серверы) и net_admin (роутеры)"

_HEAD = "#!/bin/bash\nset -euo pipefail\n\n"

# дополнительные группы: [обязательные если есть, опциональные]
_EXTRA_GROUPS = {
    "sshuser": (["wheel"], []),
    "net_admin": (["wheel", "sudo"], ["frr", "frrvty", "quagga"]),
}

_PASSWORD_KEYS = {
    "sshuser": "global.password_sshuser",
    "net_admin": "global.password_netadmin",
}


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

def _spec(ctx, key):
    """Описание пользователя из cfg['users'][<key>] (+ пароль и хосты)."""
    cfg = ctx.cfg
    node = C.get(cfg, "users." + key, None)
    if not isinstance(node, dict):
        node = {}

    uid = node.get("uid")
    if uid in (None, ""):
        uid = C.get(cfg, "global.uid_sshuser", 0) if key == "sshuser" else 0
    uid = int(uid or 0)

    pw_ref = str(node.get("password_ref", "") or "")
    password = str(C.get(cfg, pw_ref, "") or "") if pw_ref else ""
    if not password:
        password = str(C.get(cfg, _PASSWORD_KEYS.get(key, "global.password_" + key),
                             "") or "")
    if not password:
        raise StepError("users: не задан пароль для " + key +
                        " (users." + key + ".password_ref / global)")

    on = node.get("on") or []
    if isinstance(on, str):
        on = [h for h in on.replace(",", " ").split() if h]
    hosts = []
    for host in on:
        osname = str(C.get(cfg, "os." + str(host), "") or "")
        if osname.startswith("alt"):
            hosts.append(str(host))
        else:
            ctx.log.warn("users: " + key + " не создаём на " + str(host) +
                         " (" + osname + ") — не Linux, см. platforms/eltex.py")

    required, optional = _EXTRA_GROUPS.get(key, ([], []))
    return {
        "name": key,
        "uid": uid,
        "password": password,
        "shell": str(node.get("shell", "/bin/bash") or "/bin/bash"),
        "home": str(node.get("home", "/home/" + key) or ("/home/" + key)),
        "max_priv": bool(node.get("max_privileges", key == "net_admin")),
        "sudo_nopass": bool(node.get("sudo_nopass", True)),
        "hosts": hosts,
        "groups_req": required,
        "groups_opt": optional,
        "sudoers": "/etc/sudoers.d/" + key,
    }


def _sudoers_content(s):
    """sudo-файл: NOPASSWD (для net_admin — максимальные привилегии)."""
    line = s["name"] + " ALL=(ALL:ALL) NOPASSWD: ALL"
    if not s["sudo_nopass"]:
        line = s["name"] + " ALL=(ALL:ALL) ALL"
    return ("# Сгенерировано модулем users (exam-deploy).\n"
            "# " + s["name"] + ": полные права" +
            (" без пароля" if s["sudo_nopass"] else " (с паролем)") + ".\n"
            "# net_admin на роутерах = максимальные привилегии (priv 15),\n"
            "# привязка уровня к сетевому оборудованию — в модуле radius.\n"
            + line + "\n")


# --------------------------------------------------------------- скрипты

def _apply_script(s):
    """Идемпотентно создаёт пользователя, группы, пароль. sudoers — отдельно."""
    grp_req = " ".join(s["groups_req"])
    grp_opt = " ".join(s["groups_opt"])
    return _script([
        "# ---- утилиты",
        "have() { command -v \"$1\" >/dev/null 2>&1 || [ -x \"/usr/sbin/$1\" ] || [ -x \"/sbin/$1\" ]; }",
        "",
        "NAME=" + _q(s["name"]),
        "UID_WANT=" + _q(s["uid"]),
        "HOME_DIR=" + _q(s["home"]),
        "SHELL_BIN=" + _q(s["shell"]),
        "PASS=" + _q(s["password"]),
        "GROUPS_REQ=" + _q(grp_req),
        "GROUPS_OPT=" + _q(grp_opt),
        "# ---- режим: " + ("максимальные привилегии" if s["max_priv"] else "обычный пользователь"),
        "",
        "# ---- 0. openssl нужен для хеша пароля",
        "if ! have openssl; then",
        "  apt-get install -y openssl >/dev/null 2>&1 || true",
        "fi",
        "if ! have openssl; then",
        "  echo \"ERROR: openssl недоступен, не могу построить хеш пароля\" >&2",
        "  exit 1",
        "fi",
        "",
        "# ---- 1. первичная группа",
        "if ! getent group \"$NAME\" >/dev/null; then",
        "  if have groupadd; then",
        "    groupadd -g \"$UID_WANT\" \"$NAME\" 2>/dev/null || groupadd \"$NAME\" 2>/dev/null || true",
        "  fi",
        "fi",
        "",
        "# ---- 2. пользователь (useradd с фолбэком на usermod)",
        "if getent passwd \"$NAME\" >/dev/null; then",
        "  if have usermod; then",
        "    usermod -d \"$HOME_DIR\" -s \"$SHELL_BIN\" \"$NAME\" 2>/dev/null || true",
        "    usermod -u \"$UID_WANT\" \"$NAME\" 2>/dev/null || true",
        "  fi",
        "else",
        "  PGID=\"$(getent group \"$NAME\" 2>/dev/null | cut -d: -f3)\"",
        "  if have useradd && [ -n \"$PGID\" ]; then",
        "    useradd -u \"$UID_WANT\" -g \"$PGID\" -d \"$HOME_DIR\" -m -s \"$SHELL_BIN\" \"$NAME\" 2>/dev/null \\",
        "      || useradd -d \"$HOME_DIR\" -m -s \"$SHELL_BIN\" \"$NAME\"",
        "  elif have useradd; then",
        "    useradd -u \"$UID_WANT\" -d \"$HOME_DIR\" -m -s \"$SHELL_BIN\" \"$NAME\" 2>/dev/null \\",
        "      || useradd -d \"$HOME_DIR\" -m -s \"$SHELL_BIN\" \"$NAME\"",
        "  else",
        "    echo \"ERROR: ни useradd, ни системы пользователей — создайте $NAME вручную\" >&2",
        "    exit 1",
        "  fi",
        "fi",
        "# гарантируем uid из cfg (если useradd создал с другим)",
        "if have usermod; then",
        "  CUR_UID=\"$(getent passwd \"$NAME\" | cut -d: -f3)\"",
        "  if [ \"$CUR_UID\" != \"$UID_WANT\" ]; then usermod -u \"$UID_WANT\" \"$NAME\" 2>/dev/null || true; fi",
        "fi",
        "mkdir -p \"$HOME_DIR\"",
        "chown \"$NAME\":\"$NAME\" \"$HOME_DIR\" 2>/dev/null || true",
        "chmod 750 \"$HOME_DIR\" 2>/dev/null || true",
        "",
        "# ---- 3. дополнительные группы (wheel/sudo и.т.п.)",
        "for g in $GROUPS_REQ; do",
        "  if [ -n \"$g\" ] && getent group \"$g\" >/dev/null; then",
        "    if ! id -nG \"$NAME\" 2>/dev/null | tr ' ' '\\n' | grep -qx \"$g\"; then",
        "      usermod -aG \"$g\" \"$NAME\" 2>/dev/null || true",
        "    fi",
        "  fi",
        "done",
        "for g in $GROUPS_OPT; do",
        "  if [ -n \"$g\" ] && getent group \"$g\" >/dev/null; then",
        "    if ! id -nG \"$NAME\" 2>/dev/null | tr ' ' '\\n' | grep -qx \"$g\"; then",
        "      usermod -aG \"$g\" \"$NAME\" 2>/dev/null || true",
        "    fi",
        "  fi",
        "done",
        "",
        "# ---- 4. пароль: openssl passwd -6 + usermod -p",
        "HASH=\"$(openssl passwd -6 \"$PASS\")\"",
        "if have usermod; then",
        "  usermod -p \"$HASH\" \"$NAME\" || { echo \"$NAME:$HASH\" | chpasswd -e; }",
        "else",
        "  echo \"$NAME:$HASH\" | chpasswd -e",
        "fi",
        "",
        "# ---- 5. sudo: includedir + валидация (файл кладёт ctx.put)",
        "SUDOERS=" + _q(s["sudoers"]),
        "if [ -f /etc/sudoers ] && ! grep -Eq '^[[:space:]]*#?includedir[[:space:]]+/etc/sudoers.d' /etc/sudoers; then",
        "  printf '\\n#includedir /etc/sudoers.d\\n' >> /etc/sudoers",
        "fi",
        "if [ -f \"$SUDOERS\" ]; then",
        "  if have visudo; then",
        "    if ! visudo -cf \"$SUDOERS\" >/tmp/visudo.out 2>&1; then",
        "      echo \"ERROR: $SUDOERS невалиден:\" >&2",
        "      cat /tmp/visudo.out >&2 || true",
        "      exit 1",
        "    fi",
        "  fi",
        "  chmod 0440 \"$SUDOERS\"",
        "  chown root:root \"$SUDOERS\" 2>/dev/null || true",
        "else",
        "  echo \"ERROR: $SUDOERS отсутствует\" >&2",
        "  exit 1",
        "fi",
        "",
        "# ---- 6. максимальные привилегии",
        "# членство в wheel + NOPASSWD в " + s["sudoers"],
        "# уже дают максимальные привилегии на Linux-роутере.",
        "# Уровень 15 на сетевом оборудовании (ESR) привязывается",
        "# через AAA/RADIUS — см. модуль radius.",
        "# ---- факты",
        "echo \"FACT:uid:$(getent passwd \"$NAME\" 2>/dev/null | cut -d: -f3 || true)\"",
        "echo \"FACT:home:$(getent passwd \"$NAME\" 2>/dev/null | cut -d: -f6 || true)\"",
        "echo \"FACT:shell:$(getent passwd \"$NAME\" 2>/dev/null | cut -d: -f7 || true)\"",
        "echo \"FACT:groups:$(id -nG \"$NAME\" 2>/dev/null | tr ' ' ',' || true)\"",
    ])


def _probe_script(s):
    """Читаем текущее состояние пользователя (только чтение)."""
    return _script([
        "have() { command -v \"$1\" >/dev/null 2>&1 || [ -x \"/usr/sbin/$1\" ] || [ -x \"/sbin/$1\" ]; }",
        "NAME=" + _q(s["name"]),
        "SUDOERS=" + _q(s["sudoers"]),
        "echo \"FACT:exists:$(getent passwd \"$NAME\" >/dev/null 2>&1 && echo 1 || echo 0)\"",
        "echo \"FACT:uid:$(getent passwd \"$NAME\" 2>/dev/null | cut -d: -f3 || true)\"",
        "echo \"FACT:home:$(getent passwd \"$NAME\" 2>/dev/null | cut -d: -f6 || true)\"",
        "echo \"FACT:shell:$(getent passwd \"$NAME\" 2>/dev/null | cut -d: -f7 || true)\"",
        "echo \"FACT:groups:$(id -nG \"$NAME\" 2>/dev/null | tr ' ' ',' || true)\"",
        "HASH=\"$(getent shadow \"$NAME\" 2>/dev/null | cut -d: -f2 || true)\"",
        "echo \"FACT:hash:$(printf '%s' \"$HASH\" | cut -c1-3)\"",
        "echo \"FACT:sudoers:$( [ -f \"$SUDOERS\" ] && echo 1 || echo 0)\"",
        "echo \"FACT:sudoers_mode:$(stat -c '%a' \"$SUDOERS\" 2>/dev/null || true)\"",
        "echo \"FACT:visudo:$(have visudo && visudo -cf \"$SUDOERS\" >/dev/null 2>&1 && echo 1 || echo 0)\"",
        "echo \"FACT:includedir:$(grep -Eq '^[[:space:]]*#?includedir[[:space:]]+/etc/sudoers.d' /etc/sudoers 2>/dev/null && echo 1 || echo 0)\"",
        "NOPASS=0",
        "if have sudo; then",
        "  if sudo -l -U \"$NAME\" 2>/dev/null | grep -q 'NOPASSWD'; then NOPASS=1; fi",
        "fi",
        "echo \"FACT:nopasswd:$NOPASS\"",
    ])


# --------------------------------------------------------------- API

def apply(ctx):
    """Создаёт пользователей из cfg['users']. Возвращает факты."""
    keys = ["sshuser", "net_admin"]
    facts = {}
    for key in keys:
        s = _spec(ctx, key)
        if not s["hosts"]:
            ctx.log.warn("users: для " + key + " нет Linux-хостов — пропуск")
            facts[key] = {"hosts": []}
            continue
        # sudoers-файл кладём на каждый хост (ctx.put сам бэкапит)
        for host in s["hosts"]:
            _put(ctx, host, s["sudoers"], _sudoers_content(s), mode=0o440)

        host_facts = {}
        for host in s["hosts"]:
            step = NAME + "." + key + "." + host
            if ctx.done(step):
                ctx.log.info("[" + host + "] " + key + " уже создан — читаю факты")
            else:
                ctx.step_msg("users " + host + ": " + key + " uid=" + str(s["uid"]) +
                             (" (макс. привилегии)" if s["max_priv"] else ""))
                _run(ctx, host, _apply_script(s), NAME + "-" + key, timeout=300)
                if not _dry(ctx):
                    ctx.mark(step)
            host_facts[host] = _facts(_run(ctx, host, _probe_script(s),
                                           NAME + "-" + key + "-probe",
                                           timeout=120).out)
            _report(ctx, step, TITLE + " — " + host + "/" + key, [
                "uid: " + str(host_facts[host].get("uid", "—")),
                "группы: " + str(host_facts[host].get("groups", "—")),
                "хеш пароля: " + str(host_facts[host].get("hash", "—")) + " (SHA-512 = $6$)",
                "sudoers: " + s["sudoers"] + " mode " +
                str(host_facts[host].get("sudoers_mode", "—")),
            ])
        facts[key] = {"hosts": list(s["hosts"]), "uid": s["uid"],
                      "max_privileges": s["max_priv"], "hosts_facts": host_facts}
    return facts


def check(ctx):
    out = []
    for key in ["sshuser", "net_admin"]:
        s = _spec(ctx, key)
        if not s["hosts"]:
            continue
        for host in s["hosts"]:
            f = _facts(_run(ctx, host, _probe_script(s), NAME + "-" + key + "-check",
                            timeout=120).out)
            pre = host + "/" + key
            out.append(_emit(ctx, pre + ": пользователь существует",
                             f.get("exists") == "1",
                             "getent passwd " + key))
            out.append(_emit(ctx, pre + ": uid = " + str(s["uid"]),
                             f.get("uid") == str(s["uid"]),
                             "getent: " + str(f.get("uid"))))
            out.append(_emit(ctx, pre + ": домашний каталог " + s["home"],
                             f.get("home") == s["home"],
                             "getent: " + str(f.get("home"))))
            out.append(_emit(ctx, pre + ": оболочка " + s["shell"],
                             f.get("shell") == s["shell"],
                             "getent: " + str(f.get("shell"))))
            groups = [g for g in (f.get("groups", "") or "").split(",") if g]
            out.append(_emit(ctx, pre + ": группа wheel (полные права)",
                             "wheel" in groups,
                             "id -nG: " + str(f.get("groups"))))
            out.append(_emit(ctx, pre + ": пароль задан, хеш SHA-512 ($6$)",
                             f.get("hash") == "$6$",
                             "getent shadow: " + str(f.get("hash"))))
            out.append(_emit(ctx, pre + ": sudoers " + s["sudoers"] + " существует",
                             f.get("sudoers") == "1",
                             "файл: " + s["sudoers"]))
            out.append(_emit(ctx, pre + ": sudoers mode 0440",
                             f.get("sudoers_mode") == "440",
                             "stat: " + str(f.get("sudoers_mode"))))
            out.append(_emit(ctx, pre + ": sudoers проходит visudo -c",
                             f.get("visudo") == "1",
                             "visudo -cf " + s["sudoers"]))
            out.append(_emit(ctx, pre + ": #includedir /etc/sudoers.d",
                             f.get("includedir") == "1",
                             "/etc/sudoers"))
            if s["sudo_nopass"]:
                out.append(_emit(ctx, pre + ": sudo NOPASSWD",
                                 f.get("nopasswd") == "1",
                                 "sudo -l -U " + key))
            if s["max_priv"]:
                out.append(_emit(ctx, pre + ": максимальные привилегии (wheel + NOPASSWD)",
                                 ("wheel" in groups) and (f.get("nopasswd") == "1") and
                                 (f.get("sudoers_mode") == "440"),
                                 "groups=" + str(f.get("groups")) +
                                 ", nopasswd=" + str(f.get("nopasswd")) +
                                 ", mode=" + str(f.get("sudoers_mode"))))
    return out