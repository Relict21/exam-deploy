"""Транспорт исполнения: локально, по SSH, на Proxmox и на Eltex ESR.

Каждый Shell умеет:
    run(cmd)              -> ExecResult
    run_script(body)      -> ExecResult   (bash -s, при besoin под sudo)
    put(path, content)    -> ExecResult   (atomarная запись файла)
    get(path)             -> str
"""
from __future__ import annotations

import base64
import os
import shlex
import subprocess
import time


class ExecResult:
    __slots__ = ("rc", "out", "cmd", "host")

    def __init__(self, rc=0, out="", cmd="", host=""):
        self.rc, self.out, self.cmd, self.host = rc, out, cmd, host

    def __bool__(self):
        return self.rc == 0

    def __repr__(self):
        return f"<ExecResult {self.host} rc={self.rc} out={self.out[:200]!r}>"


class Shell:
    kind = "base"

    def __init__(self, name="shell", log=None):
        self.name, self.log = name, log

    # --- реализации переопределяют эти методы
    def _exec(self, cmd: str, stdin: str = "", timeout: int = 900) -> ExecResult:
        raise NotImplementedError

    def run(self, cmd: str, timeout: int = 900) -> ExecResult:
        return self._exec(cmd, "", timeout)

    def run_script(self, body: str, sudo=True, timeout: int = 900) -> ExecResult:
        if sudo:
            pw = getattr(self, "password", "") or ""
            if pw:
                cmd = f"echo {shlex.quote(pw)} | sudo -S -p '' bash -s"
            else:
                cmd = "sudo -n bash -s"
        else:
            cmd = "bash -s"
        return self._exec(cmd, body, timeout)

    def put(self, path: str, content: str, mode=0o644) -> ExecResult:
        b64 = base64.b64encode(content.encode("utf-8")).decode()
        body = (
            "set -e\n"
            f"umask 077\n"
            f"tmp=$(mktemp /tmp/.put.XXXXXX)\n"
            f"echo {b64} | base64 -d > \"$tmp\"\n"
            f"mkdir -p $(dirname {shlex.quote(path)})\n"
            f"cat \"$tmp\" > {shlex.quote(path)}\n"
            f"chmod {mode:o} {shlex.quote(path)}\n"
            f"rm -f \"$tmp\"\n"
            "sync\n"
        )
        return self.run_script(body, sudo=True)

    def get(self, path: str) -> str:
        res = self.run(f"cat {shlex.quote(path)} 2>/dev/null || true")
        return res.out

    def close(self):
        pass


class LocalShell(Shell):
    kind = "local"

    def __init__(self, name="local", log=None, password=""):
        super().__init__(name, log)
        self.password = password

    def _exec(self, cmd, stdin="", timeout=900):
        proc = subprocess.run(["bash", "-lc", cmd], input=stdin, capture_output=True,
                              text=True, timeout=timeout, encoding="utf-8", errors="replace")
        out = (proc.stdout or "") + (proc.stderr or "")
        return ExecResult(proc.returncode, out, cmd, self.name)


class SkipShell(Shell):
    """Заглушка для режима --device: шаги, относящиеся к ДРУГИМ устройствам,
    не выполняются. Возвращает «успех», чтобы модули корректно перебирали хосты.
    """

    kind = "skip"

    def __init__(self, name="skip", log=None, target=""):
        super().__init__(name, log)
        self.password = ""
        self.target = target

    def _exec(self, cmd, stdin="", timeout=900):
        msg = "[device-mode: настраивается только %s]" % (self.target or "-")
        return ExecResult(0, msg, cmd, self.name)

    def put(self, path, content, mode=0o644):
        return ExecResult(0, "[device-mode]", path, self.name)


class SshShell(Shell):
    """SSH-транспорт: paramiko если доступен, иначе ssh/plink CLI."""
    kind = "ssh"

    def __init__(self, name, host, user="root", password="", port=22, key=None,
                 log=None, timeout=900, connect_timeout=20):
        super().__init__(name, log)
        self.host, self.user, self.password, self.port, self.key = host, user, password, int(port), key
        self.default_timeout, self.connect_timeout = timeout, connect_timeout
        self._client = None
        self._backend = None

    # -- paramiko backend
    def _paramiko(self):
        if self._client is not None:
            return self._client
        import paramiko  # noqa
        cli = paramiko.SSHClient()
        cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        kwargs = dict(hostname=self.host, port=self.port, username=self.user,
                      timeout=self.connect_timeout, banner_timeout=self.connect_timeout,
                      auth_timeout=self.connect_timeout, look_for_keys=False,
                      allow_agent=False)
        if self.key:
            kwargs["key_filename"] = self.key
        else:
            kwargs["password"] = self.password
        cli.connect(**kwargs)
        self._client = cli
        return cli

    def _paramiko_exec(self, cmd, stdin="", timeout=900):
        cli = self._paramiko()
        transport = cli.get_transport()
        chan = transport.open_session()
        chan.settimeout(timeout)
        chan.exec_command(f"bash -lc {shlex.quote(cmd)}")
        if stdin:
            chan.sendall(stdin.encode())
            chan.shutdown_write()
        out = b""
        while True:
            if chan.recv_ready():
                out += chan.recv(65536)
            elif chan.exit_status_ready() and not chan.recv_ready():
                break
            else:
                time.sleep(0.05)
        try:
            rc = chan.recv_exit_status()
        except Exception:
            rc = 0
        chan.close()
        return ExecResult(rc, out.decode("utf-8", "replace"), cmd, self.name)

    # -- CLI backend (ssh/plink)
    def _cli_exec(self, cmd, stdin="", timeout=900):
        from .shellcli import build_argv
        argv = build_argv(self.host, self.user, self.password, self.port, self.key)
        full = argv + ["bash -lc " + shlex.quote(cmd)]
        try:
            proc = subprocess.run(full, input=stdin, capture_output=True, text=True,
                                  timeout=timeout, encoding="utf-8", errors="replace")
        except FileNotFoundError as exc:
            raise RuntimeError(f"SSH-клиент недоступен ({exc}). "
                               "Установите paramiko (pip install paramiko) либо OpenSSH/plink")
        return ExecResult(proc.returncode, (proc.stdout or "") + (proc.stderr or ""), cmd, self.name)

    def _exec(self, cmd, stdin="", timeout=900):
        if self._backend is None:
            try:
                import paramiko  # noqa
                self._backend = "paramiko"
            except Exception:
                self._backend = "cli"
        if self._backend == "paramiko":
            try:
                return self._paramiko_exec(cmd, stdin, timeout)
            except Exception as exc:
                if self.log:
                    self.log.debug(f"[{self.name}] paramiko не справился ({exc}), пробую CLI")
                self._backend = "cli"
        return self._cli_exec(cmd, stdin, timeout)

    def alive(self):
        return self.run("true").rc == 0

    def close(self):
        if self._client:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None


class PveShell(SshShell):
    """Shell на ноде Proxmox (нужен для qm/pvesh/snapshots)."""
    kind = "pve"


class DryShell(Shell):
    """Ничего не выполняет, всё протоколирует. Используется в --dry-run."""
    kind = "dry"

    def __init__(self, name="dry", log=None, sink=None):
        super().__init__(name, log)
        self.password = ""
        self.sink = sink if sink is not None else []

    def _exec(self, cmd, stdin="", timeout=900):
        self.sink.append(("run", self.name, cmd, stdin))
        return ExecResult(0, "[dry-run]", cmd, self.name)

    def put(self, path, content, mode=0o644):
        self.sink.append(("put", self.name, path, content))
        return ExecResult(0, "[dry-run]", path, self.name)


def make_shell(spec, name=None, log=None, dry=False, sink=None):
    """Создаёт Shell по описанию из конфига: platform.access.<host>."""
    if dry:
        return DryShell(name or (spec or {}).get("host") or "dry", log=log, sink=sink)
    spec = spec or {}
    kind = (spec.get("kind") or "ssh").lower()
    if kind == "local":
        return LocalShell(name=name or "local", log=log, password=spec.get("password", ""))
    if kind in ("ssh", "pve"):
        from .errors import StepError
        host_name = spec.get("host")
        if not host_name:
            raise StepError(
                "Не настроен доступ к устройству '%s': заполните platform.access.%s.host "
                "(IP/имя) в конфиге или в мастере (--wizard)" % (name or "?", name or "?"))
        cls = PveShell if kind == "pve" else SshShell
        return cls(name=name or host_name, host=host_name,
                   user=spec.get("user", "root"), password=spec.get("password", ""),
                   port=int(spec.get("port", 22) or 22), key=spec.get("key") or None,
                   log=log)
    raise ConfigError(f"Неизвестный тип доступа: {kind}")