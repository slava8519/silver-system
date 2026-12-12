"""Render a private, offline review of recorded shop measurements."""
from __future__ import annotations

import argparse
from hashlib import sha256
from html import escape
import json
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any

if __package__:
    from .scenarios import CASES
else:
    from scenarios import CASES


TITLES = {
    "regression": "Изменение кода оформления",
    "dependency": "Замедление расчёта цены",
    "healthy": "Нейтральный выпуск",
    "unknown": "Выпуск без данных о версии",
    "duplicate": "Повторный расчёт всей корзины",
    "combined": "Изменение кода и замедление расчёта",
    "canary": "Выпуск на одной из двух реплик",
    "rejected": "Отклонённый выпуск",
}
STYLE = """
*{box-sizing:border-box}
body{margin:0;background:#f3f6fa;color:#192e43;font:15px/1.5 system-ui,sans-serif;font-variant-numeric:tabular-nums}
main{width:min(1200px,94%);margin:40px auto}
h1,h2,p{margin:0}
h1{font-size:clamp(26px,4vw,40px);letter-spacing:-.04em;margin:4px 0}
h2{font-size:20px;line-height:1.25;margin:6px 0}
p,small{color:#496177}
small{font-size:13px}
header b{font-size:12px;letter-spacing:.1em;text-transform:uppercase;color:#275172}
aside,.top{display:flex;align-items:center;gap:8px 18px;flex-wrap:wrap}
aside{margin:22px 0 16px}
aside span:before{content:"";display:inline-block;width:21px;height:9px;border-radius:2px;margin-right:7px}
.one:before,.one i{background:#08786f}
.eight:before,.eight i{background:#474dc2}
section{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,480px),1fr));gap:18px;align-items:start}
article{background:white;border:1px solid #d5e0ea;border-radius:14px;padding:clamp(14px,2vw,24px);break-inside:avoid}
.top{justify-content:space-between}
.phase{margin-top:16px;border-top:1px solid #e1e9f1;padding-top:12px}
.row{display:grid;grid-template-columns:1.3em 1fr 6em 4.5em;gap:5px;text-align:right;align-items:center}
.row span:first-child,.row strong{text-align:left}
.row strong{grid-column:span 2}
.track{background:#edf1f6;border-radius:3px;overflow:hidden}
i{display:block;height:11px;border-radius:3px}
.details,.alert{font-size:14px;padding:8px 12px;border-radius:6px;margin-top:8px}
.details{background:#eef5fb;color:#23486c}
.alert{background:#fff0d6;color:#834000}
.partial{border-color:#d99137}
@media print{body{background:white;print-color-adjust:exact}main{margin:0;width:100%}}
"""


def _load(path: Path, checksum: str | None = None) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise ValueError
    raw = path.read_bytes()
    if checksum is not None and checksum != sha256(raw).hexdigest():
        raise ValueError
    obj = json.loads(raw)
    if not isinstance(obj, dict):
        raise ValueError
    return obj


def _number(value: Any) -> str:
    if type(value) not in (int, float) or not 0 <= value < 1e12:
        raise ValueError
    return f"{value:.3f}".rstrip("0").rstrip(".").replace(".", ",")


def _bar(size: int, ms: float, calls: float, limit: int) -> str:
    label = "one" if size == 1 else "eight"
    value, rate = _number(ms), _number(calls)
    return (f'<div class="row {label}"><span>{size}</span>'
            f'<div class="track"><i style="width:{100 * ms / limit:.3f}%"></i></div>'
            f'<b>{value}</b><span>{rate}</span></div>')


def _replicas(phase: dict[str, Any]) -> str:
    first, second = phase["primary_count"], phase["peer_count"]
    if (any(type(n) is not int or n <= 0 for n in (first, second))
            or first + second != phase["count"]):
        raise ValueError
    a, b = _number(phase["primary_p95_ms"]), _number(phase["peer_p95_ms"])
    return ('<p class="details">8 товаров · доля заказов и p95<br>'
            f'Основная · {_number(100 * first / (first + second))}% · {a} мс<br>'
            f'Вторая · {_number(100 * second / (first + second))}% · {b} мс</p>')


def _chart(case: str, truth: dict[str, Any]) -> str:
    phases = truth["phases"]
    if (truth.get("state") != "ready" or truth.get("case") != case
            or not isinstance(phases, list) or len(phases) != len(CASES[case])):
        raise ValueError
    peak = max(p[key] for p in phases for key in ("control_p95_ms", "p95_ms"))
    limit = max(10, math.ceil(peak / 10) * 10)
    parts = [f'<small>Шкала опыта · 0–{limit} мс</small>']
    for index, phase in enumerate(phases):
        label = ("Исходное состояние", "После изменения", "После отката", "Финал")[index]
        if index == len(phases) - 1:
            label = "Финал"
        parts.append(f'<div class="phase"><div class="row"><strong>{index + 1} · {label}</strong>'
                     '<small>p95, мс</small><small>Вызовы</small></div>')
        parts.append(_bar(1, phase["control_p95_ms"], phase["control_calls"], limit))
        parts.append(_bar(8, phase["p95_ms"], phase["calls_per_order"], limit))
        if case == "canary":
            parts.append(_replicas(phase))
        if case == "rejected" and index == 1:
            if not phase.get("failed_sha"):
                raise ValueError
            parts.append('<p class="alert">HTTP 503 при проверке готовности. '
                         'Новая реплика получила 0% заказов.</p>')
        parts.append("</div>")
    return "".join(parts)


def _episode(private: Path, row: dict[str, Any]) -> tuple[str, bool]:
    identifier, case = row.get("id"), row.get("case")
    if not isinstance(identifier, str) or not re.fullmatch("[a-f0-9]{16}", identifier):
        raise ValueError
    if not isinstance(case, str) or case not in TITLES:
        raise ValueError
    folder = private / identifier
    if folder.is_symlink():
        raise ValueError
    complete = False
    try:
        if row.get("passed") is not True:
            raise ValueError
        truth = _load(folder / "truth.json", row.get("truthSha256"))
        body = _chart(case, truth)
        complete = True
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        body = '<p class="alert">Неполный опыт. Данные отсутствуют или не прошли проверку.</p>'
    if row.get("cleaned") is False:
        body += '<p class="alert">Очистка стенда не подтверждена.</p>'
    mode = {True: "Короткий замер", False: "Полный замер"}.get(row.get("quick"), "")
    return (f'<article class="{"" if complete else "partial"}"><div class="top">'
            f'<code>{escape(identifier)}</code><small>{mode}</small></div>'
            f'<h2>{escape(TITLES[case])}</h2>{body}</article>', complete)


def generate(directory: Path) -> Path:
    """Write a private HTML review, never following input or output symlinks."""
    private = directory / "private"
    if private.is_symlink():
        raise ValueError
    report = _load(private / "report.json")
    episodes = report.get("episodes")
    if report.get("state") != "finished" or not isinstance(episodes, list):
        raise ValueError
    cards = [_episode(private, row) for row in episodes if isinstance(row, dict)]
    if len(cards) != len(episodes) or not cards:
        raise ValueError
    complete = sum(ok for _, ok in cards)
    total = report.get("count", len(cards))
    if type(total) is not int or total < len(cards):
        raise ValueError
    warning = '<p class="alert">Серия неполная</p>' if complete < total else ""
    page = f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>Магазин · задержка оформления</title><style>{STYLE}</style></head>
<body><main><header><b>Магазин · только для проверяющего</b>
<h1>Задержка оформления заказа</h1>
<p>Замеры стенда. Проверено опытов {complete} из {total}. Для оценки модели нужен отдельный разбор ответов.</p>
{warning}</header>
<aside><span class="one">1 товар</span><span class="eight">8 товаров</span>
<p>Длина полосы показывает p95. У каждого опыта своя шкала.</p>
<p>Вызовы — среднее число обращений к сервису цен на один заказ в группе.</p></aside>
<section>{''.join(card for card, _ in cards)}</section></main></body></html>"""
    target = private / "review.html"
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=private, delete=False) as out:
        temporary = Path(out.name)
        try:
            out.write(page)
            out.close()
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    try:
        generate(parser.parse_args().directory)
    except (ValueError, OSError, TypeError):
        parser.error("Проверьте каталог и итоговый отчёт серии.")
    print("Готово · private/review.html")
