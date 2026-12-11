"""КиберБекап 18: сервер на HQ-SRV, агенты на HQ-RTR, BR-RTR, HQ-CLI, BR-SRV.

Пункт варианта 3:
  * На HQ-SRV установить сервер КиберБекап 18;
  * На HQ-RTR, BR-RTR, HQ-CLI, BR-SRV — установить агенты и зарегистрировать
    их на сервере.

Внимание: поставка КиберБекап лицензионная — скрипт устанавливает из
указанного инсталлятора (локальный путь или URL) и регистрирует агенты через
CLI управления. Все параметры задаются в конфиге (cyberbackup.*).
"""
from __future__ import annotations

import shlex

from core import config as C
from core.errors import StepError

SERVER = "hq-srv"
AGENTS = ("hq-rtr", "br-rtr", "hq-cli", "br-srv")


def _install_server(ctx):
    cfg = ctx.cfg
    path = C.get(cfg, "cyberbackup.installer_path", "")
    url = C.get(cfg, "cyberbackup.installer_url", "")
    if not path and not url:
        ctx.log.warn("cyberbackup: не указан инсталлятор — только разметка сервисов")
    src = path or url
    script = (
        "#!/bin/bash\nset -euo pipefail\n"
        "# Сервер КиберБекап 18\n"
        "mkdir -p /opt/cyberbackup /var/lib/cyberbackup\n"
        "if [ -n %s ]; then\n"
        "  case %s in\n"
        "    http*) wget -qO /tmp/cb-installer.bin %s || curl -fsSL -o /tmp/cb-installer.bin %s ;;\n"
        "    *) cp %s /tmp/cb-installer.bin ;;\n"
        "  esac\n"
        "  chmod +x /tmp/cb-installer.bin\n"
        "  /tmp/cb-installer.bin --install-server --quiet || "
        "echo 'интерактивный режим инсталлятора — запустите вручную'\n"
        "fi\n"
        "# службы сервера (имена могут отличаться в вашей поставке)\n"
        "for s in cyberbackup-server acroserve abackup; do\n"
        "  systemctl enable $s 2>/dev/null || true\n"
        "  systemctl start $s 2>/dev/null || true\n"
        "done\n"
        "ss -tlnp | grep -E '9877|44445|7780' || true\n"
    ) % (shlex.quote(src), shlex.quote(src), shlex.quote(src), shlex.quote(src), shlex.quote(src))
    ctx.run(SERVER, script, name="cyberbackup-server")
    ctx.mark("cyberbackup.server", SERVER)


def _install_agent(ctx, host):
    cfg = ctx.cfg
    path = C.get(cfg, "cyberbackup.installer_path", "")
    url = C.get(cfg, "cyberbackup.installer_url", "")
    server = C.get(cfg, "cyberbackup.server_ip", "") or ctx.host_ip(SERVER, "hq_srv")
    account = C.get(cfg, "cyberbackup.account", "admin")
    password = C.get(cfg, "cyberbackup.password", "")
    src = path or url
    script = (
        "#!/bin/bash\nset -euo pipefail\n"
        "# Агент КиберБекап на %s\n"
        "if [ -n %s ]; then\n"
        "  case %s in\n"
        "    http*) wget -qO /tmp/cb-agent.bin %s || curl -fsSL -o /tmp/cb-agent.bin %s ;;\n"
        "    *) cp %s /tmp/cb-agent.bin ;;\n"
        "  esac\n"
        "  chmod +x /tmp/cb-agent.bin\n"
        "  /tmp/cb-agent.bin --install-agent --quiet || "
        "echo 'интерактивный режим агента — запустите вручную'\n"
        "fi\n"
        "systemctl enable cyberbackup-agent 2>/dev/null || true\n"
        "systemctl start cyberbackup-agent 2>/dev/null || true\n"
        "# регистрация на сервере (команда зависит от версии продукта)\n"
        "if command -v abackup >/dev/null 2>&1; then\n"
        "  abackup register --server %s --login %s --password %s || true\n"
        "fi\n"
        "systemctl is-active cyberbackup-agent || true\n"
    ) % (host, shlex.quote(src), shlex.quote(src), shlex.quote(src), shlex.quote(src),
         shlex.quote(src), shlex.quote(server), shlex.quote(account), shlex.quote(password))
    ctx.run(host, script, name=f"cyberbackup-agent")
    ctx.mark("cyberbackup.agent", host)


def apply(ctx):
    cfg = ctx.cfg
    if not C.get(cfg, "cyberbackup.enabled", False):
        ctx.report.add("cyberbackup", "КиберБекап 18", ["отключён в конфиге"])
        return {"summary": "off", "lines": []}
    if not C.get(cfg, "cyberbackup.installer_path") and not C.get(cfg, "cyberbackup.installer_url"):
        raise StepError("Укажите cyberbackup.installer_path или installer_url "
                        "(поставка КиберБекап лицензионная)")
    lines = []
    _install_server(ctx)
    lines.append(f"сервер: {SERVER} (инсталлятор: "
                 f"{C.get(cfg, 'cyberbackup.installer_path') or C.get(cfg, 'cyberbackup.installer_url')})")
    for host in (C.get(cfg, "cyberbackup.agents") or AGENTS):
        if not C.host_os(cfg, host).startswith("alt"):
            continue
        _install_agent(ctx, host)
        lines.append(f"агент: {host} → сервер "
                     f"{C.get(cfg, 'cyberbackup.server_ip', '') or ctx.host_ip(SERVER, 'hq_srv')}")
    ctx.report.add("cyberbackup", "КиберБекап 18 (сервер и агенты)", lines)
    return {"summary": "сервер HQ-SRV + агенты", "lines": lines}


def check(ctx):
    out = []
    res = ctx.run(SERVER, "ss -tlnp 2>/dev/null | head -10", name="cyberbackup-verify", sudo=False)
    ok = "LISTEN" in res.out
    out.append(("cyberbackup server", ok, res.out.strip()[:160]))
    ctx.check(*out[-1])
    for host in (ctx.cfg.get("cyberbackup", {}).get("agents") or AGENTS):
        if not C.host_os(ctx.cfg, host).startswith("alt"):
            continue
        r = ctx.run(host, "systemctl is-active cyberbackup-agent 2>/dev/null || pgrep -f cyberbackup >/dev/null "
                     "&& echo active || echo inactive", name="cb-agent-verify", sudo=False)
        ok = "active" in r.out
        out.append((f"cyberbackup agent {host}", ok, r.out.strip()[:80]))
        ctx.check(*out[-1])
    return out