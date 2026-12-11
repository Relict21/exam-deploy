"""Платформа: кластер Альт Виртуализации / Proxmox VE и развёртывание ВМ.

Структура шага apply(ctx):
  1) кластер из трёх нод: pvecm create на первой ноде, pvecm add на остальных
     (идемпотентно: состояние берём из pvecm status / /etc/pve/corosync.conf);
  2) VLAN-aware мост (platform.proxmox.bridge, по умолчанию vmbr0) на всех нодах —
     теги 100/200/999 доезжают до ВМ как tag=<vlan> в net0..netN;
  3) ВМ для устройств из core.config.HOSTS: qm create + qm set + qm start;
     распределение по нодам round-robin с учётом загрузки
     (pvesh get /nodes/<нода>/status);
  4) ожидание доступности ВМ: qm agent <vmid> ping + TCP-проверка SSH с ноды.

Все адреса/имена/пароли/порты берутся из ctx.cfg через core.config.get.
HTTP API не используется: работаем CLI (qm/pvesh/pvecm) непосредственно на ноде,
доступ — по SSH (access.kind == 'ssh'/'pve').
Устройства с ОС не-alt (например eltex-esr) — реальное железо, ВМ для них не создаём.
"""
from __future__ import annotations

import ipaddress
import json
import re
import shlex
import time

from core import config as C
from core.errors import StepError
from core.shell import DryShell, make_shell


# ------------------------------------------------------------------ мелкие утилиты

def _log(ctx, msg, level="info"):
    fn = getattr(getattr(ctx, "log", None), level, None)
    if callable(fn):
        fn(msg)


def _report(ctx, step, title, lines):
    rep = getattr(ctx, "report", None)
    add = getattr(rep, "add", None)
    if callable(add):
        try:
            add(step, title, lines)
        except Exception as exc:  # движок может не принимать такой вызов — не критично
            _log(ctx, "report.add не принял раздел: " + str(exc), "debug")


def _q(cmd):
    """Экранирование для POSIX-команды, которую мы гоним на ноду."""
    return " ".join(shlex.quote(a) for a in cmd)


def _pve(cfg, path, default=None):
    return C.get(cfg, "platform.proxmox." + path, default)


def _nets(cfg):
    return C.get(cfg, "net", {}) or {}


def _mask(cidr):
    try:
        return str(ipaddress.ip_network(str(cidr), strict=False).netmask)
    except ValueError:
        return "255.255.255.0"


def _wildcard(cidr):
    try:
        net = ipaddress.ip_network(str(cidr), strict=False)
        return str(net.hostmask)
    except ValueError:
        return "0.0.0.255"


def _network_addr(cidr):
    try:
        return str(ipaddress.ip_network(str(cidr), strict=False).network_address)
    except ValueError:
        return str(cidr).split("/")[0]


def _iface_index(iface):
    m = re.search(r"(\d+)$", str(iface or ""))
    return int(m.group(1)) if m else 999


# ------------------------------------------------------------------ доступ к нодам

def _access(cfg):
    return C.get(cfg, "platform.access", {}) or {}


def _cluster_nodes(cfg):
    """Ноды кластера из platform.proxmox.cluster.nodes: [{name, host}]."""
    nodes = []
    for raw in (C.get(cfg, "platform.proxmox.cluster.nodes", []) or []):
        if not isinstance(raw, dict) or not raw.get("name"):
            continue
        nodes.append({"name": str(raw["name"]),
                      "host": str(raw.get("host") or raw["name"])})
    if not nodes:
        raise StepError("Не заданы ноды кластера: platform.proxmox.cluster.nodes")
    return nodes


def _node_spec(cfg, node):
    """Спека доступа к ноде: явный platform.access[<нода>], иначе дефолт из конфига."""
    acc = _access(cfg)
    spec = dict(acc.get(node["name"]) or acc.get(node["host"]) or {})
    kind = str(spec.get("kind") or "pve").lower()
    if kind not in ("ssh", "pve", "local"):
        kind = "pve"
    spec["kind"] = kind
    spec["host"] = spec.get("host") or node["host"]
    spec["user"] = spec.get("user") or _pve(cfg, "ssh_user", "root") or "root"
    if not spec.get("password"):
        pw = C.get(cfg, "platform.proxmox.auth.password", "") or ""
        if pw:
            spec["password"] = pw
    if not spec.get("port"):
        spec["port"] = int(_pve(cfg, "ssh_port", 22) or 22)
    return spec


class _NodeShell:
    """Обёртка Shell ноды: все команды проходят через ctx, поэтому в --dry-run
    они видны в build/scripts/<нода>-*.sh (можно проверить перед экзаменом)."""

    def __init__(self, ctx, shell, node):
        self._ctx, self._shell, self._node = ctx, shell, node
        self.user = getattr(shell, "user", "root")
        self.name = node["name"]

    def run(self, cmd, timeout=900):
        return self._ctx.cmd_on(self._shell, cmd, timeout=timeout)

    def run_script(self, body, sudo=True, timeout=900):
        return self._ctx.run_on(self._shell, body, name="pve", sudo=sudo, timeout=timeout)

    def put(self, path, content, mode=0o644):
        return self._ctx.put_on(self._shell, path, content, mode)

    def __getattr__(self, item):
        return getattr(self._shell, item)


def _node_shell(ctx, cfg, node):
    """Shell ноды: сначала ctx.shell(<нода>) — движок сам возьмёт access."""
    name = node["name"]
    if ctx.dry:
        return _NodeShell(ctx, DryShell(name, log=ctx.log), node)
    maker = getattr(ctx, "shell", None)
    shell = None
    if callable(maker):
        try:
            shell = maker(name)
        except Exception as exc:
            _log(ctx, "[" + name + "] ctx.shell недоступен (" + str(exc)
                + "), собираю Shell напрямую", "debug")
            shell = None
    if shell is None:
        shell = make_shell(_node_spec(cfg, node), name=name, log=ctx.log)
    return _NodeShell(ctx, shell, node)


def _is_dry(sh):
    return str(getattr(sh, "kind", "")) == "dry"


def _run(sh, body, timeout=900):
    """Скрипт на ноду: под sudo, если пользователь не root (на PVE обычно root)."""
    sudo = str(getattr(sh, "user", "") or "root") != "root"
    return sh.run_script(body, sudo=sudo, timeout=timeout)


def _reachable(sh):
    if _is_dry(sh):
        return True
    return sh.run("pvenodeversion 2>&1 || true").rc == 0


# ------------------------------------------------------------------ кластер

def _cluster_name(cfg):
    return str(C.get(cfg, "platform.proxmox.cluster.name", "exam-cluster")
               or "exam-cluster")


def _link0_cidr(cfg):
    return str(C.get(cfg, "platform.proxmox.cluster.link0", "") or "")


def _link0_addr(cfg, node):
    """Адрес ноды в сети межнодовой связи link0 (для ring0/link0 пvecm)."""
    host = str(node.get("host") or "")
    cidr = _link0_cidr(cfg)
    if cidr:
        try:
            net = ipaddress.ip_network(cidr, strict=False)
            addr = ipaddress.ip_address(host)
            if addr in net:
                return host
        except ValueError:
            pass
    return host


def _cluster_state(sh):
    """-> (кластер создан: bool, имя кластера: str)."""
    res = sh.run("pvecm status 2>&1 || true")
    if res.rc == 0:
        for line in res.out.splitlines():
            m = re.match(r"\s*(?:Cluster name|Name)\s*:\s*(\S+)", line)
            if m:
                return True, m.group(1)
        return True, ""
    res = sh.run("grep -m1 -i " + shlex.quote("name:")
                 + " /etc/pve/corosync.conf 2>/dev/null || true")
    if res.out.strip():
        parts = res.out.split(":", 1)
        return True, (parts[1].strip() if len(parts) == 2 else "")
    return False, ""


def _cluster_members(sh):
    """Список нод, уже входящих в кластер (pvecm nodes)."""
    res = sh.run("pvecm nodes 2>&1 || true")
    return set(l.strip().split()[0] for l in res.out.splitlines() if l.strip())


def _pvecm_create(sh, name, addr):
    """pvecm create: имя опции ring0/link0 отличается между версиями — пробуем по очереди."""
    attempts = []
    if addr:
        attempts.append(["pvecm", "create", name, "--link0", addr])
        attempts.append(["pvecm", "create", name, "--ring0_addr", addr])
    attempts.append(["pvecm", "create", name])
    last = ""
    for argv in attempts:
        res = sh.run(_q(argv) + " 2>&1")
        last = res.out
        if res.rc == 0:
            return res.out
        low = last.lower()
        if ("unknown option" in low or "unrecognized option" in low
                or "invalid option" in low):
            continue  # опция не поддержана — пробуем следующий вариант
        break
    raise StepError("pvecm create не удался: " + last[:400])


def _pvecm_add(sh, primary_host, addr):
    """pvecm add <нода>: тащим конфигурацию corosync с первой ноды."""
    argv = ["pvecm", "add", primary_host]
    if addr:
        argv += ["--link0", addr]
    res = sh.run(_q(argv) + " 2>&1")
    if res.rc == 0:
        return res.out
    res = sh.run(_q(["pvecm", "add", primary_host]) + " 2>&1")
    if res.rc == 0:
        return res.out
    raise StepError(
        "pvecm add " + primary_host + " не удался: " + res.out[:400]
        + " | проверьте доверие root@SSH между нодами (pvecm add копирует corosync.conf по SSH)")


def _apply_cluster(ctx, cfg, nodes, sh_by_node, lines):
    name = _cluster_name(cfg)
    create = bool(C.get(cfg, "platform.proxmox.cluster.create", True))
    join = bool(C.get(cfg, "platform.proxmox.cluster.join", True))
    primary = nodes[0]
    psh = sh_by_node[primary["name"]]

    exists, cur = _cluster_state(psh)
    if exists:
        lines.append("Кластер уже создан (name=" + (cur or "?")
                     + ") — pvecm create пропущен")
    elif create:
        addr = _link0_addr(cfg, primary)
        _pvecm_create(psh, name, addr)
        lines.append("Создан кластер: pvecm create " + name
                     + " (link0 " + (addr or "auto") + ")")
        exists = True
    else:
        lines.append("cluster.create=false — кластер не создавали")

    if join and exists and len(nodes) > 1:
        for node in nodes[1:]:
            members = _cluster_members(psh)
            if node["name"] in members:
                lines.append(node["name"] + " уже в кластере — pvecm add пропущен")
                continue
            _pvecm_add(sh_by_node[node["name"]], primary["host"],
                       _link0_addr(cfg, node))
            lines.append(node["name"] + " добавлена в кластер: pvecm add "
                         + primary["host"])
    elif join and not exists:
        lines.append("cluster.join=true, но кластера нет — добавлять ноды некуда")


# ------------------------------------------------------------------ VLAN-aware мост

def _interfaces_file(cfg, bridge):
    base = str(C.get(cfg, "platform.proxmox.interfaces_file",
                     "/etc/network/interfaces.d") or "/etc/network/interfaces.d")
    return base.rstrip("/") + "/" + bridge


def _bridge_body(bridge, ports, vlan_aware, vids, comment):
    lines = [
        "# " + comment,
        "# exam-deploy: VLAN-aware мост для ВМ (теги доезжают до netN ВМ)",
        "auto " + bridge,
        "iface " + bridge + " inet manual",
        "\tbridge-ports " + (ports or "none"),
        "\tbridge-stp off",
        "\tbridge-fd 0",
    ]
    if vlan_aware:
        lines.append("\tbridge-vlan-aware yes")
        lines.append("\tbridge-vids " + str(vids))
    return "\n".join(lines) + "\n"


def _apply_bridge(sh, cfg, bridge, lines, node_name):
    """Идемпотентно: пишем /etc/network/interfaces.d/<bridge> и перезагружаем сеть."""
    path = _interfaces_file(cfg, bridge)
    ports = C.get(cfg, "platform.proxmox.bridge_ports", "")
    if isinstance(ports, (list, tuple)):
        ports = " ".join(str(p) for p in ports)
    vlan_aware = bool(C.get(cfg, "platform.proxmox.vlan_aware", True))
    vids = C.get(cfg, "platform.proxmox.vids", "2-4094") or "2-4094"
    body = _bridge_body(bridge, str(ports or ""), vlan_aware, vids,
                        node_name + ": " + bridge)

    cur = sh.run("cat " + shlex.quote(path) + " 2>/dev/null || true").out
    if body.strip() and body.strip() in cur:
        lines.append(node_name + ": " + bridge + " уже VLAN-aware (vids "
                     + str(vids) + ") — без изменений")
        return False
    put = sh.put(path, body, mode=0o644)
    if put.rc != 0:
        raise StepError("Не удалось записать " + path + ": " + put.out[:300])
    sh.run("ifreload -a 2>&1 || systemctl restart networking 2>&1 || true")
    lines.append(node_name + ": " + bridge + " VLAN-aware=" + str(vlan_aware)
                 + " ports=" + (str(ports) or "none") + " vids=" + str(vids)
                 + " — конфиг обновлён, ifreload выполнен")
    return True


# ------------------------------------------------------------------ сетевые модели ВМ

def _guest_net_groups(cfg, host):
    """Сети устройства, сгруппированные по имени интерфейса из конфига.

    Один NIC ВМ = один интерфейс ОС. Если через один интерфейс идут несколько
    сетей (hq-rtr: eth1 -> VLAN 100/200/999), NIC делаем транком без тега:
    VLAN-сабинтерфейсы строит ОС (etcnet), теги расставляет она.
    """
    groups = []
    index = {}
    for name, net in _nets(cfg).items():
        ips = net.get("ips") or {}
        if host not in ips:
            continue
        iface = (net.get("iface") or {}).get(host) or ""
        if not iface or str(iface).startswith("tun"):
            continue  # туннельные интерфейсы создаёт ОС, не PVE
        vlan = int(net.get("vlan") or 0)
        if iface in index:
            groups[index[iface]]["vlans"].append(vlan)
        else:
            index[iface] = len(groups)
            groups.append({"iface": iface, "nets": [name], "vlans": [vlan]})
    groups.sort(key=lambda g: _iface_index(g["iface"]))
    return groups


def _uplink_iface(cfg, host, groups):
    """Uplink-интерфейс (DHCP, без тега): ISP выходит в Интернет отдельным портом."""
    own = C.get(cfg, "platform.proxmox.uplink_iface", {}) or {}
    if isinstance(own, str) and own:
        return own
    if host in (own or {}):
        return str(own[host])
    if host != "isp":
        return ""
    used = set(g["iface"] for g in groups)
    idx = 0
    while ("eth" + str(idx)) in used:
        idx += 1
    return "eth" + str(idx)


def _group_tag(group):
    """Тег VLAN для NIC: только если через интерфейс идёт ровно одна сеть с тегом."""
    vlans = set(group["vlans"])
    if len(group["nets"]) == 1 and len(vlans) == 1:
        return vlans.pop()
    return 0  # транк — теги расставляет ОС


def _vm_nets(cfg, host, bridge):
    """Строки net0..netN для qm create/set: virtio + bridge [+ tag=VLAN]."""
    groups = _guest_net_groups(cfg, host)
    entries = []
    uplink = _uplink_iface(cfg, host, groups)
    if uplink:
        entries.append((uplink, 0, ["uplink"]))
    for group in groups:
        entries.append((group["iface"], _group_tag(group), group["nets"]))
    out = []
    for idx, (_iface, vlan, _names) in enumerate(entries):
        opts = ["virtio", "bridge=" + bridge]
        if vlan:
            opts.append("tag=" + str(vlan))
        out.append("net" + str(idx) + "=" + ",".join(opts))
    return out


def _guest_ip(cfg, host):
    """Любой адрес устройства из конфига — нужен для TCP-проверки SSH с ноды."""
    for _name, net in _nets(cfg).items():
        ips = net.get("ips") or {}
        if host in ips and ips[host]:
            return str(ips[host])
    return ""


def _iso_vol(cfg, host):
    """ISO-том ВМ: только volume id (storage:iso/file); URL не монтируем —
    ВМ поднялась бы без установочного образа, поэтому URL молча игнорируем."""
    isos = C.get(cfg, "platform.proxmox.iso", {}) or {}
    vol = str(isos.get(host) or "")
    if not vol or vol.startswith(("http://", "https://", "ftp://")):
        return ""
    return vol


# ------------------------------------------------------------------ параметры ВМ

def _vm_params(cfg):
    vm = C.get(cfg, "platform.proxmox.vm", {}) or {}
    return {
        "cores": int(vm.get("cores", 2) or 2),
        "memory": int(vm.get("memory", 2048) or 2048),
        "disk_gb": int(vm.get("disk_gb", 32) or 32),
        "cpu": str(vm.get("cpu", "host") or "host"),
        "scsihw": str(vm.get("scsihw", "virtio-scsi-pci") or "virtio-scsi-pci"),
        "onboot": bool(vm.get("onboot", True)),
        "agent": bool(vm.get("agent", True)),
        "balloon": bool(vm.get("balloon", False)),
        "start": bool(vm.get("start_after_create", True)),
        "ostype": str(vm.get("ostype", "l26") or "l26"),
        "vga": str(vm.get("vga", "std") or "std"),
    }


def _iso_full(vol, iso_storage):
    vol = str(vol)
    if ":" in vol:
        return vol
    return iso_storage + ":" + vol


def _qm_create_argv(vmid, host, params, nets, storage, iso_full):
    argv = ["qm", "create", str(vmid), "--name", host,
            "--cores", str(params["cores"]),
            "--memory", str(params["memory"]),
            "--scsihw", params["scsihw"],
            "--scsi0", storage + ":" + str(params["disk_gb"]),
            "--cpu", params["cpu"],
            "--ostype", params["ostype"],
            "--vga", params["vga"],
            "--serial0", "socket"]
    if params["onboot"]:
        argv += ["--onboot", "1"]
    if params["agent"]:
        argv += ["--agent", "1"]
    # balloon=0 выключает ballooning (в конфиге vm.balloon=false)
    argv += ["--balloon", str(params["memory"]) if params["balloon"] else "0"]
    argv += list(nets)
    if iso_full:
        argv += ["--ide2", iso_full + ",media=cdrom", "--boot", "order=scsi0;ide2"]
    else:
        argv += ["--boot", "order=scsi0"]
    return argv


def _qm_set_argv(vmid, nets, iso_full):
    argv = ["qm", "set", str(vmid)] + list(nets)
    if iso_full:
        argv += ["--ide2", iso_full + ",media=cdrom", "--boot", "order=scsi0;ide2"]
    return argv


def _vm_exists(sh, vmid):
    if _is_dry(sh):
        return False
    return sh.run("qm status " + str(vmid) + " >/dev/null 2>&1 && echo yes || true").out.strip() == "yes"


def _vm_running(sh, vmid):
    return "running" in sh.run("qm status " + str(vmid) + " 2>/dev/null || true").out


# ------------------------------------------------------------------ загрузка и выбор ноды

def _node_load(sh, name):
    """Загрузка ноды из pvesh get /nodes/<нода>/status (CLI ноды, без HTTP API).

    Возвращает 0..1 или None, если нода не отвечает/не отдаёт JSON.
    """
    if _is_dry(sh):
        return None
    res = sh.run("pvesh get /nodes/" + shlex.quote(name)
                 + "/status --output-format json 2>/dev/null")
    try:
        data = json.loads(res.out)
    except Exception:
        data = None
    if isinstance(data, dict):
        load = 0.0
        cpu = data.get("cpu")
        if isinstance(cpu, (int, float)):
            load += 0.6 * float(cpu)
        mem = data.get("memory") or {}
        used, total = mem.get("used"), mem.get("total")
        if isinstance(used, (int, float)) and isinstance(total, (int, float)) and total:
            load += 0.4 * (float(used) / float(total))
        return load
    # запасной вариант: количество запущенных ВМ через pvesh get /nodes/<нода>/qemu
    q = sh.run("pvesh get /nodes/" + shlex.quote(name)
               + "/qemu --output-format json 2>/dev/null")
    try:
        vms = json.loads(q.out)
        running = sum(1 for v in vms if isinstance(v, dict) and v.get("status") == "running")
        return 0.05 * float(running)
    except Exception:
        return None


def _select_node(nodes, loads, rot, threshold=1.25):
    """round-robin с учётом загрузки.

    Обходим ноды по кругу, начиная с rot, и берём первую, у которой загрузка
    не выше средней*threshold; если все тяжёлые — берём наименее загруженную.
    """
    known = [i for i in range(len(nodes)) if loads.get(i) is not None]
    if not known:
        return rot % len(nodes), rot + 1
    avg = sum(loads[i] for i in known) / float(len(known))
    for step in range(len(nodes)):
        idx = (rot + step) % len(nodes)
        if loads.get(idx) is not None and loads[idx] <= avg * threshold:
            return idx, rot + 1
    return min(known, key=lambda i: loads[i]), rot + 1


def _used_vmids(sh_by_node):
    """Занятые vmid по кластеру (pvesh get /cluster/resources --type vm)."""
    out = set()
    for _name, sh in sh_by_node.items():
        if _is_dry(sh):
            continue
        res = sh.run("pvesh get /cluster/resources --type vm "
                     "--output-format json 2>/dev/null")
        try:
            data = json.loads(res.out)
            for vm in data:
                if isinstance(vm, dict) and str(vm.get("vmid", "")).isdigit():
                    out.add(int(vm["vmid"]))
        except Exception:
            for line in sh.run("qm list 2>/dev/null || true").out.splitlines()[2:]:
                parts = line.split()
                if parts and parts[0].isdigit():
                    out.add(int(parts[0]))
    return out


def _next_vmid(used, base):
    v = int(base)
    while v in used:
        v += 1
    return v


# ------------------------------------------------------------------ ожидание ВМ

def _wait_vm(ctx, cfg, sh, vmid, host, lines):
    """Ждём доступности ВМ: qm agent ping + TCP-проверка SSH (22 и global.ssh_port)."""
    timeout = int(C.get(cfg, "platform.proxmox.wait_ssh", 300) or 300)
    ip = _guest_ip(cfg, host)
    ports = [22, int(C.get(cfg, "global.ssh_port", 22) or 22)]
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _vm_running(sh, vmid):
            sh.run("qm start " + str(vmid) + " 2>&1 || true")
        agent = sh.run("qm agent " + str(vmid) + " ping 2>&1 || true")
        agent_ok = agent.rc == 0
        tcp_ok = False
        if ip:
            for port in ports:
                probe = "exec 3<>/dev/tcp/" + ip + "/" + str(port) + " && echo SSH-READY"
                res = sh.run("timeout 5 bash -c " + shlex.quote(probe) + " 2>&1 || true")
                if "SSH-READY" in res.out:
                    tcp_ok = True
                    break
        dev_ok = _guest_ssh(ctx, cfg, host)
        if agent_ok or tcp_ok or dev_ok:
            lines.append(host + ": ВМ отвечает (agent=" + str(agent_ok)
                         + " tcp=" + str(tcp_ok) + " ssh=" + str(dev_ok) + ")")
            return True
        time.sleep(5)
    lines.append(host + ": ВМ " + str(vmid) + " не ответила за " + str(timeout)
                 + " с (проверьте ISO/загрузку гостя)")
    return False


def _guest_ssh(ctx, cfg, host):
    """Дополнительно: живой SSH до самого устройства, если для него задан доступ."""
    spec = _access(cfg).get(host) or {}
    if not spec or ctx.dry:
        return False
    maker = getattr(ctx, "shell", None)
    if not callable(maker):
        return False
    try:
        return maker(host).run("true").rc == 0
    except Exception:
        return False


# ------------------------------------------------------------------ сам шаг

def _disabled(cfg):
    """Шаг выключен: enabled=false И ни одной ноды с доступом kind=pve/ssh/local."""
    if bool(C.get(cfg, "platform.proxmox.enabled", False)):
        return False
    for spec in (_access(cfg) or {}).values():
        if isinstance(spec, dict) and str(spec.get("kind", "")).lower() in ("pve",):
            return False
    return True


def apply(ctx) -> dict:
    cfg = ctx.cfg
    if _disabled(cfg):
        lines = ["platform.proxmox.enabled=false и в platform.access нет нод kind=pve "
                 "— шаг пропущен"]
        _log(ctx, lines[0], "warn")
        _report(ctx, "proxmox", "Proxmox VE — кластер и ВМ", lines)
        return {"ok": True, "skipped": True, "vms": {}, "nodes": [],
                "lines": lines, "config": "\n".join(lines)}

    nodes = _cluster_nodes(cfg)
    lines = ["Ноды кластера: " + ", ".join(n["name"] + "/" + n["host"] for n in nodes)]

    # --- 1. подключение к нодам
    sh_by_node = {}
    for node in nodes:
        sh_by_node[node["name"]] = _node_shell(ctx, cfg, node)
        if not _reachable(sh_by_node[node["name"]]):
            raise StepError("Нода " + node["name"] + " (" + node["host"]
                            + ") недоступна: qm/pvesh не отвечают")
        lines.append("Нода " + node["name"] + " (" + node["host"] + ") доступна")

    # --- 2. кластер
    _apply_cluster(ctx, cfg, nodes, sh_by_node, lines)

    # --- 3. VLAN-aware мост
    bridge = str(C.get(cfg, "platform.proxmox.bridge", "vmbr0") or "vmbr0")
    for node in nodes:
        _apply_bridge(sh_by_node[node["name"]], cfg, bridge, lines, node["name"])

    # --- 4. ВМ
    vms_out = dict(C.get(cfg, "platform.proxmox.vms", {}) or {})
    params = _vm_params(cfg)
    storage = str(C.get(cfg, "platform.proxmox.storage", "local") or "local")
    iso_storage = str(C.get(cfg, "platform.proxmox.iso_storage", "local") or "local")
    base = int(C.get(cfg, "platform.proxmox.vmid_start", 100) or 100)
    used = _used_vmids(sh_by_node)
    for info in vms_out.values():
        try:
            used.add(int(info["vmid"]))
        except Exception:
            pass
    loads = {}
    for idx, node in enumerate(nodes):
        loads[idx] = _node_load(sh_by_node[node["name"]], node["name"])
    rot = 0

    for host in C.HOSTS:
        os_name = str(C.host_os(cfg, host) or "")
        if not os_name.startswith("alt"):
            lines.append(host + ": ОС " + os_name
                         + " — реальное железо, ВМ не создаём")
            continue
        prev = vms_out.get(host) or {}
        prev_id, prev_node = prev.get("vmid"), prev.get("node")
        if prev_id and prev_node in sh_by_node and _vm_exists(sh_by_node[prev_node], prev_id):
            lines.append(host + ": ВМ " + str(prev_id) + " на " + str(prev_node)
                         + " уже существует — пропуск (идемпотентность)")
            continue

        idx, rot = _select_node(nodes, loads, rot)
        node = nodes[idx]
        sh = sh_by_node[node["name"]]
        vmid = _next_vmid(used, base)
        used.add(vmid)
        nets = _vm_nets(cfg, host, bridge)
        raw_iso = _iso_vol(cfg, host)
        iso_full = _iso_full(raw_iso, iso_storage) if raw_iso else ""

        if not ctx.dry:
            create_res = sh.run(_q(_qm_create_argv(vmid, host, params, nets,
                                                   storage, iso_full)) + " 2>&1")
            if create_res.rc != 0 and "already exists" not in create_res.out.lower():
                raise StepError("qm create " + host + " (vmid " + str(vmid)
                                + ") упал: " + create_res.out[:400])
            set_res = sh.run(_q(_qm_set_argv(vmid, nets, iso_full)) + " 2>&1")
            if set_res.rc != 0:
                raise StepError("qm set " + host + " (vmid " + str(vmid)
                                + ") упал: " + set_res.out[:400])
            if params["start"]:
                sh.run("qm start " + str(vmid) + " 2>&1 || true")
            ready = _wait_vm(ctx, cfg, sh, vmid, host, lines)
            if not ready and not _vm_running(sh, vmid):
                raise StepError("ВМ " + host + " (vmid " + str(vmid) + ") не запустилась")
        else:
            # dry-run: пишем те же команды в build/scripts — можно проверить заранее
            body = "\n".join([
                "#!/bin/bash",
                "set -euo pipefail",
                "# Proxmox: развёртывание " + host + " (vmid " + str(vmid)
                + ") на ноде " + node["name"],
                _q(_qm_create_argv(vmid, host, params, nets, storage, iso_full)) + " 2>&1",
                _q(_qm_set_argv(vmid, nets, iso_full)) + " 2>&1",
                ("qm start " + str(vmid) + " 2>&1 || true") if params["start"] else "",
                "qm status " + str(vmid) + " 2>&1",
            ]) + "\n"
            ctx.run_on(sh, body, name="vm-" + host)
            lines.append(host + ": [dry-run] qm create vmid=" + str(vmid)
                         + " node=" + node["name"] + " nets=" + ",".join(nets))

        info = {"vmid": vmid, "node": node["name"], "nets": nets,
                "status": "running" if params["start"] else "stopped"}
        if iso_full:
            info["iso"] = iso_full
        vms_out[host] = info
        lines.append(host + ": vmid=" + str(vmid) + " node=" + node["name"]
                     + " nets=" + ",".join(nets)
                     + ((" iso=" + iso_full) if iso_full else ""))

    # --- 5. фиксируем фактические vmid/node в конфиге
    C.set(cfg, "platform.proxmox.vms", vms_out)

    text = "\n".join(lines)
    _report(ctx, "proxmox", "Proxmox VE — кластер и ВМ", lines)
    return {"ok": True, "skipped": False,
            "vms": dict((k, dict(v)) for k, v in vms_out.items()),
            "nodes": [n["name"] for n in nodes],
            "lines": lines, "config": text}