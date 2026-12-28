"""Validate and replay criterion events, including the legacy Markdown ledger."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, localcontext
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping
import uuid

from ..core import evidence, state_store, storage
from ..work import api as plan_core
from ..core.types import Record, validate_literal_span
from .contracts import CardEntry, ResultService
from .metric_bindings import metric_bindings
from .metric_periods import PERIOD_FIELDS, options, observation_fields
from .okr_core import (
    check_observation_date,
    check_quote,
    check_write_base,
    dated_observation,
    measured_date,
    parse_number,
    ratio_observation,
    require_line,
    validate_ratio_values,
    verify_observation_source,
)
from .okr_evidence import (
    validate_display_note,
    validate_monthly_targets,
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


def active_weight(criteria: Mapping[str, Mapping[str, Any]]) -> Decimal:
    with localcontext() as context:
        context.prec = 600
        return sum((
            Decimal(c["weight"]) for c in criteria.values()
            if c.get("weight") is not None
            and not (c["resolutionHistory"] and c["resolutionHistory"][-1]["status"] == "cancelled")
        ), Decimal(0))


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
    display_note: str | None = None,
) -> dict[str, Any]:
    day = measured_date(date, observed=True)
    note = validate_display_note(display_note)
    if baseline and note is not None:
        raise ValueError("Подпись контекста применима только к фактическому замеру.")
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
    if note is not None:
        details["displayNote"] = note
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


def _replay_rename(
    criterion: dict[str, Any],
    event: dict[str, Any],
    source_lines: SourceLines | None,
    line_number: int,
) -> None:
    if not datetime.fromisoformat(event["changedAt"]).tzinfo:
        raise ValueError
    _basis(event, source_lines, line_number)
    if event.get("actor") not in ("manual", "ai"):
        raise ValueError
    old_title = require_line(event["fromTitle"], "прежнее название критерия")
    if old_title != criterion["title"]:
        raise ValueError
    new_title = require_line(event["title"], "название критерия")
    if "shortLabel" in event:
        short_raw = event["shortLabel"]
        if short_raw is None:
            criterion.pop("shortLabel", None)
        else:
            short_label = require_line(short_raw, "короткую подпись критерия")
            if len(short_label) > 80:
                raise ValueError
            criterion["shortLabel"] = short_label
    criterion["title"] = new_title


def _replay_delete(
    criteria: Criteria,
    identifier: str,
    criterion: dict[str, Any],
    event: dict[str, Any],
    source_lines: SourceLines | None,
    line_number: int,
) -> None:
    if not datetime.fromisoformat(event["changedAt"]).tzinfo:
        raise ValueError
    _basis(event, source_lines, line_number)
    if event.get("actor") not in ("manual", "ai"):
        raise ValueError
    if criterion["history"] or criterion["baselineHistory"] or criterion["resolutionHistory"]:
        raise ValueError
    criteria.pop(identifier)


def _replay_define(
    criteria: Criteria,
    identifier: str,
    event: dict[str, Any],
    *,
    line_number: int,
    source_lines: SourceLines | None,
) -> dict[str, Any]:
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
    if "monthlyTargets" in event:
        mt = validate_monthly_targets(
            event["monthlyTargets"],
            kind=criterion["kind"],
            period=criterion.get("period", "point"),
            ratio=criterion.get("ratio", False),
        )
        if mt:
            criterion["monthlyTargets"] = mt
    if "proportional" in event:
        prop = event["proportional"]
        if type(prop) is not bool:
            raise ValueError
        if prop:
            if criterion["kind"] != "numeric" or criterion["operator"] not in (">=", "<="):
                raise ValueError
            criterion["proportional"] = True
    if "changedAt" in event:
        criterion["definition"] = _basis(event, source_lines, line_number)
    criteria[identifier] = criterion
    return criterion


def _replay_target(
    criterion: dict[str, Any],
    event: dict[str, Any],
    *,
    line_number: int,
    source_lines: SourceLines | None,
) -> None:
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
    if "monthlyTargets" in event or "fromMonthlyTargets" in event:
        mt = validate_monthly_targets(
            event.get("monthlyTargets"),
            kind="numeric",
            period=criterion.get("period", "point"),
            ratio=criterion.get("ratio", False),
        )
        change["fromMonthlyTargets"] = criterion.get("monthlyTargets")
        if mt:
            criterion["monthlyTargets"] = mt
            change["monthlyTargets"] = mt
        else:
            criterion.pop("monthlyTargets", None)
            change["monthlyTargets"] = None
    if criterion.get("monthlyTargets") and criterion.get("period", "point") != "month":
        raise ValueError
    if "proportional" in event or "fromProportional" in event:
        prop = event.get("proportional")
        if type(prop) is not bool:
            raise ValueError
        if prop and change["operator"] not in (">=", "<="):
            raise ValueError
        change["fromProportional"] = bool(criterion.get("proportional", False))
        change["proportional"] = prop
        if prop:
            criterion["proportional"] = True
        else:
            criterion.pop("proportional", None)
    if criterion.get("proportional") and change["operator"] not in (">=", "<="):
        raise ValueError
    criterion["targetHistory"].append(change)
    criterion.update(operator=change["operator"], target=change["target"])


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
        return _replay_define(criteria, identifier, event, line_number=line_number, source_lines=source_lines)
    criterion = criteria[identifier]
    if action == "target":
        _replay_target(criterion, event, line_number=line_number, source_lines=source_lines)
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
        if action == "baseline":
            if event.get("displayNote") is not None:
                raise ValueError
        elif "displayNote" in event:
            note = validate_display_note(event["displayNote"])
            if note is not None:
                details["displayNote"] = note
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
    elif action == "rename":
        _replay_rename(criterion, event, source_lines, line_number)
    elif action == "delete":
        _replay_delete(criteria, identifier, criterion, event, source_lines, line_number)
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


def tx_entry(
    root: Path,
    path: Path,
    before: bytes | None,
    after: bytes | None,
    *,
    record_kind: str,
    record_id: str,
    paired_path: Path | None = None,
) -> dict[str, Any]:
    return {
        "rel_path": path.relative_to(root).as_posix(),
        "record_kind": record_kind,
        "record_id": record_id,
        "action": "create" if before is None else ("delete" if after is None else "update"),
        "before_bytes": before,
        "after_bytes": after,
        "paired_path": paired_path.relative_to(root).as_posix() if paired_path is not None else None,
    }


def tx_guards(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    guards: list[dict[str, Any]] = []
    for entry in entries:
        after_bytes = entry["after_bytes"]
        if after_bytes is None:
            guards.append({
                "guard_type": "file_absent", "target_kind": entry["record_kind"],
                "target_id": entry["record_id"], "rel_path": entry["rel_path"], "expected": {"absent": True},
            })
        else:
            guards.append({
                "guard_type": "file_sha256", "target_kind": entry["record_kind"],
                "target_id": entry["record_id"], "rel_path": entry["rel_path"],
                "expected": {"sha256": hashlib.sha256(after_bytes).hexdigest(), "byteLen": len(after_bytes)},
            })
    return guards


def normalize_short_label(short_label: object) -> str | None:
    if short_label is None:
        return None
    if not isinstance(short_label, str) or "\0" in short_label or (short_label and short_label.splitlines() != [short_label]):
        raise ValueError("Короткая подпись критерия должна занимать одну строку до 80 символов.")
    cleaned = short_label.strip()
    if not cleaned:
        return None
    if len(cleaned) > 80:
        raise ValueError("Короткая подпись критерия должна занимать одну строку до 80 символов.")
    return cleaned


def open_plan_binding_removals(
    root: Path, kr_id: str, match_cids: set[str],
) -> tuple[list[tuple[str, str, list[dict[str, Any]]]], int]:
    affected: list[tuple[str, str, list[dict[str, Any]]]] = []
    removed = 0
    for _, _, p_rec, _ in plan_core.PlanCards(root).entries("plan"):
        if plan_core.closed_metadata(p_rec) is not None:
            continue
        bindings = metric_bindings(root, p_rec["id"])
        filtered = [b for b in bindings if not (b["resultId"] == kr_id and b["criterionId"] in match_cids)]
        if len(filtered) != len(bindings):
            removed += len(bindings) - len(filtered)
            affected.append((p_rec["id"], p_rec["revision"], filtered))
    return affected, removed


def stage_delete_criterion_tx(
    service: ResultService,
    entry: CardEntry,
    *,
    updated_bytes: bytes,
    saved: Record,
    existing_events: list[dict[str, Any]],
    event: dict[str, Any],
    updated_criteria: Criteria,
    affected_plans: list[tuple[str, str, list[dict[str, Any]]]],
    is_primary: bool,
    cleared_fields: list[str],
    removed_bindings: int,
    criterion_title: str,
    actor: str,
    fp: str,
) -> dict[str, Any]:
    path, original, record, _ = entry
    cid = event["id"]
    s_path, s_before, s_after = state_store.prepare_domains(
        service.root, "key_result", record["id"], {"criteriaEvents": [*existing_events, event]},
    )
    state_store.apply_revision(service.root, saved, state_bytes=s_after)
    check_write_base(service.root, entry, s_before)
    receipt = service.summarize(path, saved, detailed=True, criteria=updated_criteria, ledger=[] if is_primary else None)
    tx_ops: list[tuple[Any, ...]] = []
    entries: list[dict[str, Any]] = []
    if updated_bytes != original:
        tx_ops.append((path, original, updated_bytes))
        entries.append(tx_entry(service.root, path, original, updated_bytes, record_kind="key_result", record_id=record["id"]))
        tx_ops.append((s_path, s_before, s_after, path))
        entries.append(tx_entry(service.root, s_path, s_before, s_after, record_kind="key_result", record_id=record["id"], paired_path=path))
    else:
        tx_ops.append((s_path, s_before, s_after))
        entries.append(tx_entry(service.root, s_path, s_before, s_after, record_kind="key_result", record_id=record["id"]))
    for pid, _, filtered in affected_plans:
        p_s_path, p_s_before, p_s_after = state_store.prepare_domains(
            service.root, "plan", pid, {"metricBindings": filtered},
        )
        tx_ops.append((p_s_path, p_s_before, p_s_after))
        entries.append(tx_entry(service.root, p_s_path, p_s_before, p_s_after, record_kind="plan", record_id=pid))
    return {
        "tx_ops": tx_ops, "entries": entries, "guards": tx_guards(entries),
        "target_kind": "key_result", "target_id": record["id"],
        "summary": {
            "action": "okr.criterion_delete", "criterionId": cid, "title": criterion_title,
            "primary": is_primary, "clearedCardFields": cleared_fields, "removedBindingsCount": removed_bindings,
            "actor": actor, "updatedPaths": [e["rel_path"] for e in entries], "entryCount": len(entries),
        },
        "result": {
            **receipt, "deletedCriterionId": cid, "criterionId": cid, "deletedTitle": criterion_title,
            "primary": is_primary, "clearedCardFields": cleared_fields, "removedBindingsCount": removed_bindings,
            "affectedPlanIds": [pid for pid, _, _ in affected_plans], "applied": True,
        },
        "request_fingerprint": fp,
    }
