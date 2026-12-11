"""DHCP-сервер на HQ-RTR для сети HQ-CLI (VLAN 200) — пункт задания «DHCP в офисе HQ».

Что делает модуль:
* backend выбирается по cfg['dhcp']['backend']: 'dnsmasq' (по умолчанию) или 'dhcpd';
* пул cfg['dhcp']['range_start'] / 'range_end', шлюз = IP маршрутизатора в
  сети cfg['dhcp']['net'], DNS = адреса cfg['dhcp']['dns'] (HQ-SRV),
  domain-search = cfg['dhcp']['domain'], lease = cfg['dhcp']['lease_hours'];
* адрес маршрутизатора исключается из выдачи:
    - dnsmasq: 'dhcp-host=<gw>,ignore' + разбиение dhcp-range вокруг шлюза;
    - dhcpd:   несколько 'range' без адреса шлюза + 'option routers';
* при backend='dnsmasq' DNS-часть отключена (port=0): DNS живёт на HQ-SRV
  (см. modules/dns.py), dnsmasq здесь только раздаёт адреса.

Все адреса/имена берутся из ctx.cfg через core.config.get / resolve_ip.
Платформа: ALT Linux (пакет dnsmasq либо dhcp-server, systemd-сервис).
"""
from __future__ import annotations

import ipaddress
import shlex

from core import config as C
from core.errors import StepError

STEP = "dhcp"
TITLE = "DHCP-сервер ({backend}) на {host} для сети {net}"

# Выбор первого существующего systemd-юнита (ALT: dnsmasq / dhcpd)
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

# Разведка: где конфиги, какой сервис, какие бинарники есть
PROBE = (
    "#!/bin/bash\n"
    "set -euo pipefail\n"
    + PICK_SVC +
    'echo "SVC=$(pick_service dnsmasq dhcpd dhcp)"\n'
    'DHCPDIR=""\n'
    'for d in /etc/dhcp /etc/dhcpd /etc/dhcp-server; do\n'
    '  if [ -d "$d" ]; then DHCPDIR="$d"; break; fi\n'
    'done\n'
    'if [ -z "$DHCPDIR" ]; then DHCPDIR="/etc/dhcp"; fi\n'
    'echo "DHCPCONF=$DHCPDIR/dhcpd.conf"\n'
    'echo "DHCPDROPDROPIN=/etc/systemd/system/$(pick_service dhcpd dhcp-server dhcp).service.d/10-exam-deploy.conf"\n'
    'echo "DNSMASQCONF=/etc/dnsmasq.conf"\n'
    'echo "IFACE=$(basename "$(ls -d /sys/class/net/e* 2>/dev/null | head -1)" 2>/dev/null || true)"\n'
    'echo "HAVE_DNSMASQ=$(command -v dnsmasq >/dev/null 2>&1 && echo yes || echo no)"\n'
    'echo "HAVE_DHCPD=$(command -v dhcpd >/dev/null 2>&1 && echo yes || echo no)"\n'
)


def q(v):
    """shlex-квотирование значения для bash."""
    return shlex.quote(str(v))


def _is_ip(v):
    v = str(v or "").strip()
    if v.count(".") != 3:
        return False
    return all(p.isdigit() and 0 <= int(p) <= 255 for p in v.split("."))


def _as_ip(cfg, value, what):
    """Принимает готовый IP либо ip_ref вида net.hq_srv.ips['hq-srv']."""
    if not isinstance(value, str) or not value.strip():
        raise StepError("%s: ожидался адрес/IP-ссылка, получено %r" % (what, value))
    v = value.strip()
    if _is_ip(v):
        return v
    return C.resolve_ip(cfg, v)


def _host_ip(cfg, host, prefer_net=None):
    """IP хоста: сначала в целевой сети, затем в служебных сетях, затем где угодно."""
    nets = cfg.get("net") or {}
    if prefer_net:
        ips = (nets.get(prefer_net) or {}).get("ips") or {}
        if host in ips:
            return ips[host]
    for name, nd in nets.items():
        if "mgmt" in name or "link" in name:
            continue
        if host in (nd.get("ips") or {}):
            return nd["ips"][host]
    for name, nd in nets.items():
        if host in (nd.get("ips") or {}):
            return nd["ips"][host]
    raise StepError("Не найден IP для %s (net.%s)" % (host, prefer_net))


def _dns_list(cfg, values, pool_net):
    out = []
    for v in values or []:
        if not isinstance(v, str) or not v.strip():
            continue
        v = v.strip()
        if _is_ip(v):
            ip = v
        elif v.startswith("net.") or "[" in v:
            ip = _as_ip(cfg, v, "dhcp.dns")
        elif v in C.HOSTS:
            ip = _host_ip(cfg, v, prefer_net=pool_net)
        else:
            raise StepError("dhcp.dns: не разобрал значение %r" % v)
        if ip not in out:
            out.append(ip)
    return out


def _split_range(start, end, exclude):
    """Режем пул так, чтобы адрес exclude не выдавался (dnsmasq/dhcpd)."""
    s = int(ipaddress.ip_address(start))
    e = int(ipaddress.ip_address(end))
    x = int(ipaddress.ip_address(exclude)) if exclude else None
    out = []
    cur = s
    if x is not None and s <= x <= e:
        if cur < x:
            out.append((cur, x - 1))
        cur = x + 1
    if cur <= e:
        out.append((cur, e))
    return [(str(ipaddress.ip_address(a)), str(ipaddress.ip_address(b))) for a, b in out]


def _probe(ctx, host):
    """Возвращает dict PATH=VALUE из разведывательного скрипта."""
    res = ctx.run(host, PROBE, name="dhcp-probe")
    if res.rc != 0:
        raise StepError("dhcp: не удалось разведать окружение на %s: %s" % (host, res.out.strip()))
    out = {}
    for line in res.out.splitlines():
        line = line.strip()
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _ensure_pkgs(ctx, host, packages, need=None):
    """Доставляем только отсутствующие пакеты (идемпотентность)."""
    lines = ["#!/bin/bash", "set -euo pipefail", 'MISSING=""']
    for pkg in packages:
        lines.append("if ! rpm -q --quiet %s >/dev/null 2>&1; then MISSING=\"$MISSING %s\"; fi"
                     % (q(pkg), q(pkg)))
    lines.append('echo "MISSING=$MISSING"')
    res = ctx.run(host, "\n".join(lines) + "\n", name="dhcp-pkg-probe")
    missing = []
    if res.rc == 0:
        # в dry-run ответ "[dry-run]" — тогда просто ставим всё из списка
        if "[dry-run]" in res.out:
            missing = list(packages)
        else:
            for line in res.out.splitlines():
                if line.startswith("MISSING="):
                    missing = [p for p in line[len("MISSING="):].split() if p]
    else:
        missing = list(packages)
    ctx.log.debug("dhcp: отсутствуют пакеты %s", missing)
    if missing:
        inst = ctx.pkg_install(host, missing)
        if inst.rc != 0:
            raise StepError("dhcp: не установились пакеты %s: %s" % (missing, inst.out.strip()))
    return missing or []


def _skip(ctx, *hosts):
    """Идемпотентность: шаг уже выполнен ранее (маркер модуля или хоста).

    ВАЖНО: ctx.mark(step) создаёт маркер и возвращает None, поэтому
    проверяем готовые маркеры через ctx.done(step, host).
    """
    for host in hosts or (None,):
        try:
            if ctx.done(STEP, host):
                return True
        except Exception:
            pass
    return False


def apply(ctx):
    cfg = ctx.cfg
    host = C.get(cfg, "dhcp.server", "hq-rtr")
    if not C.get(cfg, "dhcp.enabled", True):
        ctx.log.info("dhcp: отключён в конфиге (dhcp.enabled=false)")
        return {"skipped": True, "reason": "dhcp.enabled=false"}

    if _skip(ctx, host):
        ctx.log.info("dhcp: маркер идемпотентности уже стоит — пропускаю")
        return {"skipped": True, "reason": "done-marker"}

    net_name = C.get(cfg, "dhcp.net", "hq_cli")
    net = C.get(cfg, "net." + net_name) or {}
    cidr = net.get("cidr")
    if not cidr:
        raise StepError("dhcp: не задана сеть net.%s.cidr" % net_name)
    network = ipaddress.ip_network(cidr, strict=False)

    backend = (C.get(cfg, "dhcp.backend", "dnsmasq") or "dnsmasq").lower()
    gw = net.get("gw") or _host_ip(cfg, host, prefer_net=net_name)
    lease_h = int(C.get(cfg, "dhcp.lease_hours", 12) or 12)
    lease_s = lease_h * 3600
    domain = C.get(cfg, "dhcp.domain", C.get(cfg, "global.domain", "au-team.irpo"))
    rng_start = _as_ip(cfg, C.get(cfg, "dhcp.range_start"), "dhcp.range_start")
    rng_end = _as_ip(cfg, C.get(cfg, "dhcp.range_end"), "dhcp.range_end")
    exclude_router = bool(C.get(cfg, "dhcp.exclude_router", True))
    dns_srv = _dns_list(cfg, C.get(cfg, "dhcp.dns", []), net_name)
    if not dns_srv:
        raise StepError("dhcp: пустой список DNS (cfg['dhcp']['dns'])")

    ranges = _split_range(rng_start, rng_end, gw if exclude_router else None)
    if not ranges:
        raise StepError("dhcp: пул %s-%s пуст после исключения %s" % (rng_start, rng_end, gw))

    facts = {
        "host": host, "net": net_name, "backend": backend, "cidr": str(network),
        "gw": gw, "dns": dns_srv, "domain": domain, "lease_seconds": lease_s,
        "range_start": rng_start, "range_end": rng_end,
        "ranges": ["%s-%s" % (a, b) for a, b in ranges],
        "exclude_router": exclude_router, "paths": [], "lines": [],
    }

    info = _probe(ctx, host)
    ctx.step_msg("dhcp: backend=%s, сеть %s (%s), шлюз %s, пул %s"
                 % (backend, net_name, network, gw, ", ".join(facts["ranges"])))

    if backend == "dnsmasq":
        pkgs = ["dnsmasq"]
    elif backend == "dhcpd":
        pkgs = ["dhcp-server"]
    else:
        raise StepError("dhcp: неизвестный backend %r (ожидалось dnsmasq|dhcpd)" % backend)

    _ensure_pkgs(ctx, host, pkgs, backend)
    # после доставки пакетов пути могли появиться
    info = _probe(ctx, host)

    if backend == "dnsmasq":
        conf = info.get("DNSMASQCONF", "/etc/dnsmasq.conf")
        lines = [
            "# exam-deploy: DHCP-сервер (%s) для сети %s (%s)" % (host, net_name, network),
            "# DNS-часть отключена (port=0): DNS обслуживает %s" % (", ".join(dns_srv)),
            "port=0",
            "bind-interfaces",
            "listen-address=%s" % gw,
            "dhcp-authoritative",
            "domain=%s" % domain,
        ]
        for a, b in ranges:
            lines.append("dhcp-range=%s,%s,%s,%dh" % (a, b, network.netmask, lease_h))
        if exclude_router and ranges and ranges[0][0] != rng_start:
            lines.append("dhcp-host=%s,ignore" % gw)
        lines.append("dhcp-option=option:router,%s" % gw)
        lines.append("dhcp-option=option:dns-server,%s" % ",".join(dns_srv))
        lines.append("dhcp-option=option:domain-search,%s" % domain)
        lines.append("dhcp-option=option:subnet-mask,%s" % network.netmask)
        lines.append("dhcp-leasefile=/var/lib/dnsmasq/dnsmasq.leases")
        lines.append("log-facility=/var/log/dnsmasq.log")
        content = "\n".join(lines) + "\n"
        ctx.put(host, conf, content)
        facts["paths"].append(conf)
        facts["lines"] = lines[1:]
        facts["service"] = info.get("SVC", "dnsmasq")

        script = (
            "#!/bin/bash\n"
            "set -euo pipefail\n"
            + PICK_SVC +
            "mkdir -p /var/lib/dnsmasq /var/log\n"
            "SVC=$(pick_service dnsmasq)\n"
            "systemctl enable %s >/dev/null 2>&1 || true\n"
            "systemctl restart %s\n"
            "systemctl is-active %s\n"
            "ss -lun 2>/dev/null | grep ':67 ' || echo 'WARN: udp/67 не слушается'\n"
            % (q(info.get("SVC", "dnsmasq")), q(info.get("SVC", "dnsmasq")),
               q(info.get("SVC", "dnsmasq")))
        )
        res = ctx.run(host, script, name="dhcp-dnsmasq-apply")
        if res.rc != 0:
            raise StepError("dhcp: dnsmasq не поднялся: %s" % res.out.strip())

    else:  # dhcpd
        conf = info.get("DHCPCONF", "/etc/dhcp/dhcpd.conf")
        dropin = info.get("DHCPDROPDROPIN",
                          "/etc/systemd/system/dhcpd.service.d/10-exam-deploy.conf")
        lines = [
            "# exam-deploy: dhcpd (%s) для сети %s (%s)" % (host, net_name, network),
            "ddns-update-style none;",
            "authoritative;",
            "default-lease-time %d;" % lease_s,
            "max-lease-time %d;" % lease_s,
            "subnet %s netmask %s {" % (network.network_address, network.netmask),
        ]
        for a, b in ranges:
            lines.append("    range %s %s;" % (a, b))
        lines.append("    option routers %s;" % gw)
        lines.append("    option subnet-mask %s;" % network.netmask)
        lines.append("    option domain-name-servers %s;" % ", ".join(dns_srv))
        lines.append('    option domain-name "%s";' % domain)
        lines.append('    option domain-search "%s";' % domain)
        lines.append("}")
        content = "\n".join(lines) + "\n"
        ctx.put(host, conf, content)
        facts["paths"].append(conf)
        facts["paths"].append(dropin)
        facts["lines"] = lines[1:]
        svc = info.get("SVC", "dhcpd")
        iface = _iface_or_none(cfg, net_name, host)

        # systemd drop-in: явно указываем конфиг и интерфейс (ALT-юнит dhcpd без аргументов)
        dropin_body = (
            "# exam-deploy: dhcpd слушает %s и читает %s\n"
            "[Service]\n"
            "ExecStart=\n"
            "ExecStart=/usr/sbin/dhcpd -f -q -cf %s -pf /run/dhcpd.pid%s\n"
        ) % (iface or "все интерфейсы", conf, conf, (" " + iface) if iface else "")
        ctx.put(host, dropin, dropin_body)
        facts["dropin"] = dropin_body

        script = (
            "#!/bin/bash\n"
            "set -euo pipefail\n"
            + PICK_SVC +
            "mkdir -p /var/lib/dhcp /run\n"
            "touch /var/lib/dhcp/dhcpd.leases 2>/dev/null || true\n"
            "chown dhcpd:dhcpd /var/lib/dhcp/dhcpd.leases 2>/dev/null || true\n"
            "SVC=$(pick_service dhcpd dhcp-server dhcp)\n"
            "systemctl daemon-reload\n"
            "systemctl enable %s >/dev/null 2>&1 || true\n"
            "systemctl restart %s\n"
            "systemctl is-active %s\n"
            "ss -lun 2>/dev/null | grep ':67 ' || echo 'WARN: udp/67 не слушается'\n"
            % (q(svc), q(svc), q(svc))
        )
        res = ctx.run(host, script, name="dhcp-dhcpd-apply")
        if res.rc != 0:
            raise StepError("dhcp: dhcpd не поднялся: %s" % res.out.strip())

    facts["service"] = facts.get("service") or info.get("SVC", "dnsmasq" if backend == "dnsmasq" else "dhcpd")
    try:
        ctx.mark(STEP, host)
    except Exception:
        pass
    _report(ctx, facts)
    return facts


def _iface_or_none(cfg, net_name, host):
    cfgi = C.get(cfg, "dhcp.interface")
    if cfgi:
        return cfgi
    net = C.get(cfg, "net." + net_name) or {}
    iface = (net.get("iface") or {}).get(host)
    return iface or ""


def _report(ctx, facts):
    lines = [
        "Устройство: %s (роль DHCP-сервер)" % facts["host"],
        "Сеть: %s (%s), шлюз %s" % (facts["net"], facts["cidr"], facts["gw"]),
        "Пул: %s — %s (исключён шлюз: %s)"
        % (facts["range_start"], facts["range_end"],
           "да" if facts["exclude_router"] else "нет"),
        "Аренда: %d ч (%d с), domain-search: %s"
        % (facts["lease_seconds"] // 3600, facts["lease_seconds"], facts["domain"]),
        "DNS-опция: %s" % ", ".join(facts["dns"]),
        "Backend: %s, сервис: %s" % (facts["backend"], facts["service"]),
        "Файлы: %s" % ", ".join(facts["paths"]),
    ]
    for line in facts["lines"]:
        lines.append("  " + line)
    if facts.get("dropin"):
        for line in facts["dropin"].strip().splitlines():
            lines.append("  " + line)
    try:
        ctx.report.add(STEP, TITLE.format(**facts), lines)
        ctx.report.fact("dhcp.range", "%s-%s" % (facts["range_start"], facts["range_end"]))
        ctx.report.fact("dhcp.gateway", facts["gw"])
        ctx.report.fact("dhcp.dns", ", ".join(facts["dns"]))
        ctx.report.fact("dhcp.backend", facts["backend"])
        ctx.report.fact("dhcp.paths", ", ".join(facts["paths"]))
    except Exception:
        pass


def check(ctx):
    """Проверки: сервис, конфиг, udp/67, файлы."""
    cfg = ctx.cfg
    if not C.get(cfg, "dhcp.enabled", True):
        return [("dhcp", True, "отключён в конфиге")]

    host = C.get(cfg, "dhcp.server", "hq-rtr")
    net_name = C.get(cfg, "dhcp.net", "hq_cli")
    net = C.get(cfg, "net." + net_name) or {}
    cidr = net.get("cidr")
    if not cidr:
        raise StepError("dhcp(check): не задана сеть net.%s.cidr" % net_name)
    network = ipaddress.ip_network(cidr, strict=False)
    backend = (C.get(cfg, "dhcp.backend", "dnsmasq") or "dnsmasq").lower()
    gw = net.get("gw") or _host_ip(cfg, host, prefer_net=net_name)
    rng_start = _as_ip(cfg, C.get(cfg, "dhcp.range_start"), "dhcp.range_start")
    rng_end = _as_ip(cfg, C.get(cfg, "dhcp.range_end"), "dhcp.range_end")
    exclude = bool(C.get(cfg, "dhcp.exclude_router", True))
    ranges = _split_range(rng_start, rng_end, gw if exclude else None)

    info = _probe(ctx, host)
    svc = info.get("SVC", "dnsmasq" if backend == "dnsmasq" else "dhcpd")
    conf = info.get("DNSMASQCONF" if backend == "dnsmasq" else "DHCPCONF",
                    "/etc/dnsmasq.conf" if backend == "dnsmasq" else "/etc/dhcp/dhcpd.conf")
    lease_s = int(C.get(cfg, "dhcp.lease_hours", 12) or 12) * 3600

    out = []
    res = ctx.run(host, "systemctl is-active %s" % q(svc), name="dhcp-check-svc")
    out.append(("dhcp: сервис %s активен" % svc, res.rc == 0, res.out.strip()))

    res = ctx.run(host, "test -s %s" % q(conf), name="dhcp-check-conf")
    out.append(("dhcp: конфиг %s на месте" % conf, res.rc == 0, res.out.strip()))

    needles = []
    if backend == "dnsmasq":
        needles.append("listen-address=%s" % gw)
        needles.append("port=0")
        for a, b in ranges:
            needles.append("dhcp-range=%s,%s,%s,%dh" % (a, b, network.netmask,
                                                        lease_s // 3600))
        if exclude and ranges and ranges[0][0] != rng_start:
            needles.append("dhcp-host=%s,ignore" % gw)
        needles.append("dhcp-option=option:dns-server,")
    else:
        for a, b in ranges:
            needles.append("range %s %s;" % (a, b))
        needles.append("option routers %s;" % gw)
        needles.append("default-lease-time %d;" % lease_s)
    grep_pat = " | ".join(n.replace("|", "\\|") for n in needles)
    res = ctx.run(host, "grep -Eq %s %s" % (q(grep_pat), q(conf)), name="dhcp-check-opts")
    out.append(("dhcp: в конфиге есть пул/шлюз/DNS", res.rc == 0, "grep: %s" % grep_pat))

    res = ctx.run(host, "ss -lun 2>/dev/null | grep -q ':67 '", name="dhcp-check-listen")
    out.append(("dhcp: слушает udp/67", res.rc == 0, res.out.strip()))

    leasefile = ("/var/lib/dnsmasq/dnsmasq.leases" if backend == "dnsmasq"
                 else "/var/lib/dhcp/dhcpd.leases")
    res = ctx.run(host, "test -s %s" % q(leasefile), name="dhcp-check-leasefile")
    out.append(("dhcp: файл аренд %s не пуст" % leasefile, res.rc == 0,
                res.out.strip() or "нет выданных адресов (норма для новой установки)"))

    for name, ok, detail in out:
        try:
            ctx.check(name, ok, detail)
        except Exception:
            pass
    return out