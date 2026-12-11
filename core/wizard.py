"""Интерактивный мастер настройки: IP, платформа, тонкие параметры.

Запуск: python exam.py --wizard  (или автоматически, если конфига ещё нет).
Все ответы имеют значения по умолчанию, нажаттие Enter = принять значение.
Любой параметр можно потом поправить в JSON-конфиге или через --set key=value.
"""
from __future__ import annotations

import getpass
import ipaddress
import os
import shlex
import sys

from . import config as C


# ---------------------------------------------------------------- ввод
def ask(prompt, default="", validator=None, secret=False):
    suffix = f" [{default}]" if default != "" else ""
    # при перенаправленном вводе (пайп/файл) getpass зависает на Windows —
    # читаем обычным input(), пароль будет виден в потоке, но сценарий работает
    hidden = bool(secret) and sys.stdin.isatty()
    while True:
        try:
            if hidden:
                val = getpass.getpass(f"{prompt}{suffix}: ")
            else:
                val = input(f"{prompt}{suffix}: ")
        except (EOFError, KeyboardInterrupt):
            raise SystemExit("Прервано пользователем")
        val = val.strip()
        if val == "":
            return default
        if validator:
            try:
                res = validator(val)
                if res is not True:
                    print(f"  ! {res}")
                    continue
            except Exception as exc:
                print(f"  ! {exc}")
                continue
        return val


def ask_choice(prompt, options, default=None):
    for i, opt in enumerate(options, 1):
        mark = " (по умолчанию)" if opt == default else ""
        print(f"  {i}. {opt}{mark}")
    raw = ask(prompt, str((options.index(default) + 1) if default in options else 1),
              validator=lambda v: True if v.isdigit() and 1 <= int(v) <= len(options) else "введите номер")
    return options[int(raw) - 1]


def ask_int(prompt, default):
    return int(ask(prompt, str(default),
                   validator=lambda v: True if v.isdigit() else "нужно целое число"))


def ask_ip(prompt, default):
    def val(v):
        try:
            ipaddress.ip_address(v)
            return True
        except ValueError:
            return f"некорректный IP-адрес: {v}"
    return ask(prompt, default, val)


def ask_cidr(prompt, default, limit=None):
    def val(v):
        try:
            net = ipaddress.ip_network(v, strict=False)
        except ValueError as exc:
            return f"некорректная сеть: {exc}"
        if limit:
            usable = max(net.num_addresses - 2, 0)
            if "max" in limit and usable > limit["max"]:
                return f"в сети {net} {usable} адресов, а допускается не более {limit['max']}"
            if "min" in limit and usable < limit["min"]:
                return f"в сети {net} {usable} адресов, а нужно не менее {limit['min']}"
        return True
    hint = ""
    if limit:
        hint = " (" + limit["why"] + ")"
    return ask(prompt + hint, default, val)


def ask_yes(prompt, default=False):
    raw = ask(prompt, "y" if default else "n",
              validator=lambda v: True if v.lower() in ("y", "n", "yes", "no", "д", "н") else "y/n")
    return raw.lower() in ("y", "yes", "д")


def _subnet_ip(cidr, offset):
    net = ipaddress.ip_network(cidr, strict=False)
    try:
        return str(net.network_address + offset)
    except Exception:
        return str(net.network_address + 1)


# ---------------------------------------------------------------- разделы
def section_variant(cfg):
    print("\n=== 1. Вариант экзамена ===")
    print("  1. Виртуальная площадка (Alt JeOS/Сервер/Станция) — DNS, DHCP, RAID, NFS, NTP, проброс портов")
    print("  2. Реальное оборудование, маршрутизаторы Eltex ESR — RADIUS")
    print("  3. Виртуальная площадка — КиберБекап 18")
    print("  4. Реальное оборудование — кластер АльтВиртуализации (PVE), 3 ноды")
    num = ask_int("Вариант", int(cfg.get("variant", 1)))
    if num not in (1, 2, 3, 4):
        print("  ! только 1..4")
        num = int(cfg.get("variant", 1))
    return num


def default_access_ip(cfg, host):
    """Адрес устройства для управления: сначала сеть mgmt, затем любая другая."""
    order = ["hq_mgmt", "hq_srv", "br_srv", "hq_cli", "link_hq_isp", "link_br_isp", "tunnel"]
    for name in order:
        net = (cfg.get("net") or {}).get(name) or {}
        if host in (net.get("ips") or {}):
            return net["ips"][host]
    return ""


def section_platform(ctx, cfg):
    print("\n=== 2. Площадка ===")
    mode = ask_choice("Где разворачивать", ["auto", "proxmox", "eltex", "local", "ssh"],
                      default=C.get(cfg, "platform.mode", "auto"))
    C.set(cfg, "platform.mode", mode)
    if mode == "proxmox":
        pv = cfg["platform"]["proxmox"]
        pv["enabled"] = True
        pv["api"] = ask("Адрес PVE API", pv.get("api", "https://10.10.10.1:8006/api2/json"))
        pv["user"] = ask("Пользователь", pv.get("user", "root@pam"))
        auth_kind = ask_choice("Аутентификация", ["password", "token"], default="password")
        if auth_kind == "token":
            pv["auth"]["kind"] = "token"
            pv["auth"]["token_id"] = ask("Token ID", pv["auth"].get("token_id", ""))
            pv["auth"]["token_secret"] = ask("Token secret", secret=True)
        else:
            pv["auth"]["kind"] = "password"
            pv["auth"]["password"] = ask("Пароль PVE", secret=True)
        pv["storage"] = ask("Хранилище ВМ", pv.get("storage", "local"))
        pv["bridge"] = ask("Виртуальный мост", pv.get("bridge", "vmbr0"))
        pv["vlan_aware"] = ask_yes("Мост VLAN-aware?", default=bool(pv.get("vlan_aware", True)))
        cl = pv["cluster"]
        cl["create"] = ask_yes("Создавать кластер (pvecm create)?", default=cl.get("create", True))
        cl["join"] = ask_yes("Подключать ноды к кластеру?", default=cl.get("join", True))
        cl["link0"] = ask("Сеть межнодовой связи", cl.get("link0", "10.10.10.0/24"))
        for i, node in enumerate(cl["nodes"], 1):
            node["name"] = ask(f"Имя ноды {i}", node.get("name", f"pve{i}"))
            node["host"] = ask_ip(f"IP ноды {i}", node.get("host", f"10.10.10.{i}"))
        vm = pv["vm"]
        vm["cores"] = ask_int("vCPU у ВМ", vm.get("cores", 2))
        vm["memory"] = ask_int("RAM ВМ (МБ)", vm.get("memory", 2048))
        vm["disk_gb"] = ask_int("Диск ВМ (ГБ)", vm.get("disk_gb", 32))
    elif mode == "eltex":
        el = cfg["platform"]["eltex"]
        el["user"] = ask("Пользователь ESR", el.get("user", "admin"))
        el["password"] = ask("Пароль ESR", secret=True)
        el["enable_password"] = ask("Пароль enable (если есть)", secret=True)
        el["port"] = ask_int("Порт SSH ESR", el.get("port", 22))
        el["save_to_file"] = ask_yes("Сохранить CLI-конфиг в файл для ручного применения?",
                                     default=el.get("save_to_file", True))
    elif mode == "local":
        iso = ask("Путь к ISO образа", C.get(cfg, "platform.iso.default", ""))
        C.set(cfg, "platform.iso.default", iso)
    return cfg


def section_network(cfg):
    print("\n=== 3. Схема адресации (Enter = принять значение) ===")
    cfg["platform"]["isp_uplink_iface"] = ask(
        "Интерфейс ISP к магистральному провайдеру (DHCP)",
        C.get(cfg, "platform.isp_uplink_iface", "eth0"))
    order = ["link_hq_isp", "link_br_isp", "hq_srv", "hq_cli", "hq_mgmt", "br_srv", "tunnel"]
    for name in order:
        net = cfg["net"][name]
        limit = C.NET_LIMITS.get(name)
        label = {
            "link_hq_isp": "ISP ↔ HQ-RTR", "link_br_isp": "ISP ↔ BR-RTR",
            "hq_srv": "HQ-SRV (VLAN 100)", "hq_cli": "HQ-CLI (VLAN 200)",
            "hq_mgmt": "управление (VLAN 999)", "br_srv": "BR-SRV", "tunnel": "туннель HQ↔BR",
        }[name]
        net["cidr"] = ask_cidr(f"Сеть {label}", net["cidr"], limit)
        if name not in ("link_hq_isp", "link_br_isp"):
            net["gw"] = ask_ip(f"  шлюз {label}", net.get("gw") or _subnet_ip(net["cidr"], 1))
        for host, ip in list((net.get("ips") or {}).items()):
            net["ips"][host] = ask_ip(f"  {host} в сети {label}", ip)
        if name == "tunnel":
            print("  туннель используется OSPF, IP меняются при необходимости")
    # VLAN-идентификаторы — тоже спрашиваем (тонкая настройка)
    if ask_yes("Изменить VLAN ID?", default=False):
        for name in ("hq_srv", "hq_cli", "hq_mgmt"):
            cfg["net"][name]["vlan"] = ask_int(f"VLAN для {name}", cfg["net"][name]["vlan"])
    return cfg


def section_interfaces(cfg):
    print("\n=== 3b. Соответствие интерфейсов (тонкая настройка) ===")
    if not ask_yes("Настраивать имена интерфейсов вручную?", default=False):
        return cfg
    for name, net in cfg["net"].items():
        for host in list((net.get("iface") or {}).keys()):
            cur = net["iface"].get(host, "eth0")
            net["iface"][host] = ask(f"Интерфейс {host} в сети {name}", cur)
    return cfg


def section_access(cfg):
    print("\n=== 4. Доступ к устройствам ===")
    mode = C.get(cfg, "platform.mode", "auto")
    if mode in ("ssh", "auto", "eltex", "local", "proxmox"):
        for host in C.HOSTS:
            cur = (cfg["platform"]["access"].get(host) or {})
            default_kind = "local" if (mode == "local" and host == "local") else (
                "ssh" if not C.host_os(cfg, host).startswith("eltex") else "ssh")
            kind = ask_choice(f"Доступ к {host} ({C.host_os(cfg, host)})",
                             ["ssh", "local"], default=default_kind)
            spec = {"kind": kind}
            if kind == "ssh":
                default_host = cur.get("host") or default_access_ip(cfg, host)
                spec["host"] = ask_ip(f"  IP/имя {host}", default_host)
                spec["port"] = ask_int("  порт SSH", int(cur.get("port", 22) or 22))
                spec["user"] = ask("  пользователь", cur.get("user", "root"))
                spec["password"] = ask("  пароль (Enter = по ключу)", secret=True)
                if not spec["password"] and cur.get("key"):
                    spec["key"] = ask("  путь к ключу", cur.get("key", ""))
            cfg["platform"]["access"][host] = spec
    return cfg


def section_services(cfg):
    print("\n=== 5. Службы ===")
    g = cfg["global"]
    g["domain"] = ask("DNS-домен", g["domain"])
    g["timezone"] = ask("Часовой пояс", g["timezone"])
    g["password_sshuser"] = ask("Пароль sshuser", g["password_sshuser"], secret=True)
    g["password_netadmin"] = ask("Пароль net_admin", g["password_netadmin"], secret=True)
    g["uid_sshuser"] = ask_int("UID sshuser", g["uid_sshuser"])
    g["net_backend"] = ask_choice("Механизм сети", ["etcnet", "raw", "nmcli"], default=g["net_backend"])
    g["firewall"] = ask_choice("Файрвол", ["nftables", "iptables"], default=g["firewall"])
    g["ssh_port"] = ask_int("Порт SSH на серверах", g["ssh_port"])

    t = cfg["tunnel"]
    t["type"] = ask_choice("Тип туннеля", ["gre", "ipip"], default=t["type"])
    t["mtu"] = ask_int("MTU туннеля", t["mtu"])
    t["ttl"] = ask_int("TTL туннеля", t["ttl"])
    t["name"] = ask("Имя интерфейса туннеля", t["name"])

    o = cfg["ospf"]
    o["area"] = ask("OSPF area", o["area"])
    o["md5_key"] = ask("OSPF MD5-ключ", o["md5_key"], secret=True)
    o["md5_key_id"] = ask_int("OSPF key-id", o["md5_key_id"])
    o["redistribute"] = ask("OSPF redistribute (через пробел)",
                            " ".join(o.get("redistribute") or ["connected"])).split()

    d = cfg["dhcp"]
    d["range_start"] = ask("DHCP: начало пула", d["range_start"])
    d["range_end"] = ask("DHCP: конец пула", d["range_end"])
    d["lease_hours"] = ask_int("DHCP: время аренды (ч)", d["lease_hours"])

    dn = cfg["dns"]
    dn["forwarders"] = ask("DNS forwarders (через пробел)",
                           " ".join(dn.get("forwarders") or [])).split()

    n = cfg["ntp"]
    n["upstream"] = ask("NTP upstream (через пробел)", " ".join(n.get("upstream") or [])).split()
    n["stratum"] = ask_int("NTP stratum сервера ISP", n["stratum"])

    r = cfg["raid"]
    r["disks"] = ask("Диски под RAID (через пробел)", " ".join(r.get("disks") or [])).split()
    r["mountpoint"] = ask("Точка монтирования RAID", r["mountpoint"])

    nf = cfg["nfs"]
    nf["export"] = ask("NFS экспорт", nf["export"])
    nf["mountpoint"] = ask("Точка монтирования NFS на клиенте", nf["mountpoint"])
    nf["automount"] = ask_choice("Автомонтирование", ["fstab", "autofs"], default=nf["automount"])

    b = cfg["browser"]
    b["method"] = ask_choice("Способ установки браузера", ["auto", "apt", "epm", "manual"],
                             default=b["method"])
    if b["method"] in ("epm", "manual"):
        b["url"] = ask("URL/путь к пакету браузера", b.get("url", ""))

    if cfg["variant"] == 2:
        rad = cfg["radius"]
        rad["enabled"] = ask_yes("Настраивать RADIUS на BR-SRV?", default=True)
        if rad["enabled"]:
            for user, spec in rad["users"].items():
                spec["password"] = ask(f"Пароль RADIUS-пользователя {user}",
                                       spec.get("password", ""), secret=True)
    if cfg["variant"] == 3:
        cb = cfg["cyberbackup"]
        cb["enabled"] = ask_yes("Настраивать КиберБекап 18?", default=True)
        if cb["enabled"]:
            cb["installer_path"] = ask("Путь к инсталлятору (пусто = URL)", cb.get("installer_path", ""))
            cb["installer_url"] = ask("URL инсталлятора (пусто = путь)", cb.get("installer_url", ""))
            cb["password"] = ask("Пароль учётной записи управления", secret=True)
    return cfg


def section_tasks(cfg):
    print("\n=== 6. Задания ===")
    print("  полный список шагов: python exam.py --list --config <файл>")
    only = ask("Выполнить только эти шаги (через пробел, Enter = все)",
               " ".join((cfg.get("tasks") or {}).get("only") or []))
    skip = ask("Пропустить шаги (через пробел, Enter = ничего)",
               " ".join((cfg.get("tasks") or {}).get("skip") or []))
    cfg["tasks"]["only"] = [x for x in only.split() if x]
    cfg["tasks"]["skip"] = [x for x in skip.split() if x]
    return cfg


def section_fine(cfg):
    """Тонкие настройки: правка любой настройки по пути key=value."""
    print("\n=== 7. Тонкие настройки (key=value, Enter — закончить) ===")
    print("  примеры: ospf.hello=5  net.hq_srv.vlan=100  ssh.permit_root_login=no")
    while True:
        raw = ask("Параметр", "")
        if not raw or "=" not in raw:
            break
        key, _, val = raw.partition("=")
        try:
            C.set(cfg, key.strip(), _auto(val.strip()))
            print(f"  установлено {key.strip()} = {C.get(cfg, key.strip())}")
        except Exception as exc:
            print(f"  ! не удалось: {exc}")
    return cfg


def _auto(val):
    if val.lower() in ("true", "false"):
        return val.lower() == "true"
    if val.lstrip("-").isdigit():
        return int(val)
    if val.startswith("[") and val.endswith("]"):
        import json
        try:
            return json.loads(val)
        except Exception:
            return val
    return val


def quick(cfg, log=None):
    """Быстрый режим: 6-8 вопросов и запуск.

    Спрашиваем только то, без чего нельзя: вариант, площадку и доступ.
    Вся схема адресации и службы берутся из значений по умолчанию
    (они уже соответствуют ограничениям задания). Тонкая настройка — позже:
    python exam.py --wizard  или правка JSON-конфига / --set key=value.
    """
    cfg["variant"] = section_variant(cfg)
    cfg["os"] = C.OSS[cfg["variant"]]
    cfg = section_platform(None, cfg)
    mode = C.get(cfg, "platform.mode", "auto")

    # один пароль/пользователь для всех Linux-устройств
    if mode != "local":
        user = ask("Пользователь доступа к устройствам", "root")
        password = ask("Пароль (Enter = по ключу)", secret=True)
        port = ask_int("Порт SSH", 22)
        el_user = el_password = ""
        if mode == "eltex" or any(C.host_os(cfg, h).startswith("eltex") for h in C.HOSTS):
            el_user = ask("Пользователь Eltex ESR", "admin")
            el_password = ask("Пароль Eltex ESR", secret=True)
        for host in C.HOSTS:
            if C.host_os(cfg, host).startswith("eltex"):
                cfg["platform"]["access"][host] = {
                    "kind": "ssh", "host": default_access_ip(cfg, host),
                    "user": el_user, "password": el_password, "port": int(port or 22)}
            else:
                cfg["platform"]["access"][host] = {
                    "kind": "ssh", "host": default_access_ip(cfg, host),
                    "user": user, "password": password, "port": int(port or 22)}
        print("\nАдреса доступа (Enter — принять предложенные):")
        for host in C.HOSTS:
            spec = cfg["platform"]["access"][host]
            spec["host"] = ask_ip(f"  {host}", spec["host"])
    else:
        cfg["platform"]["access"]["local"] = {"kind": "local"}

    errors = C.validate(cfg)
    hard = [e for e in errors if not e.startswith("ВНИМАНИЕ")]
    if hard:
        print("\nПроблемы конфигурации:")
        for e in errors:
            print("  - " + e)
        raise SystemExit("Исправьте схему адресации (python exam.py --wizard) и повторите")
    path = ask("Куда сохранить конфиг", os.path.join("config", f"variant{cfg['variant']}.json"))
    if not path.endswith((".json", ".yaml", ".yml")):
        path += ".json"
    C.save(cfg, path)
    print(f"\nКонфигурация сохранена: {path}")
    run_now = ask_yes("Запустить настройку сейчас?", default=True)
    return path, run_now


def device_mode(cfg, log=None, variant=None):
    """Режим «настроить одну машину»: вариант → устройство → запуск на ней самой.

    Возвращает (путь_к_конфигу, хост, запустить_сейчас).
    """
    if variant:
        cfg["variant"] = int(variant)
    cfg["variant"] = int(cfg.get("variant", 1))
    cfg["os"] = C.OSS[cfg["variant"]]

    print("\n=== Какую машину настраиваем? ===")
    hosts = list(C.HOSTS)
    for i, host in enumerate(hosts, 1):
        print(f"  {i}. {host:<8} ({C.host_os(cfg, host)})")
    num = ask_int("Номер устройства", 1)
    if not 1 <= num <= len(hosts):
        num = 1
    target = hosts[num - 1]
    print(f"Настраиваем: {target} ({C.host_os(cfg, target)})")

    # устройство настраивается с себя же: локальное исполнение
    cfg["platform"]["access"][target] = {"kind": "local"}
    C.set(cfg, "platform.mode", "ssh")
    C.set(cfg, "platform.device_mode", True)

    # схема адресации: значения по умолчанию + возможность быстрой правки
    if ask_yes("Изменить схему адресации (по умолчанию — под задание)?", default=False):
        cfg = section_network(cfg)

    errors = C.validate(cfg)
    hard = [e for e in errors if not e.startswith("ВНИМАНИЕ")]
    if hard:
        print("\nПроблемы конфигурации:")
        for e in errors:
            print("  - " + e)
        raise SystemExit("Исправьте схему адресации и повторите")

    path = ask("Куда сохранить конфиг устройства",
               os.path.join("config", "device-%s-variant%d.json" % (target, cfg["variant"])))
    if not path.endswith((".json", ".yaml", ".yml")):
        path += ".json"
    C.save(cfg, path)
    print(f"\nКонфигурация устройства сохранена: {path}")
    run_now = ask_yes("Запустить настройку этой машины сейчас?", default=True)
    return path, target, run_now


def wizard(cfg, log=None):
    try:
        cfg["variant"] = section_variant(cfg)
        cfg["os"] = C.OSS[cfg["variant"]]
        cfg = section_platform(None, cfg)
        cfg = section_network(cfg)
        cfg = section_interfaces(cfg)
        cfg = section_access(cfg)
        cfg = section_services(cfg)
        cfg = section_tasks(cfg)
        cfg = section_fine(cfg)
    except (EOFError, KeyboardInterrupt):
        raise SystemExit("Прервано")
    errors = C.validate(cfg)
    hard = [e for e in errors if not e.startswith("ВНИМАНИЕ")]
    if hard:
        print("\nОбнаружены проблемы конфигурации:")
        for e in errors:
            print("  - " + e)
        if not ask_yes("Сохранить всё равно?", default=False):
            raise SystemExit("Исправьте настройки и запустите снова")
    else:
        for warn in errors:
            print("  " + warn)
    path = ask("Куда сохранить конфиг", os.path.join("config", f"variant{cfg['variant']}.json"))
    if not path.endswith((".json", ".yaml", ".yml")):
        path += ".json"
    C.save(cfg, path)
    print(f"\nКонфигурация сохранена: {path}")
    run_now = ask_yes("Запустить настройку сейчас?", default=True)
    return path, run_now