"""Frozen v2 rendering. Preserve one output line per protected fragment on redaction."""

from __future__ import annotations

from decimal import Decimal

from ..core import storage
from .delivery_types import DeliveryMetric, DeliveryReportContent, DeliveryResult


def _cell(value: str) -> str:
    return storage.markdown_label(" ".join(value.splitlines())).replace("|", "&#124;")


def _metric(row: DeliveryMetric, en: bool) -> str:
    def number(value: object) -> str:
        return str(value) if en else str(value).replace(".", ",")

    unit = row.get("unit") or ""
    reading = row.get("measurement")
    value = reading.get("value") if reading else None
    if row.get("status") == "noBase":
        fact = "No denominator" if en else "Нет базы для расчёта"
    elif value is None:
        fact = {"stale": ("Устарело", "Stale"), "incompatible": ("Несопоставимо", "Incompatible"),
                "unavailable": ("Нет доступа", "Unavailable")}.get(str(row.get("status")), ("Нет замера", "No reading"))[int(en)]
    elif isinstance(value, bool):
        fact = ("Yes" if en else "Да") if value else ("No" if en else "Нет")
    else:
        fact = f"{number(value)} {unit}".strip()
    if row.get("status") == "interim":
        fact += " (interim)" if en else " (промежуточный)"
    target = ""
    if row["kind"] == "boolean":
        target = "Target: yes" if en else "Цель — да"
    elif row.get("target") is not None:
        op = str(row.get("operator") or "")
        sign = {">=": "≥", "<=": "≤"}.get(op, op)
        target = f"{sign} {number(row['target'])} {unit}".strip()
    return _cell(" · ".join(filter(None, (row.get("shortLabel") or row["title"], fact, target,
                                         row.get("window"), reading.get("date") if reading else None))))


def _card(row: DeliveryResult, en: bool) -> str:
    parts = [_cell(row["title"])]
    if row["deliveryStatus"] == "proposed":
        parts.append("Pending confirmation" if en else "На подтверждении")
    outcome = row.get("outcome") or {}
    due_val = outcome.get("due")
    if due_val:
        parts.append(due_val)
    comp_val = outcome.get("completed")
    if comp_val:
        parts.append(("Delivered " if en else "Сдано ") + comp_val)
    parts.extend(_metric(metric, en) for metric in row["metrics"])
    return "<br>".join(parts)


def delivery_lines(data: DeliveryReportContent, en: bool) -> list[str]:
    lines: list[str] = []
    months = data["months"]
    for goal in data["objectives"]:
        title = goal["title"]
        work_readiness = goal.get("workReadiness")
        if work_readiness is not None:
            value = str(Decimal(work_readiness).quantize(Decimal("0.1")))
            title += " · " + ("≈" if goal.get("workEstimated") else "") + (value if en else value.replace(".", ",")) + "%"
        elif goal.get("planned"):
            title += " · Planned" if en else " · Запланировано"
        lines.extend(["## " + _cell(title), ""])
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
        lines.append("")
    return lines
