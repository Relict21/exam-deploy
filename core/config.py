"""Модель конфигурации, значения по умолчанию и валидация.

Единый источник правды для схемы адресации и всех "тонких" настроек.
Конфиг можно хранить в JSON (всегда работает) или YAML (если установлен PyYAML).

Структура (сокращённо):

variant, global, os, platform{access,proxmox,eltex}, net{...}, tunnel, ospf,
dhcp, dns, raid, nfs, ntp, portmap, radius, cyberbackup, browser, tasks
"""
from __future__ import annotations

import copy
import ipaddress
import json
import os
import re

try:
    import yaml  # type: ignore
except Exception:  # pragma: no cover
    yaml = None


class ConfigError(Exception):
    pass


HOSTS = ("isp", "hq-rtr", "br-rtr", "hq-srv", "br-srv", "hq-cli")
ROUTERS = ("hq-rtr", "br-rtr")
OSS = {
    1: {"isp": "alt-jeos", "hq-rtr": "alt-jeos", "br-rtr": "alt-jeos",
        "hq-srv": "alt-server", "br-srv": "alt-server", "hq-cli": "alt-workstation"},
    2: {"isp": "eltex-esr", "hq-rtr": "eltex-esr", "br-rtr": "eltex-esr",
        "hq-srv": "alt-server", "br-srv": "alt-server", "hq-cli": "alt-workstation"},
    3: {"isp": "alt-jeos", "hq-rtr": "alt-jeos", "br-rtr": "alt-jeos",
        "hq-srv": "alt-server", "br-srv": "alt-server", "hq-cli": "alt-workstation"},
    4: {"isp": "alt-jeos", "hq-rtr": "alt-jeos", "br-rtr": "alt-jeos",
        "hq-srv": "alt-server", "br-srv": "alt-server", "hq-cli": "alt-workstation"},
}

DOMAIN_DEFAULT = "au-team.irpo"
TZ_DEFAULT = "Europe/Moscow"

# Ограничения из задания: сколько адресов (usable hosts) должна вмещать сеть
NET_LIMITS = {
    "hq_srv": {"max": 32, "why": "сеть в сторону HQ-SRV (VLAN 100) — не более 32 адресов"},
    "hq_cli": {"min": 16, "why": "сеть в сторону HQ-CLI (VLAN 200) — не менее 16 адресов"},
    "hq_mgmt": {"max": 8, "why": "сеть управления (VLAN 999) — не более 8 адресов"},
    "br_srv": {"max": 16, "why": "сеть в сторону BR-SRV — не более 16 адресов"},
}


def _usable(net):
    return max(int(net.num_addresses) - 2, 0)


def _is_private(net):
    return any(net.subnet_of(p) for p in (
        ipaddress.ip_network("10.0.0.0/8"),
        ipaddress.ip_network("172.16.0.0/12"),
        ipaddress.ip_network("192.168.0.0/16"),
    ))


def default_config(variant: int = 1) -> dict:
    """Схема адресации по умолчанию (полностью соответствуем ограничениям задания)."""
    cnfg = {
        "variant": int(variant),
        "global": {
            "domain": DOMAIN_DEFAULT,
            "timezone": TZ_DEFAULT,
            "password_sshuser": "P@ssw0rd",
            "password_netadmin": "P@ssw0rd",
            "uid_sshuser": 2026,
            "ssh_port": 2026,
            "ssh_banner": "Authorized access only",
            "ssh_maxauthtries": 2,
            "dns_forwarders": ["77.88.8.7", "77.88.8.3"],
            "net_backend": "etcnet",       # etcnet | raw(ip/networkd-like)
            "firewall": "nftables",        # nftables | iptables
            "repo_mirror": "auto",         # apt mirror / repo selection
        },
        "os": dict(OSS[int(variant)]),
        "platform": {
            "mode": "auto",               # auto | proxmox | eltex | ssh | local
            "isp_uplink_iface": "eth0",   # порт ISP к магистральному провайдеру (DHCP)
            "access": {},
            "proxmox": {
                "enabled": False,
                "api": "https://127.0.0.1:8006/api2/json",
                "user": "root@pam",
                "auth": {"kind": "password", "password": "",
                         "token_id": "", "token_secret": ""},
                "verify_ssl": False,
                "cluster": {"name": "exam-cluster", "create": True, "join": True,
                            "link0": "10.10.10.0/24",
                            "nodes": [{"name": "pve1", "host": "10.10.10.1"},
                                      {"name": "pve2", "host": "10.10.10.2"},
                                      {"name": "pve3", "host": "10.10.10.3"}]},
                "storage": "local",
                "iso_storage": "local",
                "bridge": "vmbr0",
                "vlan_aware": True,
                "vm": {"cores": 2, "memory": 2048, "disk_gb": 32,
                       "cpu": "host", "scsihw": "virtio-scsi-pci",
                       "onboot": True, "agent": True, "balloon": False,
                       "start_after_create": True},
                "vms": {},                 # host -> {vmid, node, ...} (заполняется визардом/авто)
                "iso": {},                 # host -> iso volume id / url
            },
            "eltex": {
                "user": "admin", "password": "", "enable_password": "",
                "transport": "ssh", "port": 22,
                "save_to_file": True, "config_file": "eltex-config.txt",
            },
        },
        "net": {
            "link_hq_isp": dict(vlan=0, cidr="172.16.1.0/28", gw="172.16.1.1",
                                ips={"hq-rtr": "172.16.1.2", "isp": "172.16.1.1"},
                                iface={"hq-rtr": "eth0", "isp": "eth1"}, private=False),
            "link_br_isp": dict(vlan=0, cidr="172.16.2.0/28", gw="172.16.2.1",
                                ips={"br-rtr": "172.16.2.2", "isp": "172.16.2.1"},
                                iface={"br-rtr": "eth0", "isp": "eth2"}, private=False),
            "hq_srv": dict(vlan=100, cidr="192.168.100.0/27", gw="192.168.100.1",
                           ips={"hq-rtr": "192.168.100.1", "hq-srv": "192.168.100.10"},
                           iface={"hq-rtr": "eth1", "hq-srv": "eth0"}),
            "hq_cli": dict(vlan=200, cidr="192.168.200.0/27", gw="192.168.200.1",
                           ips={"hq-rtr": "192.168.200.1", "hq-cli": "192.168.200.10"},
                           iface={"hq-rtr": "eth1", "hq-cli": "eth0"}),
            "hq_mgmt": dict(vlan=999, cidr="192.168.99.0/29", gw="192.168.99.1",
                            ips={"hq-rtr": "192.168.99.1", "br-rtr": "192.168.99.2",
                                 "hq-srv": "192.168.99.3", "br-srv": "192.168.99.4",
                                 "hq-cli": "192.168.99.5", "isp": "192.168.99.6"},
                            iface={"hq-rtr": "eth1", "br-rtr": "eth1",
                                   "hq-srv": "eth1", "br-srv": "eth1", "hq-cli": "eth1",
                                   "isp": "eth3"}),
            "br_srv": dict(vlan=0, cidr="192.168.16.0/28", gw="192.168.16.1",
                           ips={"br-rtr": "192.168.16.1", "br-srv": "192.168.16.10"},
                           iface={"br-rtr": "eth1", "br-srv": "eth0"}),
            "tunnel": dict(vlan=0, cidr="10.255.255.0/30", gw="10.255.255.1",
                           ips={"hq-rtr": "10.255.255.1", "br-rtr": "10.255.255.2"},
                           iface={"hq-rtr": "tun0", "br-rtr": "tun0"}),
        },
        "tunnel": {
            "type": "gre",                # gre | ipip
            "name": "tun0",
            "mtu": 1476,
            "ttl": 64,
            "key": 0,
            "local_hint": "hq-rtr", "remote_hint": "br-rtr",
        },
        "ospf": {
            "enabled": True,
            "impl": "frr",                # frr (Alt) | eltex
            "process": 1,
            "router_id": {"hq-rtr": "10.255.255.1", "br-rtr": "10.255.255.2"},
            "area": "0.0.0.0",
            "version": 2,
            "md5_key_id": 1,
            "md5_key": "OspfSecret2026",
            "hello": 10, "dead": 40,
            "passive_default": True,
            "interfaces": ["tun0"],
            "redistribute": [],
            "reference_bandwidth": 1000,
            "log_adjacency": True,
        },
        "dhcp": {
            "enabled": True,
            "server": "hq-rtr",
            "backend": "dnsmasq",         # dnsmasq | dhcpd
            "interface": "eth1.200",
            "net": "hq_cli",
            "range_start": "192.168.200.20", "range_end": "192.168.200.40",
            "lease_hours": 12,
            "dns": ["hq-srv"],
            "domain": DOMAIN_DEFAULT,
            "exclude_router": True,
            "options_extra": [],
        },
        "dns": {
            "enabled": True,
            "server": "hq-srv",
            "backend": "bind",             # bind | dnsmasq
            "zone": DOMAIN_DEFAULT,
            "allow_query": ["192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12", "127.0.0.0/8"],
            "forwarders": ["77.88.8.7", "77.88.8.3"],
            "records": [                    # Таблица 2 варианта 1
                {"name": "hq-rtr", "type": "A,PTR", "ip_ref": "net.hq_mgmt.ips['hq-rtr']"},
                {"name": "br-rtr", "type": "A", "ip_ref": "net.hq_mgmt.ips['br-rtr']"},
                {"name": "hq-srv", "type": "A,PTR", "ip_ref": "net.hq_srv.ips['hq-srv']"},
                {"name": "hq-cli", "type": "A,PTR", "ip_ref": "net.hq_cli.ips['hq-cli']"},
                {"name": "br-srv", "type": "A", "ip_ref": "net.br_srv.ips['br-srv']"},
                {"name": "docker", "type": "A", "ip_ref": "net.link_hq_isp.ips['isp']"},
                {"name": "web", "type": "A", "ip_ref": "net.link_br_isp.ips['isp']"},
            ],
            "reverse_zones": True,
        },
        "raid": {
            "enabled": True, "server": "hq-srv", "device": "md0", "level": 0,
            "disks": ["/dev/sdb", "/dev/sdc"], "partitions": ["/dev/sdb1", "/dev/sdc1"],
            "size_gb": 1, "fs": "ext4", "mountpoint": "/raid",
            "madadm_conf": True, "fstab": True,
        },
        "nfs": {
            "enabled": True, "server": "hq-srv", "export": "/raid/nfs",
            "client_net": "hq_cli", "mode": "rw", "options": "rw,sync,no_subtree_check",
            "client": "hq-cli", "mountpoint": "/mnt/nfs", "automount": "fstab",
        },
        "ntp": {
            "enabled": True, "server": "isp", "stratum": 5,
            "upstream": ["pool.ntp.org"], "upstream_pool": True,
            "clients": ["hq-srv", "hq-cli", "br-rtr", "br-srv"],
            "port": 123,
        },
        "portmap": [
            {"router": "hq-rtr", "external_port": 2055, "wan_iface": "eth0",
             "target_host": "hq-srv", "target_port": 2026, "proto": "tcp",
             "desc": "ssh HQ-SRV из внешних сетей"},
            {"router": "br-rtr", "external_port": 2055, "wan_iface": "eth0",
             "target_host": "br-srv", "target_port": 2026, "proto": "tcp",
             "desc": "ssh BR-SRV из внешних сетей"},
        ],
        "nat": {
            "mode": "dynamic",             # dynamic | none
            "masquerade_out": {"hq-rtr": ["eth0"], "br-rtr": ["eth0"]},
            "hairpin": False,
            "isp_pat": True,               # NAT/Overload на ISP в Интернет
        },
        "ssh": {
            "enabled": True, "hosts": ["hq-srv", "br-srv"], "port": 2026,
            "allow_users": ["sshuser"], "max_auth_tries": 2,
            "banner": "Authorized access only", "banner_file": "/etc/ssh-banner",
            "permit_root_login": "no", "password_auth": True,
            "pubkey_auth": True, "x11_forwarding": False,
            "config_path": "auto",         # auto | /etc/ssh/sshd_config | /etc/openssh/sshd_config
        },
        "users": {
            "sshuser": {"on": ["hq-srv", "br-srv"], "uid": 2026,
                        "password_ref": "global.password_sshuser",
                        "shell": "/bin/bash", "home": "/home/sshuser",
                        "sudo_nopass": True},
            "net_admin": {"on": ["hq-rtr", "br-rtr"], "uid": 2027,
                          "password_ref": "global.password_netadmin",
                          "shell": "/bin/bash", "home": "/home/net_admin",
                          "sudo_nopass": True, "max_privileges": True},
        },
        "vlan": {
            "trunk_iface": {"hq-rtr": "eth1", "br-rtr": "eth1"},
            "vlans": [100, 200, 999],
            "native_vlan": None,
            "router_on_a_stick": True,
            # именованные сегменты схемы (для отчёта)
            "segment_names": {
                "link_hq_isp": "ISP-HQ", "link_br_isp": "ISP-BR",
                "hq_srv": "SRV-Net", "hq_cli": "CLI-Net",
                "hq_mgmt": "MGMT", "br_srv": "BR-Net", "tunnel": "HQ-BR (туннель)",
            },
            # план портов коммутатора HQ-SW (реальное железо / Proxmox)
            "switch_ports": {
                "Gi0/1": {"mode": "trunk", "native": None,
                          "desc": "в сторону HQ-RTR (HQ-Net), VLAN 100/200/999"},
                "Gi0/2": {"mode": "access", "native": 100, "desc": "в сторону HQ-SRV (SRV-Net)"},
                "Gi0/3": {"mode": "access", "native": 200, "desc": "в сторону HQ-CLI (CLI-Net)"},
                "Gi0/4": {"mode": "access", "native": 999, "desc": "управление (MGMT)"},
            },
            # Linux-ВМ в роли HQ-SW (если коммутатор виртуальный): настраивает VLAN-aware мост
            "switch_host": "",
        },
        "radius": {
            "enabled": False, "server": "br-srv", "backend": "freeradius",
            "auth_port": 1812, "acct_port": 1813,
            "clients": {"hq-rtr": {"secret": "RadiusSecret2026", "net": "hq_mgmt"},
                        "br-rtr": {"secret": "RadiusSecret2026", "net": "hq_mgmt"}},
            "users": {"read": {"password": "read", "privilege": 1,
                               "desc": "только чтение"},
                      "sysadmin": {"password": "sysadmin", "privilege": 15,
                                   "desc": "максимальные привилегии"}},
        },
        "cyberbackup": {
            "enabled": False, "server": "hq-srv", "version": "18",
            "installer_url": "", "installer_path": "",
            "agents": ["hq-rtr", "br-rtr", "hq-cli", "br-srv"],
            "management_server": "", "account": "admin", "password": "",
            "package": "cyberbackup",
        },
        "browser": {
            "enabled": True, "host": "hq-cli", "package": "yandex-browser-stable",
            "method": "auto",              # auto | apt | epm | manual
            "url": "", "install_deps": True,
        },
        "tasks": {
            "skip": [],                    # шаги, которые нужно пропустить
            "only": [],                    # если не пусто — выполняем только эти шаги
        },
    }
    cnfg["dhcp"]["dns"] = [get(cnfg, "net.hq_srv.ips['hq-srv']")]
    cnfg["dns"]["forwarders"] = list(cnfg["global"]["dns_forwarders"])
    return cnfg


# ---------------------------------------------------------------- helpers

_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_\-]*")
_INDEX_RE = re.compile(r"^\[(['\"]?)(.*?)\1\]")


def _tokenize(path):
    """'net.hq_srv.cidr' -> ['net', 'hq_srv', 'cidr'] (с учётом скобок)."""
    out, buf, depth = [], "", 0
    for ch in path:
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
        if ch == "." and depth == 0:
            out.append(buf)
            buf = ""
            continue
        buf += ch
    if buf:
        out.append(buf)
    return out


def _parse_token(tok):
    """'ips['hq-srv']' -> ('ips', ['hq-srv'])"""
    m = _NAME_RE.match(tok)
    if not m:
        raise ConfigError(f"Не разобрал путь: {tok}")
    name, rest, idxs = m.group(0), tok[m.end():], []
    while rest:
        m = _INDEX_RE.match(rest)
        if not m:
            raise ConfigError(f"Не разобрал индекс в {tok}")
        idxs.append(m.group(2))
        rest = rest[m.end():]
    return name, idxs


def get(cfg, path, default=None):
    """Доступ к вложенным ключам: 'net.hq_srv.cidr', "net.hq_srv.ips['hq-srv']"."""
    cur = cfg
    for tok in _tokenize(path):
        name, idxs = _parse_token(tok)
        if not isinstance(cur, dict) or name not in cur:
            return default
        cur = cur[name]
        for idx in idxs:
            if isinstance(cur, list) and idx.isdigit():
                if int(idx) >= len(cur):
                    return default
                cur = cur[int(idx)]
            elif isinstance(cur, dict) and idx in cur:
                cur = cur[idx]
            else:
                return default
    return cur


def set(cfg, path, value):
    """Устанавливает значение по пути, создавая промежуточные словари."""
    toks = _tokenize(path)
    cur = cfg
    for tok in toks[:-1]:
        name, idxs = _parse_token(tok)
        nxt = cur.setdefault(name, {})
        for idx in idxs:
            if isinstance(nxt, list) and idx.isdigit():
                nxt = nxt[int(idx)]
            else:
                nxt = nxt.setdefault(idx, {})
        cur = nxt
    name, idxs = _parse_token(toks[-1])
    if not idxs:
        cur[name] = value
        return
    target = cur.setdefault(name, {})
    for idx in idxs[:-1]:
        target = target.setdefault(idx, {})
    if idxs[-1].isdigit() and isinstance(target, list):
        target[int(idxs[-1])] = value
    else:
        target[idxs[-1]] = value


def deep_merge(base, patch):
    out = dict(base)
    for k, v in (patch or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load(path):
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if path.endswith((".yaml", ".yml")) and yaml:
        data = yaml.safe_load(text)
    else:
        try:
            data = json.loads(text)
        except Exception as exc:
            raise ConfigError(f"Не разобрал конфиг {path}: {exc}. "
                              "Используйте JSON или установите PyYAML для YAML")
    if not isinstance(data, dict):
        raise ConfigError("Корень конфига должен быть объектом")
    return data


def save(cfg, path):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        if path.endswith((".yaml", ".yml")) and yaml:
            yaml.safe_dump(cfg, fh, allow_unicode=True, sort_keys=False, default_flow_style=False)
        else:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)


def validate(cfg):
    """Проверяем ограничения задания. Возвращает список ошибок и предупреждений."""
    errors, warnings = [], []
    for net_name, limits in NET_LIMITS.items():
        net = cfg.get("net", {}).get(net_name)
        if not net or not net.get("cidr"):
            errors.append(f"Не задана сеть {net_name}")
            continue
        try:
            parsed = ipaddress.ip_network(net["cidr"], strict=False)
        except ValueError as exc:
            errors.append(f"{net_name}: некорректная сеть {net['cidr']} ({exc})")
            continue
        if net.get("private", True) and not _is_private(parsed):
            errors.append(f"{net_name}: сеть {parsed} не из RFC1918 приватного диапазона")
        usable = _usable(parsed)
        if "max" in limits and usable > limits["max"]:
            errors.append(f"{net_name}: {parsed} (usable {usable}) — {limits['why']}")
        if "min" in limits and usable < limits["min"]:
            errors.append(f"{net_name}: {parsed} (usable {usable}) — {limits['why']}")
        gw = net.get("gw")
        if gw and parsed.version == ipaddress.ip_address(gw).version:
            if ipaddress.ip_address(gw) not in parsed:
                errors.append(f"{net_name}: шлюз {gw} вне сети {parsed}")
        for dev, ip in (net.get("ips") or {}).items():
            try:
                addr = ipaddress.ip_address(ip)
            except ValueError:
                errors.append(f"{net_name}: некорректный IP {dev}={ip}")
                continue
            if addr not in parsed:
                errors.append(f"{net_name}: адрес {dev}={ip} вне сети {parsed}")
            if addr.packed[-1] == 255 or addr == parsed.network_address:
                warnings.append(f"{net_name}: адрес {dev}={ip} — broadcast/network адрес")
        values = list((net.get("ips") or {}).values())
        if len(values) != len(list(dict.fromkeys(values))):
            errors.append(f"{net_name}: дублирующиеся адреса")

    # уникальность адресов по всем сетям (исключая mgmt broadcast)
    seen = {}
    for net_name, net in (cfg.get("net") or {}).items():
        for dev, ip in (net.get("ips") or {}).items():
            if ip in seen and seen[ip] != (net_name, dev):
                warnings.append(f"Адрес {ip} используется дважды: {seen[ip]} и {(net_name, dev)}")
            seen[ip] = (net_name, dev)

    for rec in (cfg.get("dns", {}).get("records") or []):
        if not rec.get("name") or not rec.get("type"):
            errors.append(f"DNS-запись без имени/типа: {rec}")
    try:
        int(cfg.get("global", {}).get("ssh_port", 2026))
    except Exception:
        errors.append("global.ssh_port должен быть числом")
    if cfg.get("variant") not in (1, 2, 3, 4):
        errors.append("variant должен быть 1, 2, 3 или 4")
    return errors + [f"ВНИМАНИЕ: {w}" for w in warnings]


def host_os(cfg, host):
    return (cfg.get("os") or {}).get(host, "linux")


def ssh_targets(cfg):
    """Список хостов, к которым нужен SSH (Linux-устройства)."""
    return [h for h in HOSTS if (cfg.get("os") or {}).get(h, "").startswith("alt")]


def resolve_ip(cfg, expr):
    """Позволяет в конфиге писать ссылки вида net.hq_srv.ips['hq-srv']."""
    if not isinstance(expr, str):
        return expr
    val = get(cfg, expr, None)
    return val if val is not None else expr