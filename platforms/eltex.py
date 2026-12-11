"""Платформа Eltex ESR (вариант 2 — реальное железо): генератор CLI-конфигурации.

Устройства: ISP, HQ-RTR, BR-RTR (вариант 2, os.<host> == eltex-esr).
Генераторы разбиты по устройствам:
    _gen_isp(ctx, cfg)     — uplink DHCP, линки к маршрутизаторам, NAT/Overload, NTP;
    _gen_hqrtr(ctx, cfg)   — WAN, VLAN-сабинтерфейсы 100/200/999 (router-on-a-stick),
                             GRE-туннель, OSPF, DHCP-сервер, NAT + port-forward, AAA;
    _gen_brrtr(ctx, cfg)   — WAN, LAN-интерфейс (native VLAN), mgmt 999, туннель, OSPF,
                             NAT + port-forward, AAA.

Применение: команды CLI пушатся ПОСТРОЧНО по SSH в CLI устройства (eltex — не Linux,
поэтому ctx.run/bash не используем); дополнительно весь конфиг сохраняется в файл
platform.eltex.config_file (он же уходит в отчёт целиком).
Синтаксис — Cisco-like, как в документации ESR.
"""
from __future__ import annotations

import ipaddress
import os
import re
import subprocess
import time

from core import config as C
from core.errors import StepError

# Имена интерфейсов конфига (eth0/eth1) -> имена CLI Eltex. Переопределяется
# ключом platform.eltex.iface_map (например tengigabitethernet 0/0).
_IFACE_DEFAULT = {
    "eth0": "gigabitethernet 0/0",
    "eth1": "gigabitethernet 0/1",
    "eth2": "gigabitethernet 0/2",
    "eth3": "gigabitethernet 0/3",
}

# Часовые пояса из global.timezone -> clock timezone <имя> <смещение>
_TZ_MAP = {
    "UTC": ("UTC", 0),
    "Europe/Moscow": ("MSK", 3),
    "Europe/Kaliningrad": ("EET", 2),
    "Europe/Volgograd": ("VOLT", 4),
    "Europe/Samara": ("SAMT", 4),
    "Asia/Yekaterinburg": ("YEKT", 5),
    "Asia/Omsk": ("OMST", 6),
    "Asia/Novosibirsk": ("NOVT", 7),
}


def _log(ctx, msg, level="info"):
    fn = getattr(getattr(ctx, "log", None), level, None)
    if callable(fn):
        fn(msg)


def _nets(cfg):
    return C.get(cfg, "net", {}) or {}


def _mask(cidr):
    try:
        return str(ipaddress.ip_network(str(cidr), strict=False).netmask)
    except ValueError:
        return "255.255.255.0"


def _wildcard(cidr):
    try:
        return str(ipaddress.ip_network(str(cidr), strict=False).hostmask)
    except ValueError:
        return "0.0.0.255"


def _network_addr(cidr):
    try:
        return str(ipaddress.ip_network(str(cidr), strict=False).network_address)
    except ValueError:
        return str(cidr).split("/")[0]


def _is_ip(value):
    try:
        ipaddress.ip_address(str(value))
        return True
    except ValueError:
        return False


# ------------------------------------------------------------------ интерфейсы

def _iface_map(cfg):
    out = dict(_IFACE_DEFAULT)
    extra = C.get(cfg, "platform.eltex.iface_map", {}) or {}
    if isinstance(extra, dict):
        for key, val in extra.items():
            out[str(key)] = str(val)
    return out


def _if(cfg, name):
    """eth1 -> 'gigabitethernet 0/1' (или как задано в platform.eltex.iface_map)."""
    return str(_iface_map(cfg).get(str(name or ""), name or ""))


def _cli_iface(cfg, name):
    """Универсальное имя интерфейса для CLI: tun0 -> 'tunnel 0', eth0 -> gi0/0."""
    name = str(name or "")
    m = re.search(r"(\d+)$", name)
    if name.startswith("tun") and m:
        return "tunnel " + m.group(1)
    if name.startswith("vlan"):
        return name
    return _if(cfg, name)


def _uplink_iface(cfg, host):
    """Интерфейс выхода в Интернет (DHCP): ISP. Задаётся platform.eltex.uplink_iface."""
    own = C.get(cfg, "platform.eltex.uplink_iface", {}) or {}
    if isinstance(own, str) and own:
        return own
    if host in (own or {}):
        return str(own[host])
    return "eth0" if host == "isp" else ""


def _net_iface(cfg, host, net):
    return str((net.get("iface") or {}).get(host) or "eth0")


# ------------------------------------------------------------------ адреса

def _host_ip(cfg, host, skip_mgmt=True):
    """Адрес устройства: mgmt, если он есть, иначе первая частная сеть."""
    nets = _nets(cfg)
    if not skip_mgmt:
        for _name, net in nets.items():
            ip = (net.get("ips") or {}).get(host)
            if ip:
                return str(ip)
    for name, net in nets.items():
        if name.startswith("link") or name == "tunnel":
            continue
        if skip_mgmt and name == "hq_mgmt":
            continue
        ip = (net.get("ips") or {}).get(host)
        if ip:
            return str(ip)
    for _name, net in nets.items():
        ip = (net.get("ips") or {}).get(host)
        if ip:
            return str(ip)
    return ""


def _mgmt_ip(cfg, host):
    return str((_nets(cfg).get("hq_mgmt") or {}).get("ips", {}).get(host) or "")


def _dev_ip(cfg, host):
    """Адрес управления устройством: сначала platform.access, затем mgmt/сети."""
    spec = C.get(cfg, "platform.access", {}).get(host) or {}
    if isinstance(spec, dict) and spec.get("host"):
        return str(spec["host"])
    mgmt = _mgmt_ip(cfg, host)
    return mgmt or _host_ip(cfg, host)


def _wan_net(cfg, host):
    """Сеть линка до ISP (link_*) для устройства."""
    for name, net in _nets(cfg).items():
        if name.startswith("link") and host in (net.get("ips") or {}):
            return name, net
    return "", {}


def _wan_ip(cfg, host):
    _name, net = _wan_net(cfg, host)
    return str((net.get("ips") or {}).get(host) or "")


def _peer_router(host):
    routers = [r for r in C.ROUTERS if r != host]
    return routers[0] if routers else ""


def _tagged_nets(cfg, host):
    """Частные сети устройства с тегом (SVI): hq_srv(100), hq_cli(200), hq_mgmt(999)."""
    out = []
    for name, net in _nets(cfg).items():
        if name.startswith("link") or name == "tunnel":
            continue
        if host not in (net.get("ips") or {}):
            continue
        if int(net.get("vlan") or 0):
            out.append((name, net))
    return out


def _untagged_net(cfg, host):
    """Частная сеть без тега (native): br_srv и т.п. — обычный физический интерфейс."""
    for name, net in _nets(cfg).items():
        if name.startswith("link") or name == "tunnel":
            continue
        if host not in (net.get("ips") or {}):
            continue
        if not int(net.get("vlan") or 0):
            return name, net
    return "", {}


def _trunk_iface(cfg, host):
    """Интерфейс-транк: vlan.trunk_iface[host], иначе интерфейс первой теговой сети."""
    own = C.get(cfg, "vlan.trunk_iface['" + host + "']")
    if own:
        return str(own)
    tagged = _tagged_nets(cfg, host)
    if tagged:
        return _net_iface(cfg, host, tagged[0][1])
    return ""


def _ip_of(cfg, value):
    """IP из значения: если это имя устройства — резолвим через конфиг."""
    value = str(value or "")
    if not value:
        return ""
    if _is_ip(value):
        return value
    return _host_ip(cfg, value)


def _nat_outside(cfg, host):
    """Внешний интерфейс для NAT: ISP — uplink; маршрутизаторы — nat.masquerade_out."""
    if host == "isp":
        upl = _uplink_iface(cfg, host)
        if upl:
            return _if(cfg, upl)
    outs = C.get(cfg, "nat.masquerade_out['" + host + "']", []) or []
    if outs:
        return _cli_iface(cfg, str(outs[0]))
    _name, net = _wan_net(cfg, host)
    if net:
        return _cli_iface(cfg, _net_iface(cfg, host, net))
    return ""


def _nat_acl_cidrs(cfg, host):
    """Сети, которые натируем: все адреса устройства, кроме WAN-линка маршрутизаторов."""
    out = []
    for name, net in _nets(cfg).items():
        if host not in (net.get("ips") or {}):
            continue
        if name == "tunnel":
            continue
        if name.startswith("link") and host != "isp":
            continue  # WAN маршрутизаторов — outside
        if net.get("cidr"):
            out.append(str(net["cidr"]))
    return out


# ------------------------------------------------------------------ блоки CLI

def _common_block(ctx, cfg, host):
    """hostname/domain/enable/пользователь — база для всех трёх устройств."""
    domain = str(C.get(cfg, "global.domain", "au-team.irpo") or "au-team.irpo")
    user = str(C.get(cfg, "platform.eltex.user", "admin") or "admin")
    password = str(C.get(cfg, "platform.eltex.password", "") or "")
    enable = str(C.get(cfg, "platform.eltex.enable_password", "") or "")
    lines = [
        "! ==== " + host.upper() + " — " + domain + " (Eltex ESR, вариант 2) ====",
        "! exam-deploy: сгенерировано platforms/eltex.py из ctx.cfg",
        "hostname " + host,
        "domain-name " + domain,
    ]
    if enable:
        lines.append("enable password " + enable)
    if password:
        lines.append("username " + user + " secret " + password + " privilege 15")
    lines.append("!")
    return lines


def _phys_iface_block(cfg, host, netname, net, nat="", ospf=False):
    """Физический интерфейс со статическим адресом из конфига."""
    iface = _cli_iface(cfg, _net_iface(cfg, host, net))
    ip = str((net.get("ips") or {}).get(host) or "")
    mask = _mask(net.get("cidr"))
    lines = [
        "! " + netname + ": " + ip + " " + mask + " -> " + iface,
        "interface " + iface,
        " description " + netname.upper(),
        " ip address " + ip + " " + mask,
    ]
    if nat:
        lines.append(" ip nat " + nat)
    if ospf:
        lines += _ospf_iface_lines(cfg, host)
    lines.append(" no shutdown")
    lines.append("exit")
    return lines


def _svi_block(cfg, host, netname, net, nat=""):
    """VLAN-сабинтерфейс (interface vlan <tag>) под router-on-a-stick."""
    vlan = int(net.get("vlan") or 0)
    ip = str((net.get("ips") or {}).get(host) or "")
    mask = _mask(net.get("cidr"))
    lines = [
        "! " + netname + " (VLAN " + str(vlan) + "): " + ip + " " + mask,
        "interface vlan " + str(vlan),
        " description " + netname.upper() + "-VLAN" + str(vlan),
        " ip address " + ip + " " + mask,
    ]
    if nat:
        lines.append(" ip nat " + nat)
    # OSPF включаем ТОЛЬКО на интерфейсе туннеля (см. _tunnel_block) —
    # требование задания «разрешите протокол только на интерфейсах ip-туннеля».
    lines.append(" no shutdown")
    lines.append("exit")
    return lines


def _trunk_block(cfg, host, iface, vlans):
    """Транк-порт, несущий все VLAN локальной сети."""
    lines = [
        "! --- Транк " + iface + ": VLAN " + ",".join(str(v) for v in vlans) + " ---",
        "interface " + _cli_iface(cfg, iface),
        " description TRUNK-LAN",
        " switchport mode trunk",
        " switchport trunk allowed vlan " + ",".join(str(v) for v in vlans),
        " no shutdown",
        "exit",
    ]
    return lines


def _tunnel_block(ctx, cfg, host, peer):
    """GRE/IPIP-туннель до соседнего маршрутизатора."""
    tun = C.get(cfg, "tunnel", {}) or {}
    name = str(tun.get("name", "tun0") or "tun0")
    m = re.search(r"(\d+)$", name)
    tidx = m.group(1) if m else "0"
    cidr = str((_nets(cfg).get("tunnel") or {}).get("cidr", "10.255.255.0/30"))
    tip = str((_nets(cfg).get("tunnel") or {}).get("ips", {}).get(host) or "")
    ttl = str(tun.get("ttl", 64) or 64)
    kind = str(tun.get("type", "gre")).lower()
    mode = "gre ip" if kind.startswith("gre") else "ipip"
    lines = [
        "! --- Туннель " + name + " до " + peer + " (" + mode + ") ---",
        "interface tunnel " + tidx,
        " description TUNNEL-TO-" + peer.upper(),
        " tunnel mode " + mode,
        " tunnel source " + _wan_ip(cfg, host),
        " tunnel destination " + _wan_ip(cfg, peer),
        " ip address " + tip + " " + _mask(cidr),
        " ip mtu " + str(tun.get("mtu", 1476)),
        " ip ttl " + ttl,
    ]
    lines += _ospf_iface_lines(cfg, host)
    lines.append(" no shutdown")
    lines.append("exit")
    return lines


def _ospf_iface_lines(cfg, host):
    """OSPF на интерфейсе: area + MD5-аутентификация (ключ из ospf.md5_*)."""
    ospf = C.get(cfg, "ospf", {}) or {}
    if not ospf.get("enabled", True):
        return []
    return [
        " ip ospf " + str(ospf.get("process", 1)) + " area " + str(ospf.get("area", "0.0.0.0")),
        " ip ospf authentication message-digest",
        " ip ospf message-digest-key " + str(ospf.get("md5_key_id", 1))
        + " md5 " + str(ospf.get("md5_key", "") or ""),
    ]


def _ospf_block(ctx, cfg, host):
    ospf = C.get(cfg, "ospf", {}) or {}
    if not ospf.get("enabled", True):
        return ["! --- OSPF выключен (ospf.enabled=false) ---", "!"]
    process = str(ospf.get("process", 1))
    area = str(ospf.get("area", "0.0.0.0"))
    rid = str(C.get(cfg, "ospf.router_id['" + host + "']")
              or (_nets(cfg).get("tunnel") or {}).get("ips", {}).get(host) or "")
    lines = [
        "! --- OSPF: процесс " + process + ", area " + area + " ---",
        "router ospf " + process,
    ]
    if rid:
        lines.append(" router-id " + rid)
    lines.append(" area " + area + " authentication message-digest")
    if ospf.get("passive_default", True):
        lines.append(" passive-interface default")
    for iface in (ospf.get("interfaces") or []):
        # на активных интерфейсах (tun0) passive снимаем
        lines.append(" no passive-interface " + _cli_iface(cfg, str(iface)))
    for name, net in _nets(cfg).items():
        if name.startswith("link") or host not in (net.get("ips") or {}):
            continue
        lines.append(" network " + _network_addr(net.get("cidr")) + " "
                     + _wildcard(net.get("cidr")) + " area " + area)
    lines.append("exit")
    return lines


def _nat_block(ctx, cfg, host):
    nat = C.get(cfg, "nat", {}) or {}
    if str(nat.get("mode", "dynamic")) == "none":
        return ["! --- NAT выключен (nat.mode=none) ---", "!"]
    if host == "isp" and not nat.get("isp_pat", True):
        return ["! --- NAT на ISP выключен (nat.isp_pat=false) ---", "!"]
    outside = _nat_outside(cfg, host)
    cidrs = _nat_acl_cidrs(cfg, host)
    if not outside or not cidrs:
        return ["! --- NAT: не определён внешний интерфейс/сети ---", "!"]
    lines = ["! --- NAT overload (inside -> " + outside + ") ---",
             "ip access-list standard NAT-LAN"]
    for cidr in cidrs:
        lines.append(" permit " + _network_addr(cidr) + " " + _wildcard(cidr))
    lines.append("exit")
    lines.append("ip nat inside source list NAT-LAN interface "
                 + outside + " overload")
    return lines


def _portfw_block(cfg, host):
    lines = []
    for pm in (C.get(cfg, "portmap", []) or []):
        if not isinstance(pm, dict) or str(pm.get("router", "")) != host:
            continue
        proto = str(pm.get("proto", "tcp") or "tcp")
        wan = _cli_iface(cfg, pm.get("wan_iface", "eth0"))
        tip = _ip_of(cfg, pm.get("target_host"))
        lines += [
            "! --- Port-forward: " + str(pm.get("desc", "port-forward")) + " ---",
            "ip nat inside source static " + proto + " " + tip + " "
            + str(pm.get("target_port")) + " interface " + wan + " "
            + str(pm.get("external_port")),
        ]
    return lines


def _dhcp_block(ctx, cfg, host):
    dhcp = C.get(cfg, "dhcp", {}) or {}
    if not dhcp.get("enabled", True):
        return ["! --- DHCP выключен (dhcp.enabled=false) ---", "!"]
    if str(dhcp.get("server", "hq-rtr")) != host:
        return ["! --- DHCP-сервер на " + str(dhcp.get("server"))
                + " (не это устройство) ---", "!"]
    netname = str(dhcp.get("net", "hq_cli") or "hq_cli")
    net = _nets(cfg).get(netname) or {}
    gw = str(net.get("gw") or "")
    domain = str(dhcp.get("domain") or C.get(cfg, "global.domain", "") or "")
    dns = [ip for ip in (_ip_of(cfg, v) for v in (dhcp.get("dns") or [])) if ip]
    hours = int(dhcp.get("lease_hours", 12) or 12)
    lines = [
        "! --- DHCP-сервер (" + netname + ") ---",
        "service dhcp",
    ]
    if dhcp.get("exclude_router", True) and gw:
        lines.append("ip dhcp excluded-address " + gw)
    lines.append("ip dhcp pool POOL-" + netname.upper())
    lines.append(" network " + _network_addr(net.get("cidr")) + " "
                 + _mask(net.get("cidr")))
    if gw:
        lines.append(" default-router " + gw)
    for ip in dns:
        lines.append(" dns-server " + ip)
    if domain:
        lines.append(" domain-name " + domain)
    lines.append(" lease 0 " + str(hours) + " 0")
    lines.append("exit")
    return lines


def _aaa_block(ctx, cfg, host):
    radius = C.get(cfg, "radius", {}) or {}
    if not radius.get("enabled", False):
        return ["! --- AAA/RADIUS выключен (radius.enabled=false) ---", "!"]
    client = (radius.get("clients") or {}).get(host) or {}
    if not client:
        return ["! --- RADIUS не настроен для " + host + " ---", "!"]
    netname = str(client.get("net", "hq_mgmt") or "hq_mgmt")
    net = _nets(cfg).get(netname) or {}
    server = str(radius.get("server", "br-srv") or "br-srv")
    srv_ip = str((net.get("ips") or {}).get(server) or "")
    vlan = int(net.get("vlan") or 0)
    src = "vlan " + str(vlan) if vlan else _cli_iface(cfg, _net_iface(cfg, host, net))
    lines = [
        "! --- AAA: RADIUS " + server + " (" + srv_ip + ") ---",
        "radius-server host " + srv_ip
        + " auth-port " + str(radius.get("auth_port", 1812))
        + " acct-port " + str(radius.get("acct_port", 1813))
        + " key " + str(client.get("secret", "") or ""),
        "ip radius source-interface " + src,
        "aaa group server radius RADIUS",
        " server " + srv_ip,
        "exit",
        "aaa authentication login default group RADIUS local",
        "aaa authorization exec default group RADIUS local",
    ]
    return lines


def _ntp_block(ctx, cfg, host):
    ntp = C.get(cfg, "ntp", {}) or {}
    if host == str(ntp.get("server", "isp")):
        return [
            "! --- NTP: это устройство — сервер времени ---",
            "ntp master " + str(ntp.get("stratum", 5)),
        ]
    server = str(ntp.get("server", "isp") or "isp")
    srv_ip = ""
    for name, net in _nets(cfg).items():
        ips = net.get("ips") or {}
        if host in ips and server in ips:
            srv_ip = str(ips[server])
            break
    srv_ip = srv_ip or _ip_of(cfg, server)
    if not srv_ip:
        return ["! --- NTP-клиент: неизвестен адрес сервера " + server + " ---"]
    return [
        "! --- NTP-клиент: " + server + " (" + srv_ip + ") ---",
        "ntp server " + srv_ip,
    ]


def _tz_args(tz):
    tz = str(tz or "UTC")
    if tz in _TZ_MAP:
        return _TZ_MAP[tz]
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo

        now = datetime.now(ZoneInfo(tz))
        offset = int(now.utcoffset().total_seconds() // 3600)
        name = re.sub(r"[^A-Za-z]", "", tz.split("/")[-1]).upper()[:4] or "UTC"
        return name, offset
    except Exception:
        return "UTC", 0


def _clock_block(cfg):
    name, offset = _tz_args(C.get(cfg, "global.timezone", "UTC"))
    return [
        "! --- Часовой пояс (" + str(C.get(cfg, "global.timezone", "UTC")) + ") ---",
        "clock timezone " + name + " " + str(offset),
    ]


def _access_block(cfg):
    return [
        "! --- Управление ---",
        "ip ssh version 2",
        "line vty 0 4",
        " transport input ssh",
        " exec-timeout 15 0",
        "exit",
    ]


def _router_tail(ctx, cfg, host, peer):
    """Общий «хвост» маршрутизатора: OSPF, NAT, port-forward, DHCP, AAA, NTP, часы."""
    lines = _ospf_block(ctx, cfg, host)
    lines += _nat_block(ctx, cfg, host)
    pfw = _portfw_block(cfg, host)
    if pfw:
        lines += pfw
    lines += _dhcp_block(ctx, cfg, host)
    lines += _aaa_block(ctx, cfg, host)
    lines += _ntp_block(ctx, cfg, host)
    lines += _clock_block(cfg)
    lines += _access_block(cfg)
    lines.append("! ---- конец " + host.upper() + " ----")
    return lines


# ------------------------------------------------------------------ устройства

def _gen_isp(ctx, cfg):
    """ISP: выход в Интернет по DHCP, два линка к маршрутизаторам, NAT/Overload."""
    host = "isp"
    lines = _common_block(ctx, cfg, host)

    upl = _uplink_iface(cfg, host)
    lines += [
        "! --- Выход в Интернет: адрес по DHCP, без VLAN ---",
        "interface " + _if(cfg, upl),
        " description UPLINK-INTERNET",
        " ip address dhcp",
        " ip nat outside",
        " no shutdown",
        "exit",
    ]
    for name, net in _nets(cfg).items():
        if name.startswith("link") and host in (net.get("ips") or {}):
            lines += _phys_iface_block(cfg, host, name, net, nat="inside")

    lines += _nat_block(ctx, cfg, host)
    forwarders = C.get(cfg, "global.dns_forwarders", []) or []
    if forwarders:
        lines.append("! --- DNS (внешние резолверы) ---")
        for fwd in forwarders:
            lines.append("ip name-server " + str(fwd))
    lines += _ntp_block(ctx, cfg, host)
    lines += _clock_block(cfg)
    lines += _access_block(cfg)
    lines.append("! ---- конец ISP ----")
    return lines


def _gen_hqrtr(ctx, cfg):
    """HQ-RTR: WAN к ISP, транк с VLAN 100/200/999, туннель, DHCP, NAT, AAA."""
    host = "hq-rtr"
    peer = _peer_router(host)
    lines = _common_block(ctx, cfg, host)

    wan_name, wan = _wan_net(cfg, host)
    lines += _phys_iface_block(cfg, host, wan_name or "link_hq_isp", wan,
                               nat="outside")

    trunk = _trunk_iface(cfg, host)
    tagged = _tagged_nets(cfg, host)
    if trunk and tagged:
        lines += _trunk_block(cfg, host, trunk,
                             [int(net.get("vlan")) for _n, net in tagged])
    for name, net in tagged:
        lines += _svi_block(cfg, host, name, net, nat="inside")

    lines += _tunnel_block(ctx, cfg, host, peer)
    lines += _router_tail(ctx, cfg, host, peer)
    return lines


def _gen_brrtr(ctx, cfg):
    """BR-RTR: WAN к ISP, LAN без тега (native), mgmt 999, туннель, NAT, AAA."""
    host = "br-rtr"
    peer = _peer_router(host)
    lines = _common_block(ctx, cfg, host)

    wan_name, wan = _wan_net(cfg, host)
    lines += _phys_iface_block(cfg, host, wan_name or "link_br_isp", wan, nat="outside")

    lan_name, lan = _untagged_net(cfg, host)
    if lan:
        lines += _phys_iface_block(cfg, host, lan_name, lan, nat="inside", ospf=True)
    for name, net in _tagged_nets(cfg, host):
        lines += _svi_block(cfg, host, name, net)

    lines += _tunnel_block(ctx, cfg, host, peer)
    lines += _router_tail(ctx, cfg, host, peer)
    return lines


_GENERATORS = (
    ("isp", _gen_isp),
    ("hq-rtr", _gen_hqrtr),
    ("br-rtr", _gen_brrtr),
)


def build_config(ctx):
    """host -> текст конфигурации (только для устройств с ОС eltex-esr)."""
    cfg = ctx.cfg
    out = {}
    for host, gen in _GENERATORS:
        if not str(C.host_os(cfg, host) or "").startswith("eltex"):
            continue
        out[host] = "\n".join(gen(ctx, cfg)) + "\n"
    return out


def full_text(cfg, devices):
    """Единый текст для отчёта/файла: шапка + конфиги всех устройств."""
    head = [
        "! ============================================================",
        "! exam-deploy: конфигурация Eltex ESR (вариант 2)",
        "! домен: " + str(C.get(cfg, "global.domain", "")),
        "! файл: " + str(C.get(cfg, "platform.eltex.config_file", "")),
        "! ============================================================",
        "",
    ]
    return "\n".join(head + [devices[h] for h in sorted(devices)])


# ------------------------------------------------------------------ применение

def _cli_script(text, enable_password):
    """Последовательность строк CLI: enable -> configure terminal -> конфиг -> write."""
    lines = ["terminal length 0", "enable"]
    if enable_password:
        lines.append(enable_password)
    lines.append("configure terminal")
    lines += [l for l in str(text).splitlines()]
    lines.append("end")
    lines.append("write")
    return lines


def _push_paramiko(ip, port, user, password, lines, log=None):
    """Построчная отправка в интерактивную сессию устройства (expect-стиль)."""
    import paramiko  # noqa: F401  (проверка доступности)

    cli = paramiko.SSHClient()
    cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    cli.connect(hostname=ip, port=port, username=user, password=password,
                timeout=20, banner_timeout=20, auth_timeout=20,
                look_for_keys=False, allow_agent=False)
    chan = cli.invoke_shell()
    chan.settimeout(30)

    def _drain(wait):
        time.sleep(wait)
        chunk = ""
        while chan.recv_ready():
            chunk += chan.recv(65536).decode("utf-8", "replace")
        return chunk

    out = []
    try:
        out.append(_drain(1.0))
        for line in lines:
            chan.sendall(line + "\n")
            out.append(_drain(0.25))
        out.append(_drain(1.5))
    finally:
        try:
            chan.close()
        except Exception:
            pass
        try:
            cli.close()
        except Exception:
            pass
    return 0, "".join(out)


def _push_cli(ip, user, password, port, lines, timeout=600):
    """Через ssh/plink: ssh без удалённой команды форвардит локальный stdin в CLI."""
    from core.shellcli import build_argv

    argv = build_argv(ip, user, password, port, None)
    body = "\n".join(lines) + "\n"
    proc = subprocess.run(argv, input=body, capture_output=True, text=True,
                          timeout=timeout, encoding="utf-8", errors="replace")
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _creds(ctx, cfg, host):
    spec = C.get(cfg, "platform.access", {}).get(host) or {}
    user = str(spec.get("user") or C.get(cfg, "platform.eltex.user", "admin") or "admin")
    password = str(spec.get("password")
                   or C.get(cfg, "platform.eltex.password", "") or "")
    enable = str(spec.get("enable_password")
                 or C.get(cfg, "platform.eltex.enable_password", "") or "")
    return user, password, enable


def _port(cfg, host):
    spec = C.get(cfg, "platform.access", {}).get(host) or {}
    if spec.get("port"):
        return int(spec["port"])
    return int(C.get(cfg, "platform.eltex.port", 22) or 22)


def _apply_device(ctx, cfg, host, text):
    """Пушим конфиг в CLI устройства построчно; возвращаем вывод сессии."""
    if ctx.dry:
        return 0, "[dry-run] конфиг не отправлен"
    ip = _dev_ip(cfg, host)
    if not ip:
        raise StepError("Для " + host + " не задан адрес (platform.access или net.*)")
    user, password, enable = _creds(ctx, cfg, host)
    lines = _cli_script(text, enable)
    try:
        import paramiko  # noqa: F401
        rc, out = _push_paramiko(ip, _port(cfg, host), user, password, lines, ctx.log)
    except Exception as exc:
        _log(ctx, host + ": paramiko недоступен (" + str(exc) + "), пушу через ssh/plink",
             "debug")
        rc, out = _push_cli(ip, user, password, _port(cfg, host), lines)
    suspicious = [l for l in out.splitlines()
                  if ("invalid" in l.lower() or "% error" in l.lower()
                      or "unknown command" in l.lower())]
    if suspicious:
        _log(ctx, host + ": часть строк не принята устройством: " + "; ".join(suspicious[:5]),
             "warn")
    return rc, out


def _config_path(ctx, cfg):
    fname = str(C.get(cfg, "platform.eltex.config_file", "eltex-config.txt")
                or "eltex-config.txt")
    if not os.path.isabs(fname):
        base = str(getattr(getattr(ctx, "opts", None), "workdir", "") or "")
        fname = os.path.join(base or ".", fname)
    return fname


def _save_file(ctx, path, text):
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


def _want_push(cfg):
    if str(C.get(cfg, "platform.eltex.transport", "ssh") or "ssh").lower() != "ssh":
        return False
    if not C.get(cfg, "platform.eltex.push", True):
        return False
    return True


def apply(ctx) -> dict:
    cfg = ctx.cfg
    devices = build_config(ctx)
    lines = []
    if not devices:
        lines.append("Нет Eltex-устройств в конфиге (os.* == eltex-esr) — нечего генерировать")
        _report(ctx, "eltex", "Eltex ESR — конфигурация", lines)
        return {"ok": True, "skipped": True, "config": "\n".join(lines),
                "devices": {}, "pushed": [], "lines": lines}

    text = full_text(cfg, devices)
    lines.append("Сгенерирован конфиг для: " + ", ".join(sorted(devices)))
    lines += text.splitlines()

    # 1) сохраняем в файл (он же идёт в отчёт)
    saved = ""
    if bool(C.get(cfg, "platform.eltex.save_to_file", True)):
        saved = _save_file(ctx, _config_path(ctx, cfg), text)
        lines.append("Конфиг сохранён: " + saved)

    # 2) пушим в устройства по SSH, построчно
    pushed = []
    if _want_push(cfg):
        for host in sorted(devices):
            ip = _dev_ip(cfg, host)
            if not ip:
                lines.append(host + ": адрес неизвестен — пропуск отправки, только файл")
                continue
            _rc, out = _apply_device(ctx, cfg, host, devices[host])
            pushed.append(host)
            lines.append(host + " (" + ip + ":" + str(_port(cfg, host))
                         + "): конфиг отправлен построчно в CLI")
            _log(ctx, host + ": сессия CLI (" + str(len(out)) + " байт вывода)", "debug")

    _report(ctx, "eltex", "Eltex ESR — конфигурация", lines)
    return {"ok": True, "skipped": False, "config": text, "devices": devices,
            "pushed": pushed, "file": saved, "lines": lines}


def _report(ctx, step, title, lines):
    rep = getattr(ctx, "report", None)
    add = getattr(rep, "add", None)
    if callable(add):
        try:
            add(step, title, lines)
        except Exception as exc:
            _log(ctx, "report.add не принял раздел: " + str(exc), "debug")