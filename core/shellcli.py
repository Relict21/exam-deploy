"""Сборка argv для SSH-клиентов: PuTTY plink (Windows) и OpenSSH.

Нужен core.shell.SshShell для CLI-бэкенда:

    argv = build_argv(host, user, password, port, key)
    subprocess.run(argv + ["bash -lc " + shlex.quote(cmd)])

Зачем отдельный модуль:
  * plink умеет пароль прямо в argv (-pw); на Windows это обычно самый простой путь;
  * OpenSSH пароль в argv не принимает — используется SSH_ASKPASS: временный
    скрипт, который печатает пароль; сам пароль в командной строке не виден;
  * файл askpass кэшируется в tempfile.gettempdir() и перезаписывается только
    при смене пароля/хоста/порта (идемпотентность + минимум обращений к ФС).

Особенности платформ:
  * Windows: UserKnownHostsFile=NUL (специальное имя NULL-устройства), askpass — .cmd;
  * Linux:   UserKnownHostsFile=/dev/null, askpass — /bin/sh-скрипт;
  * имя файла известных хостов можно переопределить: EXAM_SSH_KNOWN_HOSTS.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import stat  # noqa: F401  (права на askpass-скрипт; на Windows не применяются)
import tempfile

IS_WINDOWS = os.name == "nt"

# Обёртка setsid: убираем управляющий терминал, чтобы ssh гарантированно
# обращался к askpass, а не читал пароль из /dev/tty. Только для POSIX
# (на Windows используем plink).
USE_SETSID = not IS_WINDOWS

# "force" — ssh обязательно спрашивает askpass. Значение never заставило бы ssh
# висеть на запросе пароля из /dev/tty; под subprocess без tty askpass и так
# используется, но force делает поведение детерминированным на любой версии ssh.
ASKPASS_REQUIRE = "force"

# Куда plink/ssh могут быть установлены помимо PATH.
_PLINK_WIN_PATHS = (
    r"C:\Program Files\PuTTY\plink.exe",
    r"C:\Program Files (x86)\PuTTY\plink.exe",
)
_SSH_WIN_PATHS = (r"C:\Windows\System32\OpenSSH\ssh.exe",)

# "<host>|<user>|<port>" -> (путь к askpass, пароль) — чтобы не переписывать файл
_ASKPASS_CACHE = {}

__all__ = ["build_argv", "plink_path", "ssh_path", "askpass_env", "cleanup"]


# ------------------------------------------------------------------ поиск клиентов

def plink_path():
    """Путь к plink или None (PuTTY на Windows — штатный SSH-клиент экзамена)."""
    found = shutil.which("plink")
    if found:
        return found
    if IS_WINDOWS:
        for path in _PLINK_WIN_PATHS:
            if os.path.isfile(path):
                return path
    return None


def ssh_path():
    """Путь к OpenSSH-клиенту (ssh)."""
    found = shutil.which("ssh")
    if found:
        return found
    if IS_WINDOWS:
        for path in _SSH_WIN_PATHS:
            if os.path.isfile(path):
                return path
    return "ssh"


def _setsid_path():
    found = shutil.which("setsid")
    return found or None


def _known_hosts_file():
    """Файл known_hosts: NULL-устройство, чтобы не засорять и не спрашивать."""
    override = os.environ.get("EXAM_SSH_KNOWN_HOSTS")
    if override:
        return override
    return "NUL" if IS_WINDOWS else "/dev/null"


# ------------------------------------------------------------------ askpass

def _write_file(path, content, executable=False):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)
    if executable:
        try:
            mode = os.stat(path).st_mode
            os.chmod(path, mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        except OSError:
            pass
    return path


def _askpass_script(host, password):
    """Текст askpass: печатает пароль в stdout (ssh читает первую строку)."""
    delim = "EXAM_ASKPASS_EOF"
    while delim in (password or ""):
        delim += "X"
    return (
        "#!/bin/sh\n"
        "# exam-deploy: SSH_ASKPASS-обёртка, выводит пароль из конфига.\n"
        "# Файл создаётся core/shellcli.py, удаляется cleanup().\n"
        "cat <<'" + delim + "'\n"
        + (password or "") + "\n"
        + delim + "\n"
    )


def _askpass_cmd(secret_path):
    """Windows-вариант: пароль лежит отдельным файлом, чтобы не экранировать %&^."""
    return (
        "@echo off\r\n"
        "rem exam-deploy: SSH_ASKPASS-обёртка, печатает пароль из секрет-файла\r\n"
        'type "' + secret_path + '"\r\n'
    )


def askpass_path(host, user, password, port):
    """Кэшированный askpass-файл для (host, user, port). Перезапись при смене пароля."""
    key = "|".join([str(host), str(user), str(port)])
    sig = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    tmpdir = tempfile.gettempdir()
    cached = _ASKPASS_CACHE.get(key)
    if cached and cached[1] == password and os.path.isfile(cached[0]):
        return cached[0]

    stem = os.path.join(tmpdir, "exam-askpass-" + sig)
    if IS_WINDOWS:
        secret = stem + ".secret"
        path = stem + ".cmd"
        _write_file(secret, (password or "") + "\r\n")
        _write_file(path, _askpass_cmd(secret))
    else:
        path = stem + ".sh"
        _write_file(path, _askpass_script(host, password), executable=True)
    _ASKPASS_CACHE[key] = (path, password)
    return path


def askpass_env(path):
    """Env для ssh: путь к askpass + режим 'force' (см. ASKPASS_REQUIRE)."""
    env = os.environ
    env["SSH_ASKPASS"] = path
    env["SSH_ASKPASS_REQUIRE"] = ASKPASS_REQUIRE
    env.pop("SSH_ASKPASS_DISPLAY", None)
    return env


def cleanup():
    """Удалить кэшированные askpass-файлы (по завершении прогона)."""
    for _key, (path, _pw) in list(_ASKPASS_CACHE.items()):
        for suffix in ("", ".secret"):
            target = path + suffix
            try:
                if os.path.isfile(target):
                    os.remove(target)
            except OSError:
                pass
    _ASKPASS_CACHE.clear()


# ------------------------------------------------------------------ argv

def _ssh_options(port, user):
    return [
        "-p", str(port),
        "-l", user or "root",
        "-o", "StrictHostKeyChecking=no",
        "-o", "UserKnownHostsFile=" + _known_hosts_file(),
        "-o", "LogLevel=ERROR",
        "-o", "ConnectTimeout=20",
    ]


def build_argv(host, user, password, port, key=None):
    """argv для SSH-подключения. Пароль либо -pw (plink), либо через SSH_ASKPASS.

    host     — IP/имя целевого устройства;
    user     — пользователь (root и т.п.);
    password — пароль (не попадает в argv для OpenSSH);
    port     — TCP-порт SSH;
    key      — путь к приватному ключу (тогда пароль не нужен вообще).
    """
    if not host:
        raise ValueError("build_argv: не задан host")
    port = int(port or 22)

    # --- plink (Windows)
    plink = plink_path()
    if plink:
        argv = [plink, "-ssh", "-P", str(port), "-l", user or "root"]
        if key:
            argv += ["-i", key]
        elif password:
            argv += ["-pw", password]
        return argv

    # --- OpenSSH
    ssh = ssh_path()
    opts = _ssh_options(port, user)
    if key:
        # ключ: пароль не спрашиваем, агент не трогаем
        return [ssh] + opts + ["-i", key, "-o", "IdentitiesOnly=yes", host]
    if not password:
        # нет ни ключа, ни пароля: ssh повиснет на запросе пароля.
        # Всё равно возвращаем корректный argv — вызывающий код решит, что делать.
        return [ssh] + opts + [host]

    askpass = askpass_path(host, user, password, port)
    askpass_env(askpass)
    argv = [ssh] + opts + [host]
    if USE_SETSID:
        setsid = _setsid_path()
        if setsid:
            argv = [setsid] + argv
    return argv


if __name__ == "__main__":  # небольшая самопроверка: python -m core.shellcli <host>
    import sys

    _host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
    _user = sys.argv[2] if len(sys.argv) > 2 else "root"
    _port = int(sys.argv[3]) if len(sys.argv) > 3 else 2026
    print("plink:", plink_path())
    print("ssh:", ssh_path())
    print("known_hosts:", _known_hosts_file())
    print("argv:", " ".join(build_argv(_host, _user, "", _port, None)))
    print("argv+key:", " ".join(build_argv(_host, _user, "", _port, "id_rsa")))