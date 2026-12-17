"""Validate and replay criterion events, including the legacy Markdown ledger."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path
import re
from typing import Any, Mapping
import uuid

from ..core import evidence, state_store, storage
from .okr_core import (check_observation_date, check_quote, dated_observation, measured_date,
                       parse_number, require_line, verify_observation_source)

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
_YES_NO = re.compile(r'(?:^|[.;:!=—–]|\s-)\s*[«"]?(да|нет|yes|no|true|false)(?=\s*(?:$|[.,;!»"]))', re.I)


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
        raise ValueError("Для качественного критерия передайте подтверждённое да или нет.")
    return value


def _validate_observation(
    criterion: Mapping[str, Any], value: str | bool, date: str, quote: str, line: str | None = None,
) -> None:
    if criterion["kind"] == "numeric":
        if not isinstance(value, str):
            raise ValueError
        check_quote(value, criterion["unit"], date, quote, full_line=line, allow_counts=True)
        return
    def answers(text: str) -> set[bool]:
        return {word.casefold() in ("да", "yes", "true") for word in _YES_NO.findall(text)}
    # An entire multi-date line selected in the browser is also the saved quotation.
    if line is None and len(answers(quote)) > 1:
        line = quote
    if line is None:
        line = quote
        check_observation_date(date, line)
    else:
        line, quote, _ = dated_observation(date, line, quote)
    # The owner classifies the cited statement. Where the statement explicitly
    # records a yes/no answer, reject a contradictory submitted choice.
    full, excerpt = answers(line), answers(quote)
    bare = quote.strip().casefold() in ("да", "нет", "yes", "no", "true", "false")
    if ((full and value not in full) or (excerpt and value not in excerpt)
            or (bare and value not in full)):
        raise ValueError("Ответ да/нет расходится с указанной строкой источника.")
    if len(full) > 1 and len(excerpt) != 1:
        raise ValueError("Выберите точную цитату с ответом для этого критерия.")


def check_observation(
    root: Path, criterion: dict[str, Any], value: object, date: object, source: object,
) -> dict[str, Any]:
    value, date = _value(criterion, value), measured_date(date, observed=True)
    checked, line = verify_observation_source(root, source)
    _validate_observation(criterion, value, date, checked["quote"], line)
    return {"value": value, "date": date, "source": checked}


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
        criteria[identifier] = criterion
        return criterion
    criterion = criteria[identifier]
    if action == "target":
        if criterion["kind"] != "numeric" or not datetime.fromisoformat(event["changedAt"]).tzinfo:
            raise ValueError
        change = {k: event[k] for k in ("fromOperator", "fromTarget", "operator", "target", "changedAt")}
        _, change["target"] = check_comparison(change["operator"], change["target"])
        if change["fromTarget"] is not None:
            change["fromTarget"] = parse_number(change["fromTarget"])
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
        value = _value(criterion, event["value"])
        date = measured_date(event["date"])
        source = evidence.linked_source(event["source"], allow_originals=True)
        _validate_observation(criterion, value, date, source["quote"])
        ledger = criterion["baselineHistory" if action == "baseline" else "history"]
        ledger.append({"value": value, "date": date, "source": source})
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
