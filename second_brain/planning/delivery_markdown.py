"""Frozen v2 / v2.1 rendering. Preserve one output line per protected fragment on redaction."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Mapping

from ..core import storage
from .delivery_types import DeliveryGoal, DeliveryMetric, DeliveryReportContent, DeliveryResult


def _cell(value: str) -> str:
    return storage.markdown_label(" ".join(value.splitlines())).replace("|", "&#124;")


def _fmt_num(value: object, en: bool) -> str:
    return str(value) if en else str(value).replace(".", ",")


def _fmt_percent(value: object, en: bool) -> str:
    dec = str(Decimal(str(value)).quantize(Decimal("0.1"))).rstrip("0").rstrip(".")
    return (dec if en else dec.replace(".", ",")) + "%"


def _fmt_weight(weight: object, en: bool) -> str | None:
    if weight is None:
        return None
    dec = (Decimal(str(weight)) * 100).quantize(Decimal("0.1"))
    text = format(dec, "f").rstrip("0").rstrip(".")
    return (text if en else text.replace(".", ",")) + "%"


def _metric_text(row: Mapping[str, Any], en: bool, *, hide_boolean_target: bool = False) -> str:
    unit = row.get("unit") or ""
    reading = row.get("measurement")
    value = reading.get("value") if isinstance(reading, Mapping) else None
    if row.get("status") == "noBase":
        fact = "No denominator" if en else "Нет базы для расчёта"
    elif value is None:
        fact = {
            "stale": ("Устарело", "Stale"),
            "incompatible": ("Несопоставимо", "Incompatible"),
            "unavailable": ("Нет доступа", "Unavailable"),
        }.get(str(row.get("status")), ("Нет замера", "No reading"))[int(en)]
    elif isinstance(value, bool):
        fact = ("Yes" if en else "Да") if value else ("No" if en else "Нет")
    else:
        fact = f"{_fmt_num(value, en)} {unit}".strip()
    if row.get("status") == "interim":
        fact += " (interim)" if en else " (промежуточный)"
    target = ""
    if row.get("kind") == "boolean":
        if not hide_boolean_target:
            target = "Target: yes" if en else "Цель — да"
    elif row.get("target") is not None:
        op = str(row.get("operator") or "")
        sign = {">=": "≥", "<=": "≤"}.get(op, op)
        target = f"{sign} {_fmt_num(row['target'], en)} {unit}".strip()
    note = reading.get("displayNote") if isinstance(reading, Mapping) and value is not None else None
    return " · ".join(
        filter(
            None,
            (
                row.get("shortLabel") or row["title"],
                fact,
                target,
                note,
                row.get("window"),
                reading.get("date") if isinstance(reading, Mapping) else None,
            ),
        )
    )


def _metric(row: DeliveryMetric, en: bool, *, hide_boolean_target: bool = False) -> str:
    return _cell(_metric_text(row, en, hide_boolean_target=hide_boolean_target))


def _card(row: DeliveryResult, en: bool, *, v21: bool = False) -> str:
    title = row["title"]
    if v21:
        w = _fmt_weight(row.get("weight"), en)
        if w:
            title += f" · {w}"
    parts = [_cell(title)]
    if row["deliveryStatus"] == "proposed":
        parts.append("Pending confirmation" if en else "На подтверждении")
    elif (row.get("outcome") or {}).get("proposalUnavailable"):
        parts.append(_cell("Unavailable" if en else "Нет доступа"))
    outcome = row.get("outcome") or {}
    due_val = outcome.get("due")
    if due_val:
        parts.append(due_val)
    comp_val = outcome.get("completed")
    if comp_val:
        parts.append(("Delivered " if en else "Сдано ") + comp_val)
    parts.extend(_metric(metric, en, hide_boolean_target=v21) for metric in row["metrics"])
    return "<br>".join(parts)


def _month_state_label(state: str, en: bool) -> str:
    labels = {
        "met": ("Выполнено", "Met"),
        "missed": ("Ниже порога", "Missed"),
        "missing": ("Нет замера", "No reading"),
        "interim": ("Идёт · предварительно", "Interim"),
        "future": ("Запланировано", "Planned"),
        "inactive": ("Не в периоде", "Not active"),
        "unavailable": ("Нет доступа", "Unavailable"),
        "stale": ("Устарело", "Stale"),
        "incompatible": ("Несопоставимо", "Incompatible"),
        "noBase": ("Нет базы для расчёта", "No denominator"),
    }
    return labels.get(state, ("Запланировано", "Planned"))[int(en)]


def _month_criterion_cell(crit: Mapping[str, Any], month_state: str, en: bool) -> str:
    unit = crit.get("unit") or ""
    state = str(crit.get("state") or month_state)
    reading = crit.get("measurement")
    accepted_on = crit.get("acceptedOn")
    if state == "unavailable":
        fact = "Unavailable" if en else "Нет доступа"
    elif accepted_on:
        fact = ("Accepted " if en else "Принято ") + str(accepted_on)
    elif state in ("future", "noBase", "stale", "incompatible", "missing"):
        fact = _month_state_label(state, en)
    elif isinstance(reading, Mapping) and reading.get("value") is not None:
        val = reading["value"]
        if isinstance(val, bool):
            fact = ("Yes" if en else "Да") if val else ("No" if en else "Нет")
        else:
            fact = f"{_fmt_num(val, en)} {unit}".strip()
        if state == "interim":
            fact += " (interim)" if en else " (промежуточный)"
    else:
        fact = _month_state_label(state, en)
    target = ""
    if crit.get("kind") != "boolean" and crit.get("target") is not None:
        op = str(crit.get("operator") or "")
        sign = {">=": "≥", "<=": "≤"}.get(op, op)
        target = f"{sign} {_fmt_num(crit['target'], en)} {unit}".strip()
    note = reading.get("displayNote") if isinstance(reading, Mapping) and state != "unavailable" else None
    label = str(crit.get("shortLabel") or crit.get("title") or "")
    return _cell(" · ".join(filter(None, (label, fact, target, note))))


def _kr_header(kr: DeliveryResult, en: bool, kind_label: str) -> str:
    bits: list[str] = [kind_label]
    weight = _fmt_weight(kr.get("weight"), en)
    if weight:
        bits.append(weight)
    closed = kr.get("closedMonths")
    if isinstance(closed, Mapping):
        met = closed.get("met", 0)
        total_q = closed.get("totalQuarter", 3)
        bits.append(f"{met} of {total_q} mo." if en else f"{met} из {total_q} мес.")
    readiness = kr.get("readiness")
    if readiness is not None:
        prefix = "≈" if kr.get("hasEstimates") else ""
        bits.append(prefix + _fmt_percent(readiness, en))
    else:
        bits.append("Planned" if en else "Запланировано")
    return f"{kr['title']} · " + " · ".join(bits)


def _quarter_metric_line(qm: Mapping[str, Any], en: bool) -> str:
    base = _metric_text(qm, en, hide_boolean_target=True)
    trend = qm.get("trend") or ()
    if not trend:
        return _cell(base)
    unit = qm.get("unit") or ""
    points: list[str] = []
    for pt in trend:
        if not isinstance(pt, Mapping):
            continue
        month = str(pt.get("month") or "")
        if pt.get("unavailable") or pt.get("value") is None:
            val_text = "Unavailable" if en else "Нет доступа"
        else:
            val_text = f"{_fmt_num(pt['value'], en)} {unit}".strip()
            if pt.get("displayNote"):
                val_text += f" ({pt['displayNote']})"
        points.append(f"{month} {val_text}".strip())
    trend_prefix = "Trend: " if en else "Динамика: "
    return _cell(base + " · " + trend_prefix + " → ".join(points))


def _goal_header(goal: DeliveryGoal, en: bool, *, v21: bool) -> str:
    title = goal["title"]
    readiness = goal.get("readiness") if v21 and goal.get("readiness") is not None else goal.get("workReadiness")
    estimated = goal.get("hasEstimates") if v21 and goal.get("readiness") is not None else goal.get("workEstimated")
    if readiness is not None:
        value = str(Decimal(str(readiness)).quantize(Decimal("0.1")))
        title += " · " + ("≈" if estimated else "") + (value if en else value.replace(".", ",")) + "%"
    elif goal.get("planned"):
        title += " · Planned" if en else " · Запланировано"
    return "## " + _cell(title)


def _legacy_delivery_lines(data: DeliveryReportContent, en: bool) -> list[str]:
    lines: list[str] = []
    months = data["months"]
    for goal in data["objectives"]:
        lines.extend([_goal_header(goal, en, v21=False), ""])
        summary = goal.get("summary")
        if summary and summary["status"] == "current":
            lines += [_cell(summary.get("text") or "…"), ""]
        count = goal.get("composition")
        if count and count["originalCount"] != count["activeCount"]:
            before, after = count["originalCount"], count["activeCount"]
            lines += [(f"Original plan — {before} KRs, current — {after} KRs" if en else
                       f"Исходный план — {before} КР, актуальный — {after} КР"), ""]
        columns: dict[str, list[str]] = {month: [] for month in months}
        outside: list[str] = []
        for kr in goal["results"]:
            month = kr["deliveryMonth"]
            if month in columns:
                columns[month].append(_card(kr, en))
            elif month:
                outside.append("- " + _cell(kr["title"]) + " → " + month)
            else:
                label = "Date required" if en else "Требуется определить срок"
                outside.append("- " + label + " · " + _card(kr, en))
        lines += ["| " + " | ".join(months) + " |", "|---|---|---|",
                  "| " + " | ".join("<br><br>".join(col) for col in columns.values()) + " |", "", *outside]
        lines.extend(_decision_and_escalation_lines(data, goal, en))
        lines.append("")
    return lines


def _decision_and_escalation_lines(data: DeliveryReportContent, goal: DeliveryGoal, en: bool) -> list[str]:
    lines: list[str] = []
    for decision in data["decisions"]:
        if decision["objectiveId"] != goal["id"]:
            continue
        label = ("Customer decision" if en else "Решение заказчика") if decision["customerDecision"] else (
            "Transfer" if en else "Перенос")
        lines.append(_cell(" · ".join([label, decision["title"],
                                       (decision.get("from") or "—") + " → " + (decision.get("to") or "—"),
                                       decision.get("reason") or ""])))
    escalation = goal.get("escalation")
    if escalation and escalation["status"] == "current":
        lines.append(_cell(escalation.get("text") or "…"))
    return lines


def delivery_lines(data: DeliveryReportContent, en: bool) -> list[str]:
    has_v21 = any(
        bool(goal.get("metrics")) or any("layoutBand" in kr for kr in goal["results"])
        for goal in data["objectives"]
    )
    if not has_v21:
        return _legacy_delivery_lines(data, en)

    lines: list[str] = []
    months = data["months"]
    for goal in data["objectives"]:
        lines.extend([_goal_header(goal, en, v21=True), ""])
        summary = goal.get("summary")
        if summary and summary["status"] == "current":
            lines += [_cell(summary.get("text") or "…"), ""]
        count = goal.get("composition")
        if count and count["originalCount"] != count["activeCount"] and data.get("status") != "draft":
            before, after = count["originalCount"], count["activeCount"]
            lines += [(f"Original plan — {before} KRs, current — {after} KRs" if en else
                       f"Исходный план — {before} КР, актуальный — {after} КР"), ""]
        if goal.get("metrics"):
            for metric in goal["metrics"]:
                lines.append("- " + _metric(metric, en, hide_boolean_target=True))
            lines.append("")

        monthly: list[DeliveryResult] = []
        quarterly: list[DeliveryResult] = []
        grid_krs: list[DeliveryResult] = []
        unscheduled: list[DeliveryResult] = []
        for kr in goal["results"]:
            band = kr.get("layoutBand")
            if band == "monthly_metrics":
                monthly.append(kr)
            elif band == "quarterly_metrics":
                quarterly.append(kr)
            elif band == "month_grid" or (band is None and kr.get("deliveryMonth") is not None):
                grid_krs.append(kr)
            else:
                unscheduled.append(kr)

        for kr in monthly:
            kind_label = "Monthly metric" if en else "Ежемесячная метрика"
            lines.append("### " + _cell(_kr_header(kr, en, kind_label)))
            lines.append("| " + " | ".join(_cell(m) for m in months) + " |")
            lines.append("|---|---|---|")
            by_month = {str(entry.get("month")): entry for entry in (kr.get("monthSeries") or ())}
            row_cells: list[str] = []
            for m in months:
                entry = by_month.get(m)
                if entry and entry.get("criteria"):
                    row_cells.append("<br>".join(
                        _month_criterion_cell(c, str(entry.get("state") or "future"), en) for c in entry["criteria"]
                    ))
                else:
                    state = str(entry.get("state") or "future") if entry else "future"
                    row_cells.append(_cell(_month_state_label(state, en)))
            lines.append("| " + " | ".join(row_cells) + " |")
            lines.append("")

        for kr in quarterly:
            kind_label = "Quarterly metric" if en else "Метрика квартала"
            lines.append("### " + _cell(_kr_header(kr, en, kind_label)))
            q_metrics = kr.get("quarterMetrics") if "quarterMetrics" in kr else kr.get("metrics")
            for qm in (q_metrics or ()):
                lines.append("- " + _quarter_metric_line(qm, en))
            lines.append("")

        if grid_krs:
            columns: dict[str, list[str]] = {month: [] for month in months}
            outside: list[str] = []
            for kr in grid_krs:
                month = kr.get("deliveryMonth")
                if month in columns:
                    columns[month].append(_card(kr, en, v21=True))
                elif month:
                    outside.append("- " + _cell(kr["title"]) + " → " + _cell(str(month)))
                else:
                    outcome = kr.get("outcome") or {}
                    proposed = outcome.get("proposedMonth")
                    if (proposed in columns or outcome.get("proposalInQuarter")) and months:
                        columns[months[0]].append(_card(kr, en, v21=True))
                    else:
                        label = "Unavailable" if en else "Нет доступа"
                        outside.append("- " + _cell(kr["title"]) + " → " + _cell(label))
            if any(columns.values()):
                lines += ["| " + " | ".join(months) + " |", "|---|---|---|",
                          "| " + " | ".join("<br><br>".join(col) for col in columns.values()) + " |", ""]
            if outside:
                lines += [*outside, ""]

        if unscheduled:
            label = "Date required" if en else "Требуется определить срок"
            for kr in unscheduled:
                lines.append("- " + label + " · " + _card(kr, en, v21=True))
            lines.append("")

        lines.extend(_decision_and_escalation_lines(data, goal, en))
        lines.append("")
    return lines
