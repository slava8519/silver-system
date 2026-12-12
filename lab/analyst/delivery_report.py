"""Generate an offline HTML summary of the three delivery experiments."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
from typing import Any

CASES = {
    "catalog": ("Обращения к каталогу", "Время до выдачи · p95"),
    "mismatch": ("Расхождение в справочнике магазинов", "Доля отказов"),
    "backlog": ("Остановка сборки", "Заказов в очереди"),
}
PHASES = ("До", "При сбое", "После")
STYLE = """
*{box-sizing:border-box}
body{margin:0;background:#f2f6f7;color:#122f41;font:15px/1.45 system-ui,sans-serif;font-variant-numeric:tabular-nums}
main{width:min(1110px,94%);margin:38px auto}
h1,h2,p,ol{margin:0}
header,article,ol{display:grid;align-items:center}
header{grid-template-columns:1fr auto;gap:12px}
h1{font-size:clamp(28px,4vw,42px);line-height:1.16;letter-spacing:-.04em;margin-top:6px}
h2{font-size:clamp(20px,2.2vw,24px);line-height:1.2;letter-spacing:-.025em}
header b,small{font-size:12px;text-transform:uppercase;letter-spacing:.1em;color:#186962;font-weight:700}
header span{padding:7px 12px;border-radius:20px;background:#d9eeea;color:#145850;font-size:14px}
ol{list-style:none;padding:18px 22px;grid-template-columns:repeat(4,1fr);align-items:start;gap:38px;
   background:#15364a;color:white;border-radius:14px;margin:22px 0}
li{position:relative;font-size:16px;font-weight:650}
li span{display:block;color:#ccdde7;font-weight:400;font-size:14px;margin-top:3px}
li+li:before{content:'→';position:absolute;left:-30px;top:3px;color:#76d4bd;font-size:19px}
article{grid-template-columns:5fr 6fr;padding:clamp(16px,2vw,26px);gap:clamp(24px,4vw,60px);margin-top:16px;
        background:white;border:1px solid #d5e1e4;border-radius:14px;break-inside:avoid}
p,caption,th{color:#4b6170}
h2+p{margin:9px 0 16px}
.note{padding:9px 12px;border-radius:7px;margin:12px 0 0;background:#edf6f5;color:#16524d;font-size:14px}
small{display:block;margin-bottom:8px;letter-spacing:.065em}
.bar{display:grid;grid-template-columns:5em 1fr auto;gap:10px;align-items:center;margin-top:7px;font-size:14px}
.bar strong{min-width:5.7em;text-align:right}
.track{height:11px;background:#e8eef0;border-radius:4px;overflow:hidden}
i{display:block;height:100%;border-radius:4px;background:#108278}
.hot i{background:#c85725}
.hot strong{color:#a04015}
table{width:100%;border-spacing:0;border-collapse:collapse;font-size:14px}
td,th{border-bottom:1px solid #e6edef;padding:6px 6px;text-align:right}
th{font-weight:500}
th:first-child{text-align:left;padding-left:0}
td:last-child,th:last-child{padding-right:0}
td{font-weight:600}
thead th{font-weight:650}
tr:last-child td,tbody tr:last-child th{border-bottom:none}
caption{text-align:left;font-size:13px;margin:0 0 6px}
footer{padding:18px 4px;font-size:14px;display:grid;gap:5px}
.warning{display:block;border-color:#deb583}
.warning p{color:#823913;margin-bottom:0}
@media(max-width:850px){
  article,header{grid-template-columns:1fr;gap:18px}
  header span{justify-self:start}
  ol{grid-template-columns:1fr;gap:12px;padding:16px 22px 16px 42px}
  li+li:before{content:'↓';left:-25px;top:0}
  li span{margin:0}
}
@media(max-width:460px){
  .bar{grid-template-columns:4.7em 1fr auto;font-size:13px}
  td,th{padding:6px 3px}
  table{font-size:13px}
  main{margin:20px auto}
}
@media print{body{background:white;print-color-adjust:exact}main{margin:0;width:100%}article{gap:20px}}
"""


def _load(path: Path) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise ValueError
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError
    return value


def _time(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError
    return parsed.astimezone(timezone.utc)


def _check(folder: Path) -> dict[str, Any]:
    truth = _load(folder / "truth.json")
    question = _load(folder / "evidence.json")["question"]
    if truth["state"] != "ready" or truth["case"] not in CASES:
        raise ValueError
    if any(question[key] != truth[key] for key in ("start", "end")):
        raise ValueError
    phases = truth["phases"]
    if not isinstance(phases, list) or len(phases) != 3:
        raise ValueError
    previous = _time(truth["start"])
    for phase in phases:
        start, end = _time(phase["start"]), _time(phase["end"])
        if start < previous or end <= start or end > _time(truth["end"]):
            raise ValueError
        previous = end
        for key in ("submitted", "accepted", "delivered", "rejected", "queue", "recovered"):
            n = phase.get(key, 0) if key == "recovered" else phase[key]
            if type(n) is not int or not 0 <= n < 10**9:
                raise ValueError
        if phase["submitted"] != phase["accepted"] + phase["rejected"] or phase["delivered"] > phase["accepted"]:
            raise ValueError
        for key in ("p95_ms", "product_calls"):
            n = phase[key]
            if n is not None and (type(n) not in (int, float) or not 0 <= n < 10**9):
                raise ValueError
    return truth


def _number(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:,.2f}".rstrip("0").rstrip(".").replace(",", " ").replace(".", ",")


def _measure(case: str, phase: dict[str, Any]) -> float | None:
    if case == "catalog":
        return phase["p95_ms"]
    if case == "backlog":
        return phase["queue"]
    if phase["submitted"]:
        return 100 * phase["rejected"] / phase["submitted"]
    return None


def _bars(case: str, phases: list[dict[str, Any]]) -> str:
    values = [_measure(case, phase) for phase in phases]
    scale = 100 if case == "mismatch" else max(1, *(n for n in values if n is not None))
    unit = {"catalog": " мс", "backlog": "", "mismatch": " %"}[case]
    rows = [f'<small>{CASES[case][1]}</small>']
    for index, value in enumerate(values):
        width = 100 * (value or 0) / scale
        style = "bar hot" if index == 1 else "bar"
        label = _number(value) + (unit if value is not None else "")
        rows.append(f'<div class="{style}"><span>{PHASES[index]}</span>'
                    f'<div class="track"><i style="width:{width:.3f}%"></i></div>'
                    f'<strong>{label}</strong></div>')
    return "".join(rows)


def _summary(case: str, phases: list[dict[str, Any]]) -> str:
    _, during, after = phases
    if case == "catalog":
        sequence = " → ".join(_number(phase["product_calls"]) for phase in phases)
        return f"Среднее число запросов к products на одну большую корзину — {sequence}."
    if case == "mismatch":
        recovery = ("После восстановления отказов не было." if after["accepted"] and not after["rejected"]
                    else f'После восстановления отклонено {_number(after["rejected"])}.')
        return (f'Во время сбоя Master API отклонил {_number(during["rejected"])} '
                f'из {_number(during["submitted"])} заказов. {recovery}')
    return (f'За время остановки принято {_number(during["accepted"])}, '
            f'из них выдано {_number(during["delivered"])}. '
            f'В конце этапа в очереди осталось {_number(during["queue"])}.')


def _table(truth: dict[str, Any]) -> str:
    phases = truth["phases"]
    start, end = _time(truth["start"]), _time(truth["end"])
    window = f"{start:%d.%m.%Y · %H:%M:%S}–{end:%H:%M:%S} UTC"
    if end.date() != start.date():
        window = f"{start:%d.%m %H:%M}–{end:%d.%m %H:%M} UTC"
    rows = [f'<table><caption>{window}</caption><thead><tr><th>Этап</th>',
            *(f'<th scope="col">{phase}</th>' for phase in PHASES), '</tr></thead><tbody>']
    for key, label in (("submitted", "Поступило"), ("accepted", "Принято"), ("rejected", "Отклонено"),
                       ("delivered", "Выдано к концу этапа"), ("queue", "Осталось в очереди"),
                       ("p95_ms", "До выдачи, p95 в мс"), ("product_calls", "Вызовы каталога")):
        cells = "".join(f'<td>{_number(phase[key])}</td>' for phase in phases)
        rows.append(f'<tr><th scope="row">{label}</th>{cells}</tr>')
    rows.append("</tbody></table>")
    if "recovered" in phases[-1] and (truth["case"] == "backlog" or phases[-1]["recovered"]):
        rows.append('<p class="note">После запуска сборки выдано ещё '
                    f'{_number(phases[-1]["recovered"])} из ранее принятых заказов.</p>')
    return "".join(rows)


def _card(truth: dict[str, Any]) -> str:
    case, phases = truth["case"], truth["phases"]
    return (f'<article><div><h2>{CASES[case][0]}</h2><p>{_summary(case, phases)}</p>'
            f'{_bars(case, phases)}</div><div>{_table(truth)}</div></article>')


def generate(directory: Path) -> Path:
    """Only show validated numbers, never arbitrary strings from the packets."""
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError
    entries: list[dict[str, Any]] = []
    skipped = 0
    for folder in directory.iterdir():
        if folder.is_symlink() or not folder.is_dir():
            continue
        if not any((folder / name).exists() for name in ("truth.json", "evidence.json")):
            continue
        try:
            entries.append(_check(folder))
        except (ValueError, KeyError, TypeError, OSError, OverflowError):
            skipped += 1
    if not entries and not skipped:
        raise ValueError
    entries.sort(key=lambda t: (list(CASES).index(t["case"]), _time(t["start"])))
    count = len({entry["case"] for entry in entries})
    cards = "".join(_card(entry) for entry in entries)
    note = ""
    if skipped or count < len(CASES):
        note = ('<article class="warning"><h2>Неполная серия</h2>'
                '<p>По части сценариев нет подтверждённых измерений. '
                f'Пропущено опытов с ошибкой или несовпадающими интервалами — {skipped}.</p></article>')
    page = f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>От приёма до выдачи заказа</title><style>{STYLE}</style></head>
<body><main><header><div><b>Учебный магазин · проверка доставки</b>
<h1>От приёма до выдачи заказа</h1></div><span>Сценариев с данными · {count} из {len(CASES)}</span></header>
<ol><li>Master API<span>Проверяет магазин и товары через shops и products</span></li>
<li>Redis Streams<span>Хранит заказ до подтверждения сборки</span></li>
<li>Сборка<span>Получает список товаров из products</span></li>
<li>Курьерка<span>Записывает результат в PostgreSQL</span></li></ol>
{cards}{note}
<footer><p>Каждый столбец относится к заказам, поступившим на этом этапе. В очереди учтены все заказы на конец этапа.</p>
<p>p95 показывает время, за которое дошли до выдачи 95 % выполненных заказов.
Ожидание в очереди учтено, даже если заказ выдали позже.</p>
<p>Для вызовов каталога взято среднее по корзинам из восьми товаров.
Панель Grafana объединяет корзины обоих размеров и показывает выдачу в момент её регистрации.
Прочерк означает отсутствие замера.</p></footer>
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
    except (ValueError, OSError):
        parser.error("Нужен каталог с результатами опытов по доставке.")
    print("Готово · review.html")
