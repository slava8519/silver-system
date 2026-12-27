"""Validate and replay criterion events, including the legacy Markdown ledger."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import re
from typing import Any, Mapping
import uuid

from ..core import evidence, state_store, storage
from ..core.types import validate_literal_span
from .metric_periods import PERIOD_FIELDS, options, observation_fields
from .okr_core import (
    check_observation_date,
    check_quote,
    dated_observation,
    measured_date,
    parse_number,
    ratio_observation,
    require_line,
    validate_ratio_values,
    verify_observation_source,
)

Criteria = dict[str, dict[str, Any]]
SourceLines = list[tuple[int, Any]]


def weight_value(value: object) -> str | None:
    if value is None:
        return None
    number = parse_number(value)
    if not 0 <= Decimal(number) <= 1:
        raise ValueError("Вес критерия должен быть от 0 до 1.")
    return number


_BEGIN, _END = "<!-- okr-criteria -->", "<!-- /okr-criteria -->"
_PREFIX = " <!-- okr-criterion: "
_OPERATORS = ("<=", ">=", "=")
_SYMBOLS = {"<=": "≤", ">=": "≥", "=": "="}


def criterion_id(identifier: str, request_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"second-brain/criterion/{identifier}/{request_id}"))


def check_comparison(operator: str | None, target: object) -> tuple[str, str]:
    if operator is None or operator not in _OPERATORS:
        raise ValueError("Выберите условие сравнения <=, >= или =.")
    return operator, parse_number(target)


def _value(criterion: Mapping[str, Any], value: object) -> str | bool:
    if criterion["kind"] == "numeric":
        return parse_number(value)
    if type(value) is not bool:
        raise ValueError("Для качественного критерия передайте логическое значение (true или false).")
    return value


def check_observation(
    root: Path,
    criterion: dict[str, Any],
    value: object,
    date: object,
    source: object,
    *,
    numerator: object = None,
    denominator: object = None,
    baseline: bool = False,
    literal_span: object = None,
) -> dict[str, Any]:
    day = measured_date(date, observed=True)
    checked, line = verify_observation_source(root, source)
    if literal_span is not None:
        start, end = validate_literal_span(checked["quote"], literal_span)
        if checked.get("literal_span") is not None and checked["literal_span"] != [start, end]:
            raise ValueError("Укажите единый участок literal_span без расхождений.")
        checked = {**checked, "literal_span": [start, end]}
    effective_span = checked.get("literal_span")
    details = observation_fields(criterion, day)
    if "period" in details:
        details["recordedAt"] = datetime.now(timezone.utc).isoformat()
    if criterion.get("ratio") and not baseline:
        if value is not None:
            raise ValueError("Доля вычисляется из числителя и знаменателя. Не передавайте готовый процент.")
        pair = ratio_observation(
            numerator, denominator, day, checked["quote"], full_line=line, literal_span=effective_span,
        )
        return {**details, **pair, "date": day, "source": checked}
    if numerator is not None or denominator is not None:
        raise ValueError("Счёт числителя и знаменателя применим только к фактическому замеру доли.")
    actual = _value(criterion, value)
    if criterion["kind"] == "numeric":
        assert isinstance(actual, str)
        check_quote(
            actual, criterion["unit"], day, checked["quote"],
            full_line=line, allow_counts=True, literal_span=effective_span,
        )
    else:
        if effective_span is not None:
            raise ValueError("Для качественного критерия literal_span не используется.")
        dated_observation(day, line, checked["quote"])
    return {**details, "value": actual, "date": day, "source": checked}


def _visible(event: Mapping[str, Any], criterion: Mapping[str, Any]) -> str:
    title = storage.markdown_label(criterion["title"])
    kind = event["event"]
    unit = storage.markdown_label(criterion["unit"]) if criterion["kind"] == "numeric" else ""
    if kind == "define":
        rule = "подтверждение да/нет"
        if criterion["kind"] == "numeric":
            rule = f'{_SYMBOLS[event["operator"]]} {event["target"]} {unit}'
            if criterion["primary"]:
                rule += " · основная метрика КР"
        return f"- Критерий · {title} · {rule}"
    if kind == "target":
        old_value = "—" if event["fromTarget"] is None else event["fromTarget"]
        old_rule = " ".join(filter(None, (_SYMBOLS.get(event["fromOperator"]), old_value)))
        new_rule = f'{_SYMBOLS[event["operator"]]} {event["target"]}'
        return f'- Ориентир · {title} · {old_rule} → {new_rule} {unit} · {event["changedAt"]}'
    label = "База" if kind == "baseline" else "Факт"
    value = (event["value"] + " " + unit if criterion["kind"] == "numeric" else ("да" if event["value"] else "нет"))
    source = event["source"]
    link = storage.markdown_link(f'{source["path"]}, строка {source["line"]}', source["path"], event["directory"])
    return f'- {label} · {title} · {event["date"]} · {value} · {link}'


def event_to_state(event: dict[str, Any]) -> dict[str, Any]:
    cleaned = {k: v for k, v in event.items() if k != "directory"}
    if isinstance(cleaned.get("source"), dict):
        cleaned["source"] = {k: v for k, v in cleaned["source"].items() if k != "href"}
    return cleaned


def _basis(event: dict[str, Any], source_lines: SourceLines | None, line_number: int) -> dict[str, Any]:
    basis = {k: event[k] for k in ("changedAt", "actor", "ownerConfirmed", "reason") if k in event}
    if "changedAt" in basis and not datetime.fromisoformat(basis["changedAt"]).tzinfo:
        raise ValueError
    if (basis.get("actor") not in (None, "manual", "ai") or type(basis.get("ownerConfirmed", False)) is not bool):
        raise ValueError
    if "reason" in basis:
        require_line(basis["reason"], "основание")
    if "source" in event:
        basis["source"] = evidence.linked_source(event["source"], allow_originals=True)
        if source_lines is not None:
            source_lines.append((line_number, basis["source"]))
    return basis


def replay_event(
    criteria: Criteria, event: dict[str, Any], *, line_number: int = 0, source_lines: SourceLines | None = None,
) -> dict[str, Any]:
    if not isinstance(event, dict):
        raise ValueError
    identifier = event["id"]
    if not isinstance(identifier, str) or str(uuid.UUID(identifier)) != identifier:
        raise ValueError
    action = event["event"]
    if action == "define":
        if identifier in criteria or type(event["primary"]) is not bool:
            raise ValueError
        criterion = {k: event[k] for k in ("id", "kind", "title", "primary", "unit", "operator", "target")}
        require_line(criterion["title"], "название критерия")
        if criterion["kind"] == "numeric":
            require_line(criterion["unit"], "единицу измерения")
            _, criterion["target"] = check_comparison(criterion["operator"], criterion["target"])
            if criterion["primary"] and any(c["primary"] for c in criteria.values()):
                raise ValueError
        elif (criterion["kind"] != "boolean" or criterion["primary"]
              or any(criterion[k] is not None for k in ("unit", "operator", "target"))):
            raise ValueError
        criterion.update(
            history=[], baselineHistory=[], targetHistory=[], resolutionHistory=[],
            weight=weight_value(event.get("weight")),
            requestHash=event["requestHash"],
        )
        if "period" in event:
            criterion.update(options(criterion["kind"], criterion["unit"], criterion["target"],
                                     **{k: event[k] for k in PERIOD_FIELDS}))
        if "changedAt" in event:
            criterion["definition"] = _basis(event, source_lines, line_number)
        criteria[identifier] = criterion
        return criterion
    criterion = criteria[identifier]
    if action == "target":
        if criterion["kind"] != "numeric" or not datetime.fromisoformat(event["changedAt"]).tzinfo:
            raise ValueError
        change = {k: event[k] for k in ("fromOperator", "fromTarget", "operator", "target", "changedAt")}
        change.update(_basis(event, source_lines, line_number))
        _, change["target"] = check_comparison(change["operator"], change["target"])
        if change["fromTarget"] is not None:
            change["fromTarget"] = parse_number(change["fromTarget"])
        if "period" in event:
            change["unit"] = require_line(event["unit"], "единицу измерения")
            change.update(options("numeric", change["unit"], change["target"], **{k: event[k] for k in PERIOD_FIELDS}))
            for key, default in (("unit", None), ("period", "point"), ("mode", "once"), ("ratio", False)):
                change["from" + key.title()] = criterion.get(key, default)
                criterion[key] = change[key]
        criterion["targetHistory"].append(change)
        criterion.update(operator=change["operator"], target=change["target"])
    elif action == "weight":
        if not datetime.fromisoformat(event["changedAt"]).tzinfo:
            raise ValueError
        criterion["weight"] = weight_value(event.get("weight"))
    elif action == "resolve":
        status = storage.validate_resolution(event.get("resolution"))
        if status is None:
            raise ValueError
        res_date = measured_date(event["date"])
        actor = event.get("actor")
        owner_confirmed = event.get("ownerConfirmed")
        if actor not in ("manual", "ai") or type(owner_confirmed) is not bool:
            raise ValueError
        reason = event.get("reason")
        if reason is not None:
            require_line(reason, "основание")
        src = event.get("source")
        if src is not None:
            src = evidence.linked_source(src, allow_originals=True)
            if source_lines is not None:
                source_lines.append((line_number, src))
        elif status == "accepted_by_stakeholder" or not (reason and (actor == "manual" or owner_confirmed)):
            raise ValueError
        entry = {
            "status": status,
            "date": res_date,
            "reason": reason,
            "actor": actor,
            "ownerConfirmed": owner_confirmed,
            "source": src,
            **({"changedAt": event["changedAt"]} if event.get("changedAt") else {}),
        }
        history = criterion["resolutionHistory"]
        history.append(entry)
        # Backfilled decisions belong to their effective date. Preserve the
        # append order of same-day corrections and the original event journal.
        if len(history) > 1 and history[-2]["date"] > res_date:
            history.sort(key=lambda decision: decision["date"])
    elif action in ("measure", "baseline"):
        if (action == "baseline" and criterion["kind"] != "numeric"
                or action == "measure" and criterion["primary"]):
            raise ValueError
        date = measured_date(event["date"])
        source = evidence.linked_source(event["source"], allow_originals=True)
        details = observation_fields(criterion, date)
        if "recordedAt" in event:
            if not datetime.fromisoformat(event["recordedAt"]).tzinfo:
                raise ValueError
            details["recordedAt"] = event["recordedAt"]
        if any(event.get(k) != expected for k, expected in details.items()
               if not (k == "unit" and k not in event and not event.get("period"))):
            raise ValueError
        span = event.get("literal_span")
        if span is None:
            span = source.get("literal_span")
        elif source.get("literal_span") is not None and list(validate_literal_span(source["quote"], span)) != source["literal_span"]:
            raise ValueError
        if criterion.get("ratio") and action == "measure":
            check_observation_date(date, source["quote"])
            value = validate_ratio_values(event["numerator"], event["denominator"], event["value"])
            if span is not None:
                ratio_observation(event["numerator"], event["denominator"], date, source["quote"], literal_span=span)
            details.update(value=value, numerator=int(str(event["numerator"])), denominator=int(str(event["denominator"])))
        else:
            value = _value(criterion, event["value"])
            check_observation_date(date, source["quote"])
            if criterion["kind"] == "numeric":
                assert isinstance(value, str)
                check_quote(value, criterion["unit"], date, source["quote"], allow_counts=True, literal_span=span)
            elif span is not None:
                raise ValueError
            details["value"] = value
        ledger = criterion["baselineHistory" if action == "baseline" else "history"]
        ledger.append({**details, "date": date, "source": source})
        if source_lines is not None:
            source_lines.append((line_number, source))
    else:
        raise ValueError
    return criterion


def _legacy_read_events(
    record: Mapping[str, Any], *, source_lines: SourceLines | None = None,
) -> tuple[Criteria, int | None, list[dict[str, Any]]]:
    lines = record["body"].splitlines()
    if not any(marker in record["body"] for marker in (_BEGIN, _END, _PREFIX)):
        return {}, None, []
    try:
        if lines.count(_BEGIN) != 1 or lines.count(_END) != 1:
            raise ValueError
        begin, end = lines.index(_BEGIN), lines.index(_END)
        if begin >= end:
            raise ValueError
        criteria: Criteria = {}
        events = []
        for i, line in enumerate(lines):
            if _PREFIX not in line:
                if begin < i < end and line.startswith(("- Критерий · ", "- Ориентир · ", "- Факт · ", "- База · ")):
                    raise ValueError
                continue
            if not begin < i < end or not line.endswith(" -->"):
                raise ValueError
            visible, encoded = line.rsplit(_PREFIX, 1)
            event = json.loads(encoded[:-4])
            criterion = replay_event(criteria, event, line_number=record["body_start"] + i, source_lines=source_lines)
            if visible != _visible(event, criterion):
                raise ValueError
            events.append(event_to_state(event))
        return criteria, end, events
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise storage.ConflictError(f'Проверьте раздел критериев в «{record["title"]}».') from error


def read_events(
    record: Mapping[str, Any], *, root: Path | None = None, source_lines: SourceLines | None = None,
) -> tuple[Criteria, list[dict[str, Any]]]:
    present, raw = state_store.get_domain(root, "key_result", record.get("id"), "criteriaEvents")
    if present:
        try:
            if not isinstance(raw, list):
                raise ValueError
            criteria: Criteria = {}
            events = []
            for event in raw:
                replay_event(criteria, event, line_number=0, source_lines=source_lines)
                events.append(event_to_state(event))
            return criteria, events
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            raise storage.ConflictError(f'Проверьте раздел критериев в «{record["title"]}».') from error
    criteria, _, events = _legacy_read_events(record, source_lines=source_lines)
    return criteria, events


def read_criteria(
    record: Mapping[str, Any], *, root: Path | None = None, source_lines: SourceLines | None = None,
) -> tuple[Criteria, None]:
    criteria, _ = read_events(record, root=root, source_lines=source_lines)
    return criteria, None
