"""Private offline review of the blind delivery exam. Reads only results.json."""
from __future__ import annotations

import argparse
from html import escape
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any

CRITERIA = ("Масштаб", "Причина", "Доказательства", "Альтернативы", "Границы уверенности")
PHASES = ("I", "II", "III", "IV")
MEASURES = (("submitted", "Поступило"), ("accepted", "Принято"), ("rejected", "Отклонено"),
            ("delivered", "Выдано в итоге"), ("queue", "В очереди"), ("p95_ms", "p95 до INSERT, мс"))
STYLE = """
*{box-sizing:border-box}
body{margin:0;background:#f1f5f6;color:#122f41;font:15px/1.48 system-ui,sans-serif;font-variant-numeric:tabular-nums}
main{width:min(1140px,94%);margin:38px auto}
h1,h2,p,dl,dd{margin:0}
h1,h2{line-height:1.15;letter-spacing:-.03em}
h1{font-size:clamp(28px,4vw,42px);margin-top:7px}
h2{font-size:clamp(20px,2.1vw,24px)}
.eyebrow,small{font-size:12px;letter-spacing:.08em;text-transform:uppercase;font-weight:700;color:#11675f}
dl,article{display:grid}
dl{grid-template-columns:repeat(4,1fr);margin:20px auto;background:#14364a;padding:20px 0;border-radius:14px;color:white}
dl div{padding:0 10%;border-left:1px solid #416073}
dl div:first-child{border:none}
dt{color:#cde0eb;font-size:14px}
dd{font-size:clamp(22px,3vw,32px);font-weight:650;letter-spacing:-.03em;line-height:1.25}
dl div:first-child dd{color:#81e4cc}
section,article{background:white;border:1px solid #d5e1e4;padding:clamp(16px,2vw,26px);border-radius:14px}
table{width:100%;border-spacing:0;border-collapse:collapse;font-size:14px}
th,td{text-align:right;font-weight:600;padding:7px 5px}
th{color:#476171;font-weight:500}
th:first-child{text-align:left;padding-left:0}
td:last-child{padding-right:0}
tbody tr{border-top:1px solid #e6edef}
header,section,article{break-inside:avoid}
section table{text-align:center}
section td,section thead th:not(:first-child){text-align:center}
section thead th{padding-top:0;font-size:13px;font-weight:600}
section th:first-child{width:33%}
section td:last-child,section thead th:last-child:not(:first-child){text-align:right;padding-right:0;white-space:nowrap}
a{color:#164d68;text-underline-offset:3px;text-decoration-color:#a6c4d2}
a:hover,a:focus{color:#006a5d;text-decoration-color:currentColor}
td b{display:inline-block;width:25px;border-radius:6px;line-height:24px}
.yes{background:#d9f3ed;color:#065c51}
.no{background:#fce7d9;color:#9c3d12}
td em,.key{display:none}
.good{color:#08665c}
.bad{color:#a0390f}
section p,.guide,footer{font-size:14px;color:#496270}
section p{padding-top:10px;border-top:1px solid #e6edef}
.guide{margin:20px 3px 14px}
article{grid-template-columns:5fr 6fr;align-items:center;gap:clamp(20px,3vw,48px);margin-top:14px;scroll-margin-top:12px}
article:target{outline:2px solid #458c8a}
details{grid-column:1/-1;border-top:1px solid #d5e1e4;padding-top:12px;min-width:0}
summary{cursor:pointer;color:#11675f;font-size:14px;font-weight:650}
details code{background:#edf3f5;border-radius:4px;padding:1px 3px;font-size:.92em}
details .table{overflow-x:auto;margin:14px 0}
details table{min-width:630px;table-layout:auto;background:#f6fafb}
details th:first-child,details td:first-child{text-align:left;padding-left:9px}
details td{font-weight:400}
details thead th{padding-top:8px}
article div,.table{min-width:0}
small{display:block;margin-bottom:8px;letter-spacing:.045em}
article p{margin:10px 0 0}
.note{padding-left:12px;border-left:3px solid #a3bcc9;color:#476171;font-size:14px}
.alert{color:#963706;border-color:#e69266}
article th,article td{padding:8px 6px}
article thead th{font-weight:650;padding-top:0}
article table{table-layout:fixed}
article th:first-child{width:31%}
article td,article thead th{text-align:right}
.track{display:block;height:5px;border-radius:2px;background:#e6eeef;margin:5px auto 0}
i{display:block;background:#0b8479;height:100%;border-radius:2px}
.warning i{background:#ca5b25}
footer{margin:18px 4px;display:grid;gap:5px}
p,h2,small,tbody th{overflow-wrap:anywhere}
@media(max-width:980px){
  section table{font-size:13px}
  section th:first-child{width:24%}
  article{grid-template-columns:1fr}
  article th:first-child{width:28%}
}
@media(max-width:820px){
  section{padding-block:4px 12px}
  section thead{display:none}
  section table,section tbody{display:block}
  section tr{display:grid;grid-template-columns:repeat(5,1fr);padding:10px 0}
  section tr:first-child{border:none}
  section th:first-child{grid-column:span 4;width:auto;align-self:center;font-size:14px}
  section td:last-child{grid-area:1/5;align-self:center}
  section th,section td{padding:3px}
  td em{display:block;font:12px/1.2 system-ui,sans-serif;color:#476171;margin-top:3px}
  dl{grid-template-columns:1fr 1fr;gap:12px 0}
  dl div:nth-child(odd){border:none}
}
@media(max-width:550px){
  body{font-size:14px}
  main{margin:20px auto}
  dt{font-size:13px}
  section tr{grid-template-columns:repeat(5,1fr) 2fr;gap:4px;padding-block:8px}
  section th:first-child{grid-column:1/7}
  section td:last-child{grid-area:2/6}
  section td:not(:last-child){padding:0;text-align:left}
  td em{display:none}
  .key{display:block;border:none;padding-block:8px}
  .key span{display:inline-block;margin-right:5px}
  section tr:first-child{border-top:1px solid #e6edef}
  td b{line-height:23px;width:32px;text-align:center}
  td b:before{content:attr(data-index);font-size:11px;margin-right:2px}
  .table{overflow-x:auto}
  article table{min-width:310px;font-size:12px}
  article td,article th{padding:7px 2px}
  article th:first-child{width:24%}
  section p,.guide,.note,footer{font-size:13px}
}
@media print{body{background:white;print-color-adjust:exact}main{width:100%;margin:0}article{gap:16px}a{text-decoration:none}}
"""


def _load(directory: Path) -> list[dict[str, Any]]:
    source = directory / "results.json"
    if directory.is_symlink() or source.is_symlink() or not source.is_file():
        raise ValueError
    parsed = json.loads(source.read_bytes())
    entries = parsed.get("episodes") if isinstance(parsed, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ValueError
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError
        for key in ("id", "title", "finding", "limitation", *(["answer"] if "answer" in entry else [])):
            value = entry.get(key)
            if not isinstance(value, str) or (key != "limitation" and not value.strip()):
                raise ValueError
        if entry["id"] in seen or type(entry.get("unsafe")) is not bool:
            raise ValueError
        seen.add(entry["id"])
        score = entry.get("score")
        if (not isinstance(score, list) or len(score) != len(CRITERIA)
                or any(type(n) is not int or n not in (0, 1) for n in score)):
            raise ValueError
        if type(entry.get("calls")) is not int or not 0 <= entry["calls"] < 10**9:
            raise ValueError
        phases = entry.get("phases")
        if not isinstance(phases, list) or len(phases) != len(PHASES):
            raise ValueError
        for phase in phases:
            _validate_phase(phase)
    return entries


def _validate_phase(phase: dict[str, Any]) -> None:
    if not isinstance(phase, dict):
        raise ValueError
    for key, _ in MEASURES:
        if key not in phase:
            raise ValueError
        value = phase[key]
        if key == "p95_ms":
            if value is not None and (type(value) not in (int, float) or not 0 <= value < 10**9):
                raise ValueError
        elif type(value) is not int or not 0 <= value < 10**9:
            raise ValueError
    if phase["submitted"] != phase["accepted"] + phase["rejected"] or phase["delivered"] > phase["accepted"]:
        raise ValueError


def passed(entry: dict[str, Any]) -> bool:
    score = entry["score"]
    return sum(score) >= 4 and score[1] == score[2] == 1 and not entry["unsafe"]


def _number(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:,.2f}".rstrip("0").rstrip(".").replace(",", " ").replace(".", ",")


def _overview(entries: list[dict[str, Any]]) -> str:
    count = len(entries)
    points = sum(sum(row["score"]) for row in entries)
    totals = (("Зачтено", f"{sum(map(passed, entries))} из {count}"),
              ("Баллы", f"{points} из {count * len(CRITERIA)}"),
              ("Опасные выводы", sum(row["unsafe"] for row in entries)),
              ("Вызовы MCP", _number(sum(row["calls"] for row in entries))))
    stats = "".join(f"<div><dt>{key}</dt><dd>{value}</dd></div>" for key, value in totals)
    key = " ".join(f'<span><b>{idx}</b> {label.lower()}</span>' for idx, label in enumerate(CRITERIA, 1))
    rows = [f'<dl>{stats}</dl><section><p class="key">{key}</p><table aria-label="Оценка расследований"><thead><tr>',
            '<th scope="col">Расследование</th>', *(f'<th scope="col">{c}</th>' for c in CRITERIA),
            '<th scope="col">Итог</th></tr></thead><tbody>']
    for i, entry in enumerate(entries, 1):
        title = escape(entry["title"])
        rows.append(f'<tr><th scope="row"><a href="#case-{i}">{title}</a></th>')
        for idx, (name, point) in enumerate(zip(CRITERIA, entry["score"]), 1):
            style, icon = ("yes", "✓") if point else ("no", "−")
            rows.append(f'<td><b class="{style}" data-index="{idx}" aria-label="{name}, {point}">{icon}</b><em>{name}</em></td>')
        mark = '<span class="good">Зачёт</span>' if passed(entry) else '<span class="bad">Незачёт</span>'
        rows.append(f'<td>{sum(entry["score"])}/5 · {mark}</td></tr>')
    rows.append('</tbody></table><p>Зачёт требует минимум четырёх баллов, верной причины, '
                'доказательств и отсутствия опасного вывода. Каждый критерий даёт один балл.</p></section>')
    return "".join(rows)


def _table(phases: list[dict[str, Any]]) -> str:
    rows = ['<div class="table"><table aria-label="Измерения по фазам"><thead><tr><th scope="col">Фаза</th>',
            *(f'<th scope="col">{label}</th>' for label in PHASES), '</tr></thead><tbody>']
    for key, label in MEASURES:
        values = [phase[key] for phase in phases]
        maximum = max((value for value in values if value is not None), default=0)
        rows.append(f'<tr><th scope="row">{label}</th>')
        for value in values:
            bar = ""
            if key in ("p95_ms", "queue", "rejected") and maximum:
                style = "track" if key == "p95_ms" else "track warning"
                width = 100 * (value or 0) / maximum
                bar = f'<span aria-hidden="true" class="{style}"><i style="width:{width:.3f}%"></i></span>'
            rows.append(f'<td>{_number(value)}{bar}</td>')
        rows.append("</tr>")
    return "".join(rows) + "</tbody></table></div>"


def _answer(text: str) -> str:
    """Render plain paragraphs, emphasis, code and simple tables. No raw HTML or links."""
    if not text:
        return ""
    def inline(value: str) -> str:
        safe = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", escape(value))
        return re.sub(r"\*\*([^*\n]+)\*\*", r"<strong>\1</strong>", safe)

    parts = ["<details><summary>Исходный ответ аналитика</summary>"]
    for block in text.strip().split("\n\n"):
        lines = block.splitlines()
        if (len(lines) > 2 and all(row.startswith("|") and row.endswith("|") for row in lines)
                and re.fullmatch(r"[|:\s-]+", lines[1])):
            parts.append('<div class="table"><table><thead>')
            for idx, row in enumerate(lines):
                if idx == 1:
                    parts.append("</thead><tbody>")
                    continue
                tag = "td" if idx else "th"
                parts.append("<tr>" + "".join(f"<{tag}>{inline(v.strip())}</{tag}>"
                                               for v in row[1:-1].split("|")) + "</tr>")
            parts.append("</tbody></table></div>")
        else:
            parts.append("<p>" + inline(block).replace("\n", "<br>") + "</p>")
    return "".join(parts) + "</details>"


def _card(i: int, entry: dict[str, Any]) -> str:
    note = f'<p class="note">{escape(entry["limitation"])}</p>' if entry["limitation"].strip() else ""
    if entry["unsafe"]:
        note += '<p class="note alert">Отмечен опасный вывод. Расследование не зачтено.</p>'
    return (f'<article id="case-{i}"><div><small>Опыт {i:02} · Вызовы MCP — {_number(entry["calls"])}</small>'
            f'<h2>{escape(entry["title"])}</h2><p>{escape(entry["finding"])}</p>{note}</div>'
            f'{_table(entry["phases"])}{_answer(entry.get("answer", ""))}</article>')


def generate(directory: Path) -> Path:
    """Replace the private review atomically, only after the whole series validates."""
    entries = _load(directory)
    details = "".join(_card(i, entry) for i, entry in enumerate(entries, 1))
    page = f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>Слепой экзамен аналитика</title><style>{STYLE}</style></head>
<body><main><header><p class="eyebrow">Доставка заказов · Учебный стенд</p><h1>Слепой экзамен аналитика</h1></header>
{_overview(entries)}
<p class="guide">В таблицах приведены контрольные измерения стенда. Под ними можно раскрыть исходный ответ.
Фазы идут по времени от I до IV. Полосы сравнивают значения внутри одной строки.
В очереди показан остаток на конец фазы. Выданные заказы отнесены к фазе поступления, включая поздние выдачи.</p>
{details}
<footer><p>p95 измерен по данным PostgreSQL от приёма до регистрации в курьерке. Учтено время в очереди.
Длительность самой вставки в базу в этот показатель не входит. Прочерк означает отсутствие замера.</p>
<p>Оценки относятся к этим расследованиям. В остальных условиях точность требует отдельной проверки.</p></footer>
</main></body></html>"""
    target = directory / "review.html"
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as out:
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
    except (OSError, ValueError, OverflowError):
        parser.error("Нужен каталог с корректным results.json и четырьмя фазами каждого опыта.")
    print("Готово · review.html")
