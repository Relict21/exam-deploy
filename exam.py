#!/usr/bin/env python3
"""exam-deploy — запуск информационной системы по варианту экзамена ИРПО.

Одна команда:
    python exam.py                        # мастер + запуск
    python exam.py --wizard --variant 4   # мастер для варианта 4
    python exam.py -c config/v1.json      # запуск по готовому конфигу
    python exam.py -c config/v1.json --only net,vlan
    python exam.py -c config/v1.json --dry-run

Вариант 1: виртуальная площадка (Alt JeOS/Сервер/Станция) — полный набор служб.
Вариант 2: реальное железо, маршрутизаторы Eltex ESR — RADIUS.
Вариант 3: виртуальная площадка — КиберБекап 18.
Вариант 4: реальное железо + кластер АльтВиртуализации (PVE) из трёх нод.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core import config as C
from core import wizard as wizard_mod
from core.engine import Ctx, Engine, Step, load_steps
from core.errors import ConfigError, ExamError, StepError

LOG = logging.getLogger("exam")


def setup_logging(level):
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    LOG.handlers[:] = [handler]
    LOG.setLevel(getattr(logging, level.upper(), logging.INFO))


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        prog="exam.py",
        description="Развёртывание и настройка информационной системы по варианту экзамена",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-c", "--config", help="путь к JSON/YAML-конфигу")
    p.add_argument("-w", "--wizard", action="store_true", help="полный мастер со всеми настройками")
    p.add_argument("-q", "--quick", action="store_true",
                   help="быстрый мастер: вариант, площадка, доступ (по умолчанию, если запуск без аргументов)")
    p.add_argument("-d", "--device", metavar="HOST", nargs="?", const="__ASK__", default=None,
                   help="режим одной машины: настроить только указанное устройство "
                        "(%s); без значения — спросит интерактивно" % ", ".join(C.HOSTS))
    p.add_argument("-v", "--variant", type=int, choices=(1, 2, 3, 4),
                   help="вариант (если конфиг не задан)")
    p.add_argument("-l", "--list", action="store_true", help="показать шаги варианта и выйти")
    p.add_argument("-n", "--dry-run", action="store_true",
                   help="только сгенерировать скрипты, ничего не применять")
    p.add_argument("--only", help="выполнить только эти шаги (через запятую)")
    p.add_argument("--skip", help="пропустить шаги (через запятую)")
    p.add_argument("--set", dest="set", action="append", default=[],
                   help="переопределить параметр: --set net.hq_srv.cidr=192.168.100.0/27")
    p.add_argument("--state-dir", default=os.path.join("build", ".state"))
    p.add_argument("--build-dir", default=None, help="каталог генерации (по умолчанию build/vN)")
    p.add_argument("--report-dir", default=os.path.join("reports"))
    p.add_argument("--no-verify", action="store_true", help="не выполнять финальную проверку")
    p.add_argument("-y", "--yes", action="store_true", help="не спрашивать, запускать сразу")
    p.add_argument("--log-level", default="INFO",
                   choices=("DEBUG", "INFO", "WARN", "ERROR"))
    return p.parse_args(argv)


def apply_overrides(cfg, overrides):
    for item in overrides:
        key, sep, val = item.partition("=")
        if not sep:
            raise ConfigError(f"--set ожидает key=value, получено: {item}")
        C.set(cfg, key.strip(), _auto(val.strip()))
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


def default_config_path(variant):
    return os.path.join("config", f"variant{int(variant)}.json")


def prepare_config(opts):
    """Возвращает (путь к конфигу, target-устройство или None).

    * --device HOST — настроить только одну машину (режим «на этой машине»);
    * --wizard      — полный мастер со всеми тонкими настройками;
    * --quick       — быстрый мастер (вариант + площадка + доступ), всё остальное по умолчанию;
    * без аргументов — тоже быстрый мастер (главный сценарий «запустил и работаем»).
    """
    path = opts.config

    def _base_cfg():
        cfg = C.default_config(opts.variant or 1)
        if path and os.path.exists(path):
            try:
                cfg = C.deep_merge(cfg, C.load(path))
            except ConfigError:
                pass
        return cfg

    if opts.device:
        if opts.device == "__ASK__":
            # интерактивный выбор варианта и машины (мастер-per-device)
            path, target, run_now = wizard_mod.device_mode(_base_cfg(), variant=opts.variant)
            if not run_now:
                LOG.info("Сохранено. Запуск: python exam.py -c %s --device %s" % (path, target))
                return None, None
            return path, target
        if opts.device not in C.HOSTS:
            raise ConfigError(f"--device {opts.device}: устройство из списка {list(C.HOSTS)}")
        cfg = _base_cfg()
        cfg["variant"] = int(cfg.get("variant", opts.variant or 1))
        cfg["os"] = C.OSS[cfg["variant"]]
        target = opts.device
        cfg["platform"]["access"][target] = {"kind": "local"}
        C.set(cfg, "platform.mode", "ssh")
        C.set(cfg, "platform.device_mode", True)
        path = path or os.path.join(
            "config", "device-%s-variant%d.json" % (target, cfg["variant"]))
        C.save(cfg, path)
        return path, target

    if opts.wizard:
        path, run_now = wizard_mod.wizard(_base_cfg())
        if not run_now:
            LOG.info("Мастер завершён. Запуск: python exam.py -c %s" % path)
            return None, None
        return path, None

    wants_quick = opts.quick or not path
    if wants_quick and opts.variant and os.path.exists(default_config_path(opts.variant)):
        # конфиг варианта уже есть — запускаем сразу, мастер не нужен
        return default_config_path(opts.variant), None
    if wants_quick:
        path, run_now = wizard_mod.quick(_base_cfg())
        if not run_now:
            LOG.info("Сохранено. Запуск: python exam.py -c %s" % path)
            return None, None
        return path, None

    if not path:
        path = default_config_path(opts.variant or 1)
        if not os.path.exists(path):
            raise ConfigError(
                f"Конфиг {path} не найден. Запустите: python exam.py --quick "
                f"(быстро) или --wizard (полный мастер), либо укажите --config <файл>")
    return path, None


def list_steps(variant):
    steps = load_steps(f"variants.v{variant}.steps")
    print(f"\nВариант {variant}: {len(steps)} шагов\n")
    width = max(len(s.id) for s in steps)
    for s in steps:
        hosts = ", ".join(s.hosts) if s.hosts else "-"
        print(f"  {s.id:<{width}}  {s.title}")
        print(f"  {'':<{width}}  хосты: {hosts}")
    print()


def main(argv=None):
    opts = parse_args(argv)
    setup_logging(opts.log_level)
    # нормализуем --only/--skip в списки шагов
    opts.only = [x.strip() for x in (opts.only or "").split(",") if x.strip()]
    opts.skip = [x.strip() for x in (opts.skip or "").split(",") if x.strip()]
    try:
        path, target = prepare_config(opts)
        if not path:
            return 0
        cfg = C.load(path)
        cfg["variant"] = int(cfg.get("variant", opts.variant or 1))
        cfg.setdefault("os", C.OSS[cfg["variant"]])
        cfg = apply_overrides(cfg, opts.set)
    except (ConfigError, ExamError) as exc:
        LOG.error(f"Ошибка конфигурации: {exc}")
        return 2

    if opts.list:
        list_steps(cfg["variant"])
        return 0

    errors = C.validate(cfg)
    hard = [e for e in errors if not e.startswith("ВНИМАНИЕ")]
    for warn in errors:
        LOG.warning(warn)
    if hard and not opts.dry_run:
        LOG.error("\n".join(hard))
        LOG.error("Конфигурация не прошла проверку. Исправьте и повторите "
                  "(подсказки: --set net.hq_cli.cidr=192.168.200.0/27)")
        return 2

    variant = cfg["variant"]
    # проверяем доступ к устройствам до старта (fail-fast с понятной подсказкой)
    problems = []
    device_mode = bool(target)
    if not opts.dry_run and not device_mode:
        for host in C.ssh_targets(cfg):
            spec = ((cfg.get("platform") or {}).get("access") or {}).get(host) or {}
            if (spec.get("kind") or "ssh") == "ssh" and not spec.get("host"):
                ip = ""
                for name in ("hq_mgmt", "hq_srv", "br_srv", "hq_cli"):
                    net = (cfg.get("net") or {}).get(name) or {}
                    if host in (net.get("ips") or {}):
                        ip = net["ips"][host]
                        break
                problems.append(f"  {host}: не задан platform.access.{host}.host"
                                + (f" (предложение: {ip})" if ip else ""))
    if problems:
        LOG.error("Не настроен доступ к устройствам:\n" + "\n".join(problems)
                  + "\nЗапустите мастер: python exam.py --wizard, "
                    "или добавьте platform.access в конфиг.")
        return 2

    build_dir = opts.build_dir or (os.path.join("build", "device-%s" % target)
                                  if device_mode
                                  else os.path.join("build", f"variant{variant}"))
    os.makedirs(build_dir, exist_ok=True)
    opts.workdir = build_dir          # сюда кладём артефакты платформ (eltex CLI и т.п.)
    ctx = Ctx(cfg, opts, log=LOG, dry=opts.dry_run, state_dir=opts.state_dir,
              build_dir=build_dir, target=target)
    if opts.no_verify:
        C.set(cfg, "tasks.skip", list(set((cfg.get("tasks") or {}).get("skip") or []) + ["verify"]))
    steps = load_steps(f"variants.v{variant}.steps")
    if device_mode:
        eltex_target = C.host_os(cfg, target).startswith("eltex")
        if eltex_target:
            # Eltex ESR — не Linux: в этом режиме только генерация CLI-конфига устройства
            C.set(cfg, "platform.mode", "eltex")
            C.set(cfg, "platform.eltex.push", False)
            steps = [s for s in steps if s.id in ("platform", "verify")]
            LOG.info("Eltex: генерирую CLI-конфиг для %s (bash-шаги неприменимы)" % target)
        else:
            steps = [s for s in steps
                     if (not s.hosts or target in s.hosts) and s.id != "platform"]
        LOG.info(f"Вариант {variant}: настраиваем {target} ({path}) | "
                 f"режим={'dry-run' if opts.dry_run else 'на устройстве'}"
                 f" | шагов: {len(steps)}")
    else:
        LOG.info(f"Вариант {variant}: {path} | режим={'dry-run' if opts.dry_run else 'применение'}"
                 f" | шагов: {len(steps)}")
    engine = Engine(ctx)
    results = engine.run(steps)

    md, ht = ctx.report.write(opts.report_dir, f"report-variant{variant}")
    LOG.info(f"Отчёт: {md}")
    LOG.info(f"Отчёт: {ht}")

    ok = [r for r in results if r[1] == "ok"]
    fail = [r for r in results if r[1] == "fail"]
    skip = [r for r in results if r[1] == "skip"]
    LOG.info("\nИтог: выполнено %d, пропущено %d, ошибок %d" % (len(ok), len(skip), len(fail)))
    if ctx.failed:
        for sid, msg in ctx.failed:
            LOG.error(f"  [{sid}] {msg}")
        LOG.info("Повторить проблемный шаг: python exam.py -c %s --only %s"
                 % (path, ctx.failed[0][0]))
    if opts.dry_run:
        LOG.info(f"Скрипты (dry-run) в {build_dir}/scripts и {build_dir}/files")
    return 1 if fail else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nПрервано")
        sys.exit(130)