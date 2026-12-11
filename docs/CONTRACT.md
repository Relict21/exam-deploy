# Контракт движка (docs/CONTRACT.md)

## Общие положения

Проект: `exam-deploy` — набор скриптов для сдачи заданий экзамена ИРПО (4 варианта).
Один вход: `python exam.py --config config/v1.json` или `./run.sh --wizard`.
Целевые устройства — Альт Линукс (JeOS / Сервер / Станция) и Eltex ESR.

Язык модулей — Python 3.8+, синтаксис без сторонних зависимостей, кроме предложенных ниже.
Все пути импорта — от корня проекта (`core`, `modules`, `platforms`, `variants`).

## Ctx (контекст выполнения)

Передаётся единственным аргументом в `apply(ctx) -> dict` каждого модуля.

```python
ctx.cfg          # dict — конфигурация (schema: core/config.py). Читать через core.config.get()
ctx.opts         # Namespace: dry_run, only, skip, log_level, state_dir, workdir
ctx.dry          # bool — True при --dry-run
ctx.log          # logger с .debug/.info/.warn/.error(msg)
ctx.report       # Report: ctx.report.add(step_id, title, lines:list[str]), ctx.report.fact(key, value)
ctx.state_dir    # каталог маркеров идемпотентности

ctx.shell(host: str) -> Shell            # кэшированный Shell устройства host ('hq-rtr', ...)
ctx.run(host: str, script: str, name=None, sudo=True, timeout=900) -> ExecResult
    # - кладёт копию скрипта в build/<variant>/scripts/<host>-<name>.sh
    # - в dry-run только пишет файл и возвращает rc=0, out='[dry-run]'
ctx.put(host: str, path: str, content: str, mode=0o644) -> ExecResult   # атомарная запись + backup
ctx.get(host: str, path: str) -> str
ctx.host_ip(host: str, net: str = None) -> str    # IP устройства в указанной сети или 'primary'
ctx.mark(step: str) -> None / ctx.done(step) -> bool   # маркеры идемпотентности
ctx.step_msg(text: str) -> None              # строка в отчёт и лог
ctx.pkg_install(host, packages: list) -> ExecResult   # apt-get install с обработкой ошибок
ctx.check(name: str, ok: bool, detail='')    # проверка для верификации и отчёта
```

Правила:
- Скрипт для целевого устройства — POSIX `bash` (`#!/bin/bash`, `set -euo pipefail`), исполняется под root
  (через `sudo`). Многострочный Python-строки с f-string запрещены внутри
  heredoc-без-кавычек: использовать `bash = "..." + переменные через shlex.quote`.
- Все IP/имена/пароли/порты брать ТОЛЬКО из `ctx.cfg` (хеширование не требуется).
- Никакого `reboot`, `rm -rf /`, действий вне целевого устройства.
- Пиши комментарии по-русски, Gin AT style: коротко и по делу.
- Ошибку шага обозначай `raise StepError(msg)` (импорт из `core.errors`).

## core/config.py — API конфигурации

```python
from core import config as C
C.get(cfg, "net.hq_srv.cidr")                     # получение значения
C.get(cfg, "net.hq_srv.ips['hq-srv']")
C.set(cfg, "tunnel.type", "ipip")
C.resolve_ip(cfg, "net.hq_srv.ips['hq-srv']")
C.default_config(1); C.validate(cfg); C.load(path); C.save(cfg, path)
```

Устройства: `C.HOSTS = ('isp','hq-rtr','br-rtr','hq-srv','br-srv','hq-cli')`.
Сети (`cfg['net']`): `link_hq_isp`, `link_br_isp`, `hq_srv`, `hq_cli`, `hq_mgmt`, `br_srv`, `tunnel`;
в каждой: `vlan`, `cidr`, `gw`, `ips{host: ip}`, `iface{host: iface}`, `private`.

## Слои и файлы

- `core/` — config, shell, engine, wizard, report, verify, errors
- `modules/` — по шагу задания (base, net, vlan, tunnel, ospf, nat, isp, dhcp, dns, raid, nfs, ntp,
  ssh, portfw, radius, browser, cyberbackup)
- `platforms/` — proxmox (кластер/ВМ), eltex (реальное железо), local (qemu)
- `variants/` — v1..v4: список шагов DAG
- `run.sh` / `run.ps1` / `exam.py` — единая точка входа