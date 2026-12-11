"""NFS-сервер на HQ-SRV и клиент на HQ-CLI — пункт задания «NFS-ресурс /raid/nfs для HQ-CLI».

Что делает модуль:
* на cfg['nfs']['server'] (HQ-SRV) ставит nfs-server (и nfs-client для showmount);
* экспорт cfg['nfs']['export'] (/raid/nfs) только для подсети
  cfg['net'][cfg['nfs']['client_net']]['cidr'] с опциями cfg['nfs']['options'],
  режим доступа — cfg['nfs']['mode']; применяется через exportfs -ra;
* на cfg['nfs']['client'] (HQ-CLI) — автомонтирование в cfg['nfs']['mountpoint']:
    - 'fstab'   — строка в /etc/fstab с _netdev+auto;
    - 'autofs'  — /etc/auto.master.d/ + map-файл (+ systemd autofs);
* автозапуск nfs-server/nfs-client, проверка showmount -e и mount.

Все адреса/подсети берутся из ctx.cfg через core.config.get.
Платформа: ALT Linux (пакеты nfs-server / nfs-client / autofs).
"""
from __future__ import annotations

import ipaddress
import shlex

from core import config as C
from core.errors import StepError

STEP = "nfs"
TITLE = "NFS {export} ({cidr}) для {client}:{mountpoint}"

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


def _is_ip(v):
    v = str(v or "").strip()
    if v.count(".") != 3:
        return False
    return all(p.isdigit() and 0 <= int(p) <= 255 for p in v.split("."))


def _skip(ctx, *hosts):
    """Идемпотентность: проверяем маркеры (ctx.mark только пишет, done — читает)."""
    for host in hosts or (None,):
        try:
            if ctx.done(STEP, host):
                return True
        except Exception:
            pass
    return False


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
    raise StepError("nfs: не найден IP для %s" % host)


def _drop_lines(entries, key_index, value):
    """Фильтр строк конфига: убираем записи, где поле key_index == value."""
    out = []
    for ln in entries:
        f = ln.split()
        if len(f) > key_index and f[key_index] == value:
            continue
        out.append(ln)
    return out


def _client_cidr(cfg):
    net_name = C.get(cfg, "nfs.client_net", "hq_cli")
    net = C.get(cfg, "net." + net_name) or {}
    cidr = net.get("cidr")
    if not cidr:
        raise StepError("nfs: не задана сеть net.%s.cidr" % net_name)
    netobj = ipaddress.ip_network(cidr, strict=False)
    return net_name, str(netobj), netobj


def _export_options(cfg):
    opts = [o.strip() for o in str(C.get(cfg, "nfs.options", "rw,sync,no_subtree_check")
                                   or "").split(",") if o.strip()]
    mode = str(C.get(cfg, "nfs.mode", "rw") or "rw").strip()
    if mode and mode not in opts:
        opts.insert(0, mode)
    return ",".join(opts)


def _install(ctx, host, packages):
    lines = ["#!/bin/bash", "set -euo pipefail", 'MISSING=""']
    for pkg in packages:
        lines.append("if ! rpm -q --quiet %s >/dev/null 2>&1; then MISSING=\"$MISSING %s\"; fi"
                     % (q(pkg), q(pkg)))
    lines.append('echo "MISSING=$MISSING"')
    res = ctx.run(host, "\n".join(lines) + "\n", name="nfs-pkg-probe")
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
            raise StepError("nfs: не установились пакеты %s: %s" % (missing, inst.out.strip()))
    return missing


def _kv(res, key):
    for line in res.out.splitlines():
        line = line.strip()
        if line.startswith(key + "="):
            return line[len(key) + 1:].strip()
    return ""


def apply(ctx):
    cfg = ctx.cfg
    srv = C.get(cfg, "nfs.server", "hq-srv")
    cli = C.get(cfg, "nfs.client", "hq-cli")
    if not C.get(cfg, "nfs.enabled", True):
        ctx.log.info("nfs: отключён в конфиге (nfs.enabled=false)")
        return {"skipped": True, "reason": "nfs.enabled=false"}
    if _skip(ctx, srv, cli):
        ctx.log.info("nfs: маркер идемпотентности уже стоит — пропускаю")
        return {"skipped": True, "reason": "done-marker"}

    export = C.get(cfg, "nfs.export", "/raid/nfs")
    mp = C.get(cfg, "nfs.mountpoint", "/mnt/nfs")
    automount = str(C.get(cfg, "nfs.automount", "fstab") or "fstab").lower()
    if automount not in ("fstab", "autofs"):
        raise StepError("nfs: неизвестный automount %r (ожидалось fstab|autofs)" % automount)
    net_name, cidr, _ = _client_cidr(cfg)
    options = _export_options(cfg)
    srv_ip = C.get(cfg, "net.hq_srv.ips['%s']" % srv) or ""
    if not srv_ip:
        srv_ip = C.resolve_ip(cfg, "net.hq_srv.ips['%s']" % srv)
    if not _is_ip(srv_ip):
        srv_ip = _host_ip(cfg, srv)
    export_line = "%s %s(%s)" % (export, cidr, options)

    facts = {
        "server": srv, "client": cli, "export": export, "mountpoint": mp,
        "client_net": net_name, "cidr": cidr, "options": options,
        "automount": automount, "export_line": export_line, "server_ip": srv_ip,
        "paths": [], "client_conf": [], "server_conf": [],
    }
    ctx.step_msg("nfs: %s экспортирует %s -> %s (%s), клиент %s:%s (%s)"
                 % (srv, export, cidr, options, cli, mp, automount))

    # ---------------- сервер: экспорт -----------------------------------
    _install(ctx, srv, ["nfs-server", "nfs-client"])
    _install(ctx, cli, ["nfs-client"] if automount == "fstab" else ["nfs-client", "autofs"])

    cur = ctx.get(srv, "/etc/exports") or ""
    # сохраняем комментарии и чужие экспорты, обновляем только нашу строку
    lines = _drop_lines(cur.splitlines(), 0, export)
    lines.append(export_line)
    exports_body = "# /etc/exports (exam-deploy)\n" + "\n".join(lines) + "\n"
    ctx.put(srv, "/etc/exports", exports_body)
    facts["paths"].append("/etc/exports (%s)" % srv)
    facts["server_conf"] = exports_body.strip().splitlines()

    srv_script = (
        "#!/bin/bash\n"
        "set -euo pipefail\n"
        + PICK_SVC +
        "mkdir -p %s\n" % q(export) +
        "SVC=$(pick_service nfs-server nfs-serverd nfs)\n"
        "systemctl enable \"$SVC\" >/dev/null 2>&1 || true\n"
        "systemctl restart \"$SVC\"\n"
        "systemctl is-active \"$SVC\"\n"
        "RPC=$(pick_service rpcbind rpc-statd)\n"
        "systemctl enable \"$RPC\" >/dev/null 2>&1 || true\n"
        "systemctl restart \"$RPC\" >/dev/null 2>&1 || true\n"
        "exportfs -ra\n"
        "exportfs -v\n"
        "showmount -e 127.0.0.1\n"
    )
    res = ctx.run(srv, srv_script, name="nfs-server-apply")
    if res.rc != 0:
        raise StepError("nfs: сервер %s не поднялся: %s" % (srv, res.out.strip()))
    facts["showmount"] = [ln for ln in res.out.splitlines() if ln.strip()]
    facts["service"] = "nfs-server"

    # ---------------- клиент: автомонтирование --------------------------
    cli_lines = []
    if automount == "fstab":
        cur = ctx.get(cli, "/etc/fstab") or ""
        keep = _drop_lines(cur.splitlines(), 1, mp)
        nfs_opts = str(C.get(cfg, "nfs.fstab_opts", "_netdev,auto") or "_netdev,auto")
        fstab_line = "%s:%s %s nfs4 %s 0 0" % (srv_ip, export, mp, nfs_opts)
        keep.append(fstab_line)
        ctx.put(cli, "/etc/fstab",
                "# /etc/fstab (exam-deploy)\n" + "\n".join(keep) + "\n")
        facts["paths"].append("/etc/fstab (%s)" % cli)
        facts["client_conf"] = [fstab_line]
    else:
        master = "/etc/auto.master.d/exam-deploy.nfs.autofs"
        automap = "/etc/auto.exam-deploy.nfs"
        ctx.put(cli, master, "# exam-deploy: автомонтирование NFS\n%s %s\n" % (mp, automap))
        ctx.put(cli, automap,
                "# exam-deploy: NFS-ресурс %s:%s\n* -fstype=nfs4,%s %s:%s\n"
                % (srv_ip, export, options, srv_ip, export))
        facts["paths"].append("%s, %s (%s)" % (master, automap, cli))
        facts["client_conf"] = ["%s %s" % (mp, automap),
                                "* -fstype=nfs4,%s %s:%s" % (options, srv_ip, export)]

    if automount == "fstab":
        cli_script = (
            "#!/bin/bash\n"
            "set -euo pipefail\n"
            + PICK_SVC +
            "mkdir -p %s\n" % q(mp) +
            "mount %s 2>/dev/null || mount -a || true\n" % q(mp) +
            "mountpoint -q %s || mount -a\n" % q(mp) +
            "mount | grep %s || true\n" % q(mp)
        )
    else:
        cli_script = (
            "#!/bin/bash\n"
            "set -euo pipefail\n"
            + PICK_SVC +
            "mkdir -p %s\n" % q(mp) +
            "SVC=$(pick_service autofs)\n"
            "systemctl enable %s >/dev/null 2>&1 || true\n"
            "systemctl restart %s\n"
            "systemctl is-active %s\n"
            "sleep 2\n"
            "ls -la %s\n"
            % (q("autofs"), q("autofs"), q("autofs"), q(mp))
        )
    res = ctx.run(cli, cli_script, name="nfs-client-apply")
    if res.rc != 0:
        raise StepError("nfs: клиент %s не смонтировал %s: %s" % (cli, mp, res.out.strip()))
    facts["client_out"] = [ln for ln in res.out.splitlines() if ln.strip()]

    try:
        ctx.mark(STEP, srv)
        ctx.mark(STEP, cli)
    except Exception:
        pass
    _report(ctx, facts)
    return facts


def _report(ctx, facts):
    lines = [
        "Сервер: %s -> экспорт %s для %s (%s), опции %s"
        % (facts["server"], facts["export"], facts["client_net"], facts["cidr"],
           facts["options"]),
        "Строка экспорта: %s" % facts["export_line"],
        "Сервис: %s (nfs-server)" % facts["service"],
        "Клиент: %s, точка %s, способ: %s" % (facts["client"], facts["mountpoint"],
                                              facts["automount"]),
    ]
    for ln in facts["client_conf"]:
        lines.append("  " + ln)
    for ln in facts.get("client_out", [])[:6]:
        lines.append("  клиент: " + ln)
    for ln in facts.get("showmount", [])[:8]:
        lines.append("  showmount: " + ln)
    try:
        ctx.report.add(STEP, TITLE.format(**facts), lines)
        ctx.report.fact("nfs.export_line", facts["export_line"])
        ctx.report.fact("nfs.cidr", facts["cidr"])
        ctx.report.fact("nfs.options", facts["options"])
        ctx.report.fact("nfs.client", "%s:%s (%s)" % (facts["client"], facts["mountpoint"],
                                                     facts["automount"]))
        ctx.report.fact("nfs.paths", "; ".join(facts["paths"]))
    except Exception:
        pass


def check(ctx):
    """Проверки: systemctl is-active, exportfs/showmount -e, mount на клиенте."""
    cfg = ctx.cfg
    if not C.get(cfg, "nfs.enabled", True):
        return [("nfs", True, "отключён в конфиге")]

    srv = C.get(cfg, "nfs.server", "hq-srv")
    cli = C.get(cfg, "nfs.client", "hq-cli")
    export = C.get(cfg, "nfs.export", "/raid/nfs")
    mp = C.get(cfg, "nfs.mountpoint", "/mnt/nfs")
    automount = str(C.get(cfg, "nfs.automount", "fstab") or "fstab").lower()
    net_name, cidr, _ = _client_cidr(cfg)
    options = _export_options(cfg)
    srv_ip = C.get(cfg, "net.hq_srv.ips['%s']" % srv) or _host_ip(cfg, srv)

    out = []

    res = ctx.run(srv, "systemctl is-active nfs-server 2>/dev/null || systemctl is-active nfs 2>/dev/null",
                  name="nfs-check-srv-svc")
    out.append(("nfs: сервис nfs-server активен на %s" % srv, res.rc == 0, res.out.strip()))

    res = ctx.run(srv, "exportfs | grep -q %s" % q(export), name="nfs-check-exportfs")
    out.append(("nfs: exportfs показывает %s" % export, res.rc == 0, res.out.strip()))

    res = ctx.run(srv, "exportfs -v | grep -E %s" % q("%s +%s" % (export, cidr)),
                  name="nfs-check-export-options")
    out.append(("nfs: экспорт %s для %s (%s)" % (export, cidr, options),
                res.rc == 0, res.out.strip()))

    res = ctx.run(srv, "showmount -e 127.0.0.1 | grep -q %s" % q(export),
                  name="nfs-check-showmount")
    out.append(("nfs: showmount -e отдаёт %s" % export, res.rc == 0, res.out.strip()))

    res = ctx.run(cli, "mountpoint -q %s && ls %s" % (q(mp), q(mp)), name="nfs-check-mount")
    out.append(("nfs: клиент %s смонтировал %s" % (cli, mp), res.rc == 0,
                res.out.strip() or "ресурс пуст (это норма)"))

    res = ctx.run(cli, "mount | grep %s" % q(mp), name="nfs-check-mount-table")
    out.append(("nfs: строка в таблице монтирования", res.rc == 0, res.out.strip()))

    if automount == "fstab":
        res = ctx.run(cli, "grep -E '^%s:%s +%s +nfs' %s"
                      % (srv_ip.replace(".", "\\."), export, mp, q("/etc/fstab")),
                      name="nfs-check-fstab")
        out.append(("nfs: в /etc/fstab клиента есть %s:%s" % (srv_ip, export),
                    res.rc == 0, res.out.strip()))

    for name, ok, detail in out:
        try:
            ctx.check(name, ok, detail)
        except Exception:
            pass
    return out