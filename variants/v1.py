"""Вариант 1 — виртуальная площадка (Alt JeOS / Сервер / Станция).

Полный набор заданий: базовая настройка, ISP, коммутация VLAN, туннель,
OSPF, NAT, DHCP, DNS, RAID0, NFS, Chrony, проброс портов, sshuser/net_admin,
безопасный SSH, Яндекс Браузер.
"""
from core.engine import Step
from core import config as C

steps = [
    Step("platform", "Площадка (ПVE/QEMU/готовые ВМ)", "platforms.setup.apply",
         hosts=C.HOSTS, desc="Создание ВМ или проверка готовых устройств"),
    Step("base", "Имена устройств (FQDN) и часовой пояс", "modules.base.apply",
         hosts=C.HOSTS, desc="hostnamectl + FQDN в /etc/hosts, timedatectl"),
    Step("users", "Учётные записи sshuser / net_admin", "modules.users.apply",
         hosts=C.HOSTS, desc="sshuser uid 2026, sudo без пароля; net_admin на маршрутизаторах"),
    Step("net", "Адресация IPv4 (RFC1918, VLAN-сегменты)", "modules.net.apply",
         hosts=C.HOSTS, desc="/29 mgmt, /27 HQ-SRV, /25+ HQ-CLI, /28 BR-SRV, router-on-a-stick"),
    Step("vlan", "Коммутация HQ: VLAN 100/200/999", "modules.vlan.apply",
         hosts=C.HOSTS, desc="802.1Q-сабинтерфейсы на HQ-RTR, один сетевой адаптер"),
    Step("isp", "Доступ к Интернет на ISP (DHCP + NAT)", "modules.isp.apply",
         hosts=("isp",), desc="uplink DHCP, 172.16.1.0/28, 172.16.2.0/28, NAT/overload"),
    Step("ssh", "Безопасный удалённый доступ (HQ-SRV, BR-SRV)", "modules.ssh.apply",
         hosts=("hq-srv", "br-srv"), desc="порт 2026, только sshuser, MaxAuthTries 2, баннер"),
    Step("tunnel", "IP-туннель HQ-RTR ↔ BR-RTR (GRE / IP-in-IP)", "modules.tunnel.apply",
         hosts=("hq-rtr", "br-rtr"), desc="10.255.255.0/30, MTU, TTL"),
    Step("ospf", "Динамическая маршрутизация OSPF (только туннель)", "modules.ospf.apply",
         hosts=("hq-rtr", "br-rtr"), desc="FRR, area, MD5, passive-interface default"),
    Step("nat", "Динамическая трансляция адресов HQ-RTR/BR-RTR", "modules.nat.apply",
         hosts=("hq-rtr", "br-rtr"), desc="masquerade офисных сетей в сторону ISP"),
    Step("dhcp", "DHCP для HQ-CLI (сервер HQ-RTR)", "modules.dhcp.apply",
         hosts=("hq-rtr",), desc="пул, шлюз HQ-RTR, DNS HQ-SRV, суффикс домена"),
    Step("dns", "DNS-инфраструктура HQ и BR (HQ-SRV)", "modules.dns.apply",
         hosts=("hq-srv",), desc="A/PTR по таблице 2, forwarders 77.88.8.7"),
    Step("raid", "Дисковый массив RAID0 md0 на HQ-SRV", "modules.raid.apply",
         hosts=("hq-srv",), desc="md0, ext4, /raid, fstab, /etc/mdadm.conf"),
    Step("nfs", "Сетевая файловая система NFS", "modules.nfs.apply",
         hosts=("hq-srv", "hq-cli"), desc="/raid/nfs только для сети HQ-CLI, автомонтирование"),
    Step("ntp", "Служба сетевого времени Chrony (сервер ISP)", "modules.ntp.apply",
         hosts=("isp", "hq-srv", "hq-cli", "br-rtr", "br-srv"),
         desc="stratum 5, клиенты офисов"),
    Step("portfw", "Статическая трансляция портов 2055 → 2026", "modules.portfw.apply",
         hosts=("hq-rtr", "br-rtr"), desc="DNAT на HQ-RTR и BR-RTR"),
    Step("browser", "Яндекс Браузер на HQ-CLI", "modules.browser.apply",
         hosts=("hq-cli",), desc="apt/epm/URL из конфига"),
    Step("verify", "Финальная проверка схемы", "core.verify.apply",
         hosts=C.HOSTS, desc="связность, службы, туннель, соседство OSPF, DNS, NFS, RAID"),
]