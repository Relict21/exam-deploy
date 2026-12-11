"""IP-туннель между HQ-RTR и BR-RTR: GRE или IP-in-IP.

Пункт: «Между офисами HQ и BR необходимо сконфигурировать ip туннель,
на выбор технологии GRE или IP in IP».

Реализация: systemd-юнит + etcnet-файлы (не зависит от версий Альт),
адресация туннеля — из cfg['net']['tunnel'], конечные точки — публичные адреса
роутеров на линках к ISP (172.16.1.0/28 и 172.16.2.0/28).
"""
from __future__ import annotations

import ipaddress
import shlex

from core import config as C


def _endpoints(cfg):
    local = C.get(cfg, "net.link_hq_isp.ips['hq-rtr']")
    remote = C.get(cfg, "net.link_br_isp.ips['br-rtr']")
    a = C.get(cfg, "net.tunnel.ips['hq-rtr']")
    b = C.get(cfg, "net.tunnel.ips['br-rtr']")
    net = ipaddress.ip_network(cfg["net"]["tunnel"]["cidr"], strict=False)
    return local, remote, a, b, net


def _unit(name, mode, local, remote, addr, prefix, mtu, ttl, key):
    lines = [
        "[Unit]",
        "Description=Exam office tunnel (" + mode + ")",
        "After=network-online.target",
        "Wants=network-online.target",
        "",
        "[Service]",
        "Type=oneshot",
        "RemainAfterExit=yes",
        "ExecStartPre=-/sbin/ip tunnel del " + name,
    ]
    cmd = ("/sbin/ip tunnel add %s mode %s local %s remote %s ttl %d" %
           (name, mode, local, remote, ttl))
    if key:
        cmd += " key %d" % key
    lines.append("ExecStart=" + cmd)
    lines.append("ExecStart=/sbin/ip link set %s mtu %d" % (name, mtu))
    lines.append("ExecStart=/sbin/ip addr add %s/%d dev %s" % (addr, prefix, name))
    lines.append("ExecStart=/sbin/ip link set %s up" % name)
    lines += [
        "ExecStop=/sbin/ip link set %s down" % name,
        "ExecStop=/sbin/ip tunnel del %s" % name,
        "",
        "[Install]",
        "WantedBy=multi-user.target",
        "",
    ]
    return "\n".join(lines)


def _etcnet(name, mode, addr, prefix):
    typ = {"gre": "gre", "ipip": "ipip"}[mode]
    opts = ["TYPE=" + typ, "DISABLED=no", "ONBOOT=yes", "BOOTPROTO=static",
            "TUNLOCAL=auto", "TUNREMOTE=auto"]
    return opts


def apply(ctx):
    cfg = ctx.cfg
    if not C.get(cfg, "tunnel.type"):
        raise ValueError("tunnel.type не задан")
    local, remote, a_ip, b_ip, net = _endpoints(cfg)
    mode = cfg["tunnel"]["type"]
    name = C.get(cfg, "tunnel.name", "tun0")
    mtu = int(C.get(cfg, "tunnel.mtu", 1476))
    ttl = int(C.get(cfg, "tunnel.ttl", 64))
    key = int(C.get(cfg, "tunnel.key", 0) or 0)
    lines = []
    for host, own, peer in (("hq-rtr", a_ip, b_ip), ("br-rtr", b_ip, a_ip)):
        loc = local if host == "hq-rtr" else remote
        rem = remote if host == "hq-rtr" else local
        unit = _unit(name, mode, loc, rem, own, net.prefixlen, mtu, ttl, key)
        ctx.put(host, f"/etc/systemd/system/exam-tunnel-{name}.service", unit, mode=0o644)
        script = (
            "#!/bin/bash\nset -euo pipefail\n"
            "modprobe %s 2>/dev/null || true\n"
            "ip tunnel show %s >/dev/null 2>&1 || ip tunnel add %s mode %s local %s remote %s ttl %d%s\n"
            "ip link set %s mtu %d\n"
            "ip addr add %s/%d dev %s 2>/dev/null || true\n"
            "ip link set %s up\n"
            "systemctl daemon-reload\n"
            "systemctl enable exam-tunnel-%s.service\n"
            "ip -br addr show %s\n"
        ) % (
            "gre" if mode == "gre" else "ipip", name, name, mode, loc, rem, ttl,
            (" key %d" % key) if key else "", name, mtu, own, net.prefixlen,
            name, name, name, name,
        )
        # etcnet-совместимость
        etcnet_opts = "\n".join(_etcnet(name, mode, own, net.prefixlen))
        ctx.put(host, "/etc/net/ifaces/%s/options" % name,
                "# managed by exam-deploy (systemd unit exam-tunnel-%s.service)\n" % name
                + etcnet_opts + "\n", mode=0o644)
        ctx.put(host, "/etc/net/ifaces/%s/ipv4address" % name,
                "%s/%d\n" % (own, net.prefixlen), mode=0o644)
        ctx.run(host, script, name=f"tunnel-{mode}")
        ctx.mark("tunnel", host)
        lines.append(f"{host}: {name} mode={mode} local={loc} remote={rem} "
                     f"addr={own}/{net.prefixlen} mtu={mtu} ttl={ttl}"
                     + (f" key={key}" if key else ""))
    ctx.report.add("tunnel", f"IP-туннель {mode.upper()}", lines)
    return {"summary": f"{mode.upper()} {local} ↔ {remote}", "lines": lines}


def check(ctx):
    out = []
    name = C.get(ctx.cfg, "tunnel.name", "tun0")
    for host in ("hq-rtr", "br-rtr"):
        res = ctx.run(host, f"ip -br addr show {name} 2>/dev/null; ip tunnel show {name} 2>/dev/null",
                      name="tunnel-verify", sudo=False)
        ok = name in res.out and "DOWN" not in res.out.split("\n")[0]
        out.append((f"tunnel {host}", ok, res.out.strip()[:160]))
        ctx.check(*out[-1])
    return out