"""Отчёт о проделанной работе (Markdown + HTML).

Пункты задания требуют «сведения внесите в отчёт» — движок сам собирает факты
от каждого шага и печатает готовый отчёт по варианту.
"""
from __future__ import annotations

import datetime
import html
import os


class Report:
    def __init__(self, variant: int, title=""):
        self.variant = variant
        self.title = title or f"Отчёт о запуске информационной системы (вариант {variant})"
        self.sections = []          # (step_id, title, [lines])
        self.facts = {}             # key -> value
        self.checks = []            # (name, ok, detail)
        self.created = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def add(self, step_id, title, lines=None):
        self.sections.append((step_id, title, list(lines or [])))
        return self

    def fact(self, key, value):
        self.facts[str(key)] = value
        return self

    def check(self, name, ok, detail=""):
        self.checks.append((name, bool(ok), detail))
        return self

    # ------------------------------------------------------------------ md
    def to_markdown(self):
        out = [f"# {self.title}", "", f"Сформировано: {self.created}", ""]
        if self.facts:
            out += ["## Сводка", ""]
            for k, v in self.facts.items():
                if isinstance(v, (list, tuple)):
                    v = ", ".join(str(x) for x in v)
                out.append(f"- **{k}**: {v}")
            out.append("")
        for step_id, title, lines in self.sections:
            out.append(f"## {title}")
            out.append("")
            out += [str(x) for x in lines]
            out.append("")
        if self.checks:
            out += ["## Проверки", "", "| Проверка | Результат | Детали |", "|---|---|---|"]
            for name, ok, detail in self.checks:
                out.append(f"| {name} | {'OK' if ok else 'FAIL'} | {detail} |")
            out.append("")
        return "\n".join(out) + "\n"

    # ----------------------------------------------------------------- html
    def to_html(self):
        def esc(x):
            return html.escape(str(x))

        body = [f"<h1>{esc(self.title)}</h1>", f"<p class='muted'>Сформировано: {esc(self.created)}</p>"]
        if self.facts:
            body.append("<h2>Сводка</h2><table><tbody>")
            for k, v in self.facts.items():
                if isinstance(v, (list, tuple)):
                    v = ", ".join(str(x) for x in v)
                body.append(f"<tr><th>{esc(k)}</th><td>{esc(v)}</td></tr>")
            body.append("</tbody></table>")
        for step_id, title, lines in self.sections:
            body.append(f"<h2>{esc(title)}</h2><ul>")
            for line in lines:
                body.append(f"<li><code>{esc(line)}</code></li>")
            body.append("</ul>")
        if self.checks:
            body.append("<h2>Проверки</h2><table><thead><tr><th>Проверка</th>"
                        "<th>Результат</th><th>Детали</th></tr></thead><tbody>")
            for name, ok, detail in self.checks:
                cls = "ok" if ok else "fail"
                body.append(f"<tr><td>{esc(name)}</td><td class='{cls}'>"
                            f"{'OK' if ok else 'FAIL'}</td><td>{esc(detail)}</td></tr>")
            body.append("</tbody></table>")
        css = ("body{font-family:Segoe UI,Arial,sans-serif;margin:2rem;max-width:1000px}"
               "code{background:#f4f4f4;padding:1px 4px;border-radius:3px}"
               "table{border-collapse:collapse;width:100%}td,th{border:1px solid #ddd;padding:6px;"
               "text-align:left;vertical-align:top}.ok{color:#0a7d2c;font-weight:600}"
               ".fail{color:#c00;font-weight:600}.muted{color:#777}")
        return ("<!doctype html><html lang='ru'><meta charset='utf-8'>"
                f"<title>{esc(self.title)}</title><style>{css}</style><body>"
                + "\n".join(body) + "</body></html>")

    def write(self, directory, basename=None):
        os.makedirs(directory, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        base = basename or f"report-variant{self.variant}-{stamp}"
        md = os.path.join(directory, base + ".md")
        ht = os.path.join(directory, base + ".html")
        with open(md, "w", encoding="utf-8") as fh:
            fh.write(self.to_markdown())
        with open(ht, "w", encoding="utf-8") as fh:
            fh.write(self.to_html())
        return md, ht