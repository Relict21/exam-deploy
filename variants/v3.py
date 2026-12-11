"""Вариант 3 — виртуальная площадка + КиберБекап 18.

Задания: базовая настройка, ISP, коммутация, туннель, OSPF, NAT,
КиберБекап 18 (сервер на HQ-SRV, агенты на роутерах, CLI и BR-SRV),
Яндекс Браузер.
"""
from core.engine import Step
from core import config as C

steps = [
    Step("platform", "Площадка (ПVE/QEMU/готовые ВМ)", "platforms.setup.apply",
         hosts=C.HOSTS),
    Step("base", "Имена устройств (FQDN) и часовой пояс", "modules.base.apply",
         hosts=C.HOSTS),
    Step("users", "Учётные записи sshuser / net_admin", "modules.users.apply",
         hosts=C.HOSTS),
    Step("net", "Адресация IPv4", "modules.net.apply", hosts=C.HOSTS),
    Step("vlan", "Коммутация HQ: VLAN 100/200/999", "modules.vlan.apply", hosts=C.HOSTS),
    Step("isp", "Доступ к Интернет на ISP (DHCP + NAT)", "modules.isp.apply", hosts=("isp",)),
    Step("ssh", "Безопасный удалённый доступ", "modules.ssh.apply", hosts=("hq-srv", "br-srv"),
         when=lambda c: bool(c.get("ssh", {}).get("enabled", True))),
    Step("tunnel", "IP-туннель HQ-RTR ↔ BR-RTR", "modules.tunnel.apply",
         hosts=("hq-rtr", "br-rtr")),
    Step("ospf", "Динамическая маршрутизация OSPF", "modules.ospf.apply",
         hosts=("hq-rtr", "br-rtr")),
    Step("nat", "Динамическая трансляция адресов", "modules.nat.apply",
         hosts=("hq-rtr", "br-rtr")),
    Step("cyberbackup", "КиберБекап 18: сервер и агенты", "modules.cyberbackup.apply",
         hosts=("hq-srv", "hq-rtr", "br-rtr", "hq-cli", "br-srv"),
         when=lambda c: bool(c.get("cyberbackup", {}).get("enabled", False))),
    Step("browser", "Яндекс Браузер на HQ-CLI", "modules.browser.apply", hosts=("hq-cli",)),
    Step("verify", "Финальная проверка схемы", "core.verify.apply", hosts=C.HOSTS),
]