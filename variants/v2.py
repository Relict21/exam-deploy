"""Вариант 2 — реальное оборудование, маршрутизаторы Eltex ESR.

Задания: базовая настройка, ISP (Eltex), коммутация VLAN, туннель, OSPF,
NAT, RADIUS (сервер на BR-SRV, авторизация HQ-RTR/BR-RTR), Яндекс Браузер.
"""
from core.engine import Step
from core import config as C

steps = [
    Step("platform", "Реальное оборудование Eltex ESR (CLI)", "platforms.setup.apply",
         hosts=C.HOSTS, desc="Генерация и применение конфигурации ESR"),
    Step("base", "Имена устройств (FQDN) и часовой пояс", "modules.base.apply",
         hosts=C.HOSTS, desc="На Linux-устройствах; на ESR — hostname в CLI"),
    Step("users", "Учётные записи sshuser / net_admin", "modules.users.apply",
         hosts=C.HOSTS, desc="sshuser на серверах; на ESR net_admin настраивается в eltex.py"),
    Step("net", "Адресация IPv4", "modules.net.apply",
         hosts=C.HOSTS, desc="На серверах/станции; маршрутизаторы — в eltex.py"),
    Step("vlan", "Коммутация HQ: VLAN 100/200/999", "modules.vlan.apply",
         hosts=C.HOSTS, desc="Сабинтерфейсы ESR (eltex.py) и отчёт"),
    Step("isp", "Доступ к Интернет на ISP", "modules.isp.apply",
         hosts=("isp",), desc="На Eltex ISP — в eltex.py"),
    Step("ssh", "Безопасный удалённый доступ", "modules.ssh.apply",
         hosts=("hq-srv", "br-srv"), when=lambda c: bool(c.get("ssh", {}).get("enabled", True)),
         desc="Порт 2026, только sshuser, баннер, две попытки"),
    Step("tunnel", "IP-туннель HQ-RTR ↔ BR-RTR", "modules.tunnel.apply",
         hosts=("hq-rtr", "br-rtr"), desc="GRE/IP-in-IP; на ESR — CLI из eltex.py"),
    Step("ospf", "Динамическая маршрутизация OSPF", "modules.ospf.apply",
         hosts=("hq-rtr", "br-rtr"), desc="На ESR OSPF настраивается в eltex.py"),
    Step("nat", "Динамическая трансляция адресов", "modules.nat.apply",
         hosts=("hq-rtr", "br-rtr"), desc="masquerade; на ESR — ip nat overload"),
    Step("radius", "RADIUS-сервер на BR-SRV и авторизация роутеров", "modules.radius.apply",
         hosts=("br-srv", "hq-rtr", "br-rtr"),
         when=lambda c: bool(c.get("radius", {}).get("enabled", False)),
         desc="FreeRADIUS, клиенты HQ-RTR/BR-RTR, read/sysadmin"),
    Step("browser", "Яндекс Браузер на HQ-CLI", "modules.browser.apply",
         hosts=("hq-cli",), desc="apt/epm/URL"),
    Step("verify", "Финальная проверка схемы", "core.verify.apply",
         hosts=C.HOSTS, desc="Связность, службы, маршруты, авторизация"),
]