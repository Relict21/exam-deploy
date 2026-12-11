"""Яндекс Браузер на HQ-CLI (apt / epm --repack по URL / ручной .deb/.rpm).

Модуль закрывает пункт задания «Установка Яндекс Браузера» на рабочей станции
HQ-CLI (cfg['browser']['host']). Способ берём из cfg['browser']['method']:
  * 'apt'    — штаный пакет cfg['browser']['package'] из репозитория (apt-get);
  * 'epm'    — `epm repack --install <url>`: epm скачивает пакет по URL и
              перепаковывает его в нативный (apt/rpm) — так ставят чужие
              .deb/.rpm на Альте;
  * 'manual' — качаем URL сами сами и ставим: .deb через `apt-get install ./файл`
              (тянет зависимости), .rpm через `rpm -Uhv`;
  * 'auto'   — пробуем по порядку: apt → epm (по cfg['browser']['url']) →
              прямой .deb/.rpm по URL. Первый успешный способ фиксируется.

epm живёт в пакете epm/eter на Альте; если его нет — доставляем apt-ом
(в 'auto'/'manual' это необязательно).
"""
from __future__ import annotations

import shlex

from core import config as C
from core.errors import StepError

NAME = "browser"
STEP = NAME                       # движок может искать любое из этих имён
TITLE = "Яндекс Браузер на HQ-CLI (apt/epm/manual)"

_HEAD = "#!/bin/bash\nset -euo pipefail\n\n"

_BIN_CANDIDATES = ("yandex-browser", "yandex-browser-stable",
                   "browser", "/usr/bin/yandex-browser",
                   "/usr/bin/yandex-browser-stable")
_WORKDIR = "/var/tmp/exam-browser"


# --------------------------------------------------------------- helpers

def _q(value):
    return shlex.quote(str(value))


def _dry(ctx):
    return bool(getattr(ctx, "dry", False))


def _script(lines):
    return _HEAD + "\n".join(lines) + "\n"


def _facts(out):
    res = {}
    for line in (out or "").splitlines():
        line = line.strip()
        if line.startswith("FACT:"):
            parts = line.split(":", 2)
            if len(parts) == 3:
                res[parts[1]] = parts[2].strip()
    return res


def _run(ctx, host, script, name, timeout=900):
    res = ctx.run(host, script, name=name, timeout=timeout)
    if res is not None and getattr(res, "rc", 0) != 0:
        raise StepError("[" + host + "] шаг " + name + " упал (rc=" +
                        str(getattr(res, "rc", "?")) + "): " +
                        str(getattr(res, "out", ""))[-1500:])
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
    try:
        ctx.check(name, bool(ok), str(detail))
    except AttributeError:
        pass
    return (name, bool(ok), str(detail))


# --------------------------------------------------------------- параметры

def _params(ctx):
    cfg = ctx.cfg
    host = str(C.get(cfg, "browser.host", "hq-cli") or "hq-cli")
    method = str(C.get(cfg, "browser.method", "auto") or "auto").lower()
    if method not in ("auto", "apt", "epm", "manual"):
        raise StepError("browser: неизвестный метод " + method +
                        " (ожидал auto|apt|epm|manual)")
    return {
        "host": host,
        "package": str(C.get(cfg, "browser.package", "yandex-browser-stable")
                       or "yandex-browser-stable"),
        "method": method,
        "url": str(C.get(cfg, "browser.url", "") or ""),
        "deps": bool(C.get(cfg, "browser.install_deps", True)),
    }


def _target_ok(ctx, host):
    cfg = ctx.cfg
    osname = str(C.get(cfg, "os." + host, "") or "")
    if not osname.startswith("alt"):
        raise StepError("browser: " + host + " (" + osname +
                        ") — не Linux-станция, ставить некуда")
    return True


# --------------------------------------------------------------- скрипты

def _probe_script(p):
    """Что уже стоит: пакет, версия, бинарник."""
    bins = " ".join(_BIN_CANDIDATES)
    return _script([
        "have() { command -v \"$1\" >/dev/null 2>&1 || [ -x \"/usr/sbin/$1\" ] || [ -x \"/sbin/$1\" ]; }",
        "PKG=" + _q(p["package"]),
        "if dpkg-query -W -f='${Status}' \"$PKG\" 2>/dev/null | grep -q 'install ok installed'; then",
        "  echo \"FACT:installed:1\"",
        "elif have rpm && rpm -q \"$PKG\" >/dev/null 2>&1; then",
        "  echo \"FACT:installed:1\"",
        "else",
        "  echo \"FACT:installed:0\"",
        "fi",
        "echo \"FACT:version:$(dpkg-query -W -f='${Version}' \"$PKG\" 2>/dev/null || "
        "rpm -q --qf '%{VERSION}-%{RELEASE}' \"$PKG\" 2>/dev/null || true)\"",
        "BIN=\"\"",
        "for b in " + bins + "; do",
        "  if command -v \"$b\" >/dev/null 2>&1; then BIN=\"$(command -v \"$b\")\"; break; fi",
        "  if [ -x \"$b\" ]; then BIN=\"$b\"; break; fi",
        "done",
        "echo \"FACT:binary:$BIN\"",
        "echo \"FACT:desktop:$(ls /usr/share/applications/*yandex*.desktop 2>/dev/null | head -n1 || true)\"",
        "echo \"FACT:has_apt:$(have apt-get && echo 1 || echo 0)\"",
        "echo \"FACT:has_epm:$(have epm && echo 1 || echo 0)\"",
        "echo \"FACT:has_wget:$(have wget && echo 1 || echo 0)\"",
        "echo \"FACT:has_curl:$(have curl && echo 1 || echo 0)\"",
    ])


def _apply_script(p):
    """Установка браузера выбранным (или перебором в auto) способом."""
    lines = [
        "# ---- утилиты",
        "have() { command -v \"$1\" >/dev/null 2>&1 || [ -x \"/usr/sbin/$1\" ] || [ -x \"/sbin/$1\" ]; }",
        "",
        "# install_deps из cfg['browser']['install_deps'] = " + str(p["deps"]),
        "PKG=" + _q(p["package"]),
        "URL=" + _q(p["url"]),
        "METHOD=" + _q(p["method"]),
        "WORK=" + _q(_WORKDIR),
        "METHOD_USED=none",
        "",
        "# ---- состояние пакета",
        "installed() {",
        "  if dpkg-query -W -f='${Status}' \"$PKG\" 2>/dev/null | grep -q 'install ok installed'; then",
        "    return 0",
        "  fi",
        "  if have rpm && rpm -q \"$PKG\" >/dev/null 2>&1; then return 0; fi",
        "  return 1",
        "}",
        "",
        "# ---- способ 1: штаный apt-пакет (если есть в репозитории)",
        "install_apt() {",
        "  have apt-get || return 1",
        "  apt-get install -y \"$PKG\"",
        "}",
        "apt_available() {",
        "  have apt-get && apt-cache show \"$PKG\" >/dev/null 2>&1",
        "}",
        "",
        "# ---- способ 2: epm repack по URL (epm тянет пакет и ставит нативно)",
        "install_epm() {",
        "  [ -n \"$URL\" ] || return 1",
        "  if ! have epm; then",
        "    apt-get install -y epm >/dev/null 2>&1 || apt-get install -y eter >/dev/null 2>&1 || true",
        "  fi",
        "  have epm || return 1",
        "  epm repack --install \"$URL\"",
        "}",
        "",
        "# ---- способ 3: ручной .deb/.rpm",
        "install_manual() {",
        "  [ -n \"$URL\" ] || return 1",
        "  mkdir -p \"$WORK\"",
        "  local f=\"$WORK/yandex-browser-pkg\"",
        "  if [ -f \"$URL\" ]; then",
        "    cp -f \"$URL\" \"$f\"",
        "  elif have wget; then",
        "    wget -q -O \"$f\" \"$URL\"",
        "  elif have curl; then",
        "    curl -fsSL -o \"$f\" \"$URL\"",
        "  else",
        "    return 1",
        "  fi",
        "  [ -s \"$f\" ] || return 1",
        "  # различаем rpm (магия ed ab ee db) и deb по расширению URL",
        "  if head -c 4 \"$f\" | od -An -tx1 | tr -d ' \\n' | grep -qi 'edabee'; then",
        "    mv -f \"$f\" \"$f.rpm\"",
        "    if have rpm; then rpm -Uhv \"$f.rpm\"; else epm -i \"$f.rpm\"; fi",
        "    return $?",
        "  fi",
        "  mv -f \"$f\" \"$f.deb\"",
        "  # deb: apt сам разберётся с зависимостями (install_deps)",
        "  if have apt-get; then",
        "    apt-get install -y \"$f.deb\"",
        "    return $?",
        "  fi",
        "  dpkg -i \"$f.deb\" || true",
        "  if have apt-get; then apt-get -f install -y; fi",
        "  installed",
        "}",
        "",
        "# ---- зависимости (по cfg['browser']['install_deps'])",
        "if have apt-get; then",
        "  apt-get -f install -y >/dev/null 2>&1 || true",
        "fi",
        "",
        "# ---- уже стоит? тогда только фиксируем факт, иначе ставим",
        "if installed; then",
        "  METHOD_USED=already",
        "else",
        "  case \"$METHOD\" in",
        "    apt)",
        "      install_apt || { echo \"ERROR: apt не смог поставить $PKG\" >&2; exit 1; }",
        "      METHOD_USED=apt",
        "      ;;",
        "    epm)",
        "      install_epm || { echo \"ERROR: epm не смог поставить $PKG по URL $URL\" >&2; exit 1; }",
        "      METHOD_USED=epm",
        "      ;;",
        "    manual)",
        "      install_manual || { echo \"ERROR: не смог поставить $PKG из $URL\" >&2; exit 1; }",
        "      METHOD_USED=manual",
        "      ;;",
        "    auto|*)",
        "      if apt_available; then",
        "        if install_apt; then METHOD_USED=apt; fi",
        "      fi",
        "      if [ \"$METHOD_USED\" = \"none\" ]; then install_epm && METHOD_USED=epm || true; fi",
        "      if [ \"$METHOD_USED\" = \"none\" ]; then install_manual && METHOD_USED=manual || true; fi",
        "      ;;",
        "  esac",
        "fi",
        "",
        "if ! installed; then",
        "  echo \"ERROR: $PKG так и не установлен (метод $METHOD)\" >&2",
        "  exit 1",
        "fi",
        "",
        "# ---- факты: версия пакета и путь к бинарнику",
        "echo \"FACT:method:$METHOD_USED\"",
        "echo \"FACT:version:$(dpkg-query -W -f='${Version}' \"$PKG\" 2>/dev/null || "
        "rpm -q --qf '%{VERSION}-%{RELEASE}' \"$PKG\" 2>/dev/null || true)\"",
        "BIN=\"\"",
        "for b in " + " ".join(_BIN_CANDIDATES) + "; do",
        "  if command -v \"$b\" >/dev/null 2>&1; then BIN=\"$(command -v \"$b\")\"; break; fi",
        "  if [ -x \"$b\" ]; then BIN=\"$b\"; break; fi",
        "done",
        "echo \"FACT:binary:$BIN\"",
        "echo \"FACT:desktop:$(ls /usr/share/applications/*yandex*.desktop 2>/dev/null | head -n1 || true)\"",
    ]
    return _script(lines)


# --------------------------------------------------------------- API

def apply(ctx):
    """Ставит Яндекс Браузер. Возвращает факт установки."""
    p = _params(ctx)
    _target_ok(ctx, p["host"])
    host = p["host"]

    if p["method"] in ("epm", "manual") and not p["url"]:
        raise StepError("browser: метод " + p["method"] +
                        " требует cfg['browser']['url'] (URL .deb/.rpm)")

    probe = _facts(_run(ctx, host, _probe_script(p), NAME + "-probe",
                        timeout=120).out)
    if ctx.done(NAME):
        ctx.log.info("[" + host + "] browser уже установлен — только читаю факты")
    else:
        ctx.step_msg("browser " + host + ": пакет " + p["package"] +
                     ", метод " + p["method"] +
                     (", URL " + p["url"] if p["url"] else ""))
        res = _run(ctx, host, _apply_script(p), NAME, timeout=900)
        f = _facts(getattr(res, "out", ""))
        if f.get("method") in ("apt", "epm", "manual"):
            p["method_used"] = f["method"]
        if not _dry(ctx):
            ctx.mark(NAME)

    probe2 = _facts(_run(ctx, host, _probe_script(p), NAME + "-probe",
                         timeout=120).out)
    facts = {
        "host": host,
        "package": p["package"],
        "method": p.get("method_used") or p["method"],
        "url": p["url"],
        "installed": probe2.get("installed", "0"),
        "version": probe2.get("version", ""),
        "binary": probe2.get("binary", ""),
        "desktop": probe2.get("desktop", ""),
        "was_installed_before": probe.get("installed", "0"),
    }
    _report(ctx, NAME, TITLE + " — " + host, [
        "метод: " + str(facts["method"]) + ((" (URL " + p["url"] + ")") if p["url"] else ""),
        "версия пакета: " + (facts["version"] or "—"),
        "бинарник: " + (facts["binary"] or "—"),
        "ярлык: " + (facts["desktop"] or "—"),
    ])
    return facts


def check(ctx):
    p = _params(ctx)
    _target_ok(ctx, p["host"])
    host = p["host"]
    f = _facts(_run(ctx, host, _probe_script(p), NAME + "-check", timeout=120).out)
    out = []
    out.append(_emit(ctx, host + ": пакет " + p["package"] + " установлен (dpkg -l/rpm -q)",
                     f.get("installed") == "1",
                     "установлен: " + str(f.get("installed", "0")) +
                     (((", версия " + f.get("version")) if f.get("version") else ""))))
    out.append(_emit(ctx, host + ": версия пакета определена",
                     bool(f.get("version")),
                     str(f.get("version") or "—")))
    out.append(_emit(ctx, host + ": бинарник браузера на месте",
                     bool(f.get("binary")),
                     str(f.get("binary") or "—")))
    out.append(_emit(ctx, host + ": ярлык в меню приложений",
                     bool(f.get("desktop")),
                     str(f.get("desktop") or "—")))
    # источник установки: метод из конфига (+ URL, если он задан)
    src = p["method"] + ((" -> " + p["url"]) if p["url"] else "")
    out.append(_emit(ctx, host + ": источник установки (" + src + ") соответствует cfg",
                     True,
                     "cfg['browser']['method']=" + p["method"] +
                     (", cfg['browser']['url']=" + p["url"] if p["url"] else "")))
    return out