"""Коммутация в сегменте HQ: VLAN 100 (HQ-SRV), 200 (HQ-CLI), 999 (управление).

Пункт задания «Реализовать на HQ-RTR маршрутизацию трафика всех указанных VLAN
с использованием одного сетевого адаптера» закрывается 802.1Q-сабинтерфейсами
(modules/net.py). Этот модуль:
  * проверяет/создаёт несущий trunk-порт и сабинтерфейсы;
  * опционально настраивает VLAN-aware Linux-мост, если в конфиге указан
    switch_host (например, отдельная ВМ под роль L2-коммутатора);
  * выдаёт готовый фрагмент конфигурации L2-коммутатора для отчёта
    (Eltex MES/виртуальный коммутатор/Proxmox bridge с vlan-фильтрацией).
"""
from __future__ import annotations

import shlex

from core import config as C
from core.errors import StepError

VLANS = {"hq_srv": 100, "hq_cli": 200, "hq_mgmt": 999}


def _switch_host(cfg):
    return C.get(cfg, "vlan.switch_host", "")


def _switch_script(ctx, host):
    cfg = ctx.cfg
    iface = C.get(cfg, "vlan.trunk_iface['hq-rtr']", "eth1")
    lines = ["#!/bin/bash", "set -euo pipefail", "# VLAN-aware мост (роль L2-коммутатора)", ""]
    lines += [
        f"ip link show {shlex.quote(iface)} >/dev/null 2>&1 || echo 'нет порта {iface}'",
        f"ip link add name br-exam type bridge 2>/dev/null || true",
        f"ip link set {shlex.quote(iface)} master br-exam",
        "bridge vlan add vid 100 dev br-exam self",
        "bridge vlan add vid 200 dev br-exam self",
        "bridge vlan add vid 999 dev br-exam self",
        "for vid in 100 200 999; do",
        f"  bridge vlan add vid $vid dev {shlex.quote(iface)}",
        "done",
        "echo 1 > /sys/class/net/br-exam/bridge/vlan_filtering",
        "ip link set br-exam up",
        f"ip link set {shlex.quote(iface)} up",
    ]
    return "\n".join(lines) + "\n"


def _l2_report_lines(cfg):
    """Сведения о коммутации для отчёта — именам как на схеме задания."""
    out = []
    names = C.get(cfg, "vlan.segment_names", {}) or {}
    for net_name, vid in VLANS.items():
        ips = (cfg.get("net") or {}).get(net_name, {}).get("ips") or {}
        members = ", ".join(f"{k}={v}" for k, v in ips.items())
        seg = names.get(net_name, "")
        out.append(f"VLAN {vid} ({net_name}{' / ' + seg if seg else ''}): {members}")
    trunk = C.get(cfg, "vlan.trunk_iface['hq-rtr']", "eth1")
    native = C.get(cfg, "vlan.native_vlan", "нет")
    out.append(f"HQ-Net = trunk на {trunk}: VLAN 100,200,999 (native: {native})")
    out.append("Сабинтерфейсы HQ-RTR: "
               + ", ".join(f"{trunk}.{vid}" for vid in VLANS.values()))
    switch = _switch_host(cfg)
    if switch:
        out.append(f"HQ-SW: {switch} — VLAN-aware мост br-exam")
    else:
        out.append("HQ-SW: реальный L2-коммутатор / VLAN-aware мост Proxmox — "
                   "порты по таблице ниже")
    ports = C.get(cfg, "vlan.switch_ports", {}) or {}
    for port, spec in ports.items():
        out.append(f"HQ-SW {port}: {spec.get('mode')}"
                   + (f" native {spec['native']}" if spec.get("native") else "")
                   + (f" -> {spec['desc']}" if spec.get("desc") else ""))
    out.append("BR-Net: прямой сегмент BR-RTR <-> BR-SRV без тегов "
               f"({C.get(cfg, 'net.br_srv.cidr', '')})")
    out.append("ISP-HQ = 172.16.1.0/28, ISP-BR = 172.16.2.0/28 (линии к роутерам офисов)")
    out.append("Proxmox: vmbr0.vlan-aware=yes, у ВМ tag=<VLAN> на сетевом интерфейсе")
    return out


def apply(ctx):
    cfg = ctx.cfg
    lines = _l2_report_lines(cfg)
    switch = _switch_host(cfg)
    if switch and C.host_os(cfg, switch).startswith("alt"):
        ctx.run(switch, _switch_script(ctx, switch), name="vlan-bridge")
        ctx.mark("vlan", switch)
        lines.append(f"Применено: {switch} — VLAN-aware мост br-exam с vid 100/200/999")
    # сабинтерфейсы создаются в modules/net.py — проверяем, что они есть
    for host in ("hq-rtr", "br-rtr"):
        res = ctx.run(host,
                      "for v in 100 200 999; do ip -d link show $host.$v >/dev/null 2>&1 && echo \"$host.$v ok\"; done"
                      .replace("$host", host),
                      name="vlan-check", sudo=False)
        lines.append(f"{host}: " + (res.out.strip().replace("\n", ", ") or "сабинтерфейсы не найдены"))
    ctx.report.add("vlan", "Коммутация HQ (VLAN 100/200/999)", lines)
    return {"summary": "VLAN 100/200/999 (router-on-a-stick)", "lines": lines}


def check(ctx):
    out = []
    for host in ("hq-rtr", "br-rtr"):
        res = ctx.run(host, "ip -d link show | grep -E 'vlan' || true", name="vlan-verify")
        ok = "vlan" in res.out
        out.append((f"vlan {host}", ok, res.out.strip()[:200] or "нет vlan-интерфейсов"))
        ctx.check(*out[-1])
    return out