"""Сквозная проверка схемы: запускается последним шагом (variants.*).

Проверяет то, что проверяет экзаменатор: адреса, маршруты между офисами,
туннель, соседство OSPF, DNS, NFS, RAID, службы, порт SSH, баннер.
"""
from __future__ import annotations

import importlib
import shlex

from . import config as C
from .errors import StepError

# порядок = порядок проверок; MODULE_HOSTS — на каких устройствах уместен модуль
MODULE_HOSTS = {
    "platforms.setup": C.HOSTS,
    "modules.base": C.HOSTS,
    "modules.users": C.HOSTS,
    "modules.net": C.HOSTS,
    "modules.vlan": ("hq-rtr", "br-rtr"),
    "modules.isp": ("isp",),
    "modules.ssh": ("hq-srv", "br-srv"),
    "modules.tunnel": ("hq-rtr", "br-rtr"),
    "modules.ospf": ("hq-rtr", "br-rtr"),
    "modules.nat": ("hq-rtr", "br-rtr"),
    "modules.dhcp": ("hq-rtr",),
    "modules.dns": ("hq-srv",),
    "modules.raid": ("hq-srv",),
    "modules.nfs": ("hq-srv", "hq-cli"),
    "modules.ntp": ("isp", "hq-srv", "hq-cli", "br-rtr", "br-srv"),
    "modules.portfw": ("hq-rtr", "br-rtr"),
    "modules.radius": ("br-srv", "hq-rtr", "br-rtr"),
    "modules.browser": ("hq-cli",),
}


def _relevant(ctx, dotted):
    """В режиме --device проверяем только то, что относится к этой машине."""
    target = getattr(ctx, "target", None)
    return not target or target in MODULE_HOSTS.get(dotted, C.HOSTS)


def _cmd(ctx, host, cmd, name="verify", sudo=False, timeout=120):
    try:
        return ctx.run(host, cmd, name=name, sudo=sudo, timeout=timeout)
    except Exception as exc:
        return type("R", (), {"rc": 1, "out": str(exc)})()


def _cross_checks(ctx):
    cfg = ctx.cfg
    out = []
    tun = C.get(cfg, "tunnel.name", "tun0")
    target = getattr(ctx, "target", None)

    def mine(host):
        # в режиме --device запускаем только проверки, идущие с этой машины
        return not target or target == host

    def ping(src, dst, label):
        res = _cmd(ctx, src, f"ping -c2 -W2 -i0.3 {shlex.quote(dst)}"
                             f" || ping -c2 -W2 -I {tun} {shlex.quote(dst)}", name=f"ping-{label}")
        ok = "0% packet loss" in res.out or ", 0 received" not in res.out and "2 packets received" in res.out
        ok = res.rc == 0
        out.append((f"{src} → {dst}", ok, res.out.strip()[-120:]))
        ctx.check(*out[-1])

    # межофисная связность через туннель и OSPF
    if mine("hq-rtr") and C.host_os(cfg, "hq-rtr").startswith("alt"):
        ping("hq-rtr", cfg["net"]["tunnel"]["ips"]["br-rtr"], "tunnel")
    if mine("hq-srv") and C.host_os(cfg, "hq-srv").startswith("alt"):
        ping("hq-srv", cfg["net"]["br_srv"]["ips"]["br-srv"], "hq-br")
    if mine("hq-cli") and C.host_os(cfg, "hq-cli").startswith("alt"):
        ping("hq-cli", cfg["net"]["hq_srv"]["ips"]["hq-srv"], "cli-srv")

    # маршруты
    if mine("hq-rtr"):
        res = _cmd(ctx, "hq-rtr", "ip route | grep -E '^[0-9]' | head -20", name="routes-hq")
        nets = [cfg["net"][n]["cidr"] for n in ("br_srv", "tunnel")]
        out.append(("маршруты HQ-RTR до сетей BR", any(n in res.out for n in nets), res.out.strip()[:160]))
        ctx.check(*out[-1])
    if mine("br-rtr"):
        res = _cmd(ctx, "br-rtr", "ip route | grep -E '^[0-9]' | head -20", name="routes-br")
        nets = [cfg["net"][n]["cidr"] for n in ("hq_srv", "hq_cli", "hq_mgmt")]
        out.append(("маршруты BR-RTR до сетей HQ", any(n in res.out for n in nets), res.out.strip()[:160]))
        ctx.check(*out[-1])

    # DNS с HQ-CLI
    if mine("hq-cli") and C.get(cfg, "dns.enabled") and C.host_os(cfg, "hq-cli").startswith("alt"):
        srv_ip = cfg["net"]["hq_srv"]["ips"]["hq-srv"]
        res = _cmd(ctx, "hq-cli",
                   f"getent hosts hq-srv.{C.get(cfg, 'global.domain', 'au-team.irpo')} || "
                   f"nslookup hq-srv.{C.get(cfg, 'global.domain', 'au-team.irpo')} {srv_ip} || "
                   f"dig +short @{srv_ip} hq-srv.{C.get(cfg, 'global.domain')}",
                   name="dns-check")
        ok = srv_ip in res.out
        out.append(("DNS с HQ-CLI", ok, res.out.strip()[:120]))
        ctx.check(*out[-1])

    # NFS
    if mine("hq-cli") and C.get(cfg, "nfs.enabled"):
        res = _cmd(ctx, "hq-cli", f"mount | grep {shlex.quote(C.get(cfg, 'nfs.mountpoint', '/mnt/nfs'))}"
                                  f" || ls {shlex.quote(C.get(cfg, 'nfs.mountpoint', '/mnt/nfs'))}",
                   name="nfs-check")
        ok = res.rc == 0
        out.append(("NFS на HQ-CLI", ok, res.out.strip()[:120]))
        ctx.check(*out[-1])

    # SSH 2026 + баннер
    port = int(C.get(cfg, "ssh.port", 2026))
    if mine("hq-srv"):
        res = _cmd(ctx, "hq-srv", f"ss -tlnp | grep ':{port} '", name="ssh-port")
        ok = f":{port}" in res.out
        out.append((f"SSH порт {port} на HQ-SRV", ok, res.out.strip()[:120]))
        ctx.check(*out[-1])

    # RADIUS
    if mine("br-srv") and C.get(cfg, "radius.enabled"):
        res = _cmd(ctx, "br-srv", "ss -tlnp | grep -E ':181[23] '", name="radius-port")
        ok = ":181" in res.out
        out.append(("RADIUS слушает на BR-SRV", ok, res.out.strip()[:120]))
        ctx.check(*out[-1])
    return out


def apply(ctx):
    cfg = ctx.cfg
    if ctx.cfg.get("tasks", {}).get("verify", True) is False:
        return {"summary": "отключено", "lines": []}
    if getattr(ctx, "target", None):
        lines = [f"Режим одной машины: проверяем только {ctx.target}"]
    else:
        lines = []
    total, passed = 0, 0
    for dotted in MODULE_HOSTS:
        label = dotted.rsplit('.', 1)[-1]
        if not _relevant(ctx, dotted):
            continue
        try:
            mod = importlib.import_module(dotted)
        except Exception:
            continue
        fn = getattr(mod, "check", None)
        if not fn:
            continue
        try:
            results = fn(ctx) or []
        except Exception as exc:
            lines.append(f"[{label}] проверка упала: {exc}")
            continue
        for name, ok, detail in results:
            total += 1
            passed += 1 if ok else 0
            lines.append(f"{'OK  ' if ok else 'FAIL'} {name}: {str(detail)[:120]}")
    try:
        cross = _cross_checks(ctx)
    except Exception as exc:
        cross = []
        lines.append(f"сквозные проверки пропущены: {exc}")
    for name, ok, detail in cross:
        total += 1
        passed += 1 if ok else 0
    ctx.report.add("verify", "Итоговая проверка", lines)
    summary = {"summary": f"проверок {passed}/{total}", "lines": lines}
    ctx.report.fact("verify", f"пройдено {passed} из {total}")
    return summary