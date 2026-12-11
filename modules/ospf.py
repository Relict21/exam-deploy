"""Динамическая маршрутизация между HQ-RTR и BR-RTR (link-state, OSPF).

Пункты: «Разрешите выбранный протокол только на интерфейсах ip-туннеля»,
«Маршрутизаторы должны делиться маршрутами только друг с другом»,
«Обеспечьте защиту протокола посредством парольной защиты».

Реализация: FRR (frr) на Альт Линукс, OSPFv2, area из конфига,
message-digest (MD5) на интерфейсе туннеля, passive-interface default,
redistribute connected — офисные сети уходят соседу только через туннель.
"""
from __future__ import annotations

import shlex

from core import config as C


def _frr_conf(ctx, host):
    cfg = ctx.cfg
    o = cfg.get("ospf") or {}
    tun = C.get(cfg, "tunnel.name", "tun0")
    tun_net = cfg["net"]["tunnel"]["cidr"]
    area = C.get(o, "area", "0.0.0.0")
    rid = C.get(o, f"router_id['{host}']", cfg["net"]["tunnel"]["ips"][host])
    md5_key = C.get(o, "md5_key", "OspfSecret2026")
    md5_id = int(C.get(o, "md5_key_id", 1))
    hello = int(C.get(o, "hello", 10))
    dead = int(C.get(o, "dead", 40))
    redistribute = C.get(o, "redistribute", []) or ["connected"]
    ref_bw = int(C.get(o, "reference_bandwidth", 1000))
    lines = [
        f"hostname {host}.{C.get(cfg, 'global.domain', 'au-team.irpo')}",
        "log file /var/log/frr/frr.log",
        "service integrated-vtysh-config",
        "!",
        f"router ospf",
        f" ospf router-id {rid}",
        f" auto-cost reference-bandwidth {ref_bw}",
        f" area {area} authentication message-digest",
        " passive-interface default",
        f" redistribute {redistribute[0]}".strip() + (" " + " ".join(redistribute[1:]) if len(redistribute) > 1 else ""),
        f" network {tun_net} area {area}",
        "!",
    ]
    for iface in (C.get(o, "interfaces", ["tun0"]) or [tun]):
        lines += [
            f"interface {iface}",
            f" ip ospf message-digest-key {md5_id} md5 {md5_key}",
            f" ip ospf hello-interval {hello}",
            f" ip ospf dead-interval {dead}",
            f" ip ospf authentication message-digest",
            " no ip ospf passive",
            "!",
        ]
    lines += [
        "line vty",
        "!",
    ]
    return "\n".join(lines) + "\n"


def apply(ctx):
    cfg = ctx.cfg
    if not C.get(cfg, "ospf.enabled", True):
        ctx.report.add("ospf", "OSPF", ["отключён в конфиге"])
        return {"summary": "off", "lines": []}
    lines = []
    for host in ("hq-rtr", "br-rtr"):
        if not C.host_os(cfg, host).startswith("alt"):
            continue
        conf = _frr_conf(ctx, host)
        ctx.put(host, "/etc/frr/frr.conf", conf, mode=0o640)
        daemons = "\n".join([
            "bgpd=no", "ospfd=yes", "ospf6d=no", "ripd=no", "ripngd=no",
            "isisd=no", "pimd=no", "pim6d=no", "ldpd=no", "eigrpd=no",
            "babeld=no", "sharpd=no", "staticd=no", "fabricd=no",
            "pathd=no", "bfdd=no", "vrrpd=no",
            "", "vtysh_enable=yes", "zebra_options='-A 127.0.0.1 -s 90000000'",
            "ospfd_options='-A 127.0.0.1'", "",
        ])
        ctx.put(host, "/etc/frr/daemons", daemons, mode=0o644)
        script = (
            "#!/bin/bash\nset -euo pipefail\n"
            "mkdir -p /etc/frr /var/log/frr\n"
            "systemctl enable frr 2>/dev/null || true\n"
            "systemctl restart frr 2>/dev/null || service frr restart 2>/dev/null || true\n"
            "sleep 3\n"
            "vtysh -c 'show running-config' 2>/dev/null | grep -E 'ospf|router-id' | head -20 || true\n"
            "vtysh -c 'show ip ospf neighbor' 2>/dev/null || true\n"
        )
        ctx.run(host, script, name="ospf-frr")
        ctx.mark("ospf", host)
        lines.append(f"{host}: OSPF area {C.get(cfg,'ospf.area','0.0.0.0')}, "
                     f"router-id {C.get(cfg, f'ospf.router_id[\"{host}\"]')}, "
                     f"MD5 key {C.get(cfg,'ospf.md5_key_id',1)}, только {C.get(cfg,'tunnel.name','tun0')}")
    lines.append("redistribute connected — офисные сети анонсируются только через туннель")
    lines.append("passive-interface default + no ip ospf passive на tun0 — "
                 "соседские отношения только между HQ-RTR и BR-RTR")
    ctx.report.add("ospf", "Динамическая маршрутизация (OSPF, FRR)", lines)
    return {"summary": "OSPFv2 с MD5 на туннеле", "lines": lines}


def check(ctx):
    out = []
    for host in ("hq-rtr", "br-rtr"):
        if not C.host_os(ctx.cfg, host).startswith("alt"):
            continue
        res = ctx.run(host, "vtysh -c 'show ip ospf neighbor' 2>/dev/null", name="ospf-verify", sudo=False)
        ok = "Full" in res.out
        peer = "br-rtr" if host == "hq-rtr" else "hq-rtr"
        out.append((f"ospf neighbor {host}", ok, res.out.strip()[:160] or "нет соседа"))
        ctx.check(*out[-1])
        ping = ctx.run(host, f"ping -c2 -W2 -I {C.get(ctx.cfg,'tunnel.name','tun0')} "
                             f"{ctx.cfg['net']['tunnel']['ips'][peer]}", name="ospf-ping", sudo=False)
        ctx.check(f"tunnel reachability {host}", ping.rc == 0, ping.out.strip()[:120])
    return out