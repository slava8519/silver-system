"""Versioned success criteria and dated observations in a key result's Markdown."""

from datetime import datetime, timezone
from decimal import Decimal, Inexact, localcontext
import hashlib
import json
import re
import uuid

from ..core import evidence, plan_transaction, state_store, storage
from .okr_core import (check_observation_date, check_quote, check_revision, dated_observation, latest_observation,
                       measured_date, parse_number, observation_replayed, parse_key_result, require_line, valid_revision)


def _plain(value):
    result = format(value, "f")
    return result.rstrip("0").rstrip(".") if "." in result else result


def _share(weight, total):
    with localcontext() as ctx:
        ctx.prec = 600
        ctx.clear_flags()
        value = Decimal(weight) / Decimal(total)
        if ctx.flags[Inexact]:
            ctx.prec = 18
            value = +value
        return _plain(value)


def _weight_value(value):
    if value is None:
        return None
    number = parse_number(value)
    if not 0 <= Decimal(number) <= 1:
        raise ValueError("Вес критерия должен быть от 0 до 1.")
    return number


def _factual_progress(criterion, measure, baseline):
    if not measure or measure["source"].get("unavailable"):
        return None
    if baseline and measure["date"] < baseline["date"]:
        return None
    if criterion["kind"] == "boolean":
        return "100" if measure["value"] is True else "0"
    target_raw = criterion.get("target")
    if target_raw is None:
        return None
    actual = Decimal(measure["value"])
    target = Decimal(target_raw)
    op = criterion["operator"]
    with localcontext() as ctx:
        ctx.prec = 600
        ratio = None
        if op == ">=":
            if baseline and Decimal(target) > Decimal(baseline["value"]):
                base = Decimal(baseline["value"])
                ratio = (actual - base) * Decimal(100) / (target - base)
            elif target > 0:
                ratio = actual * Decimal(100) / target
            elif actual >= target:
                return "100"
        elif op == "<=":
            if baseline and Decimal(baseline["value"]) > target:
                base = Decimal(baseline["value"])
                ratio = (base - actual) * Decimal(100) / (base - target)
            elif actual <= target:
                return "100"
        elif op == "=":
            return "100" if actual == target else None
        if ratio is None:
            return None
        if ratio <= 0:
            return "0"
        if ratio >= 100:
            return "100"
        ctx.clear_flags()
        quant = ratio.quantize(Decimal("0.01"))
        return _plain(quant)


_BEGIN, _END = "<!-- okr-criteria -->", "<!-- /okr-criteria -->"
_PREFIX = " <!-- okr-criterion: "
_OPERATORS = ("<=", ">=", "=")
_SYMBOLS = {"<=": "≤", ">=": "≥", "=": "="}
_YES_NO = re.compile(r'(?:^|[.;:!=—–]|\s-)\s*[«"]?(да|нет|yes|no|true|false)(?=\s*(?:$|[.,;!»"]))', re.I)


def criterion_id(identifier, request_id):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"second-brain/criterion/{identifier}/{request_id}"))


def _comparison(operator, target):
    if operator not in _OPERATORS:
        raise ValueError("Выберите условие сравнения <=, >= или =.")
    return operator, parse_number(target)


def _value(criterion, value):
    if criterion["kind"] == "numeric":
        return parse_number(value)
    if type(value) is not bool:
        raise ValueError("Для качественного критерия передайте подтверждённое да или нет.")
    return value


def _validate_observation(criterion, value, date, quote, line=None):
    if criterion["kind"] == "numeric":
        check_quote(value, criterion["unit"], date, quote, full_line=line, allow_counts=True)
        return
    def answers(text):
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


def _observation(root, criterion, value, date, source):
    value, date = _value(criterion, value), measured_date(date, observed=True)
    checked, line = evidence.verify_source_line(root, source)
    _validate_observation(criterion, value, date, checked["quote"], line)
    return {"value": value, "date": date, "source": checked}


def _visible(event, criterion):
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


def _row(event, criterion):
    return _visible(event, criterion) + _PREFIX + storage.comment_json(event) + " -->"


def event_to_state(event):
    cleaned = {k: v for k, v in event.items() if k != "directory"}
    if isinstance(cleaned.get("source"), dict):
        cleaned["source"] = {k: v for k, v in cleaned["source"].items() if k != "href"}
    return cleaned


def replay_event(criteria, event, *, line_number=0, source_lines=None):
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
            _comparison(criterion["operator"], criterion["target"])
            if criterion["primary"] and any(c["primary"] for c in criteria.values()):
                raise ValueError
        elif (criterion["kind"] != "boolean" or criterion["primary"]
              or any(criterion[k] is not None for k in ("unit", "operator", "target"))):
            raise ValueError
        criterion.update(
            history=[], baselineHistory=[], targetHistory=[], resolutionHistory=[],
            weight=_weight_value(event.get("weight")),
            requestHash=event["requestHash"],
        )
        criteria[identifier] = criterion
        return criterion
    criterion = criteria[identifier]
    if action == "target":
        if criterion["kind"] != "numeric" or not datetime.fromisoformat(event["changedAt"]).tzinfo:
            raise ValueError
        _comparison(event["operator"], event["target"])
        change = {k: event[k] for k in ("fromOperator", "fromTarget", "operator", "target", "changedAt")}
        criterion["targetHistory"].append(change)
        criterion.update(operator=change["operator"], target=change["target"])
    elif action == "weight":
        if not datetime.fromisoformat(event["changedAt"]).tzinfo:
            raise ValueError
        criterion["weight"] = _weight_value(event.get("weight"))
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
        criterion["resolutionHistory"].append(entry)
    elif action in ("measure", "baseline"):
        if (action == "baseline" and criterion["kind"] != "numeric"
                or action == "measure" and criterion["primary"]):
            raise ValueError
        value = _value(criterion, event["value"])
        date = measured_date(event["date"])
        source = evidence.linked_source(event["source"])
        _validate_observation(criterion, value, date, source["quote"])
        ledger = criterion["baselineHistory" if action == "baseline" else "history"]
        ledger.append({"value": value, "date": date, "source": source})
        if source_lines is not None:
            source_lines.append((line_number, source))
    else:
        raise ValueError
    return criterion


def _legacy_read_events(record, *, source_lines=None):
    lines = record["body"].splitlines()
    if not any(marker in record["body"] for marker in (_BEGIN, _END, _PREFIX)):
        return {}, None, []
    try:
        if lines.count(_BEGIN) != 1 or lines.count(_END) != 1:
            raise ValueError
        begin, end = lines.index(_BEGIN), lines.index(_END)
        if begin >= end:
            raise ValueError
        criteria = {}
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


def read_events(record, *, root=None, source_lines=None):
    present, raw = state_store.get_domain(root, "key_result", record.get("id"), "criteriaEvents")
    if present:
        try:
            if not isinstance(raw, list):
                raise ValueError
            criteria = {}
            events = []
            for event in raw:
                replay_event(criteria, event, line_number=0, source_lines=source_lines)
                events.append(event_to_state(event))
            return criteria, events
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            raise storage.ConflictError(f'Проверьте раздел критериев в «{record["title"]}».') from error
    criteria, _, events = _legacy_read_events(record, source_lines=source_lines)
    return criteria, events


def read_criteria(record, *, root=None, source_lines=None):
    criteria, _ = read_events(record, root=root, source_lines=source_lines)
    return criteria, None


def _resolve(root, observation):
    try:
        source = evidence.resolve_source(root, observation["source"])
    except (ValueError, OSError):
        source = {**observation["source"], "unavailable": True}
    return {**observation, "source": source}


def _resolve_resolution(root, entry):
    if entry is None:
        return None
    src = entry.get("source")
    if src is None:
        return dict(entry)
    try:
        resolved = evidence.resolve_source(root, src, allow_originals=True)
    except (ValueError, OSError):
        resolved = {**src, "unavailable": True}
    return {**entry, "source": resolved}


def summarize(root, record, metric_history, detailed):
    criteria, _ = read_criteria(record, root=root)
    result = []
    for c in criteria.values():
        c.pop("requestHash")
        for key in ("history", "baselineHistory"):
            if key == "history" and c["primary"]:
                c[key] = metric_history
            else:
                ordered = sorted(c[key], key=lambda row: row["date"])
                if not detailed:
                    latest = latest_observation(ordered)
                    ordered = [latest] if latest else []
                c[key] = [_resolve(root, obs) for obs in ordered]
        if c["primary"]:
            c["target"] = record.get("target")
            if c["unit"] != record["unit"]:
                raise storage.ConflictError("Единица основной метрики и её критерия расходятся.")
        measure = c["measurement"] = latest_observation(c["history"])
        c["baseline"] = latest_observation(c["baselineHistory"])
        c["met"] = None
        after_baseline = not c["baseline"] or measure and measure["date"] >= c["baseline"]["date"]
        if measure and after_baseline and not measure["source"].get("unavailable"):
            if c["kind"] == "boolean":
                c["met"] = measure["value"]
            elif c["target"] is not None:
                actual, target = Decimal(measure["value"]), Decimal(c["target"])
                c["met"] = {"<=": actual <= target, ">=": actual >= target, "=": actual == target}[c["operator"]]
        c["factualProgress"] = _factual_progress(c, measure, c["baseline"])
        res_hist = [_resolve_resolution(root, r) for r in c.get("resolutionHistory", [])]
        latest_res = res_hist[-1] if res_hist else None
        if latest_res and latest_res["status"] == "measured":
            c["resolution"] = None
        else:
            c["resolution"] = latest_res
        if c["resolution"] and c["resolution"]["status"] == "accepted_by_stakeholder":
            c["met"] = True
            c["excludedFromCalculation"] = False
            c["effectiveProgress"] = "100"
        elif c["resolution"] and c["resolution"]["status"] == "cancelled":
            c["met"] = None
            c["excludedFromCalculation"] = True
            c["effectiveProgress"] = None
        else:
            c["excludedFromCalculation"] = False
            c["effectiveProgress"] = "100" if c["met"] is True else c["factualProgress"]
        if detailed:
            c["resolutionHistory"] = res_hist
        else:
            for key in ("history", "baselineHistory", "targetHistory", "resolutionHistory"):
                c.pop(key, None)
        result.append(c)

    # Compute effective weights across active (non-cancelled) criteria so active sum = 1.
    active = [c for c in result if not c["excludedFromCalculation"]]
    has_explicit_weights = any(c.get("weight") is not None for c in result)
    for c in result:
        if c["excludedFromCalculation"]:
            c["effectiveWeight"] = "0"
    if active:
        if has_explicit_weights:
            if all(c.get("weight") is not None for c in active):
                total_w = sum(Decimal(c["weight"]) for c in active)
                if total_w > 0:
                    for c in active:
                        c["effectiveWeight"] = "0" if Decimal(c["weight"]) == 0 else _share(c["weight"], total_w)
                else:
                    for c in active:
                        c["effectiveWeight"] = None
            else:
                for c in active:
                    c["effectiveWeight"] = None
        else:
            eq = _share(1, len(active))
            for c in active:
                c["effectiveWeight"] = eq

    values = [c["met"] for c in active]
    if record.get("target") is not None and not any(c["primary"] for c in result):
        # A pre-existing numeric target has no direction of comparison yet.
        values.append(None)
    summary = {
        "activeCount": len(active),
        "cancelledCount": len(result) - len(active),
        "acceptedCount": sum(
            1 for c in active if c.get("resolution") and c["resolution"]["status"] == "accepted_by_stakeholder"
        ),
        "metCount": sum(1 for c in active if c["met"] is True),
        "criterionWeights": {c["id"]: c.get("effectiveWeight") for c in result},
    }
    return {
        "criteria": result,
        "criteriaMet": all(values) if values and None not in values else None,
        "criteriaSummary": summary,
    }


def _save(service, entry, existing_events, new_events, *, target=None):
    path, original, record, header = entry
    all_events = [event_to_state(e) for e in existing_events] + [event_to_state(e) for e in new_events]
    # Validate full event stream in memory before touching disk.
    check = {}
    for item in all_events:
        replay_event(check, item)
    s_path, s_before, s_after = state_store.prepare_domains(
        service.root, "key_result", record["id"], {"criteriaEvents": all_events}
    )
    if target is not None:
        header = storage.patch_header(header, record, {"target": target})
        updated = header + record["body"].encode("utf-8")
        saved, _ = parse_key_result(path, updated)
        plan_transaction.publish(service.root, [(path, original, updated), (s_path, s_before, s_after, path)])
    else:
        s_path.parent.mkdir(parents=True, exist_ok=True)
        storage.replace_bytes(s_path, s_before, s_after)
        saved = dict(record)
    state_store.apply_revision(service.root, saved, state_bytes=s_after)
    return service.summarize(path, saved, detailed=True)


def _active(service, record):
    if record.get("objective_id"):
        service.active_plan(service.objective(record["objective_id"])["planId"])


def add_criterion(service, identifier, *, title, kind, revision, request_id, unit=None, operator=None,
                  target=None, primary=False, baseline=None, weight=None):
    valid_revision(revision)
    title = require_line(title, "название критерия")
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
        raise ValueError("Укажите устойчивый идентификатор запроса.")
    if kind not in ("numeric", "boolean") or type(primary) is not bool:
        raise ValueError("Выберите числовое условие или подтверждение да/нет.")
    cid = criterion_id(identifier, request_id)
    if target is not None:
        target = parse_number(target)
    if unit is not None:
        unit = require_line(unit, "единицу измерения")
    weight = _weight_value(weight)
    with storage.write_lock(service.root):
        entry = service.find(identifier)
        path, _, record, _ = entry
        criteria, existing_events = read_events(record, root=service.root)
        params = [title, kind, primary, unit, operator, target]
        if weight is not None:
            params.append(["weight", weight])
        if kind == "boolean":
            if primary or any(v is not None for v in (unit, operator, target, baseline)):
                raise ValueError("Качественный критерий хранит подтверждение да/нет и его основание.")
        else:
            if primary:
                if not record["unit"] or unit is not None and unit != record["unit"]:
                    raise ValueError("Основной критерий должен использовать единицу числовой метрики КР.")
                unit = record["unit"]
                if target is None:
                    target = criteria[cid]["target"] if cid in criteria else record.get("target")
            unit = require_line(unit, "единицу измерения")
            operator, target = _comparison(operator, target)
        definition = {"id": cid, "event": "define", "kind": kind, "title": title, "unit": unit,
                      "operator": operator, "target": target, "primary": primary}
        if weight is not None:
            definition["weight"] = weight
        new_events = []
        if baseline is not None:
            if not isinstance(baseline, dict):
                raise ValueError("Укажите значение базы, дату и ссылку на строку.")
            obs = _observation(service.root, definition, baseline.get("value"), baseline.get("date"), baseline.get("source"))
            source = obs["source"]
            params.append([obs["value"], obs["date"], source["id"], source["ref"], source["quote"]])
            new_events.append({"id": cid, "event": "baseline", **obs})
        definition["requestHash"] = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()
        if cid in criteria:
            if criteria[cid]["requestHash"] != definition["requestHash"]:
                raise storage.ConflictError("Ключ запроса использован с другими параметрами критерия.")
            return service.summarize(path, record, detailed=True)
        if primary and any(c["primary"] for c in criteria.values()):
            raise ValueError("Для основной метрики КР уже определён критерий.")
        if weight is not None:
            other_active = [
                Decimal(c["weight"]) for c in criteria.values()
                if c.get("weight") is not None
                and not (c.get("resolutionHistory") and c["resolutionHistory"][-1]["status"] == "cancelled")
            ]
            if Decimal(weight) + sum(other_active, Decimal(0)) > 1:
                raise ValueError("Сумма весов активных критериев превышает 1. Сначала уменьшите другой вес.")
        check_revision(record, revision)
        _active(service, record)
        if primary and record.get("target") is not None and record["target"] != target:
            change = {"id": cid, "event": "target", "changedAt": datetime.now(timezone.utc).isoformat(),
                      "fromOperator": None, "fromTarget": record["target"], "operator": operator, "target": target}
            new_events.insert(0, change)
        return _save(service, entry, existing_events, [definition, *new_events], target=target if primary else None)


def observe_criterion(service, identifier, criterion_id, *, value, date, source, revision, baseline=False):
    valid_revision(revision)
    if type(baseline) is not bool:
        raise ValueError("Нужно явно выбрать исходное значение или фактический замер.")
    with storage.write_lock(service.root):
        entry = service.find(identifier)
        path, _, record, _ = entry
        criteria, existing_events = read_events(record, root=service.root)
        c = criteria.get(require_line(criterion_id, "ID критерия"))
        if c is None:
            raise FileNotFoundError("Критерий не найден в указанном КР.")
        if c["primary"] and not baseline:
            return service.measure(identifier, value=value, date=date, source=source, revision=revision)
        if baseline and c["kind"] != "numeric":
            raise ValueError("Базовое значение применимо к числовому критерию.")
        obs = _observation(service.root, c, value, date, source)
        history = c["baselineHistory" if baseline else "history"]
        if observation_replayed(reversed(history), obs, fresh_revision=revision == record["revision"]):
            return service.summarize(path, record, detailed=True)
        check_revision(record, revision)
        event = {"event": "baseline" if baseline else "measure", "id": criterion_id, **obs}
        return _save(service, entry, existing_events, [event])


def set_criterion_target(service, identifier, criterion_id, *, operator, target, revision):
    valid_revision(revision)
    operator, target = _comparison(operator, target)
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
        if c["operator"] == operator and old_target == target:
            return service.summarize(path, record, detailed=True)
        check_revision(record, revision)
        _active(service, record)
        change = {"id": criterion_id, "event": "target", "changedAt": datetime.now(timezone.utc).isoformat(),
                  "fromTarget": old_target, "fromOperator": c["operator"], "operator": operator, "target": target}
        return _save(service, entry, existing_events, [change], target=target if c["primary"] else None)


def set_criterion_weight(service, identifier, criterion_id, *, weight, revision):
    valid_revision(revision)
    weight = _weight_value(weight)
    with storage.write_lock(service.root):
        entry = service.find(identifier)
        path, _, record, _ = entry
        criteria, existing_events = read_events(record, root=service.root)
        cid = require_line(criterion_id, "ID критерия")
        c = criteria.get(cid)
        if c is None:
            raise FileNotFoundError("Критерий не найден в указанном КР.")
        if c.get("weight") == weight:
            return service.summarize(path, record, detailed=True)
        check_revision(record, revision)
        _active(service, record)
        if weight is not None:
            other_active = [
                Decimal(other["weight"]) for oid, other in criteria.items()
                if oid != cid and other.get("weight") is not None
                and not (other.get("resolutionHistory") and other["resolutionHistory"][-1]["status"] == "cancelled")
            ]
            if Decimal(weight) + sum(other_active, Decimal(0)) > 1:
                raise ValueError("Сумма весов активных критериев превышает 1. Сначала уменьшите другой вес.")
        change = {"id": cid, "event": "weight", "weight": weight, "changedAt": datetime.now(timezone.utc).isoformat()}
        return _save(service, entry, existing_events, [change])


def resolve_criterion(
    service,
    identifier,
    criterion_id,
    *,
    resolution,
    date,
    revision,
    source=None,
    reason=None,
    actor="manual",
    owner_confirmed=True,
):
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
        hist = c.get("resolutionHistory", [])
        if hist:
            last = hist[-1]
            last_src = {k: v for k, v in last["source"].items() if k != "href"} if last.get("source") else None
            if (last["status"] == status and last["date"] == res_date
                    and last.get("reason") == reason and last_src == checked_source):
                return service.summarize(path, record, detailed=True)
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
        return _save(service, entry, existing_events, [event])
