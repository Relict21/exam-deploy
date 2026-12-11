"""DNS-сервер на HQ-SRV (BIND9) — пункт задания «DNS-сервер с зоной au-team.irpo».

Что делает модуль:
* разворачивает BIND9 (пакет bind) на cfg['dns']['server'] (HQ-SRV);
* пишет /etc/bind/named.conf (путь разведывается на устройстве) + zone-файлы;
* зона cfg['dns']['zone'] (au-team.irpo): A-записи из cfg['dns']['records']
  (тип может быть "A", "PTR", "A,PTR"), адрес берётся из ip_ref через
  core.config.resolve_ip (например net.hq_srv.ips['hq-srv']);
* обратные зоны (/24) со PTR-записями для всех записей с типом PTR;
* forwarders из cfg['dns']['forwarders'], recursion/allow-query из конфига.

Альтернатива: cfg['dns']['backend'] == 'dnsmasq' — тогда зона реализуется
через host-record (A+PTR) и server=<forwarder>.
Все адреса/имена берутся из ctx.cfg через core.config.get / resolve_ip.
"""
from __future__ import annotations

import ipaddress
import shlex
import time

from core import config as C
from core.errors import StepError

STEP = "dns"
TITLE = "DNS-сервер ({backend}) на {host}, зона {zone}"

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

# Разведка: главный конфиг named, каталог зон, файл корневых подсказок
PROBE = (
    "#!/bin/bash\n"
    "set -euo pipefail\n"
    + PICK_SVC +
    'MAIN=""\n'
    'for c in /etc/bind/named.conf /etc/named.conf /etc/bind9/named.conf /etc/named/named.conf; do\n'
    '  if [ -f "$c" ]; then MAIN="$c"; break; fi\n'
    'done\n'
    'if [ -z "$MAIN" ]; then MAIN="/etc/bind/named.conf"; fi\n'
    'ZD=""\n'
    'for d in /etc/bind/zone /var/named /etc/zones /etc/named /etc/bind; do\n'
    '  if [ -d "$d" ]; then ZD="$d"; break; fi\n'
    'done\n'
    'if [ -z "$ZD" ]; then ZD="$(dirname "$MAIN")/zone"; fi\n'
    'echo "MAIN=$MAIN"\n'
    'echo "ZONEDIR=$ZD"\n'
    'HINT=""\n'
    'for f in "$ZD/named.ca" /etc/bind/named.ca /var/named/named.ca /usr/share/bind/root.hints '
    '/var/named/root.hints /etc/named.ca; do\n'
    '  if [ -s "$f" ]; then HINT="$f"; break; fi\n'
    'done\n'
    'echo "HINT=$HINT"\n'
    'echo "SVC=$(pick_service bind named named-bind)"\n'
    'echo "HAVE_DIG=$(command -v dig >/dev/null 2>&1 && echo yes || echo no)"\n'
)


def q(v):
    return shlex.quote(str(v))


def _is_ip(v):
    v = str(v or "").strip()
    if v.count(".") != 3:
        return False
    return all(p.isdigit() and 0 <= int(p) <= 255 for p in v.split("."))


def _as_ip(cfg, value, what):
    if not isinstance(value, str) or not value.strip():
        raise StepError("%s: ожидался IP или ip_ref, получено %r" % (what, value))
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
    raise StepError("dns: не найден IP для %s" % host)


def _records(cfg):
    """[(name, ip, set(types))] из cfg['dns']['records'] (ip_ref -> IP)."""
    out = []
    for rec in C.get(cfg, "dns.records", []) or []:
        name = (rec.get("name") or "").strip()
        if not name:
            continue
        types = set()
        for t in str(rec.get("type") or "A").split(","):
            t = t.strip().upper()
            if t:
                types.add(t)
        if not types:
            types.add("A")
        ip = _as_ip(cfg, rec.get("ip_ref") or rec.get("ip") or rec.get("value"),
                    "dns.records[%s]" % name)
        out.append((name, ip, types))
    return out


def _rev_zone_name(net):
    """192.168.99.0/24 -> 99.168.192.in-addr.arpa"""
    octets = str(net.network_address).split(".")
    n = net.prefixlen // 8
    if n <= 0:
        return "in-addr.arpa"
    return ".".join(reversed(octets[:n])) + ".in-addr.arpa"


def _serial():
    return time.strftime("%Y%m%d") + "01"


def _probe(ctx, host):
    res = ctx.run(host, PROBE, name="dns-probe")
    if res.rc != 0:
        raise StepError("dns: не удалось разведать окружение на %s: %s" % (host, res.out.strip()))
    out = {}
    for line in res.out.splitlines():
        line = line.strip()
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _install(ctx, host, packages):
    lines = ["#!/bin/bash", "set -euo pipefail", 'MISSING=""']
    for pkg in packages:
        lines.append("if ! rpm -q --quiet %s >/dev/null 2>&1; then MISSING=\"$MISSING %s\"; fi"
                     % (q(pkg), q(pkg)))
    lines.append('echo "MISSING=$MISSING"')
    res = ctx.run(host, "\n".join(lines) + "\n", name="dns-pkg-probe")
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
            raise StepError("dns: не установились пакеты %s: %s" % (missing, inst.out.strip()))
    return missing


def _skip(ctx, *hosts):
    """Идемпотентность: проверяем маркеры (ctx.mark только пишет, done — читает)."""
    for host in hosts or (None,):
        try:
            if ctx.done(STEP, host):
                return True
        except Exception:
            pass
    return False


def _forward_zone_file(domain, ns_name, ns_ip, records, serial):
    lines = [
        "$ORIGIN %s." % domain,
        "$TTL 86400",
        "@   IN SOA %s.%s. root.%s. ( %s 86400 3600 604800 86400 )"
        % (ns_name, domain, domain, serial),
        "@   IN NS  %s.%s." % (ns_name, domain),
        "%s IN A   %s" % (ns_name, ns_ip),
    ]
    for name, ip, types in records:
        if "A" in types:
            lines.append("%s IN A   %s" % (name, ip))
    lines.append("; exam-deploy")
    return "\n".join(lines) + "\n"


def _reverse_zone_file(domain, ns_name, ns_ip, zone, ptrs, serial):
    lines = [
        "$ORIGIN %s." % zone,
        "$TTL 86400",
        "@   IN SOA %s.%s. root.%s. ( %s 86400 3600 604800 86400 )"
        % (ns_name, domain, domain, serial),
        "@   IN NS  %s.%s." % (ns_name, domain),
    ]
    for ip, fqdn in ptrs:
        lines.append("%s IN PTR %s." % (ip.split(".")[-1], fqdn))
    lines.append("; exam-deploy")
    return "\n".join(lines) + "\n"


def apply(ctx):
    cfg = ctx.cfg
    host = C.get(cfg, "dns.server", "hq-srv")
    if not C.get(cfg, "dns.enabled", True):
        ctx.log.info("dns: отключён в конфиге (dns.enabled=false)")
        return {"skipped": True, "reason": "dns.enabled=false"}
    if _skip(ctx, host):
        ctx.log.info("dns: маркер идемпотентности уже стоит — пропускаю")
        return {"skipped": True, "reason": "done-marker"}

    domain = C.get(cfg, "dns.zone", C.get(cfg, "global.domain", "au-team.irpo"))
    backend = (C.get(cfg, "dns.backend", "bind") or "bind").lower()
    records = _records(cfg)
    if not records:
        raise StepError("dns: пустой список записей cfg['dns']['records']")

    facts = {
        "host": host, "zone": domain, "backend": backend,
        "records": [{"name": n, "ip": i, "types": sorted(t)} for n, i, t in records],
        "allow_query": list(C.get(cfg, "dns.allow_query", []) or []),
        "forwarders": list(C.get(cfg, "dns.forwarders", []) or []),
        "recursion": bool(C.get(cfg, "dns.recursion", True)),
        "reverse_zones": bool(C.get(cfg, "dns.reverse_zones", True)),
        "paths": [], "zone_files": {}, "ptrs": [], "service": "named",
    }

    info = _probe(ctx, host)
    ctx.step_msg("dns: %s, зона %s, backend %s, записей %d"
                 % (host, domain, backend, len(records)))

    srv_ip = _as_ip(cfg, "net.hq_srv.ips['%s']" % host, "dns: IP сервера")
    if not _is_ip(srv_ip):
        srv_ip = _host_ip(cfg, host, prefer_net="hq_srv")
    ns_name = "ns"
    serial = _serial()

    if backend == "bind":
        _install(ctx, host, ["bind", "bind-utils"])
        info = _probe(ctx, host)
        main_conf = info.get("MAIN", "/etc/bind/named.conf")
        zdir = info.get("ZONEDIR", "/etc/bind/zone")

        # ---- zone-файлы -------------------------------------------------
        fwd_path = "%s/%s.zone" % (zdir, domain)
        fwd_body = _forward_zone_file(domain, ns_name, srv_ip, records, serial)
        files = [(fwd_path, fwd_body)]

        # ---- обратные зоны: группируем PTR по /24 ----------------------
        rev = {}
        if facts["reverse_zones"]:
            for name, ip, types in records:
                if "PTR" in types:
                    net = ipaddress.ip_network(ip + "/24", strict=False)
                    rev.setdefault(_rev_zone_name(net), []).append(
                        (ip, "%s.%s." % (name, domain)))
        for zname, ptrs in sorted(rev.items()):
            path = "%s/%s.zone" % (zdir, zname)
            body = _reverse_zone_file(domain, ns_name, srv_ip, zname, ptrs, serial)
            files.append((path, body))
            facts["ptrs"].extend("%s IN PTR %s" % (ip, fq) for ip, fq in ptrs)

        for path, body in files:
            ctx.put(host, path, body)
            facts["zone_files"][path] = body.strip().splitlines()

        # ---- named.conf --------------------------------------------------
        lines = [
            "// exam-deploy: DNS-сервер (BIND9) на %s — зона %s + обратные зоны" % (host, domain),
            "options {",
            '    directory "%s";' % zdir,
            "    listen-on { any; };",
            "    listen-on-v6 { none; };",
            "    recursion %s;" % ("yes" if facts["recursion"] else "no"),
            "    allow-query { %s };" % "; ".join(facts["allow_query"] or ["any;"]),
            "    forwarders { %s };" % "; ".join(facts["forwarders"]) + ";",
            "    forward first;",
            "    dnssec-validation no;",
            "};",
        ]
        if info.get("HINT"):
            lines.append('zone "." { type hint; file "%s"; };' % info["HINT"])
        lines.append('zone "%s" IN {' % domain)
        lines.append('    type master;')
        lines.append('    file "%s";' % fwd_path)
        lines.append("    allow-transfer { none; };")
        lines.append("    notify no;")
        lines.append("};")
        for zname in sorted(rev):
            lines.append('zone "%s" IN {' % zname)
            lines.append("    type master;")
            lines.append('    file "%s/%s.zone";' % (zdir, zname))
            lines.append("    allow-transfer { none; };")
            lines.append("    notify no;")
            lines.append("};")
        named_conf = "\n".join(lines) + "\n"
        ctx.put(host, main_conf, named_conf)
        facts["paths"] = [main_conf] + [p for p, _ in files]

        svc = info.get("SVC", "named")
        facts["service"] = svc
        script = (
            "#!/bin/bash\n"
            "set -euo pipefail\n"
            + PICK_SVC +
            "mkdir -p %s\n" % q(zdir) +
            "chown -R root:named %s 2>/dev/null || true\n" % q(zdir) +
            "named-checkconf %s\n" % q(main_conf) +
            "named-checkzone %s %s\n" % (q(domain), q(fwd_path)) +
            "SVC=$(pick_service bind named named-bind)\n"
            "systemctl enable %s >/dev/null 2>&1 || true\n"
            "systemctl restart %s\n"
            "systemctl is-active %s\n"
            "ss -lun 2>/dev/null | grep ':53 ' || echo 'WARN: udp/53 не слушается'\n"
            % (q(svc), q(svc), q(svc))
        )
        res = ctx.run(host, script, name="dns-bind-apply")
        if res.rc != 0:
            raise StepError("dns: BIND не поднялся: %s" % res.out.strip())

    elif backend == "dnsmasq":
        _install(ctx, host, ["dnsmasq"])
        conf = "/etc/dnsmasq.conf"
        lines = [
            "# exam-deploy: DNS-сервер (dnsmasq) на %s — зона %s" % (host, domain),
            "port=53",
            "listen-address=%s" % srv_ip,
            "bind-interfaces",
            "domain=%s" % domain,
            "expand-hosts",
        ]
        for name, ip, types in records:
            if "A" in types or "PTR" in types:
                lines.append("host-record=%s.%s,%s" % (name, domain, ip))
        for fw in facts["forwarders"]:
            lines.append("server=%s" % fw)
        lines.append("cache-size=1000")
        content = "\n".join(lines) + "\n"
        ctx.put(host, conf, content)
        facts["paths"] = [conf]
        facts["zone_files"][conf] = content.strip().splitlines()
        svc = info.get("SVC", "dnsmasq")
        facts["service"] = svc
        script = (
            "#!/bin/bash\n"
            "set -euo pipefail\n"
            + PICK_SVC +
            "SVC=$(pick_service dnsmasq)\n"
            "systemctl enable %s >/dev/null 2>&1 || true\n"
            "systemctl restart %s\n"
            "systemctl is-active %s\n"
            % (q(svc), q(svc), q(svc))
        )
        res = ctx.run(host, script, name="dns-dnsmasq-apply")
        if res.rc != 0:
            raise StepError("dns: dnsmasq не поднялся: %s" % res.out.strip())
    else:
        raise StepError("dns: неизвестный backend %r (ожидалось bind|dnsmasq)" % backend)

    try:
        ctx.mark(STEP, host)
    except Exception:
        pass
    _report(ctx, facts)
    return facts


def _report(ctx, facts):
    lines = [
        "Устройство: %s (роль DNS-сервер), backend: %s, сервис: %s"
        % (facts["host"], facts["backend"], facts["service"]),
        "Зона: %s, serial %s" % (facts["zone"], _serial()),
        "Forwarders: %s" % ", ".join(facts["forwarders"]),
        "Allow-query: %s" % ", ".join(facts["allow_query"]),
        "Recursion: %s" % ("yes" if facts["recursion"] else "no"),
        "Обратные зоны: %s" % ("да" if facts["reverse_zones"] else "нет"),
        "Файлы: %s" % ", ".join(facts["paths"]),
    ]
    for rec in facts["records"]:
        lines.append("  %-8s IN A   %s   (%s)" % (rec["name"], rec["ip"], ",".join(rec["types"])))
    for ptr in facts["ptrs"]:
        lines.append("  %s" % ptr)
    for path, body in sorted(facts["zone_files"].items()):
        lines.append("Zone-файл %s:" % path)
        for ln in body[:24]:
            lines.append("    " + ln)
    try:
        ctx.report.add(STEP, TITLE.format(**facts), lines)
        ctx.report.fact("dns.server", facts["host"])
        ctx.report.fact("dns.zone", facts["zone"])
        ctx.report.fact("dns.records", ", ".join("%s=%s" % (r["name"], r["ip"]) for r in facts["records"]))
        ctx.report.fact("dns.ptrs", "; ".join(facts["ptrs"]))
        ctx.report.fact("dns.forwarders", ", ".join(facts["forwarders"]))
        ctx.report.fact("dns.paths", ", ".join(facts["paths"]))
    except Exception:
        pass


def check(ctx):
    """Проверки: named-checkconf, сервис, A- и PTR-резолвинг через dig."""
    cfg = ctx.cfg
    if not C.get(cfg, "dns.enabled", True):
        return [("dns", True, "отключён в конфиге")]

    host = C.get(cfg, "dns.server", "hq-srv")
    domain = C.get(cfg, "dns.zone", C.get(cfg, "global.domain", "au-team.irpo"))
    backend = (C.get(cfg, "dns.backend", "bind") or "bind").lower()
    records = _records(cfg)

    info = _probe(ctx, host)
    out = []

    if backend == "bind":
        main_conf = info.get("MAIN", "/etc/bind/named.conf")
        res = ctx.run(host, "named-checkconf %s" % q(main_conf), name="dns-check-conf")
        out.append(("dns: named-checkconf %s" % main_conf, res.rc == 0, res.out.strip()))

        svc = info.get("SVC", "named")
        res = ctx.run(host, "systemctl is-active %s" % q(svc), name="dns-check-svc")
        out.append(("dns: сервис %s активен" % svc, res.rc == 0, res.out.strip()))

        res = ctx.run(host, "test -s %s" % q("%s/%s.zone" % (info.get("ZONEDIR", "/etc/bind/zone"), domain)),
                      name="dns-check-zone-file")
        out.append(("dns: zone-файл %s на месте" % domain, res.rc == 0, res.out.strip()))

        for name, ip, types in records:
            if "A" not in types:
                continue
            res = ctx.run(host, "dig +short @127.0.0.1 %s.%s" % (name, domain), name="dns-check-a")
            got = res.out.strip().splitlines()[0].strip() if res.out.strip() else ""
            out.append(("dns: %s.%s -> %s" % (name, domain, ip), res.rc == 0 and got == ip,
                        "получено %s" % (got or "нет ответа")))
        for name, ip, types in records:
            if "PTR" not in types:
                continue
            res = ctx.run(host, "dig +short -x %s" % ip, name="dns-check-ptr")
            got = res.out.strip().rstrip(".")
            out.append(("dns: PTR %s -> %s.%s" % (ip, name, domain),
                        res.rc == 0 and got == "%s.%s" % (name, domain),
                        "получено %s" % (got or "нет ответа")))
    else:
        svc = info.get("SVC", "dnsmasq")
        res = ctx.run(host, "systemctl is-active %s" % q(svc), name="dns-check-svc")
        out.append(("dns: сервис %s активен" % svc, res.rc == 0, res.out.strip()))
        for name, ip, types in records:
            res = ctx.run(host, "dig +short @127.0.0.1 %s.%s" % (name, domain), name="dns-check-a")
            got = res.out.strip().splitlines()[0].strip() if res.out.strip() else ""
            out.append(("dns: %s.%s -> %s" % (name, domain, ip), res.rc == 0 and got == ip,
                        "получено %s" % (got or "нет ответа")))

    for name, ok, detail in out:
        try:
            ctx.check(name, ok, detail)
        except Exception:
            pass
    return out