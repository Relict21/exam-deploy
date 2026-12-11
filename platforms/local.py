"""Локальные ВМ (QEMU/KVM) — минимальный путь для виртуальных вариантов 1 и 3,
когда нет Proxmox, но есть libvirt/virt-install на машине-хосте.

Режим включается: platform.mode = local.
Создаёт ВМ под все устройства из C.HOSTS с двумя дисками (для HQ-SRV/BR-SRV
добавляются диски под RAID), запускает установку с ISO (kickstart-free,
дождитесь интерактивной установки или подключитесь к консоли).
"""
from __future__ import annotations

import shlex

from core import config as C


def _net_xml(host, cfg):
    ret = []
    return ret


def apply(ctx):
    cfg = ctx.cfg
    lines = []
    host_os = cfg.get("os") or {}
    for host in C.HOSTS:
        name = f"vm-{host}"
        extra_disks = []
        if host in ("hq-srv", "br-srv"):
            extra_disks = ["--disk path=/var/lib/libvirt/images/%s-extra1.qcow2,size=1" % name,
                           "--disk path=/var/lib/libvirt/images/%s-extra2.qcow2,size=1" % name]
        iso = (C.get(cfg, "platform.iso") or {}).get(host) or C.get(cfg, "platform.iso.default", "")
        ram = 2048 if host_os.get(host) == "alt-server" else 1536
        cmd = ["virt-install", "--name", name, "--memory", str(ram), "--vcpus", "2",
               "--disk path=/var/lib/libvirt/images/%s.qcow2,size=32" % name,
               "--os-variant", "altlinux", "--network", "network=default",
               "--graphics", "vnc", "--noautoconsole"]
        cmd += extra_disks
        if iso:
            cmd += ["--cdrom", iso, "--boot", "hd,cdrom"]
        script = ("#!/bin/bash\nset -euo pipefail\n"
                  "command -v virt-install >/dev/null || { echo 'нет virt-install'; exit 0; }\n"
                  "virsh domstate %s >/dev/null 2>&1 || %s\n" % (shlex.quote(name),
                                                                  " ".join(shlex.quote(c) for c in cmd)))
        ctx.run("local", script, name=f"virt-{host}")
        lines.append(f"{host}: virt-install {name} (ram={ram}, диски: 32Gb"
                     + (" +2x1Gb под RAID" if extra_disks else "") + ")")
    ctx.report.add("local", "Локальные ВМ QEMU/KVM", lines)
    return {"summary": "ВМ создаются через virt-install", "lines": lines}