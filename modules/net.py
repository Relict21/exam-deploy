"""Адресация IPv4 на всех устройствах (базовая сеть задания).

Закрывает пункты: «На всех устройствах необходимо сконфигурировать IPv4»,
«IP-адрес из приватного диапазона согласно RFC1918», «локальные сети нужного
размера», «реализовать маршрутизацию VLAN с использованием одного сетевого
адаптера» (router-on-a-stick через 802.1Q-сабинтерфейсы).

Бэкенды (cfg['global']['net_backend']):
  etcnet — родной механизм Альт (файлы /etc/net/ifaces/<iface>/*), по умолчанию
  raw    — systemd-networkd (.network/.netdev) + немедленное применение через ip
  nmcli  — NetworkManager (для образов рабочий станции, где NM включён)

Топология по умолчанию (см. core/config.py):
  ISP  : eth0 DHCP (магистраль), eth1 172.16.1.0/28, eth2 172.16.2.0/28
  HQ-RTR: eth0 172.16.1.0/28, eth1 trunk → eth1.100/200/999
  BR-RTR: eth0 172.16.2.0/28, eth1 untagged BR-SRV + eth1.999 mgmt
  HQ-SRV: eth0 VLAN100, eth1 VLAN999 mgmt
  BR-SRV: eth0 untagged, eth1 VLAN999 mgmt
  HQ-CLI: eth0 VLAN200 (адрес статический либо по DHCP), eth1 VLAN999 mgmt
"""
from __future__ import annotations

import ipaddress
import shlex

from core import config as C
from core.errors import StepError

ROUTER_HOSTS = ("hq-rtr", "br-rtr")


# ------------------------------------------------------------------ plan
def plan(cfg):
    """host -> список описаний интерфейсов."""
    result = {h: [] for h in C.ssh_targets(cfg)}
    for net_name, net in (cfg.get("net") or {}).items():
        if net_name == "tunnel":
            continue                        # туннель настраивает modules/tunnel.py
        vlan = int(net.get("vlan") or 0)
        pfx = ipaddress.ip_network(net["cidr"], strict=False).prefixlen
        for host, ip in (net.get("ips") or {}).items():
            if host not in result:
                continue
            iface = (net.get("iface") or {}).get(host) or "eth0"
            if "isp" == host and net_name.startswith("link_") and iface == "eth0":
                pass
            iface_name = f"{iface}.{vlan}" if vlan else iface
            item = {
                "net": net_name, "vlan": vlan, "base": iface, "name": iface_name,
                "cidr": ipaddress.ip_network(f"{ip}/{pfx}", strict=False),
                "ip": ip, "gw": net.get("gw"),
                "dhcp": bool(net.get("dhcp")),
                "desc": f"{net_name}",
            }
            # маршрут по умолчанию — только на линке к ISP
            if host in ROUTER_HOSTS and net_name in ("link_hq_isp", "link_br_isp"):
                item["default_route"] = net.get("gw")
            result[host].append(item)
    # ISP: аплинк по DHCP
    if "isp" in result:
        isp_uplink = C.get(cfg, "platform.isp_uplink_iface", "eth0")
        result["isp"].insert(0, {
            "net": "wan", "vlan": 0, "base": isp_uplink, "name": isp_uplink,
            "cidr": None, "ip": None, "gw": None, "dhcp": True, "desc": "магистраль (DHCP)",
        })
    return result


# --------------------------------------------------------------- render
def _prefix(net):
    return net.prefixlen


def render_etcnet(host, items, extra_sysctl=None):
    """Генерирует bash-скрипт, создающий /etc/net/ifaces/* для устройства."""
    parts = ["#!/bin/bash", "set -euo pipefail", "# сгенерировано modules/net.py (etcnet)", ""]
    trunk_bases = {i["base"] for i in items if i["vlan"]}
    for it in items:
        name = it["name"]
        d = f"/etc/net/ifaces/{name}"
        parts.append(f"mkdir -p {shlex.quote(d)}")
        boot = "dhcp" if it["dhcp"] else "static"
        if it["vlan"]:
            opts = ["TYPE=vlan", f"HOST={it['base']}", f"VLAN_ID={it['vlan']}",
                    "DISABLED=no", "ONBOOT=yes", f"BOOTPROTO={boot}"]
        else:
            opts = ["TYPE=eth", "DISABLED=no", "ONBOOT=yes", f"BOOTPROTO={boot}"]
        parts.append("cat > %s/options <<'EOF'" % d)
        parts += opts + ["EOF", ""]
        if it["dhcp"]:
            parts.append(f"# {name}: адрес по DHCP")
        else:
            parts.append(f"echo '{it['ip']}/{_prefix(it['cidr'])}' > {d}/ipv4address")
        if it.get("default_route"):
            parts.append(f"echo 'default via {it['default_route']} dev {it['base']}' > {d}/ipv4route")
        elif it.get("gw") and it["ip"] != it["gw"] and not it["dhcp"]:
            parts.append(f"echo 'default via {it['gw']}' > {d}/ipv4route")
        parts.append("")
    # несущий trunk-порт: включаем, адреса живут на сабинтерфейсах
    for base in sorted(trunk_bases):
        d = f"/etc/net/ifaces/{base}"
        parts.append(f"mkdir -p {shlex.quote(d)}")
        parts.append("cat > %s/options <<'EOF'" % d)
        parts += ["TYPE=eth", "DISABLED=no", "ONBOOT=yes", "BOOTPROTO=static",
                  "# несущий порт trunk — адреса на сабинтерфейсах .100/.200/.999", "EOF"]
        parts.append("echo '0.0.0.0/0' > %s/ipv4address" % d)
        parts.append("")
    if extra_sysctl:
        parts.append("mkdir -p /etc/sysctl.d")
        parts.append("cat > /etc/sysctl.d/99-exam.conf <<'EOF'")
        parts += extra_sysctl + ["EOF", ""]
    parts += [
        "mkdir -p /etc/net",
        # применяем немедленно
        "if command -v systemctl >/dev/null 2>&1; then",
        "  systemctl restart network 2>/dev/null || service network restart 2>/dev/null || true",
        "else",
        "  service network restart || true",
        "fi",
        "sleep 2",
        "",
    ]
    for it in items:
        if it.get("ip"):
            parts.append(f"ip addr add {it['ip']}/{_prefix(it['cidr'])} dev {it['name']} 2>/dev/null || true")
        parts.append(f"ip link set {it['name']} up 2>/dev/null || true")
        if it.get("default_route"):
            parts.append(f"ip route replace default via {it['default_route']} dev {it['name']} 2>/dev/null || true")
    parts.append("ip -br addr")
    return "\n".join(parts) + "\n"


def render_raw(host, items, extra_sysctl=None):
    """systemd-networkd: .netdev для vlan, .network для адресов."""
    parts = ["#!/bin/bash", "set -euo pipefail",
             "# генерировано modules/net.py (raw/systemd-networkd)", "",
             "mkdir -p /etc/systemd/network", ""]
    for it in items:
        if it["vlan"]:
            parts.append(f"cat > /etc/systemd/network/10-{it['name']}.netdev <<'EOF'")
            parts += ["[NetDev]", f"Name={it['name']}", "Kind=vlan",
                      "[VLAN]", f"Id={it['vlan']}", "EOF", ""]
        cfg_lines = ["[Match]", f"Name={it['name']}", "", "[Network]"]
        if it["dhcp"]:
            cfg_lines.append("DHCP=yes")
        else:
            cfg_lines.append(f"Address={it['ip']}/{_prefix(it['cidr'])}")
        if it.get("default_route"):
            cfg_lines += ["[Route]", "Destination=0.0.0.0/0",
                          f"Gateway={it['default_route']}", "Metric=100"]
        elif it.get("gw"):
            cfg_lines += ["[Route]", "Destination=0.0.0.0/0",
                          f"Gateway={it['gw']}", "Metric=200"]
        cfg_lines += ["", "[Link]", "RequiredForOnline=no"]
        parts.append(f"cat > /etc/systemd/network/20-{it['name']}.network <<'EOF'")
        parts += cfg_lines + ["EOF", ""]
    if extra_sysctl:
        parts.append("cat > /etc/sysctl.d/99-exam.conf <<'EOF'")
        parts += extra_sysctl + ["EOF", ""]
    parts += [
        "systemctl enable systemd-networkd 2>/dev/null || true",
        "systemctl restart systemd-networkd 2>/dev/null || true",
        "sleep 2",
        "ip -br addr",
    ]
    return "\n".join(parts) + "\n"


def render_nmcli(host, items):
    parts = ["#!/bin/bash", "set -euo pipefail",
             "# генерировано modules/net.py (nmcli)", ""]
    for it in items:
        con = it["name"].replace(".", "-")
        parts.append(f"nmcli con delete {con} 2>/dev/null || true")
        if it["vlan"]:
            parts.append(f"nmcli con add type vlan con-name {con} ifname {it['name']} "
                         f"dev {shlex.quote(it['base'])} id {it['vlan']}")
        else:
            parts.append(f"nmcli con add type ethernet con-name {con} ifname {shlex.quote(it['name'])}")
        if it["dhcp"]:
            parts.append(f"nmcli con mod {con} ipv4.method auto")
        else:
            parts.append(f"nmcli con mod {con} ipv4.method manual "
                         f"ipv4.addresses {it['ip']}/{_prefix(it['cidr'])}")
        gw = it.get("default_route") or it.get("gw")
        if gw:
            parts.append(f"nmcli con mod {con} ipv4.gateway {gw}")
        parts.append(f"nmcli con up {con}")
    parts += ["", "ip -br addr"]
    return "\n".join(parts) + "\n"


def _sysctl(cfg, host):
    lines = []
    if host in ROUTER_HOSTS:
        lines += ["net.ipv4.ip_forward=1", "net.ipv4.conf.all.rp_filter=0",
                  "net.ipv4.conf.default.rp_filter=0", "net.ipv4.conf.all.forwarding=1"]
    return lines


# ----------------------------------------------------------------- apply
def apply(ctx):
    cfg = ctx.cfg
    backend = C.get(cfg, "global.net_backend", "etcnet")
    layout = plan(cfg)
    lines, summary = [], []
    for host, items in layout.items():
        if not items:
            continue
        sysctl = _sysctl(cfg, host)
        if backend == "raw":
            script = render_raw(host, items, sysctl)
        elif backend == "nmcli":
            script = render_nmcli(host, items)
        else:
            script = render_etcnet(host, items, sysctl)
        ctx.run(host, script, name=f"net-{backend}")
        ctx.mark("net", host)
        for it in items:
            seg = C.get(cfg, f"vlan.segment_names['{it['net']}']", "") or it["desc"]
            if it.get("ip"):
                lines.append(f"{host}: {it['name']} {it['ip']}/{_prefix(it['cidr'])} ({seg})")
                summary.append(f"{host}:{it['name']}={it['ip']}/{_prefix(it['cidr'])}")
            else:
                lines.append(f"{host}: {it['name']} DHCP ({seg})")
    ctx.report.add("net", "Адресация IPv4", lines or ["нечего настраивать"])
    return {"summary": "IPv4 настроен (" + backend + ")", "lines": lines}


def check(ctx):
    layout = plan(ctx.cfg)
    out = []
    for host, items in layout.items():
        if not host in C.ssh_targets(ctx.cfg):
            continue
        res = ctx.run(host, "ip -br -4 addr", name="net-check", sudo=False)
        txt = res.out
        for it in items:
            if it.get("ip") and it["ip"] in txt:
                ok = True
                detail = f"{it['name']} = {it['ip']}"
            elif not it.get("ip"):
                ok, detail = True, "DHCP/apлинk"
            else:
                ok, detail = False, f"нет адреса {it['ip']} на {it['name']}"
            out.append((f"net {host} {it['name']}", ok, detail))
        if host in ROUTER_HOSTS:
            fwd = ctx.run(host, "sysctl -n net.ipv4.ip_forward", name="check-fwd", sudo=False).out.strip()
            out.append((f"ip_forward {host}", fwd == "1", fwd or "нет значения"))
    for item in out:
        ctx.check(*item)
    return out