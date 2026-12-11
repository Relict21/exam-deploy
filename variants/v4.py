"""Вариант 4 — реальное оборудование + кластер АльтВиртуализации (PVE) из трёх нод,
равномерное распределение ВМ, далее полная сетевая конфигурация.
"""
from core.engine import Step
from core import config as C

steps = [
    Step("platform", "Кластер АльтВиртуализации (3 ноды) и ВМ", "platforms.setup.apply",
         hosts=C.HOSTS, desc="pvecm create/add, VLAN-aware vmbr0, развёртывание ВМ"),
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
    Step("portfw", "Статическая трансляция портов 2055 → 2026", "modules.portfw.apply",
         hosts=("hq-rtr", "br-rtr")),
    Step("browser", "Яндекс Браузер на HQ-CLI", "modules.browser.apply", hosts=("hq-cli",)),
    Step("verify", "Финальная проверка схемы", "core.verify.apply", hosts=C.HOSTS),
]