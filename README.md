# exam-deploy — запуск ИС по варианту экзамена ИРПО

Один проект для всех четырёх вариантов. Запуск — **одной строкой**: `run.cmd` (Windows)
или `./run.sh` (Linux/WSL), затем выбираете вариант и отвечаете на 6–8 вопросов
(или просто жмёте Enter — все значения по умолчанию уже соответствуют заданию).
Настройки Eltex/PVE/реального железа выбираются в мастере; тонкие параметры —
через полный мастер или `--set key=value`.

```
Вариант 1  виртуальная площадка (Alt JeOS / Альт Сервер / Альт Станция) — полный набор:
           IPv4, ISP+NAT, VLAN 100/200/999, туннель, OSPF, DHCP, DNS, RAID0, NFS, Chrony,
           проброс портов, sshuser/net_admin, SSH на 2026, Яндекс Браузер
Вариант 2  реальное оборудование, маршрутизаторы Eltex ESR — + RADIUS (BR-SRV)
Вариант 3  виртуальная площадка — + КиберБекап 18 (сервер HQ-SRV, агенты на роутерах/CLI/BR-SRV)
Вариант 4  реальное оборудование — кластер АльтВиртуализации (PVE) из 3 нод + полная сетевая часть
```

## Быстрый старт

```powershell
run.cmd               # Windows: всё с одной машины (мастер) или с одной машины per-device
run.cmd --device      # настроить В ЭТОЙ машине (выбор варианта и устройства)
run.cmd --device hq-rtr -v 1
```
```bash
# Linux / macOS / WSL / Git-Bash
./run.sh
./run.sh --device
```

Два режима работы:

| Режим | Что делает | Когда удобно |
|---|---|---|
| **вся схема** (`run.cmd`, `--quick`) | запускаете с управляющей машины: вариант → площадка → доступ → конфигурация всех 6 устройств по SSH/Proxmox | есть доступ ко всем машинам |
| **одна машина** (`--device [HOST]`) | запускаете **на самой машине**: вариант → какая это машина (isp/hq-rtr/br-rtr/hq-srv/br-srv/hq-cli) → настройка только её | экзамен: настраиваете каждую Альт-машину отдельно, логины/пароли других знать не нужно |

В per-device режиме шаги других устройств пропускаются, команды выполняются локально
(`kind=local`), конфиг сохраняется как `config/device-<host>-variantN.json`, в отчёт
попадают только проверки этой машины. Распределение шагов по машинам (вариант 1):

```
isp     : hostname, адреса (DHCP uplink, ISP-HQ/ISP-BR), NAT/overload, chrony stratum 5
hq-rtr  : адреса, VLAN 100/200/999 (router-on-a-stick), DHCP для HQ-CLI, туннель, OSPF,
          NAT, проброс 2055→2026
br-rtr  : адреса, туннель, OSPF, NAT, проброс 2055→2026, chrony-клиент
hq-srv  : sshuser+sudo, SSH на 2026 (баннер, 2 попытки), DNS BIND, RAID0 md0→/raid,
          NFS /raid/nfs, chrony-клиент
br-srv  : sshuser+sudo, SSH на 2026, chrony-клиент  (вариант 2: + FreeRADIUS)
hq-cli  : адрес/DHCP, автомонтирование NFS, chrony-клиент, Яндекс Браузер
```

```powershell
run.cmd -c config\variant1.json                  # применить готовый конфиг
run.cmd -c config\variant1.json --only net,vlan  # отдельные шаги
run.cmd -c config\variant4.json --dry-run        # только сгенерировать скрипты
run.cmd --wizard -v 4                            # полный мастер со всеми настройками
run.cmd --list -v 1                              # список шагов
```

Без обёрток: `python exam.py --quick` / `python exam.py --wizard`.

Зависимости не обязательны: без `paramiko` используется `ssh`/`plink`.
Рекомендуется: `python -m pip install paramiko` (и `pyyaml`, если нужен YAML-конфиг).

## Установка с GitHub одной строкой

```powershell
# Windows (PowerShell), подставьте свой user/repo внутри boot.ps1
irm https://raw.githubusercontent.com/<USER>/<REPO>/main/boot.ps1 | iex
```
```bash
# Linux / macOS / WSL
curl -fsSL https://raw.githubusercontent.com/<USER>/<REPO>/main/boot.sh | bash
```

Скрипт скачивает zip-архив репозитория в `%USERPROFILE%\exam-deploy` (`~/exam-deploy`)
и сразу запускает мастер.

### Как выложить свой репозиторий

**Одной командой (git тоже поставится):**

```powershell
.\publish.ps1                                # приватный репозиторий с именем папки
.\publish.ps1 -Repo user/exam-deploy -Public  # свой slug
```
```bash
./publish.sh                                 # Linux/macOS/WSL
```

Скрипт проверяет git (нет — предложит `winget install Git.Git`), прописывает
локальные user.name/user.email, делает `git init` + коммит и, если найден
`gh CLI` с выполненным `gh auth login`, создаёт репозиторий и пушит сам;
иначе печатает 2 команды для ручного добавления remote.

**Без git вообще (через веб-интерфейс):**

```powershell
.\make-zip.ps1          # соберёт exam-deploy.zip без build/, reports/, __pycache__
```

→ github.com/new → имя репозитория → **Add file → Upload files** → перетащить архив.
Личные конфиги с паролями не попадают в репозиторий (см. `.gitignore`):
в Git идут только примеры `config/variant*.json` без учётных данных.

## Что умеет мастер (`--wizard`)

1. **Вариант** экзамена (1–4).
2. **Площадка**: `auto` / `proxmox` (кластер PVE, узлы, токены/пароль, VLAN-aware мост,
   ресурсы ВМ) / `eltex` (реальное железо: логин, пароль, пароль enable) / `local` (QEMU) /
   `ssh` (устройства уже готовы).
3. **Адресация**: для каждой сети — CIDR, шлюз и адреса устройств. Значения по умолчанию
   соответствуют ограничениям задания, при вводе проверяются:
   * VLAN 100 (HQ-SRV) — не более 32 адресов;
   * VLAN 200 (HQ-CLI) — не менее 16 адресов;
   * VLAN 999 (управление) — не более 8 адресов;
   * сеть BR-SRV — не более 16 адресов;
   * все локальные сети — RFC1918.
4. **Интерфейсы** устройств (какой порт куда смотрит) — опционально.
5. **Доступ** к каждому устройству (SSH host/port/user/пароль либо `local`).
6. **Службы**: домен, часовой пояс, пароли sshuser/net_admin, UID, механизм сети
   (`etcnet` / systemd-networkd / `nmcli`), файрвол (`nftables` / `iptables`),
   тип туннеля (GRE / IP-in-IP) + MTU/TTL, OSPF (area, MD5-ключ, key-id, redistribute),
   DHCP (пул, аренда), DNS forwarders, NTP upstream и стратум, диски RAID и точка
   монтирования, NFS (экспорт, автомонтирование), метод установки браузера,
   RADIUS (пароли read/sysadmin) или КиберБекап (инсталлятор).
7. **Задания**: `only` / `skip` — выполнить только указанные шаги или пропустить.
8. **Тонкие настройки**: произвольные `key=value`, например
   `ospf.hello=5`, `net.hq_srv.vlan=100`, `ssh.permit_root_login=no`,
   `platform.proxmox.vm.memory=4096`.

Мастер спрашивает «Запустить сейчас?» — при отказе конфиг сохраняется, запуск потом:
`python exam.py -c config/variantN.json`.

## Схема (как в задании)

```
        Internet
            |
           ISP ────── ISP-BR
            |              |
         ISP-HQ         BR-RTR ──── BR-Net ──── BR-SRV
            |                        (192.168.16.0/28, без тегов)
         HQ-RTR
            |  HQ-Net = trunk, VLAN 100/200/999, один адаптер (router-on-a-stick)
         HQ-SW (L2 / VLAN-aware мост PVE)
          ├─ SRV-Net  (VLAN 100) ── HQ-SRV
          ├─ CLI-Net  (VLAN 200) ── HQ-CLI
          └─ MGMT     (VLAN 999) ── управление всеми устройствами
```
* Проброс портов и NAT — на HQ-RTR/BR-RTR к ISP, туннель HQ-RTR ↔ BR-RTR идёт **через ISP**
  (172.16.1.2 ↔ 172.16.2.2), поэтому линки ISP-HQ/ISP-BR не входят в NAT.
* Порты HQ-SW (план уходит в отчёт): Gi0/1 trunk → HQ-RTR, Gi0/2 access VLAN 100 → HQ-SRV,
  Gi0/3 access VLAN 200 → HQ-CLI, Gi0/4 access VLAN 999 → управление.
* В Proxmox роли HQ-SW исполняет VLAN-aware мост `vmbr0` (тег на интерфейсе ВМ), trunk к HQ-RTR —
  это один NIC без тега, VLAN’ы внутри ВМ.

## Схема адресации по умолчанию

| Сеть | CIDR | Назначение |
|---|---|---|
| ISP ↔ HQ-RTR | 172.16.1.0/28 | ISP .1, HQ-RTR .2 |
| ISP ↔ BR-RTR | 172.16.2.0/28 | ISP .1, BR-RTR .2 |
| HQ-SRV (VLAN 100) | 192.168.100.0/27 | HQ-RTR .1, HQ-SRV .10 |
| HQ-CLI (VLAN 200) | 192.168.200.0/27 | HQ-RTR .1, HQ-CLI .10 (DHCP) |
| Управление (VLAN 999) | 192.168.99.0/29 | HQ-RTR .1, BR-RTR .2, HQ-SRV .3, BR-SRV .4, HQ-CLI .5 |
| BR-SRV | 192.168.16.0/28 | BR-RTR .1, BR-SRV .10 |
| Туннель HQ↔BR | 10.255.255.0/30 | HQ-RTR .1, BR-RTR .2 |

## Шаги (каждый можно запускать отдельно)

```
python exam.py -c config/variant1.json --list          # список шагов
python exam.py -c config/variant1.json --only net      # один шаг
python exam.py -c config/variant1.json --skip verify   # без финальной проверки
python exam.py -c config/variant1.json --set tunnel.type=ipip
```

| Шаг | Что делает |
|---|---|
| `platform` | PVE-кластер и ВМ / Eltex CLI / QEMU / проверка готовых устройств (в `--device` пропускается) |
| `base` | hostname + FQDN (/etc/hosts, hostnamectl), часовой пояс, timedatectl |
| `users` | sshuser (uid 2026, sudo без пароля) на HQ-SRV/BR-SRV; net_admin на HQ-RTR/BR-RTR |
| `net` | IPv4 во всех сегментах, router-on-a-stick (802.1Q), ip_forward, default route |
| `vlan` | VLAN 100/200/999, trunk, конструкция для отчёта (и L2-коммутатор, если задан) |
| `isp` | uplink DHCP, линки 172.16.1/28 и 172.16.2/28, NAT/overload в Интернет |
| `ssh` | порт 2026, только sshuser, MaxAuthTries 2, баннер «Authorized access only» |
| `tunnel` | GRE или IP-in-IP между офисами, MTU/TTL/key |
| `ospf` | FRR, OSPF только на интерфейсе туннеля, MD5, passive-interface default |
| `nat` | masquerade офисных сетей на HQ-RTR и BR-RTR |
| `dhcp` | DHCP-сервер на HQ-RTR (пул, шлюз, DNS = HQ-SRV, суффикс домена) |
| `dns` | BIND на HQ-SRV: A/PTR по таблице 2 + forwarders |
| `raid` | mdadm RAID0 md0, ext4, /raid, fstab, /etc/mdadm.conf |
| `nfs` | экспорт /raid/nfs только для сети HQ-CLI, автомонтирование на HQ-CLI |
| `ntp` | Chrony: сервер на ISP (stratum 5), клиенты HQ-SRV/HQ-CLI/BR-RTR/BR-SRV |
| `portfw` | DNAT 2055 → 2026 на HQ-RTR (HQ-SRV) и BR-RTR (BR-SRV) |
| `radius` | FreeRADIUS на BR-SRV, клиенты HQ-RTR/BR-RTR, read/sysadmin |
| `cyberbackup` | сервер КиберБекап 18 на HQ-SRV + агенты |
| `browser` | Яндекс Браузер на HQ-CLI (apt / epm / URL) |
| `verify` | сквозные проверки: пинги между офисами, соседство OSPF, DNS, NFS, RAID, порты |

## Отчёт

После каждого прогона создаются `reports/report-variantN.md` и `.html` — туда
автоматически попадают все «сведения для отчёта»: таблица адресов, параметры
туннеля, OSPF, NAT, DHCP, DNS-записи, экспорт NFS, параметры RAID, Chrony,
результаты проверок.

## Файлы

```
exam.py            точка входа
run.sh, run.ps1    обёртки «одна команда»
core/              config (схема+валидация), shell (SSH/local/PVE/Eltex/dry),
                   engine (шаги), wizard (мастер), report, verify, errors
modules/           по шагу задания
platforms/         setup (диспетчер), proxmox (кластер+ВМ), eltex (CLI ESR), local (QEMU)
variants/          v1..v4 — список шагов
config/            конфиги вариантов (создаются мастером)
build/             сгенерированные bash-скрипты и файлы, маркеры идемпотентности
reports/           отчёты
```

## Проверка перед запуском

Перед боевым (не dry-run) запуском движок проверяет, что для каждого устройства
задан доступ (`platform.access.<host>.host`), и подсказывает адреса из вашей схемы.
Разумное значение по умолчанию берётся из сети управления (VLAN 999).

## Повторный запуск / идемпотентность

Каждый шаг помечается в `build/.state/variantN/<host>/<step>.done`, повторный
запуск пропускает уже выполненные шаги. Принудительно: `rm -rf build/.state`.

## Типичные проблемы

* **Нет доступа по SSH** — проверьте `platform.access.<host>.host/port/user/password`
  в конфиге (или адрес управления в сети 192.168.99.0/29).
* **etnet vs NetworkManager** — если на образе включён NM, поставьте
  `--set global.net_backend=nmcli`; для systemd-networkd — `raw`.
* **Eltex**: `platform.mode=eltex` — CLI-конфиг генерируется и применяется по SSH,
  либо сохраняется в файл (`platform.eltex.config_file`) для ручного копирования.
* **КиберБекап / Яндекс Браузер** требуют поставки: укажите путь/URL инсталлятора
  в конфиге (`cyberbackup.installer_path`, `browser.url`).