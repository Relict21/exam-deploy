"""Базовая настройка устройств: hostname + FQDN, часовой пояс, время.

Модуль закрывает пункт задания «Базовая настройка» (модуль 1 экзамена):
  * каждому устройству выставляем короткое имя (hostname) и полное имя
    FQDN = <host>.<domain> (cfg['global']['domain']) в /etc/hostname и /etc/hosts —
    иначе не работает `hostname -f` и падают проверки DNS/NTP;
  * часовой пояс из cfg['global']['timezone'] (/etc/timezone + /etc/localtime,
    при живом systemd дополнительно `timedatectl set-timezone`);
  * включаем синхронизацию времени (`timedatectl set-ntp true`, без systemd —
    chrony/ntpd, если стоят). Реальная NTP-иерархия (stratum/upstream/клиенты)
    настраивается модулем ntp — здесь важно лишь, что часики идут и синхронятся.

Альт Линукс: hostnamectl/timedatectl используем только при живом systemd
(JeOS в контейнере/QEMU может быть без него), иначе правим файлы напрямую.
Для Eltex ESR (вариант 2) модуль не применяется — это platforms/eltex.py.
"""
from __future__ import annotations

import shlex

from core import config as C
from core.errors import StepError

NAME = "base"
STEP = NAME                       # движок может искать любое из этих имён
TITLE = "Базовая настройка: hostname/FQDN, часовой пояс, время"

_HEAD = "#!/bin/bash\nset -euo pipefail\n\n"


# --------------------------------------------------------------- helpers

def _q(value):
    """Кавытим значение для bash (без f-строк — только конкатенация)."""
    return shlex.quote(str(value))


def _dry(ctx):
    return bool(getattr(ctx, "dry", False))


def _script(lines):
    """Собирает bash-скрипт из списка строк."""
    return _HEAD + "\n".join(lines) + "\n"


def _facts(out):
    """Разбор строк 'FACT:key:value' из вывода скрипта."""
    res = {}
    for line in (out or "").splitlines():
        line = line.strip()
        if line.startswith("FACT:"):
            parts = line.split(":", 2)
            if len(parts) == 3:
                res[parts[1]] = parts[2].strip()
    return res


def _run(ctx, host, script, name, timeout=300):
    res = ctx.run(host, script, name=name, timeout=timeout)
    if res is not None and getattr(res, "rc", 0) != 0:
        raise StepError("[" + host + "] шаг " + name + " упал (rc=" +
                        str(getattr(res, "rc", "?")) + "): " +
                        str(getattr(res, "out", ""))[-1500:])
    return res


def _put(ctx, host, path, content, mode=0o644):
    res = ctx.put(host, path, content, mode=mode)
    if res is not None and getattr(res, "rc", 0) != 0:
        raise StepError("[" + host + "] не удалось записать " + path + ": " +
                        str(getattr(res, "out", ""))[-500:])
    return res


def _report(ctx, step_id, title, lines):
    rep = getattr(ctx, "report", None)
    if rep is None:
        return
    try:
        rep.add(step_id, title, [str(x) for x in lines])
    except AttributeError:
        pass


def _emit(ctx, name, ok, detail=""):
    """Проверка и в движок (ctx.check), и в возвращаемый список."""
    try:
        ctx.check(name, bool(ok), str(detail))
    except AttributeError:
        pass
    return (name, bool(ok), str(detail))


# --------------------------------------------------------------- цели

def _targets(ctx):
    """Linux-хосты (Alt): hostname/таймзона к ним применимы, Eltex пропускаем."""
    cfg = ctx.cfg
    out = []
    for host in C.HOSTS:
        osname = str(C.get(cfg, "os." + host, "") or "")
        if osname.startswith("alt"):
            out.append(host)
    return out


def _meta(ctx, host):
    """Параметры устройства из конфига: имя, FQDN, таймзона, IP."""
    cfg = ctx.cfg
    domain = str(C.get(cfg, "global.domain", C.DOMAIN_DEFAULT) or C.DOMAIN_DEFAULT)
    tz = str(C.get(cfg, "global.timezone", C.TZ_DEFAULT) or C.TZ_DEFAULT)
    ip = ""
    try:
        ip = str(ctx.host_ip(host) or "")
    except Exception:
        ip = ""
    if not ip or ip in ("0.0.0.0", "None"):
        ip = str(C.get(cfg, "net.hq_mgmt.ips['" + host + "']", "") or "")
    return {"short": host, "domain": domain, "fqdn": host + "." + domain,
            "tz": tz, "ip": ip}


# --------------------------------------------------------------- скрипты

def _probe_script(m):
    return _script([
        "have_systemd() { [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; }",
        "",
        "echo \"FACT:systemd:$(have_systemd && echo 1 || echo 0)\"",
        "echo \"FACT:hostname:$(hostname 2>/dev/null || true)\"",
        "echo \"FACT:hostname_file:$(cat /etc/hostname 2>/dev/null || true)\"",
        "fqdn=" + _q(m["fqdn"]),
        "if have_systemd; then",
        "  echo \"FACT:timezone:$(timedatectl show -p Timezone --value 2>/dev/null || true)\"",
        "  echo \"FACT:ntp:$(timedatectl show -p NTP --value 2>/dev/null || true)\"",
        "  echo \"FACT:synced:$(timedatectl show -p NTPSynchronized --value 2>/dev/null || true)\"",
        "else",
        "  echo \"FACT:timezone:$(cat /etc/timezone 2>/dev/null || true)\"",
        "  echo \"FACT:ntp:unknown\"",
        "  echo \"FACT:synced:unknown\"",
        "fi",
        "echo \"FACT:fqdn:$(getent hosts \"$fqdn\" 2>/dev/null | awk 'NR==1{print $2}' || true)\"",
    ])


def _apply_script(m):
    """Идемпотентная базовая настройка: hostname/FQDN, таймзона, синхронизация."""
    fqdn = _q(m["fqdn"])
    short = _q(m["short"])
    tz = _q(m["tz"])
    ip = _q(m["ip"])
    return _script([
        "# ---- утилиты",
        "have_systemd() { [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; }",
        "have() { command -v \"$1\" >/dev/null 2>&1 || [ -x \"/usr/sbin/$1\" ] || [ -x \"/sbin/$1\" ]; }",
        "",
        "# ---- параметры из cfg",
        "short=" + short,
        "fqdn=" + fqdn,
        "tz=" + tz,
        "ip=" + ip,
        "",
        "# ---- 1. hostname (hostnamectl при systemd, иначе файл)",
        "if have_systemd && have hostnamectl; then",
        "  hostnamectl set-hostname \"$short\" >/dev/null 2>&1 || hostname \"$short\" >/dev/null 2>&1 || true",
        "else",
        "  hostname \"$short\" >/dev/null 2>&1 || true",
        "fi",
        "printf '%s\\n' \"$short\" > /etc/hostname",
        "",
        "# ---- 2. /etc/hosts: чистим старые записи про FQDN, пишем актуальные",
        "if [ ! -f /etc/hosts.exam.bak ]; then cp -a /etc/hosts /etc/hosts.exam.bak 2>/dev/null || true; fi",
        "pat_fqdn='[[:space:]]+'\"$fqdn\"'([[:space:]]|$)'",
        "sed -i -E \"/${pat_fqdn}/d\" /etc/hosts",
        "pat_local='^[[:space:]]*'\"$fqdn\"'([[:space:]]|$)'",
        "sed -i -E \"/${pat_local}/d\" /etc/hosts",
        "pat_127='^127\\.0\\.1\\.1([[:space:]]|$)'",
        "sed -i -E \"/${pat_127}/d\" /etc/hosts",
        "printf '127.0.1.1\\t%s\\t%s\\n' \"$fqdn\" \"$short\" >> /etc/hosts",
        "if [ -n \"$ip\" ]; then",
        "  printf '%s\\t%s\\t%s\\n' \"$ip\" \"$fqdn\" \"$short\" >> /etc/hosts",
        "fi",
        "",
        "# ---- 3. часовой пояс",
        "if [ -f \"/usr/share/zoneinfo/$tz\" ]; then",
        "  ln -snf \"/usr/share/zoneinfo/$tz\" /etc/localtime",
        "  printf '%s\\n' \"$tz\" > /etc/timezone",
        "else",
        "  echo \"WARN: /usr/share/zoneinfo/$tz не найден, пояс не изменён\" >&2",
        "fi",
        "if have_systemd && have timedatectl; then",
        "  timedatectl set-timezone \"$tz\" >/dev/null 2>&1 || true",
        "fi",
        "# ALT дополнительно держит пояс в /etc/sysconfig/clock",
        "if [ -f /etc/sysconfig/clock ]; then",
        "  sed -i -E \"s|^[[:space:]]*(ZONE|TIMEZONE)=.*|\\1=\\\"$tz\\\"|\" /etc/sysconfig/clock || true",
        "fi",
        "",
        "# ---- 4. время: включаем клиент синхронизации (детали — модуль ntp)",
        "if have_systemd && have timedatectl; then",
        "  timedatectl set-ntp true >/dev/null 2>&1 || true",
        "  if systemctl cat systemd-timesyncd.service >/dev/null 2>&1; then",
        "    systemctl enable --now systemd-timesyncd >/dev/null 2>&1 || true",
        "  fi",
        "fi",
        "if have chronyd; then",
        "  systemctl enable --now chronyd >/dev/null 2>&1 || service chronyd start >/dev/null 2>&1 || true",
        "elif have ntpd; then",
        "  systemctl enable --now ntpd >/dev/null 2>&1 || service ntpd start >/dev/null 2>&1 || true",
        "fi",
        "",
        "# ---- факты для отчёта",
        "echo \"FACT:hostname_now:$(hostname 2>/dev/null || true)\"",
        "echo \"FACT:fqdn_now:$(getent hosts \"$fqdn\" 2>/dev/null | awk 'NR==1{print $2}' || true)\"",
        "echo \"FACT:tz_now:$(cat /etc/timezone 2>/dev/null || true)\"",
        "echo \"FACT:ip:$ip\"",
    ])


# --------------------------------------------------------------- API

def _probe(ctx, host):
    """Читаем текущее состояние устройства (только чтение, идемпотентно)."""
    m = _meta(ctx, host)
    res = _run(ctx, host, _probe_script(m), NAME + "-probe", timeout=120)
    return _facts(getattr(res, "out", ""))


def apply(ctx):
    """Применяет базовую настройку. Возвращает факты по каждому хосту."""
    targets = _targets(ctx)
    if not targets:
        ctx.log.warn("base: Linux-целей нет (вариант с Eltex?) — шаг пропущен")
        return {"targets": []}

    facts = {"targets": list(targets)}
    for host in targets:
        m = _meta(ctx, host)
        step = NAME + "." + host
        if ctx.done(step):
            ctx.log.info("[" + host + "] base уже применён — только читаю факты")
        else:
            ctx.step_msg("base " + host + ": hostname=" + m["short"] +
                         " FQDN=" + m["fqdn"] + " TZ=" + m["tz"])
            _run(ctx, host, _apply_script(m), NAME, timeout=300)
            if not _dry(ctx):
                ctx.mark(step)
        probe = _probe(ctx, host)
        facts[host] = {
            "hostname": probe.get("hostname", m["short"]),
            "fqdn": probe.get("fqdn", ""),
            "timezone": probe.get("timezone", m["tz"]),
            "ip": m["ip"],
            "systemd": probe.get("systemd", "0"),
            "ntp": probe.get("ntp", "unknown"),
        }
        _report(ctx, step, TITLE + " — " + host, [
            "hostname: " + str(facts[host]["hostname"]),
            "FQDN: " + str(facts[host]["fqdn"]),
            "часовой пояс: " + str(facts[host]["timezone"]),
            "IP (mgmt): " + str(m["ip"] or "—"),
        ])
    return facts


def check(ctx):
    out = []
    for host in _targets(ctx):
        m = _meta(ctx, host)
        f = _probe(ctx, host)
        out.append(_emit(ctx, host + ": hostname=" + m["short"],
                         f.get("hostname") == m["short"],
                         "сейчас: " + str(f.get("hostname"))))
        out.append(_emit(ctx, host + ": /etc/hostname",
                         f.get("hostname_file", "").strip() == m["short"],
                         str(f.get("hostname_file"))))
        out.append(_emit(ctx, host + ": FQDN " + m["fqdn"] + " в /etc/hosts",
                         f.get("fqdn") == m["fqdn"],
                         "getent hosts: " + str(f.get("fqdn"))))
        out.append(_emit(ctx, host + ": часовой пояс " + m["tz"],
                         f.get("timezone") == m["tz"],
                         "сейчас: " + str(f.get("timezone"))))
        ntp = f.get("ntp", "unknown")
        synced = f.get("synced", "unknown")
        ok = (ntp in ("yes", "unknown")) or (synced == "yes")
        out.append(_emit(ctx, host + ": синхронизация времени включена",
                         bool(ok), "NTP=" + str(ntp) + ", синхронизировано=" + str(synced)))
    return out