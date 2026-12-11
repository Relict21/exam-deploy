"""MDADM RAID0 на HQ-SRV — пункт задания «RAID0 из двух дисков, монтирование в /raid».

Что делает модуль:
* на cfg['raid']['server'] (HQ-SRV) ставит пакет mdadm (если ещё нет);
* на дисках cfg['raid']['disks'] создаёт разделы по cfg['raid']['size_gb'] ГБ
  (по умолчанию по 1 ГБ, имена разделов — cfg['raid']['partitions']);
* собирает массив %(device)s уровня %(level)s (mdadm --create --run);
* mkfs.%(fs)s, пишет /etc/mdadm.conf (DEVICE + ARRAY из mdadm --detail --scan);
* монтирует в cfg['raid']['mountpoint'] ('/raid') и прописывает в /etc/fstab
  строку по UUID (идемпотентно — дубли не добавляются).

Все пути/диски берутся из ctx.cfg через core.config.get.
Платформа: ALT Linux (пакет mdadm, systemd-сервис mdadm/mdmonitor).
"""
from __future__ import annotations

import shlex

from core import config as C
from core.errors import StepError

STEP = "raid"
TITLE = "RAID{level} {device} на {host} -> {mountpoint}"

PICK_SVC = """
pick_service() {
    __ps_first="$1"; shift
    for __ps_s in "$@"; do
        if systemctl list-unit-files --type=service --no-pager 2>/dev/null | grep -q "^${__ps_s}\\.service"; then
            echo "${__ps_s}"; return 0
        fi
    done
    echo "${__ps_first}"
}
"""


def q(v):
    return shlex.quote(str(v))


def _skip(ctx, *hosts):
    """Идемпотентность: проверяем маркеры (ctx.mark только пишет, done — читает)."""
    for host in hosts or (None,):
        try:
            if ctx.done(STEP, host):
                return True
        except Exception:
            pass
    return False


def _pairs(cfg):
    """[(диск, раздел)] из cfg['raid']['disks'] + ['partitions']."""
    disks = list(C.get(cfg, "raid.disks", []) or [])
    parts = list(C.get(cfg, "raid.partitions", []) or [])
    out = []
    for i, disk in enumerate(disks):
        if not disk:
            continue
        part = parts[i] if i < len(parts) and parts[i] else disk.rstrip("0123456789") + "1"
        out.append((disk, part))
    if len(out) < 2:
        raise StepError("raid: нужно минимум 2 диска, сейчас %d" % len(out))
    return out


def _install(ctx, host, packages):
    lines = ["#!/bin/bash", "set -euo pipefail", 'MISSING=""']
    for pkg in packages:
        lines.append("if ! rpm -q --quiet %s >/dev/null 2>&1; then MISSING=\"$MISSING %s\"; fi"
                     % (q(pkg), q(pkg)))
    lines.append('echo "MISSING=$MISSING"')
    res = ctx.run(host, "\n".join(lines) + "\n", name="raid-pkg-probe")
    if res.rc != 0:
        missing = list(packages)
    elif "[dry-run]" in res.out:
        missing = list(packages)
    else:
        missing = []
        for line in res.out.splitlines():
            if line.startswith("MISSING="):
                missing = [p for p in line[len("MISSING="):].split() if p]
    if missing:
        inst = ctx.pkg_install(host, missing)
        if inst.rc != 0:
            raise StepError("raid: не установились пакеты %s: %s" % (missing, inst.out.strip()))
    return missing


def _kv(res, key):
    for line in res.out.splitlines():
        line = line.strip()
        if line.startswith(key + "="):
            return line[len(key) + 1:].strip()
    return ""


def apply(ctx):
    cfg = ctx.cfg
    host = C.get(cfg, "raid.server", "hq-srv")
    if not C.get(cfg, "raid.enabled", True):
        ctx.log.info("raid: отключён в конфиге (raid.enabled=false)")
        return {"skipped": True, "reason": "raid.enabled=false"}
    if _skip(ctx, host):
        ctx.log.info("raid: маркер идемпотентности уже стоит — пропускаю")
        return {"skipped": True, "reason": "done-marker"}

    device = C.get(cfg, "raid.device", "md0")
    level = int(C.get(cfg, "raid.level", 0) or 0)
    size_gb = int(C.get(cfg, "raid.size_gb", 1) or 1)
    fs = C.get(cfg, "raid.fs", "ext4")
    mp = C.get(cfg, "raid.mountpoint", "/raid")
    pairs = _pairs(cfg)

    facts = {
        "host": host, "device": device, "level": level, "fs": fs, "mountpoint": mp,
        "size_gb": size_gb, "disks": [d for d, _ in pairs], "partitions": [p for _, p in pairs],
        "paths": [], "fstab": "", "uuid": "", "scan": "", "components": [],
    }
    ctx.step_msg("raid: %s%s на %s из %s -> %s"
                 % (device, " (level %d)" % level, host, ", ".join(facts["disks"]), mp))

    _install(ctx, host, ["mdadm"])

    # ---- 1. разделы, массив, ФС, сбор фактов ------------------------------
    lines = ["#!/bin/bash", "set -euo pipefail"]
    for disk, part in pairs:
        lines.append("# раздел на %s размером %d ГБ (%s)" % (disk, size_gb, part))
        lines.append("if [ -b %s ] && ! [ -b %s ]; then" % (q(disk), q(part)))
        lines.append("  printf 'n\\np\\n1\\n\\n\\n+%dG\\nw\\n' | fdisk %s >/dev/null 2>&1 || true"
                     % (size_gb, q(disk)))
        lines.append("  partprobe %s 2>/dev/null || true" % q(disk))
        lines.append("fi")
        lines.append("for i in $(seq 1 10); do [ -b %s ] && break; sleep 1; done" % q(part))
        lines.append("[ -b %s ] || { echo 'NO_PART %s'; exit 5; }" % (q(part), part))
    create = "mdadm --create %s --level=%d --raid-devices=%d --run" % (
        q(device), level, len(pairs))
    for _, part in pairs:
        create += " " + q(part)
    lines.append("# сборка массива (если ещё не собран)")
    lines.append("if [ ! -e %s ]; then" % q(device))
    lines.append("  %s" % create)
    lines.append("else")
    lines.append("  mdadm --assemble %s 2>/dev/null || true" % q(device))
    lines.append("fi")
    lines.append("for i in $(seq 1 15); do [ -b %s ] && break; sleep 1; done" % q(device))
    lines.append("[ -b %s ] || { echo 'NO_MD'; exit 6; }" % q(device))
    lines.append("# состав массива")
    lines.append("COMP=\"\"")
    lines.append("for s in /sys/block/%s/slaves/*; do [ -e \"$s\" ] && COMP=\"$COMP $(basename \"$s\")\" || true; done"
                 % device.split("/")[-1])
    lines.append('echo "COMPONENTS=$COMP"')
    lines.append("# ФС")
    lines.append("if ! blkid -s TYPE -o value %s 2>/dev/null | grep -qx %s; then"
                 % (q(device), q(fs)))
    lines.append("  mkfs.%s -F %s" % (fs, q(device)))
    lines.append("fi")
    lines.append('echo "UUID=$(blkid -s UUID -o value %s)"' % q(device))
    lines.append("mdadm --detail --scan > /tmp/.exam-mdscan 2>/dev/null || true")
    lines.append('echo "SCAN=$(head -1 /tmp/.exam-mdscan)"')
    lines.append('echo "TYPE=$(blkid -s TYPE -o value %s)"' % q(device))
    res = ctx.run(host, "\n".join(lines) + "\n", name="raid-create")
    if res.rc != 0:
        raise StepError("raid: не собрался массив %s: %s" % (device, res.out.strip()))

    facts["uuid"] = _kv(res, "UUID")
    facts["scan"] = _kv(res, "SCAN")
    facts["components"] = _kv(res, "COMPONENTS").split()
    got_type = _kv(res, "TYPE")
    facts["fstype"] = got_type
    if ctx.dry:
        # в dry-run ничего не выполняется: FACTS нет, берём план из конфига
        facts["uuid"] = facts["uuid"] or "<будет создан>"
        facts["scan"] = facts["scan"] or ("ARRAY %s metadata=1.2" % device)
        facts["components"] = facts["components"] or [p for _, p in pairs]
        facts["fstype"] = got_type or fs
    if not facts["uuid"]:
        raise StepError("raid: не определился UUID %s: %s" % (device, res.out.strip()))
    comps = facts["components"]
    for _, part in pairs:
        if part not in comps and part.split("/")[-1] not in comps:
            raise StepError("raid: %s не в составе массива (есть %s)"
                            % (part, " ".join(comps)))

    # ---- 2. /etc/mdadm.conf --------------------------------------------
    if C.get(cfg, "raid.madadm_conf", True):
        body = [
            "# exam-deploy: %s (%s) — %s, массив уровня %d"
            % (device, host, fs, level),
            "DEVICE " + " ".join(p for _, p in pairs),
            facts["scan"] or ("ARRAY %s metadata=1.2" % device),
        ]
        content = "\n".join(body) + "\n"
        ctx.put(host, "/etc/mdadm.conf", content)
        facts["paths"].append("/etc/mdadm.conf")
        facts["mdadm_conf"] = content

    # ---- 3. fstab по UUID ----------------------------------------------
    fstab_line = "UUID=%s %s %s defaults 0 2" % (facts["uuid"], mp, fs)
    if C.get(cfg, "raid.fstab", True):
        current = ctx.get(host, "/etc/fstab") or ""
        # сохраняем прежние строки (включая комментарии), убираем только записи о нашей точке
        lines_f = [ln for ln in current.splitlines() if ln.split()[1:2] != [mp]]
        lines_f.append(fstab_line)
        content = "# /etc/fstab (exam-deploy)\n" + "\n".join(lines_f) + "\n"
        ctx.put(host, "/etc/fstab", content)
        facts["fstab"] = fstab_line
        facts["paths"].append("/etc/fstab")

    # ---- 4. монтирование ------------------------------------------------
    script = (
        "#!/bin/bash\n"
        "set -euo pipefail\n"
        + PICK_SVC +
        "mkdir -p %s\n" % q(mp) +
        "if ! mountpoint -q %s; then\n" % q(mp) +
        "  mount %s || mount -a\n" % q(mp) +
        "fi\n"
        "systemctl daemon-reload >/dev/null 2>&1 || true\n"
        "SVC=$(pick_service mdadm mdmonitor)\n"
        "systemctl enable \"$SVC\" >/dev/null 2>&1 || true\n"
        "mountpoint -q %s\n" % q(mp) +
        "df -h %s\n" % q(mp) +
        "mdadm --detail %s | head -20\n" % q(device)
    )
    res = ctx.run(host, script, name="raid-mount")
    if res.rc != 0:
        raise StepError("raid: %s не примонтирован: %s" % (mp, res.out.strip()))
    facts["detail"] = res.out.strip().splitlines()

    try:
        ctx.mark(STEP, host)
    except Exception:
        pass
    _report(ctx, facts)
    return facts


def _report(ctx, facts):
    lines = [
        "Устройство: %s, массив: %s (level %d, ФС %s)"
        % (facts["host"], facts["device"], facts["level"], facts.get("fstype", facts["fs"])),
        "Диски: %s, разделы: %s (по %d ГБ)"
        % (", ".join(facts["disks"]), ", ".join(facts["partitions"]), facts["size_gb"]),
        "Состав массива: %s" % " ".join(facts["components"]),
        "UUID: %s" % facts["uuid"],
        "Монтирование: %s" % (facts["mountpoint"]),
    ]
    if facts.get("fstab"):
        lines.append("fstab: %s" % facts["fstab"])
    if facts.get("mdadm_conf"):
        lines.append("/etc/mdadm.conf:")
        for ln in facts["mdadm_conf"].strip().splitlines():
            lines.append("  " + ln)
    for ln in facts.get("detail", []):
        lines.append("  " + ln)
    try:
        ctx.report.add(STEP, TITLE.format(**facts), lines)
        ctx.report.fact("raid.device", facts["device"])
        ctx.report.fact("raid.level", str(facts["level"]))
        ctx.report.fact("raid.disks", ", ".join(facts["disks"]))
        ctx.report.fact("raid.uuid", facts["uuid"])
        ctx.report.fact("raid.fstab", facts.get("fstab", ""))
        ctx.report.fact("raid.mountpoint", facts["mountpoint"])
        ctx.report.fact("raid.mdadm_conf", facts.get("mdadm_conf", "").replace("\n", " | "))
    except Exception:
        pass


def check(ctx):
    """Проверки: mdadm --detail, mountpoint, fstab, /etc/mdadm.conf, запись в /raid."""
    cfg = ctx.cfg
    if not C.get(cfg, "raid.enabled", True):
        return [("raid", True, "отключён в конфиге")]

    host = C.get(cfg, "raid.server", "hq-srv")
    device = C.get(cfg, "raid.device", "md0")
    level = int(C.get(cfg, "raid.level", 0) or 0)
    mp = C.get(cfg, "raid.mountpoint", "/raid")
    fs = C.get(cfg, "raid.fs", "ext4")
    pairs = _pairs(cfg)

    out = []

    res = ctx.run(host, "test -b %s" % q(device), name="raid-check-dev")
    out.append(("raid: устройство %s существует" % device, res.rc == 0, res.out.strip()))

    res = ctx.run(host, "mdadm --detail %s" % q(device), name="raid-check-detail")
    res2 = ctx.run(host, "mdadm --detail %s | grep -q 'Active Devices : %d'"
                  % (q(device), len(pairs)), name="raid-check-members")
    out.append(("raid: активных устройств в %s — %d" % (device, len(pairs)),
                res2.rc == 0, res2.out.strip()))
    detail = res.out or ""
    ok_detail = (res.rc == 0 and ("Raid Level : raid%d" % level) in detail
                 and "State : clean" in detail)
    out.append(("raid: mdadm --detail %s (level raid%d, State clean)" % (device, level),
                ok_detail, ", ".join(detail.strip().splitlines()[:6])))

    res = ctx.run(host, "blkid -s TYPE -o value %s" % q(device), name="raid-check-fs")
    out.append(("raid: ФС на %s — %s" % (device, fs),
                res.rc == 0 and res.out.strip() == fs, res.out.strip()))

    res = ctx.run(host, "mountpoint -q %s && df -h %s" % (q(mp), q(mp)), name="raid-check-mount")
    out.append(("raid: %s примонтирован" % mp, res.rc == 0, res.out.strip()))

    res = ctx.run(host, "grep -E '^UUID=[0-9a-f-]+ +%s +%s ' %s" % (mp, fs, q("/etc/fstab")),
                  name="raid-check-fstab")
    out.append(("raid: строка fstab %s -> %s" % (mp, device), res.rc == 0,
                res.out.strip() or "нет строки UUID в /etc/fstab"))

    res = ctx.run(host, 'test -s %s && grep -q "^ARRAY" %s' % (q("/etc/mdadm.conf"), q("/etc/mdadm.conf")),
                  name="raid-check-mdadm-conf")
    out.append(("raid: /etc/mdadm.conf содержит ARRAY", res.rc == 0, res.out.strip()))

    res = ctx.run(host, "touch %s/.exam-raid-ok && rm -f %s/.exam-raid-ok"
                  % (q(mp), q(mp)), name="raid-check-write")
    out.append(("raid: запись в %s работает" % mp, res.rc == 0, res.out.strip()))

    for name, ok, detail_ in out:
        try:
            ctx.check(name, ok, detail_)
        except Exception:
            pass
    return out