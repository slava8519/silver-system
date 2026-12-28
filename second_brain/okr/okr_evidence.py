"""Pure OKR evidence protection, number normalization, and criterion/note validators."""

from __future__ import annotations

from decimal import Decimal
import re
from typing import Any, Mapping, Sequence

from ..core import evidence

_MONTH_RE = re.compile(r"(?!0000)[0-9]{4}-(?:0[1-9]|1[0-2])")
_NUMBER_RE = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)")


def parse_number(value: object) -> str:
    """Preserve the decimal precision of CLI inputs, including a decimal comma."""
    if type(value) is float:
        value = format(Decimal(str(value)), "f")
    raw = str(value).strip().replace(",", ".").replace("−", "-")
    if len(raw) > 128 or not _NUMBER_RE.fullmatch(raw):
        raise ValueError("Укажите конечное десятичное число.")
    number = Decimal(raw)
    if not number:
        return "0"
    plain = format(number, "f")
    normalized = plain.rstrip("0").rstrip(".") if "." in plain else plain
    # A shorthand such as .000…1 can grow by one character on normalization.
    # Reject it before persistence if the stored value would be unreadable.
    if len(normalized) > 128:
        raise ValueError("Укажите число длиной до 128 символов.")
    return normalized


def validate_display_note(value: object) -> str | None:
    """Validate optional single-line measurement context note (<= 60 chars)."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Подпись контекста замера должна быть строкой.")
    if any(ord(ch) < 32 for ch in value):
        raise ValueError("Подпись контекста замера должна занимать одну строку без управляющих символов.")
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > 60:
        raise ValueError("Подпись контекста замера не должна превышать 60 символов.")
    if "<!--" in cleaned or "[[" in cleaned or "]]" in cleaned:
        raise ValueError("Подпись контекста замера содержит недопустимую разметку.")
    return cleaned


def protect_evidence_text(row: dict[str, Any]) -> dict[str, Any]:
    """Withhold free text that can repeat a restricted original, including the prior version of an edit."""
    def hidden(ref: Any) -> bool:
        return bool(isinstance(ref, dict) and ref.get("unavailable")
                    and isinstance(ref.get("path"), str) and evidence.is_original_path(ref["path"]))

    def unavailable(ref: Any) -> bool:
        return bool(isinstance(ref, dict) and ref.get("unavailable"))

    if any(hidden(ref) for ref in row.get("proposalSources") or ()):
        row.update(proposedMonth=None, proposalReason="", proposalUnavailable=True)
    if row.get("dueChanges") and row["dueChanges"][-1].get("evidenceUnavailable"):
        row["dueReason"] = None
    if hidden(row.get("source")) or any(hidden(ref) for ref in row.get("sources") or ()):
        if row.get("customerDecision") is True:
            row.update(customerDecision=False, evidenceUnavailable=True)
        for field in ("reason", "dueReason", "text", "blocked", "action"):
            if row.get(field):
                row[field] = ""
        if row.get("field") in ("latest", "brief"):
            row["after"] = ""
        for field in ("dateEvidence", "reportedEvidence"):
            row.pop(field, None)
    if unavailable(row.get("source")) or any(unavailable(ref) for ref in row.get("sources") or ()):
        if row.get("displayNote"):
            row["displayNote"] = ""
    if row.get("field") in ("latest", "brief") and any(hidden(ref) for ref in row.get("beforeSources") or ()):
        row["before"] = ""
    return row


def validate_monthly_targets(
    value: object, *, kind: str, period: str, ratio: bool,
) -> dict[str, str] | None:
    """Validate optional per-month target overrides for numeric monthly criteria."""
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError("Помесячные пороги должны быть словарём {ГГГГ-ММ: значение}.")
    if not value:
        return {}
    if kind != "numeric" or period != "month":
        raise ValueError("Помесячные пороги допустимы только для числовых критериев с периодом month.")
    normalized: dict[str, str] = {}
    for month, raw_target in value.items():
        if not isinstance(month, str) or not _MONTH_RE.fullmatch(month):
            raise ValueError("Ключ помесячного порога должен быть месяцем в формате ГГГГ-ММ.")
        if raw_target is None or type(raw_target) is bool:
            raise ValueError("Помесячный порог должен быть числом.")
        number = parse_number(raw_target)
        if ratio and not 0 <= Decimal(number) <= 100:
            raise ValueError("Помесячный порог доли должен быть от 0 до 100.")
        normalized[month] = number
    return {key: normalized[key] for key in sorted(normalized)}


def _valid_linear_threshold(
    operator: str | None, threshold: str, baseline_value: str | None,
) -> bool:
    target_dec = Decimal(threshold)
    if operator == ">=":
        if target_dec > 0:
            return True
        return baseline_value is not None and target_dec > Decimal(parse_number(baseline_value))
    if operator == "<=":
        return baseline_value is not None and Decimal(parse_number(baseline_value)) > target_dec
    return False


def validate_proportional(
    proportional: object,
    *,
    kind: str,
    operator: str | None,
    target: str | None,
    baseline: Mapping[str, Any] | None = None,
    baseline_history: Sequence[Mapping[str, Any]] | None = None,
    monthly_targets: Mapping[str, str] | None = None,
) -> bool:
    """Validate proportional scoring eligibility and linear scale bounds."""
    if type(proportional) is not bool:
        raise ValueError("Укажите логическое значение proportional.")
    if not proportional:
        return False
    if kind != "numeric":
        raise ValueError("Пропорциональный зачёт применим только к числовому критерию.")
    if operator not in (">=", "<=") or target is None:
        raise ValueError("Пропорциональный зачёт требует линейной шкалы (>= или <= с порогом).")
    base_val: str | None = None
    if baseline is not None and baseline.get("value") is not None:
        base_val = str(baseline["value"])
    elif baseline_history:
        latest = max(baseline_history, key=lambda item: str(item.get("date", "")))
        if latest.get("value") is not None:
            base_val = str(latest["value"])
    thresholds = [target, *(monthly_targets.values() if monthly_targets else ())]
    if not all(_valid_linear_threshold(operator, t, base_val) for t in thresholds):
        raise ValueError(
            "Для пропорционального зачёта нужна положительная шкала (>= с порогом > 0 или > базы, "
            "либо <= с базой > порога)."
        )
    return True
