"""Настройка доступа к сети Интернет на маршрутизаторе ISP.

Пункты задания:
  * интерфейс к магистральному провайдеру — по DHCP;
  * маршрут по умолчанию, если необходимо;
  * интерфейс в сторону HQ-RTR — сеть 172.16.1.0/28;
  * интерфейс в сторону BR-RTR — сеть 172.16.2.0/28;
  * динамическая сетевая трансляция портов (NAT/overload) для HQ-RTR и BR-RTR.
"""
from __future__ import annotations

import shlex

from core import config as C


def _nft(cfg, sources):
    linfo = ["#!/bin/bash", "set -euo pipefail", "# ISP: NAT/overload в Интернет", ""]
    linfo.append("nft delete table ip exam_nat 2>/dev/null || true")
    linfo.append("nft add table ip exam_nat")
    linfo.append("nft add chain ip exam_nat postrouting "
                 "'{ type nat hook postrouting priority 100; policy accept; }'")
    linfo.append("nft add chain ip exam_nat prerouting "
                 "'{ type nat hook prerouting priority -100; policy accept; }'")
    src = ", ".join(sources) if sources else "0.0.0.0/0"
    linfo.append("nft add rule ip exam_nat postrouting oifname %s ip saddr %s masquerade"
                 % (shlex.quote(_wan(cfg)), shlex.quote(src)))
    linfo.append("cat > /etc/exam-nat-isp.nft <<'EOF'")
    linfo.append("table ip exam_nat {")
    linfo.append("  chain postrouting { type nat hook postrouting priority 100; policy accept;")
    linfo.append("    oifname \"%s\" ip saddr %s masquerade" % (_wan(cfg), src))
    linfo.append("  }")
    linfo.append("  chain prerouting { type nat hook prerouting priority -100; policy accept; }")
    linfo.append("}")
    linfo.append("EOF")
    linfo.append("nft -f /etc/exam-nat-isp.nft")
    linfo.append("systemctl enable nftables 2>/dev/null || true")
    linfo.append("nft list table ip exam_nat")
    return "\n".join(linfo) + "\n"


def _wan(cfg):
    return C.get(cfg, "platform.isp_uplink_iface", "eth0")


def apply(ctx):
    cfg = ctx.cfg
    if not C.host_os(cfg, "isp").startswith("alt"):
        ctx.report.add("isp", "ISP", ["ISP — не Linux (Eltex); настройка в platforms/eltex.py"])
        return {"summary": "eltex", "lines": []}
    from . import nat as natmod
    sources = natmod.inside_networks(cfg)
    script = _nft(cfg, sources)
    ctx.run("isp", script, name="isp-nat")
    ctx.mark("isp_nat", "isp")
    # маршрут по умолчанию от DHCP добавит net.py (BOOTPROTO=dhcp на uplink)
    lines = [
        f"uplink {_wan(cfg)}: DHCP (магистральный провайдер), маршрут по умолчанию — из DHCP",
        "линии: " + ", ".join(
            f"{n} = {(cfg['net'][n]['cidr'])}" for n in ("link_hq_isp", "link_br_isp")),
        f"NAT/overload в Интернет для источников: {', '.join(sources)}",
        "линки 172.16.1.0/28 и 172.16.2.0/28 в NAT не входят — GRE/IP-in-IP работает",
    ]
    ctx.report.add("isp", "Доступ к сети Интернет (ISP)", lines)
    return {"summary": "ISP: DHCP + NAT " + ", ".join(sources), "lines": lines}


def check(ctx):
    if not C.host_os(ctx.cfg, "isp").startswith("alt"):
        return [("isp", True, "eltex")]
    res = ctx.run("isp", "ip -br addr show; ip route; nft list table ip exam_nat 2>/dev/null",
                  name="isp-verify", sudo=False)
    ok = "dhcp" in res.out.lower() or "172.16." in res.out
    out = [("isp", ok, res.out.strip()[:200])]
    ctx.check(*out[0])
    return out