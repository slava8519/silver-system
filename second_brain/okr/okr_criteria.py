"""Validate owner changes and persist criterion events for a key result."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, localcontext
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from .contracts import CardEntry, ResultService
from ..people.visibility_api import require_shared_sources
from ..core.types import Record
from ..core import evidence, plan_transaction, state_store, storage
from .okr_core import (check_revision, check_write_base, measured_date, observation_replayed, parse_key_result,
                       parse_number, require_line, valid_revision)
from .okr_evidence import validate_display_note, validate_monthly_targets, validate_proportional
from .metric_periods import options
from .okr_criteria_events import (
    Criteria, active_weight, check_comparison, check_observation as check_observation, criterion_id as criterion_id,
    event_to_state as event_to_state, normalize_short_label, open_plan_binding_removals,
    read_events as read_events, replay_event as replay_event, stage_delete_criterion_tx,
    tx_entry, tx_guards, weight_value, read_criteria as read_criteria,
)
from .okr_criteria_summary import criterion_page as criterion_page, summarize as summarize

UNSET = state_store.UNSET


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _save(
    service: ResultService, entry: CardEntry, existing_events: list[dict[str, Any]],
    check: Criteria, new_events: list[dict[str, Any]], *, target: str | None = None, unit: str | None = None,
) -> dict[str, Any]:
    path, original, record, header = entry
    # The caller has already replayed the entire prefix under this write lock.
    all_events = list(existing_events)
    previous = active_weight(check)
    for event in new_events:
        item = event_to_state(event)
        replay_event(check, item)
        all_events.append(item)
    # Restoring a cancelled criterion also restores its original weight. Permit
    # repairs to older overweight sets, but never increase an excess.
    if active_weight(check) > max(Decimal(1), previous):
        raise ValueError("Сумма весов активных критериев превышает 1. Сначала уменьшите другой вес.")
    domains: dict[str, Any] = {"criteriaEvents": all_events}
    ledger = None
    if unit and unit != record.get("unit"):
        # Older primary observations inherited the Markdown unit. Pin it before changing the header.
        from .okr_core import measurement_to_state, read_ledger
        ledger, _ = read_ledger(record, root=service.root)
        for _, reading in ledger:
            reading.setdefault("unit", record["unit"])
        domains["measurements"] = [measurement_to_state(obs) for _, obs in reversed(ledger)]
    s_path, s_before, s_after = state_store.prepare_domains(service.root, "key_result", record["id"], domains)
    updated = original
    saved = record.copy()
    if target is not None:
        header = storage.patch_header(header, record, {"target": target, **({"unit": unit} if unit else {})})
        updated = header + record["body"].encode("utf-8")
        saved, _ = parse_key_result(path, updated)
    state_store.apply_revision(service.root, saved, state_bytes=s_after)
    receipt = service.summarize(path, saved, detailed=True, criteria=check, ledger=ledger)
    check_write_base(service.root, entry, s_before)
    if target is not None:
        plan_transaction.publish(service.root, [(path, original, updated), (s_path, s_before, s_after, path)])
    else:
        s_path.parent.mkdir(parents=True, exist_ok=True)
        storage.replace_bytes(s_path, s_before, s_after)
    return receipt


def _active(service: ResultService, record: Record) -> None:
    if record.get("objective_id"):
        service.active_plan(service.objective(record["objective_id"])["planId"])


def _basis(
    service: ResultService, actor: str | None, owner_confirmed: bool, source: object, reason: str | None,
) -> dict[str, Any]:
    """Record the provenance of a definition without claiming an owner for legacy calls."""
    if actor not in (None, "manual", "ai") or type(owner_confirmed) is not bool:
        raise ValueError("Укажите автора и подтверждение владельца.")
    result: dict[str, Any] = {"changedAt": datetime.now(timezone.utc).isoformat()}
    if actor:
        result.update(actor=actor, ownerConfirmed=actor == "manual" or owner_confirmed)
    if reason is not None:
        result["reason"] = require_line(reason, "основание")
    if source is not None:
        checked, _ = evidence.verify_source_line(service.root, source, allow_originals=True)
        require_shared_sources(service.root, [checked])
        result["source"] = checked
    if owner_confirmed and actor != "manual" and not (source or reason):
        raise ValueError("Укажите источник решения или пояснение с подтверждением владельца.")
    return result


def add_criterion(
    service: ResultService, identifier: str, *, title: str, kind: str, revision: str, request_id: str,
    unit: str | None = None, operator: str | None = None, target: object = None, primary: bool = False,
    baseline: dict[str, Any] | None = None, weight: str | int | float | None = None,
    period: str = "point", mode: str = "once", ratio: bool = False,
    monthly_targets: Mapping[str, object] | None = None, proportional: bool = False,
    short_label: str | None = None,
    actor: str | None = None, owner_confirmed: bool = False, source: object = None, reason: str | None = None,
) -> dict[str, Any]:
    valid_revision(revision)
    title = require_line(title, "название критерия")
    norm_short = normalize_short_label(short_label)
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
        raise ValueError("Укажите устойчивый идентификатор запроса.")
    if kind not in ("numeric", "boolean") or type(primary) is not bool:
        raise ValueError("Выберите числовое условие или подтверждение да/нет.")
    cid = criterion_id(identifier, request_id)
    if target is not None:
        target = parse_number(target)
    if unit is not None:
        unit = require_line(unit, "единицу измерения")
    weight = weight_value(weight)
    with storage.write_lock(service.root):
        entry = service.find(identifier)
        path, _, record, _ = entry
        criteria, existing_events = read_events(record, root=service.root)
        params: list[Any] = [title, kind, primary, unit, operator, target]
        if weight is not None:
            params.append(["weight", weight])
        if kind == "boolean":
            if primary or any(v is not None for v in (unit, operator, target, baseline)):
                raise ValueError("Качественный критерий хранит подтверждение да/нет и его основание.")
            normalized_monthly = validate_monthly_targets(monthly_targets, kind=kind, period=period, ratio=ratio)
            is_proportional = validate_proportional(proportional, kind=kind, operator=None, target=None)
        else:
            if primary:
                if not record["unit"] or unit is not None and unit != record["unit"]:
                    raise ValueError("Основной критерий должен использовать единицу числовой метрики КР.")
                unit = record["unit"]
                if target is None:
                    target = criteria[cid]["target"] if cid in criteria else record.get("target")
            unit = require_line(unit, "единицу измерения")
            operator, target = check_comparison(operator, target)
            normalized_monthly = validate_monthly_targets(monthly_targets, kind=kind, period=period, ratio=ratio)
            is_proportional = validate_proportional(
                proportional, kind=kind, operator=operator, target=target,
                baseline=baseline, monthly_targets=normalized_monthly,
            )
        settings = options(kind, unit, target, period=period, mode=mode, ratio=ratio)
        if period != "point":
            params.append(settings)
        if normalized_monthly:
            params.append(["monthlyTargets", sorted(normalized_monthly.items())])
        if is_proportional:
            params.append(["proportional", True])
        if norm_short is not None:
            params.append(["shortLabel", norm_short])
        basis = _basis(service, actor, owner_confirmed, source, reason)
        if source is not None or reason is not None or owner_confirmed:
            ref = basis.get("source") or {}
            params.append(["basis", reason, owner_confirmed, ref.get("id"), ref.get("ref"), ref.get("quote")])
        definition: dict[str, Any] = {**basis, **settings, "id": cid, "event": "define", "kind": kind, "title": title, "unit": unit,
                      "operator": operator, "target": target, "primary": primary}
        if weight is not None:
            definition["weight"] = weight
        if normalized_monthly:
            definition["monthlyTargets"] = normalized_monthly
        if is_proportional:
            definition["proportional"] = True
        new_events = []
        if baseline is not None:
            if not isinstance(baseline, dict):
                raise ValueError("Укажите значение базы, дату и ссылку на строку.")
            obs = check_observation(
                service.root, definition, baseline.get("value"), baseline.get("date"), baseline.get("source"),
                baseline=True, literal_span=baseline.get("literal_span"),
            )
            checked = obs["source"]
            span = checked.get("literal_span")
            params.append([
                obs["value"], obs["date"], checked["id"], checked["ref"], checked["quote"],
                *([span] if span is not None else ()),
            ])
            new_events.append({"id": cid, "event": "baseline", **obs})
        definition["requestHash"] = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()
        if cid in criteria:
            if criteria[cid]["requestHash"] != definition["requestHash"]:
                raise storage.ConflictError("Ключ запроса использован с другими параметрами критерия.")
            return service.summarize(path, record, detailed=True, criteria=criteria)
        if primary and any(c["primary"] for c in criteria.values()):
            raise ValueError("Для основной метрики КР уже определён критерий.")
        check_revision(record, revision)
        _active(service, record)
        if primary and record.get("target") is not None and record["target"] != target:
            change = {**basis, "id": cid, "event": "target",
                      "fromOperator": None, "fromTarget": record["target"], "operator": operator, "target": target}
            for initial in new_events:
                if "version" in initial:
                    initial["version"] += 1
            new_events.insert(0, change)
        if norm_short is not None:
            new_events.append({"id": cid, "event": "rename", "fromTitle": title, "title": title,
                               "shortLabel": norm_short, "changedAt": definition["changedAt"], "actor": actor or "manual"})
        return _save(service, entry, existing_events, criteria, [definition, *new_events], target=target if primary else None)


def observe_criterion(
    service: ResultService, identifier: str, criterion_id: str, *, value: object = None, date: str, source: object,
    revision: str, baseline: bool = False, numerator: object = None, denominator: object = None,
    literal_span: object = None, display_note: str | None = None,
) -> dict[str, Any]:
    valid_revision(revision)
    if type(baseline) is not bool:
        raise ValueError("Нужно явно выбрать исходное значение или фактический замер.")
    note = validate_display_note(display_note)
    with storage.write_lock(service.root):
        entry = service.find(identifier)
        path, _, record, _ = entry
        criteria, existing_events = read_events(record, root=service.root)
        c = criteria.get(require_line(criterion_id, "ID критерия"))
        if c is None:
            raise FileNotFoundError("Критерий не найден в указанном КР.")
        if c["primary"] and not baseline:
            merged_source = source
            if literal_span is not None:
                if not isinstance(source, dict):
                    raise ValueError("Проверьте формат ссылки на строку.")
                if source.get("literal_span") is not None and list(source["literal_span"]) != (
                    list(literal_span) if isinstance(literal_span, (list, tuple)) else literal_span
                ):
                    raise ValueError("Укажите единый участок literal_span без расхождений.")
                merged_source = {**source, "literal_span": literal_span}
            if note is not None:
                return service.measure(identifier, value=value, date=date, source=merged_source, revision=revision,
                                       numerator=numerator, denominator=denominator, display_note=note)
            return service.measure(identifier, value=value, date=date, source=merged_source, revision=revision,
                                   numerator=numerator, denominator=denominator)
        if baseline and c["kind"] != "numeric":
            raise ValueError("Базовое значение применимо к числовому критерию.")
        obs = check_observation(service.root, c, value, date, source, baseline=baseline,
                                numerator=numerator, denominator=denominator, literal_span=literal_span,
                                display_note=note)
        history = c["baselineHistory" if baseline else "history"]
        if observation_replayed(reversed(history), obs, fresh_revision=revision == record["revision"]):
            return service.summarize(path, record, detailed=True, criteria=criteria)
        check_revision(record, revision)
        event = {"event": "baseline" if baseline else "measure", "id": criterion_id, **obs}
        return _save(service, entry, existing_events, criteria, [event])


def set_criterion_target(
    service: ResultService, identifier: str, criterion_id: str, *, operator: str, target: object, revision: str,
    unit: str | None = None, period: str | None = None, mode: str | None = None, ratio: bool | None = None,
    monthly_targets: Mapping[str, object] | None = None, clear_month_targets: bool = False,
    proportional: bool | None = None, short_label: object = UNSET,
    actor: str | None = None, owner_confirmed: bool = False, source: object = None, reason: str | None = None,
) -> dict[str, Any]:
    valid_revision(revision)
    if type(clear_month_targets) is not bool or (clear_month_targets and monthly_targets is not None):
        raise ValueError("Укажите либо monthlyTargets, либо clear_month_targets.")
    norm_short = UNSET if short_label is UNSET else normalize_short_label(short_label)
    operator, target = check_comparison(operator, target)
    with storage.write_lock(service.root):
        entry = service.find(identifier)
        path, _, record, _ = entry
        criteria, existing_events = read_events(record, root=service.root)
        c = criteria.get(require_line(criterion_id, "ID критерия"))
        if c is None:
            raise FileNotFoundError("Критерий не найден в указанном КР.")
        if c["kind"] != "numeric":
            raise ValueError("Выберите числовой критерий для изменения ориентира.")
        old_target = record.get("target") if c["primary"] else c["target"]
        unit = c["unit"] if unit is None else require_line(unit, "единицу измерения")
        prior = options("numeric", c["unit"], c["target"], period=c.get("period", "point"),
                        mode=c.get("mode", "once"), ratio=c.get("ratio", False))
        settings = options("numeric", unit, target, period=period if period is not None else prior["period"],
                           mode=mode if mode is not None else prior["mode"],
                           ratio=ratio if ratio is not None else prior["ratio"])
        old_monthly = c.get("monthlyTargets") or None
        if clear_month_targets:
            new_monthly: dict[str, str] | None = None
        elif monthly_targets is not None:
            new_monthly = validate_monthly_targets(
                monthly_targets, kind="numeric", period=settings["period"], ratio=settings["ratio"],
            ) or None
        else:
            new_monthly = old_monthly
            if new_monthly and settings["period"] != "month":
                raise ValueError("Помесячные пороги допустимы только при периоде month; передайте clear_month_targets=true.")
        old_prop = bool(c.get("proportional", False))
        new_prop = old_prop if proportional is None else validate_proportional(
            proportional, kind="numeric", operator=operator, target=target,
            baseline_history=c.get("baselineHistory"), monthly_targets=new_monthly,
        )
        if new_prop and proportional is None:
            validate_proportional(
                True, kind="numeric", operator=operator, target=target,
                baseline_history=c.get("baselineHistory"), monthly_targets=new_monthly,
            )
        target_changed = not (
            c["operator"] == operator and old_target == target and unit == c["unit"]
            and settings == prior and old_monthly == new_monthly and old_prop == new_prop
        )
        short_changed = norm_short is not UNSET and norm_short != c.get("shortLabel")
        if not target_changed and not short_changed:
            return service.summarize(path, record, detailed=True, criteria=criteria)
        check_revision(record, revision)
        _active(service, record)
        basis = _basis(service, actor, owner_confirmed, source, reason)
        events_to_save: list[dict[str, Any]] = []
        if target_changed:
            current = (c["targetHistory"] or [c.get("definition") or {}])[-1]
            protected = current.get("actor") == "manual" or current.get("ownerConfirmed") or old_target != c["target"]
            if protected and actor != "manual" and not (actor == "ai" and owner_confirmed):
                raise storage.ConflictError("Для изменения решения по критерию нужно подтверждение владельца.")
            change: dict[str, Any] = {
                **basis, "id": criterion_id, "event": "target",
                "fromTarget": old_target, "fromOperator": c["operator"], "operator": operator, "target": target,
                "unit": unit, **settings,
            }
            if new_monthly != old_monthly:
                change["fromMonthlyTargets"] = old_monthly
                change["monthlyTargets"] = new_monthly
            if new_prop != old_prop:
                change["fromProportional"] = old_prop
                change["proportional"] = new_prop
            events_to_save.append(change)
        if short_changed:
            events_to_save.append({
                "id": criterion_id, "event": "rename", "fromTitle": c["title"], "title": c["title"],
                "shortLabel": norm_short, "changedAt": basis["changedAt"], "actor": actor or "manual",
            })
        return _save(service, entry, existing_events, criteria, events_to_save,
                     target=target if (target_changed and c["primary"]) else None,
                     unit=unit if (target_changed and c["primary"]) else None)


def set_criterion_weight(
    service: ResultService, identifier: str, criterion_id: str, *, weight: str | int | float | None, revision: str,
) -> dict[str, Any]:
    valid_revision(revision)
    weight = weight_value(weight)
    with storage.write_lock(service.root):
        entry = service.find(identifier)
        path, _, record, _ = entry
        criteria, existing_events = read_events(record, root=service.root)
        cid = require_line(criterion_id, "ID критерия")
        c = criteria.get(cid)
        if c is None:
            raise FileNotFoundError("Критерий не найден в указанном КР.")
        if c.get("weight") == weight:
            return service.summarize(path, record, detailed=True, criteria=criteria)
        check_revision(record, revision)
        _active(service, record)
        change = {"id": cid, "event": "weight", "weight": weight, "changedAt": datetime.now(timezone.utc).isoformat()}
        return _save(service, entry, existing_events, criteria, [change])


def resolve_criterion(
    service: ResultService, identifier: str, criterion_id: str, *, resolution: str, date: str, revision: str,
    source: object = None, reason: str | None = None, actor: str = "manual", owner_confirmed: bool = True,
) -> dict[str, Any]:
    """Set stakeholder acceptance, cancellation, or return to measured evaluation for a criterion."""
    valid_revision(revision)
    status = storage.validate_resolution(resolution)
    if status is None:
        raise ValueError("Укажите статус закрытия критерия: measured, accepted_by_stakeholder или cancelled.")
    res_date = measured_date(date, observed=True)
    if actor not in ("manual", "ai") or type(owner_confirmed) is not bool:
        raise ValueError("Укажите автора и подтверждение владельца.")
    if reason is not None:
        reason = require_line(reason, "основание")
    if status == "accepted_by_stakeholder":
        if source is None:
            raise ValueError("Для приёмки заказчиком (accepted_by_stakeholder) нужна ссылка на источник решения.")
        if not reason:
            raise ValueError("Для приёмки заказчиком (accepted_by_stakeholder) укажите краткое основание решения.")
    elif source is None and not (reason and (actor == "manual" or owner_confirmed)):
        raise ValueError("Укажите источник решения или пояснение с подтверждением владельца.")
    with storage.write_lock(service.root):
        entry = service.find(identifier)
        path, _, record, _ = entry
        criteria, existing_events = read_events(record, root=service.root)
        cid = require_line(criterion_id, "ID критерия")
        c = criteria.get(cid)
        if c is None:
            raise FileNotFoundError("Критерий не найден в указанном КР.")
        checked_source = None
        if source is not None:
            checked_source, _ = evidence.verify_source_line(service.root, source, allow_originals=True)
            require_shared_sources(service.root, [checked_source])
        hist = c.get("resolutionHistory", [])
        if hist:
            same_day = next((r for r in reversed(hist) if r["date"] == res_date), None)
            if same_day:
                last_src = {k: v for k, v in same_day["source"].items() if k != "href"} if same_day.get("source") else None
                # The owner may confirm the exact statement already entered by an agent.
                confirmed_now = (actor == "manual" or owner_confirmed) and (
                    same_day["actor"] == "ai" and not same_day["ownerConfirmed"])
                if (not confirmed_now and same_day["status"] == status
                        and same_day.get("reason") == reason and last_src == checked_source):
                    return service.summarize(path, record, detailed=True, criteria=criteria)
            if actor == "ai" and not owner_confirmed and any(
                row["actor"] == "manual" or row["ownerConfirmed"] for row in (hist[-1], same_day) if row
            ):
                raise storage.ConflictError("Для изменения решения по критерию нужно подтверждение владельца.")
        check_revision(record, revision)
        _active(service, record)
        event = {
            "id": cid,
            "event": "resolve",
            "resolution": status,
            "date": res_date,
            "reason": reason,
            "actor": actor,
            "ownerConfirmed": owner_confirmed,
            "source": checked_source,
            "changedAt": datetime.now(timezone.utc).isoformat(),
        }
        return _save(service, entry, existing_events, criteria, [event])


def prepare_rename_criterion(
    service: ResultService,
    kr_id: str,
    criterion_id: str,
    *,
    title: str,
    short_label: object = UNSET,
    revision: str,
    actor: str = "manual",
) -> dict[str, Any]:
    """Validate and stage a criterion rename without writing to disk."""
    valid_revision(revision)
    kr_id = require_line(kr_id, "ID ключевого результата")
    cid = require_line(criterion_id, "ID критерия")
    new_title = require_line(title, "название критерия")
    if actor not in ("manual", "ai"):
        raise ValueError("Укажите автора изменения.")
    normalized_short = UNSET if short_label is UNSET else normalize_short_label(short_label)
    fp_payload = {
        "command": "okr.criterion_rename",
        "krId": kr_id,
        "criterionId": cid,
        "title": new_title,
        "shortLabel": None if normalized_short is UNSET else normalized_short,
        "shortLabelSet": normalized_short is not UNSET,
        "actor": actor,
    }
    fp = _sha256_bytes(json.dumps(fp_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    with storage.write_lock(service.root):
        entry = service.find(kr_id)
        path, _, record, _ = entry
        _active(service, record)
        criteria, existing_events = read_events(record, root=service.root)
        c = criteria.get(cid)
        if c is None:
            raise FileNotFoundError("Критерий не найден в указанном КР.")
        current_short = c.get("shortLabel")
        if c["title"] == new_title and (normalized_short is UNSET or current_short == normalized_short):
            receipt = service.summarize(path, record, detailed=True, criteria=criteria)
            return {
                "tx_ops": [],
                "entries": [],
                "guards": [],
                "target_kind": "key_result",
                "target_id": record["id"],
                "summary": {
                    "action": "okr.criterion_rename",
                    "criterionId": cid,
                    "title": new_title,
                    "actor": actor,
                    "updatedPaths": [],
                    "entryCount": 0,
                },
                "result": receipt,
                "request_fingerprint": fp,
            }
        check_revision(record, revision)
        event: dict[str, Any] = {
            "id": cid,
            "event": "rename",
            "fromTitle": c["title"],
            "title": new_title,
            "changedAt": datetime.now(timezone.utc).isoformat(),
            "actor": actor,
        }
        if normalized_short is not UNSET:
            event["shortLabel"] = normalized_short
        updated_criteria: Criteria = {k: dict(v) for k, v in criteria.items()}
        item = event_to_state(event)
        replay_event(updated_criteria, item)
        all_events = [*existing_events, item]
        s_path, s_before, s_after = state_store.prepare_domains(
            service.root, "key_result", record["id"], {"criteriaEvents": all_events},
        )
        saved = record.copy()
        state_store.apply_revision(service.root, saved, state_bytes=s_after)
        check_write_base(service.root, entry, s_before)
        receipt = service.summarize(path, saved, detailed=True, criteria=updated_criteria)
        entries = [tx_entry(service.root, s_path, s_before, s_after, record_kind="key_result", record_id=record["id"])]
        return {
            "tx_ops": [(s_path, s_before, s_after)],
            "entries": entries,
            "guards": tx_guards(entries),
            "target_kind": "key_result",
            "target_id": record["id"],
            "summary": {
                "action": "okr.criterion_rename",
                "criterionId": cid,
                "fromTitle": c["title"],
                "title": new_title,
                "actor": actor,
                "updatedPaths": [entries[0]["rel_path"]],
                "entryCount": len(entries),
            },
            "result": receipt,
            "request_fingerprint": fp,
        }


def rename_criterion(
    service: ResultService,
    kr_id: str,
    criterion_id: str,
    *,
    title: str,
    short_label: object = UNSET,
    revision: str,
    actor: str = "manual",
) -> dict[str, Any]:
    with storage.write_lock(service.root):
        prepared = prepare_rename_criterion(
            service, kr_id, criterion_id, title=title, short_label=short_label, revision=revision, actor=actor,
        )
        if prepared["tx_ops"]:
            storage.publish_transaction(service.root, prepared["tx_ops"])
        return dict(prepared["result"])


def prepare_delete_criterion(
    service: ResultService,
    kr_id: str,
    criterion_id: str,
    *,
    revision: str,
    preview: bool = False,
    token: str | None = None,
    actor: str = "manual",
) -> dict[str, Any]:
    """Validate and stage clean criterion deletion (including primary YAML/binding cleanup) without writing."""
    valid_revision(revision)
    kr_id = require_line(kr_id, "ID ключевого результата")
    cid = require_line(criterion_id, "ID критерия")
    if type(preview) is not bool or (preview and token is not None):
        raise ValueError("Передайте preview=true для проверки или token для записи.")
    if token is not None and (not isinstance(token, str) or not token.strip()):
        raise ValueError("Укажите корректный токен подтверждения.")
    if actor not in ("manual", "ai"):
        raise ValueError("Укажите автора изменения.")
    fp = _sha256_bytes(json.dumps(
        {"command": "okr.criterion_delete", "krId": kr_id, "criterionId": cid, "actor": actor},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8"))
    lock = storage.vault_lock(service.root, write=False) if preview else storage.write_lock(service.root)
    with lock:
        entry = service.find(kr_id)
        path, original, record, header = entry
        _active(service, record)
        criteria, existing_events = read_events(record, root=service.root)
        c = criteria.get(cid)
        if c is None:
            raise FileNotFoundError("Критерий не найден в указанном КР.")
        check_revision(record, revision)
        has_measurements = bool(c.get("history"))
        if c.get("primary"):
            from .okr_core import read_ledger
            ledger_rows, _ = read_ledger(record, root=service.root)
            has_measurements = has_measurements or bool(ledger_rows)
        if has_measurements or c.get("baselineHistory") or c.get("resolutionHistory"):
            raise storage.ConflictError(
                "Нельзя удалить критерий с замерами, базовыми значениями или решениями. "
                "Используйте okr-criterion-resolve --resolution cancelled."
            )
        is_primary = bool(c.get("primary"))
        affected_plans, removed_bindings = open_plan_binding_removals(
            service.root, record["id"], {cid, "primary"} if is_primary else {cid},
        )
        token_payload = [fp, record["revision"], [[pid, prev] for pid, prev, _ in affected_plans]]
        preview_token = _sha256_bytes(json.dumps(token_payload, sort_keys=True, separators=(",", ":")).encode("utf-8"))
        if not preview and token is not None and token != preview_token:
            raise storage.ConflictError("Условия удаления критерия изменились. Повторите предпросмотр.")
        event = event_to_state({"id": cid, "event": "delete", "changedAt": datetime.now(timezone.utc).isoformat(), "actor": actor})
        updated_criteria: Criteria = {k: dict(v) for k, v in criteria.items()}
        replay_event(updated_criteria, event)
        cleared_fields = [f for f in ("unit", "target") if is_primary and (f in record["field_lines"] or record.get(f) is not None)]
        updated_bytes = original
        saved = record.copy()
        if is_primary and ("unit" in record["field_lines"] or "target" in record["field_lines"]):
            new_header = storage.patch_header(header, record, {"unit": None, "target": None})
            updated_bytes = new_header + record["body"].encode("utf-8")
            saved, _ = parse_key_result(path, updated_bytes)
        if preview:
            receipt = service.summarize(path, saved, detailed=True, criteria=updated_criteria, ledger=[] if is_primary else None)
            return {
                "tx_ops": [], "entries": [], "guards": [],
                "target_kind": "key_result", "target_id": record["id"],
                "summary": {"action": "okr.criterion_delete", "criterionId": cid, "title": c["title"], "primary": is_primary, "preview": True, "entryCount": 0},
                "result": {
                    **receipt, "revision": record["revision"], "deletedCriterionId": cid, "criterionId": cid,
                    "deletedTitle": c["title"], "primary": is_primary, "clearedCardFields": cleared_fields,
                    "removedBindingsCount": removed_bindings, "affectedPlanIds": [pid for pid, _, _ in affected_plans],
                    "preview": True, "applied": False, "token": preview_token,
                },
                "request_fingerprint": fp,
            }
        return stage_delete_criterion_tx(
            service, entry, updated_bytes=updated_bytes, saved=saved, existing_events=existing_events,
            event=event, updated_criteria=updated_criteria, affected_plans=affected_plans, is_primary=is_primary,
            cleared_fields=cleared_fields, removed_bindings=removed_bindings, criterion_title=c["title"], actor=actor, fp=fp,
        )


def delete_criterion(
    service: ResultService,
    kr_id: str,
    criterion_id: str,
    *,
    revision: str,
    preview: bool = False,
    token: str | None = None,
    actor: str = "manual",
) -> dict[str, Any]:
    if preview:
        return dict(prepare_delete_criterion(
            service, kr_id, criterion_id, revision=revision, preview=True, token=token, actor=actor,
        )["result"])
    with storage.write_lock(service.root):
        prepared = prepare_delete_criterion(
            service, kr_id, criterion_id, revision=revision, preview=False, token=token, actor=actor,
        )
        if prepared["tx_ops"]:
            storage.publish_transaction(service.root, prepared["tx_ops"])
        return dict(prepared["result"])
