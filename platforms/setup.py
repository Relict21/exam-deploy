"""Подготовка площадки: диспетчер по типу (Proxmox-кластер / Eltex / QEMU / готовые ВМ).

Режим берётся из cfg['platform']['mode']:
  proxmox — кластер Альт Виртуализации/PVE и развёртывание ВМ (platforms/proxmox.py)
  eltex   — реальное железо Eltex ESR: генерация и применение CLI (platforms/eltex.py)
  local   — развёртывание ВМ в локальном QEMU/KVM (platforms/local.py)
  ssh     — устройства уже существуют, только проверяем связность
  auto    — определяется автоматически (см. detect())
"""
from __future__ import annotations

from core import config as C
from core.errors import StepError


MODE_TITLES = {
    "proxmox": "Кластер Альт Виртуализации (PVE) и развёртывание ВМ",
    "eltex": "Реальное оборудование Eltex ESR (CLI)",
    "local": "Локальные ВМ QEMU/KVM",
    "ssh": "Готовые устройства — проверка связности",
}


def detect(cfg):
    """Автоопределение режима площадки."""
    pv = (cfg.get("platform") or {}).get("proxmox") or {}
    if pv.get("enabled"):
        return "proxmox"
    eltex_hosts = [h for h in C.HOSTS if C.host_os(cfg, h).startswith("eltex")]
    if eltex_hosts:
        return "eltex"
    access = ((cfg.get("platform") or {}).get("access") or {})
    if all((access.get(h) or {}).get("host") for h in C.ssh_targets(cfg)):
        return "ssh"
    return "ssh"


def apply(ctx):
    cfg = ctx.cfg
    mode = C.get(cfg, "platform.mode", "auto")
    if mode == "auto":
        mode = detect(cfg)
        C.set(cfg, "platform.mode", mode)
        ctx.log.info(f"Площадка определена автоматически: {mode}")
    title = MODE_TITLES.get(mode, mode)
    ctx.report.add("platform", title, [f"режим: {mode}"])

    if mode == "proxmox":
        C.set(cfg, "platform.proxmox.enabled", True)   # поддержка --set platform.mode=proxmox
        from platforms import proxmox
        result = proxmox.apply(ctx)
    elif mode == "eltex":
        from platforms import eltex
        result = eltex.apply(ctx)
    elif mode == "local":
        from platforms import local as localmod
        result = localmod.apply(ctx)
    elif mode == "ssh":
        result = {"summary": "устройства уже подготовлены", "lines": _probe(ctx)}
    else:
        raise StepError(f"Неизвестный режим площадки: {mode}")
    return result


def _probe(ctx):
    lines = []
    for host in C.ssh_targets(ctx.cfg):
        try:
            res = ctx.run(host, "hostname; uname -a; cat /etc/os-release | grep PRETTY",
                          name="probe", sudo=False)
            lines.append(f"{host}: {res.out.strip().splitlines()[0] if res.out.strip() else 'НЕТ ОТВЕТА'}")
        except Exception as exc:
            lines.append(f"{host}: недоступен ({exc})")
    return lines


def check(ctx):
    out = []
    mode = C.get(ctx.cfg, "platform.mode", "ssh")
    for host in C.ssh_targets(ctx.cfg):
        try:
            res = ctx.run(host, "true", name="probe-check", sudo=False)
            ok = res.rc == 0
        except Exception:
            ok = False
        out.append((f"доступность {host}", ok, mode))
        ctx.check(*out[-1])
    return out