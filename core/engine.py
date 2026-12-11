"""Движок выполнения шагов: контекст, порядок, идемпотентность, отчёт."""
from __future__ import annotations

import importlib
import os
import shlex
import time

from . import config as C
from . import shell as shell_mod
from .errors import StepError
from .report import Report


class Step:
    def __init__(self, sid, title, fn, hosts=(), when=None, desc=""):
        self.id, self.title, self.fn = sid, title, fn
        self.hosts = tuple(hosts)
        self.when = when
        self.desc = desc

    def enabled(self, cfg):
        if self.when and not self.when(cfg):
            return False
        return True

    def __repr__(self):
        return f"<Step {self.id}: {self.title}>"


class Ctx:
    """Контекст одного запуска. Передаётся в apply(ctx) каждого модуля."""

    def __init__(self, cfg, opts, log=None, dry=False, state_dir=None, build_dir=None,
                 target=None):
        self.cfg, self.opts, self.log = cfg, opts, log
        self.dry = bool(dry or getattr(opts, "dry_run", False))
        self.target = target          # режим --device: настраиваем только это устройство
        self.state_dir = state_dir or os.path.join("build", ".state")
        self.build_dir = build_dir or os.path.join("build")
        self.report = Report(cfg.get("variant", 1))
        self._shells = {}
        self._dry_sink = []
        self.failed = []

    # ------------------------------------------------------------ shells
    def access(self, host):
        acc = ((self.cfg.get("platform") or {}).get("access") or {}).get(host) or {}
        spec = dict(acc)
        if host == "local" and not spec:
            # режим local: команды virt-install выполняются на машине-хосте
            spec = {"kind": "local"}
        spec.setdefault("kind", "ssh")
        if spec.get("kind") in ("ssh", "pve") and not spec.get("host"):
            # разумное значение по умолчанию: сеть управления, затем остальные
            for name in ("hq_mgmt", "hq_srv", "br_srv", "hq_cli",
                         "link_hq_isp", "link_br_isp", "tunnel"):
                net = (self.cfg.get("net") or {}).get(name) or {}
                if host in (net.get("ips") or {}):
                    spec["host"] = net["ips"][host]
                    break
        spec.setdefault("user", "root")
        return spec

    def shell(self, host):
        if host in self._shells:
            return self._shells[host]
        if self.target and host != self.target:
            # режим --device: другие устройства этим прогоном не трогаем
            sh = shell_mod.SkipShell(name=host, log=self.log, target=self.target)
        else:
            sh = shell_mod.make_shell(self.access(host), name=host, log=self.log,
                                      dry=self.dry, sink=self._dry_sink)
        self._shells[host] = sh
        return sh

    def dry_sink(self):
        return self._dry_sink

    # ----------------------------------------------------------- execute
    def run(self, host, script, name=None, sudo=True, timeout=900):
        name = name or "script"
        os.makedirs(os.path.join(self.build_dir, "scripts"), exist_ok=True)
        path = os.path.join(self.build_dir, "scripts", f"{host}-{name}.sh")
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(script)
        except OSError:
            pass
        if self.dry:
            self.log.info(f"[dry-run] {host}: {path} ({len(script)} байт)")
            return shell_mod.ExecResult(0, "[dry-run]", path, host)
        sh = self.shell(host)
        res = sh.run_script(script, sudo=sudo, timeout=timeout)
        if res.rc != 0:
            self.log.error(f"{host}: шаг {name} завершился с кодом {res.rc}")
            self.log.error(res.out[-3000:])
        return res

    def put(self, host, path, content, mode=0o644):
        if self.dry:
            os.makedirs(os.path.join(self.build_dir, "files", host), exist_ok=True)
            local = os.path.join(self.build_dir, "files", host, path.replace("/", "_").replace(":", ""))
            with open(local, "w", encoding="utf-8") as fh:
                fh.write(content)
            self.log.info(f"[dry-run] {host}:{path} ({len(content)} байт)")
            return shell_mod.ExecResult(0, "[dry-run]", path, host)
        return self.shell(host).put(path, content, mode)

    def get(self, host, path):
        if self.dry:
            return ""
        return self.shell(host).get(path)

    # --------------------------------------------------- exec через готовый Shell
    def run_on(self, shell, body, name=None, sudo=True, timeout=900):
        """Выполнить bash-скрипт на конкретном Shell (нода PVE, L2-коммутатор и т.п.).

        В dry-run скрипт пишется в build/scripts/<host>-<name>.sh и не исполняется —
        так можно заранее посмотреть все команды для Proxmox/Eltex.
        """
        name = name or "script"
        scripts_dir = os.path.join(self.build_dir, "scripts")
        try:
            os.makedirs(scripts_dir, exist_ok=True)
        except OSError:
            pass
        path = os.path.join(scripts_dir, f"{shell.name}-{name}.sh")
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(body)
        except OSError:
            pass
        if self.dry:
            self.log.info(f"[dry-run] {shell.name}: {path} ({len(body)} байт)")
            return shell_mod.ExecResult(0, "[dry-run]", path, shell.name)
        return shell.run_script(body, sudo=sudo, timeout=timeout)

    def cmd_on(self, shell, cmd, timeout=900, sudo=False):
        if self.dry:
            self.log.debug(f"[dry-run] {shell.name}: {cmd}")
            return shell_mod.ExecResult(0, "[dry-run]", cmd, shell.name)
        return shell.run(cmd, timeout=timeout)

    def put_on(self, shell, path, content, mode=0o644):
        if self.dry:
            local = os.path.join(self.build_dir, "files", shell.name,
                                 path.replace("/", "_").replace(":", ""))
            os.makedirs(os.path.dirname(local), exist_ok=True)
            try:
                with open(local, "w", encoding="utf-8") as fh:
                    fh.write(content)
            except OSError:
                pass
            self.log.info(f"[dry-run] {shell.name}:{path} ({len(content)} байт)")
            return shell_mod.ExecResult(0, "[dry-run]", path, shell.name)
        return shell.put(path, content, mode)

    def pkg_install(self, host, packages):
        if not packages:
            return shell_mod.ExecResult(0, "", host)
        pkgs = " ".join(shlex.quote(p) for p in packages)
        script = (
            "set -euo pipefail\n"
            "export DEBIAN_FRONTEND=noninteractive\n"
            f"missing=\"\"\nfor p in {shlex.quote(' '.join(packages))}; do\n"
            "  rpm -q \"$p\" >/dev/null 2>&1 || missing=\"$missing $p\"\n"
            "done\n"
            "if [ -z \"$missing\" ]; then echo 'packages already installed'; exit 0; fi\n"
            "apt-get update -y || true\n"
            "apt-get install -y $missing\n"
        )
        return self.run(host, script, name="pkg-install")

    # ------------------------------------------------------------- state
    def _marker(self, step, host=None):
        safe = os.path.join(self.state_dir, f"variant{self.cfg.get('variant')}",
                            (host or "-"), f"{step}.done")
        return safe

    def done(self, step, host=None):
        return os.path.exists(self._marker(step, host))

    def mark(self, step, host=None):
        if self.dry:
            return                     # в dry-run маркеры не пишем — иначе реальный запуск пропустит шаги
        if self.target and host and host != self.target:
            return                     # маркеры ставим только для настраиваемого устройства
        os.makedirs(os.path.dirname(self._marker(step, host)), exist_ok=True)
        with open(self._marker(step, host), "w", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S"))

    # ------------------------------------------------------------- misc
    def step_msg(self, text):
        self.log.info(text)
        self.report.add("log", "Выполнено", [text])

    def check(self, name, ok, detail=""):
        self.report.check(name, ok, detail)
        if self.log:
            (self.log.info if ok else self.log.warn)(f"[check] {name}: {'OK' if ok else 'FAIL'} {detail}")
        return ok

    def host_ip(self, host, net=None):
        for name, n in (self.cfg.get("net") or {}).items():
            if net and name != net:
                continue
            if host in (n.get("ips") or {}):
                return n["ips"][host]
        if net:
            raise StepError(f"Для {host} не задан адрес в сети {net}")
        raise StepError(f"Для {host} не задан ни один адрес")

    def resolve(self, expr):
        return C.resolve_ip(self.cfg, expr)


class Engine:
    def __init__(self, ctx):
        self.ctx = ctx

    def run(self, steps):
        cfg = self.ctx.cfg
        skip = set((cfg.get("tasks") or {}).get("skip") or [])
        only = set((cfg.get("tasks") or {}).get("only") or [])
        cli_skip = set(getattr(self.ctx.opts, "skip", []) or [])
        cli_only = set(getattr(self.ctx.opts, "only", []) or [])
        skip |= cli_skip
        if cli_only:
            only = cli_only
        results = []
        for step in steps:
            sid = step.id
            if sid in skip or (only and sid not in only):
                self.ctx.log.info(f"— пропуск шага {sid} ({step.title})")
                results.append((sid, "skip", 0.0))
                continue
            if not step.enabled(cfg):
                self.ctx.log.info(f"— шаг {sid} отключён в конфиге")
                results.append((sid, "off", 0.0))
                continue
            started = time.time()
            ok, detail = self._invoke(step)
            took = time.time() - started
            results.append((sid, "ok" if ok else "fail", took))
        return results

    def _invoke(self, step):
        ctx = self.ctx
        ctx.log.info(f"=== {step.id}: {step.title}")
        for host in step.hosts:
            if ctx.done(step.id, host):
                ctx.log.info(f"    {host}: уже выполнено ранее, пропуск (marker)")
        try:
            fn = self._resolve(step.fn)
            facts = fn(ctx) or {}
            if isinstance(facts, dict):
                for host in step.hosts:
                    ctx.mark(step.id, host)
                ctx.report.fact(step.id, facts.get("summary", "выполнено"))
                ctx.report.add(step.id, step.title, facts.get("lines") or [step.desc or "выполнено"])
            else:
                for host in step.hosts:
                    ctx.mark(step.id, host)
                ctx.report.add(step.id, step.title, [str(facts)])
            return True, ""
        except StepError as exc:
            ctx.log.error(f"!!! шаг {step.id} не выполнен: {exc}")
            ctx.failed.append((step.id, str(exc)))
            ctx.report.add(step.id, f"{step.title} — ОШИБКА", [str(exc)])
            return False, str(exc)
        except Exception as exc:  # неожиданная ошибка модуля
            ctx.log.error(f"!!! шаг {step.id} упал: {exc!r}")
            import traceback
            for line in traceback.format_exc().splitlines():
                ctx.log.debug(line)
            ctx.failed.append((step.id, repr(exc)))
            ctx.report.add(step.id, f"{step.title} — ОШИБКА", [repr(exc)])
            return False, repr(exc)

    @staticmethod
    def _resolve(fn):
        if callable(fn):
            return fn
        module_name, _, attr = fn.rpartition(".")
        mod = importlib.import_module(module_name)
        return getattr(mod, attr)


def load_steps(dotted):
    """'variants.v1.steps' -> список Step."""
    module_name, _, attr = dotted.rpartition(".")
    mod = importlib.import_module(module_name)
    return getattr(mod, attr)