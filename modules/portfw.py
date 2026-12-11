"""Статическая трансляция портов (Port Forwarding) на маршрутизаторах.

Пункты: «Пробросьте порт 2055 на HQ-RTR в порт 2026 сервера HQ-SRV»,
аналогично для BR-RTR → BR-SRV.

DNAT добавляется в ту же таблицу ip exam_nat, что и masquerade
(modules/nat.py), чтобы набор правил жил одним файлом /etc/exam-nat.nft.
"""
from __future__ import annotations

import ipaddress
import shlex

from core import config as C


def target_ip(cfg, item):
    host = item.get("target_host")
    net = item.get("target_net") or "hq_srv"
    net_cfg = (cfg.get("net") or {}).get(net) or {}
    ip = (net_cfg.get("ips") or {}).get(host)
    if not ip:
        for _, n in (cfg.get("net") or {}).items():
            if host in (n.get("ips") or {}):
                ip = n["ips"][host]
                break
    if not ip:
        raise ValueError(f"нет адреса для target_host={host}")
    return ip


def apply(ctx):
    cfg = ctx.cfg
    if not C.host_os(cfg, "hq-rtr").startswith("alt"):
        ctx.report.add("portfw", "Port forwarding", ["Eltex — настройка в platforms/eltex.py"])
        return {"summary": "eltex", "lines": []}
    lines = []
    for item in (cfg.get("portmap") or []):
        host = item.get("router")
        if not C.host_os(cfg, host).startswith("alt"):
            continue
        wan = item.get("wan_iface") or "eth0"
        ext = int(item.get("external_port", 2055))
        port = int(item.get("target_port", 2026))
        proto = item.get("proto", "tcp")
        tip = target_ip(cfg, item)
        script = (
            "#!/bin/bash\nset -euo pipefail\n"
            "# Port forwarding: проброс порта\n"
            "nft list table ip exam_nat >/dev/null 2>&1 || nft add table ip exam_nat\n"
            "nft list chain ip exam_nat prerouting >/dev/null 2>&1 || nft add chain ip exam_nat prerouting "
            "'{ type nat hook prerouting priority -100; policy accept; }'\n"
            "nft -a list chain ip exam_nat prerouting | awk '/dnat/ {print $NF}' | "
            "while read h; do nft delete rule ip exam_nat prerouting handle $h; done\n"
            f"nft add rule ip exam_nat prerouting iifname {shlex.quote(wan)} "
            f"{proto} dport {ext} counter dnat to {tip}:{port}\n"
            "# FORWARD для проброшенного трафика\n"
            "nft list table ip exam_filter >/dev/null 2>&1 || nft add table ip exam_filter\n"
            "nft add chain ip exam_filter forward "
            "'{ type filter hook forward priority 0; policy accept; }' 2>/dev/null || true\n"
            f"nft add rule ip exam_filter forward ip daddr {tip} {shlex.quote(proto)} "
            "dport %d counter accept\n" % port +
            "nft list table ip exam_nat\n"
        )
        ctx.run(host, script, name=f"portfw-{ext}")
        ctx.mark("portfw", host)
        lines.append(f"{host}: {wan}:{ext}/{proto} → {tip}:{port} ({item.get('desc','')})")
    ctx.report.add("portfw", "Статическая трансляция портов", lines or ["не задана"])
    return {"summary": "; ".join(lines), "lines": lines}


def check(ctx):
    out = []
    for item in (ctx.cfg.get("portmap") or []):
        host = item.get("router")
        if not C.host_os(ctx.cfg, host).startswith("alt"):
            continue
        res = ctx.run(host, "nft list table ip exam_nat 2>/dev/null", name="portfw-verify", sudo=False)
        ok = "dnat to" in res.out
        out.append((f"portfw {host} {item.get('external_port')}", ok, res.out.strip()[:160]))
        ctx.check(*out[-1])
    return out