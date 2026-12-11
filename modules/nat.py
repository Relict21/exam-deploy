"""NAT/NAPT: динамическая трансляция адресов в сторону ISP.

Пункты: «На ISP настройте динамическую сетевую трансляцию портов для доступа к
сети Интернет HQ-RTR и BR-RTR», «Настройте динамическую трансляцию адресов на
HQ-RTR и BR-RTR в сторону ISP — все устройства в офисах должны иметь доступ к
Интернет».

Важно: маскарад применим только к офисным сетям (RFC1918), но НЕ к линкам
172.16.1.0/28 и 172.16.2.0/28 — иначе GRE/IP-in-IP между офисами сломается.
"""
from __future__ import annotations

import ipaddress
import shlex

from core import config as C

INSIDE_HINT = ("офисные сети: VLAN100/200/999, BR-SRV и туннель; "
               "линки к ISP исключены — иначе туннель между офисами не работает")


def inside_networks(cfg):
    out = []
    for name, net in (cfg.get("net") or {}).items():
        if name.startswith("link_"):
            continue
        if not net.get("private", True):
            continue
        out.append(net["cidr"])
    return out


def _nft_masq(cfg, host, wan_ifaces, sources):
    lines = ["#!/bin/bash", "set -euo pipefail",
             "# NAT/overload на " + host + " (nftables)", ""]
    lines.append("nft list table ip exam_nat >/dev/null 2>&1 || nft add table ip exam_nat")
    lines.append("nft flush chain ip exam_nat postrouting")
    lines.append("nft add chain ip exam_nat postrouting '{ type nat hook postrouting priority 100; policy accept; }' "
                 "2>/dev/null || true")
    src = ", ".join(sources) if sources else "0.0.0.0/0"
    for wan in wan_ifaces:
        lines.append("nft add rule ip exam_nat postrouting oifname %s ip saddr %s "
                     "counter masquerade" % (shlex.quote(wan), shlex.quote(src)))
    lines.append("mkdir -p /etc/nftables.d 2>/dev/null || true")
    with_dst = "\n".join("  oifname \"%s\" ip saddr %s masquerade" % (w, src) for w in wan_ifaces)
    lines.append("cat > /etc/exam-nat.nft <<'EOF'")
    lines.append("table ip exam_nat {")
    lines.append("  chain postrouting {")
    lines.append("    type nat hook postrouting priority 100; policy accept;")
    lines.append(with_dst)
    lines.append("  }")
    lines.append("  chain prerouting {")
    lines.append("    type nat hook prerouting priority -100; policy accept;")
    lines.append("  }")
    lines.append("}")
    lines.append("EOF")
    lines.append("nft -f /etc/exam-nat.nft")
    lines.append("systemctl enable nftables 2>/dev/null || true")
    lines.append("nft list table ip exam_nat")
    return "\n".join(lines) + "\n"


def _ipt_masq(cfg, host, wan_ifaces, sources):
    src = " ".join(sources)
    lines = ["#!/bin/bash", "set -euo pipefail", "# NAT/overload (iptables)", "",
             "iptables -t nat -F POSTROUTING", "iptables -F FORWARD",
             "iptables -P FORWARD ACCEPT", "iptables -A FORWARD -m conntrack "
             "--ctstate ESTABLISHED,RELATED -j ACCEPT"]
    for wan in wan_ifaces:
        lines.append(f"iptables -t nat -A POSTROUTING -o {shlex.quote(wan)} -s {src} -j MASQUERADE")
    lines.append("mkdir -p /etc/iptables")
    lines.append("iptables-save > /etc/iptables/exam.rules")
    lines.append("iptables -t nat -L POSTROUTING -n")
    return "\n".join(lines) + "\n"


def apply(ctx):
    cfg = ctx.cfg
    if not C.get(cfg, "nat.mode", "dynamic"):
        ctx.report.add("nat", "NAT", ["отключён в конфиге (nat.mode=none)"])
        return {"summary": "отключён", "lines": []}
    fw = C.get(cfg, "global.firewall", "nftables")
    sources = inside_networks(cfg)
    linfo = []
    router_hosts = [h for h in ("hq-rtr", "br-rtr") if C.host_os(cfg, h).startswith("alt")]
    for host in router_hosts:
        wans = C.get(cfg, f"nat.masquerade_out['{host}']", []) or []
        if fw == "iptables":
            script = _ipt_masq(cfg, host, wans, sources)
        else:
            script = _nft_masq(cfg, host, wans, sources)
        ctx.run(host, script, name="nat-masq")
        ctx.mark("nat", host)
        linfo.append(f"{host}: masquerade {sources} -> {', '.join(wans)}")
    linfo.append(INSIDE_HINT)
    ctx.report.add("nat", "Динамическая трансляция адресов", linfo)
    return {"summary": "masquerade " + ", ".join(sources), "lines": linfo}


def check(ctx):
    out = []
    for host in ("hq-rtr", "br-rtr"):
        if not C.host_os(ctx.cfg, host).startswith("alt"):
            continue
        res = ctx.run(host, "nft list table ip exam_nat 2>/dev/null | head -30",
                      name="nat-verify", sudo=False)
        ok = "masquerade" in res.out
        out.append((f"nat {host}", ok, res.out.strip()[:160]))
        ctx.check(*out[-1])
    return out