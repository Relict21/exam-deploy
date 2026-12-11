"""chrony — NTP-сервер на ISP + клиенты (HQ-SRV, HQ-CLI, BR-RTR, BR-SRV).

Закрывает пункт задания «Синхронизация времени (NTP)»:
* на cfg['ntp']['server'] (ISP) — /etc/chrony.conf: upstream из
  cfg['ntp']['upstream'] (server/pool), `local stratum <S>` из
  cfg['ntp']['stratum'], `allow <CIDR>` для сетей офисов;
* на каждом клиенте из cfg['ntp']['clients'] — /etc/chrony.conf с
  `server <IP ISP в линке к своему маршрутизатору> iburst prefer`, `makestep`;
* сервис chronyd включён в автозагрузку и перезапущен.

Все адреса/подсети берутся из ctx.cfg (core.config.get).
Платформа: ALT Linux (пакет chrony, сервис chronyd).
"""
from __future__ import annotations

import shlex

from core import config as C
from core.errors import StepError

STEP = "ntp"
TITLE = "NTP: сервер {server} (stratum {stratum}) + клиенты {clients}"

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

# Сети, которым разрешено синхронизироваться с сервером (по умолчанию)
DEFAULT_ALLOW = ("hq_srv", "hq_cli", "hq_mgmt", "br_srv", "tunnel")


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


def _is_alt(cfg, host):
    return str(C.get(cfg, "os.%s" % host, "") or "").startswith("alt")


def _allow_nets(cfg):
    """[(имя сети, CIDR)] — из конфига либо офисные сети по умолчанию."""
    names = C.get(cfg, "ntp.allow_nets", None) or list(DEFAULT_ALLOW)
    out = []
    for name in names:
        cidr = C.get(cfg, "net.%s.cidr" % name)
        if cidr:
            out.append((name, cidr))
    return out


def _isp_ip_for_client(cfg, client):
    """IP ISP в линке, через который ходит клиент (link_hq_isp / link_br_isp)."""
    nets = cfg.get("net") or {}
    links = [(name, nd) for name, nd in nets.items() if "isp" in (nd.get("ips") or {})]
    # клиент сам в линке (маршрутизатор)
    for name, nd in links:
        if client in (nd.get("ips") or {}):
            return nd["ips"]["isp"]
    client_nets = [name for name, nd in nets.items() if client in (nd.get("ips") or {})]
    for name, nd in links:
        routers = [r for r in (nd.get("ips") or {}) if r != "isp"]
        for r in routers:
            for cn in client_nets:
                if r in ((nets.get(cn) or {}).get("ips") or {}):
                    return nd["ips"]["isp"]
    for name, nd in links:
        return nd["ips"]["isp"]
    raise StepError("ntp: не нашёл линк с ISP для клиента %s" % client)


def _install(ctx, host, packages):
    lines = ["#!/bin/bash", "set -euo pipefail", 'MISSING=""']
    for pkg in packages:
        lines.append("if ! rpm -q --quiet %s >/dev/null 2>&1; then MISSING=\"$MISSING %s\"; fi"
                     % (q(pkg), q(pkg)))
    lines.append('echo "MISSING=$MISSING"')
    res = ctx.run(host, "\n".join(lines) + "\n", name="ntp-pkg-probe")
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
            raise StepError("ntp: не установились пакеты %s: %s" % (missing, inst.out.strip()))
    return missing


def _server_conf(cfg, host):
    upstream = list(C.get(cfg, "ntp.upstream", []) or [])
    stratum = int(C.get(cfg, "ntp.stratum", 5) or 5)
    pool = bool(C.get(cfg, "ntp.upstream_pool", False))
    port = int(C.get(cfg, "ntp.port", 123) or 123)
    allow = _allow_nets(cfg)

    lines = [
        "# exam-deploy: chrony — NTP-сервер на %s (local stratum %d)" % (host, stratum),
        "driftfile /var/lib/chrony/chrony.drift",
        "logdir /var/log/chrony",
        "log measurements statistics tracking",
        "maxupdateskew 100.0",
        "rtcsync",
        "makestep 1 3",
    ]
    for src in upstream:
        if pool:
            lines.append("pool %s iburst maxsources 4" % src)
        else:
            lines.append("server %s iburst" % src)
    if not upstream:
        lines.append("server 0.pool.ntp.org iburst")
    lines.append("local stratum %d" % stratum)
    if port != 123:
        lines.append("port %d" % port)
    for name, cidr in allow:
        lines.append("# разрешаем синхронизацию сети %s" % name)
        lines.append("allow %s" % cidr)
    lines.append("allow ::1")
    lines.append("bindcmdaddress 127.0.0.1")
    return "\n".join(lines) + "\n"


def _client_conf(cfg, host, srv_ip):
    lines = [
        "# exam-deploy: chrony-клиент на %s (сервер %s)" % (host, srv_ip),
        "server %s iburst prefer" % srv_ip,
        "makestep 1 3",
        "rtcsync",
        "driftfile /var/lib/chrony/chrony.drift",
        "logdir /var/log/chrony",
        "log measurements statistics tracking",
        "maxupdateskew 100.0",
    ]
    return "\n".join(lines) + "\n"


def _apply_host(ctx, cfg, host, body, facts, note):
    conf = "/etc/chrony.conf"
    ctx.put(host, conf, body)
    facts["paths"][host] = conf
    facts["conf"][host] = body.strip().splitlines()
    script = (
        "#!/bin/bash\n"
        "set -euo pipefail\n"
        + PICK_SVC +
        # chrony: каталоги для drift/log, затем enable+restart
        "mkdir -p /var/lib/chrony /var/log/chrony\n"
        "SVC=$(pick_service chronyd chrony)\n"
        "systemctl enable \"$SVC\" >/dev/null 2>&1 || true\n"
        "systemctl restart \"$SVC\"\n"
        "systemctl is-active \"$SVC\"\n"
    )
    res = ctx.run(host, script, name="ntp-apply-%s" % host)
    if res.rc != 0:
        raise StepError("ntp: chronyd на %s не поднялся: %s" % (host, res.out.strip()))
    facts["notes"][host] = note
    return res


def apply(ctx):
    cfg = ctx.cfg
    srv = C.get(cfg, "ntp.server", "isp")
    if not C.get(cfg, "ntp.enabled", True):
        ctx.log.info("ntp: отключён в конфиге (ntp.enabled=false)")
        return {"skipped": True, "reason": "ntp.enabled=false"}
    if _skip(ctx, srv):
        ctx.log.info("ntp: маркер идемпотентности уже стоит — пропускаю")
        return {"skipped": True, "reason": "done-marker"}

    stratum = int(C.get(cfg, "ntp.stratum", 5) or 5)
    clients = [c for c in (C.get(cfg, "ntp.clients", []) or []) if c != srv]

    facts = {
        "server": srv, "stratum": stratum, "clients": clients,
        "upstream": list(C.get(cfg, "ntp.upstream", []) or []),
        "upstream_pool": bool(C.get(cfg, "ntp.upstream_pool", False)),
        "port": int(C.get(cfg, "ntp.port", 123) or 123),
        "allow_nets": _allow_nets(cfg),
        "paths": {}, "conf": {}, "notes": {}, "skipped_hosts": [],
    }
    ctx.step_msg("ntp: сервер %s (stratum %d), клиенты: %s"
                 % (srv, stratum, ", ".join(clients) or "нет"))

    if not _is_alt(cfg, srv):
        msg = ("ntp: %s — не ALT (%s), chrony неприменим, шаг пропущен"
               % (srv, C.get(cfg, "os.%s" % srv, "?")))
        ctx.log.warn(msg)
        facts["skipped_hosts"].append(srv)
        try:
            ctx.report.add(STEP, TITLE.format(**facts), [msg])
        except Exception:
            pass
        return facts

    _install(ctx, srv, ["chrony"])
    _apply_host(ctx, cfg, srv, _server_conf(cfg, srv), facts,
                "сервер времени: local stratum %d" % stratum)

    for host in clients:
        if not _is_alt(cfg, host):
            facts["skipped_hosts"].append(host)
            ctx.log.warn("ntp: клиент %s — не ALT, пропущен", host)
            continue
        srv_ip = _isp_ip_for_client(cfg, host)
        facts.setdefault("client_servers", {})[host] = srv_ip
        _install(ctx, host, ["chrony"])
        _apply_host(ctx, cfg, host, _client_conf(cfg, host, srv_ip), facts,
                    "клиент -> %s (iburst prefer)" % srv_ip)

    try:
        ctx.mark(STEP, srv)
        for host in facts["notes"]:
            ctx.mark(STEP, host)
    except Exception:
        pass
    _report(ctx, facts)
    return facts


def _report(ctx, facts):
    lines = [
        "Сервер: %s (stratum %d), upstream: %s%s"
        % (facts["server"], facts["stratum"], ", ".join(facts["upstream"]),
           " (pool)" if facts["upstream_pool"] else ""),
        "Allow-сети: %s" % ", ".join("%s=%s" % (n, c) for n, c in facts["allow_nets"]),
    ]
    for host, note in sorted(facts["notes"].items()):
        lines.append("%s: %s -> %s" % (host, note, facts["paths"].get(host)))
        for ln in facts["conf"].get(host, [])[:10]:
            lines.append("    " + ln)
    if facts["skipped_hosts"]:
        lines.append("Пропущено (не ALT): %s" % ", ".join(facts["skipped_hosts"]))
    try:
        ctx.report.add(STEP, TITLE.format(**facts), lines)
        ctx.report.fact("ntp.server", facts["server"])
        ctx.report.fact("ntp.stratum", str(facts["stratum"]))
        ctx.report.fact("ntp.upstream", ", ".join(facts["upstream"]))
        ctx.report.fact("ntp.allow", ", ".join(c for _, c in facts["allow_nets"]))
        ctx.report.fact("ntp.clients", "; ".join(
            "%s -> %s" % (h, (facts.get("client_servers") or {}).get(h, "?"))
            for h in facts["clients"] if h not in facts["skipped_hosts"]))
        ctx.report.fact("ntp.paths", "; ".join(sorted(set(facts["paths"].values()))))
    except Exception:
        pass


def check(ctx):
    """Проверки: chronyd активен, udp/123, local stratum, наличие источника у клиентов."""
    cfg = ctx.cfg
    if not C.get(cfg, "ntp.enabled", True):
        return [("ntp", True, "отключён в конфиге")]

    srv = C.get(cfg, "ntp.server", "isp")
    stratum = int(C.get(cfg, "ntp.stratum", 5) or 5)
    clients = [c for c in (C.get(cfg, "ntp.clients", []) or []) if c != srv]
    out = []

    if not _is_alt(cfg, srv):
        return [("ntp: сервер %s не ALT — chrony неприменим" % srv, True, "пропущено")]

    res = ctx.run(srv, "systemctl is-active chronyd", name="ntp-check-srv-svc")
    out.append(("ntp: chronyd активен на %s" % srv, res.rc == 0, res.out.strip()))

    res = ctx.run(srv, "ss -lun 2>/dev/null | grep -q ':123 '", name="ntp-check-port")
    out.append(("ntp: сервер слушает udp/123", res.rc == 0, res.out.strip()))

    res = ctx.run(srv, "grep -q %s /etc/chrony.conf" % q("local stratum %d" % stratum),
                  name="ntp-check-stratum")
    out.append(("ntp: local stratum %d в /etc/chrony.conf" % stratum, res.rc == 0,
                res.out.strip()))

    for name, cidr in _allow_nets(cfg):
        res = ctx.run(srv, "grep -q %s /etc/chrony.conf" % q("allow %s" % cidr),
                      name="ntp-check-allow")
        out.append(("ntp: allow %s (%s)" % (cidr, name), res.rc == 0, res.out.strip()))

    res = ctx.run(srv, "chronyc tracking >/dev/null 2>&1", name="ntp-check-tracking")
    out.append(("ntp: chronyc tracking отвечает", res.rc == 0, res.out.strip()))

    for host in clients:
        if not _is_alt(cfg, host):
            out.append(("ntp: клиент %s не ALT — пропущен" % host, True, "пропущено"))
            continue
        srv_ip = _isp_ip_for_client(cfg, host)
        res = ctx.run(host, "systemctl is-active chronyd", name="ntp-check-cli-svc")
        out.append(("ntp: chronyd активен на %s" % host, res.rc == 0, res.out.strip()))
        res = ctx.run(host, "chronyc sources 2>/dev/null | grep -q %s" % q(srv_ip),
                      name="ntp-check-cli-source")
        out.append(("ntp: %s синхронизируется с %s" % (host, srv_ip), res.rc == 0,
                    res.out.strip()))
        res = ctx.run(host, "chronyc tracking 2>/dev/null | grep -qi stratum",
                      name="ntp-check-cli-tracking")
        out.append(("ntp: chronyc tracking на %s" % host, res.rc == 0, res.out.strip()))

    for name, ok, detail in out:
        try:
            ctx.check(name, ok, detail)
        except Exception:
            pass
    return out