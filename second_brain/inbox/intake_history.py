"""One fact projection for completed Inbox decisions and reviewed historical evidence."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Iterator

from ..core import linked_facts, state_store, storage
from ..core.types import IntakeStepError, ReasonCode
from .inbox import Inbox
from .linked_targets import TARGET_FIELDS
from .routing import Routing
from .receipt_authors import clarification_authors
from .receipt_routes import receipt_routes
from .event_sources import event_sources, fragment_log, quotes_overlap, verify_event_visibility
from .inbox_core import StepConflictError, read_journal
from ..project_records.api import load_entries_state, load_stream_card, verify_source
from .recovery_store import Row, digest, encode, intake_snapshot as snapshot, intake_rows, staged_visibility

EVENTS = ("project_event", "direction_event", "direction_desk")
_RevisionChain = dict[tuple[str, str, str], str]


def required(data: Row, key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > 2000:
        raise ValueError(f"Укажите поле {key}.")
    return value


def journal(root: Path, source: str) -> dict[str, Row]:
    inbox = Inbox(root)
    raw = inbox.receipt_bytes(inbox.receipt(source), source)
    if not raw:
        raise FileNotFoundError("Квитанция оригинала не найдена.")
    jobs, _ = read_journal(raw, source, root=root)
    return jobs


def completed_steps(jobs: dict[str, Row]) -> Iterator[tuple[Row, Row]]:
    for job in jobs.values():
        if job["done"]:
            for index, result in job["steps"].items():
                yield job["actions"][index], result


def intake_fact_id(source: str, action: Row) -> str:
    return digest(encode([source, action["line"], action["quote"], action.get("fact_key")]))


def validated_targets(action: Row) -> list[Row]:
    targets = action.get("targets", [])
    if not isinstance(targets, list) or len(targets) > 50:
        raise IntakeStepError("Укажите до 50 адресатов факта.", reason_code="invalid_target_link")
    for target in targets:
        if not isinstance(target, dict) or target.keys() - TARGET_FIELDS:
            raise IntakeStepError(
                "Для адресата допустимы id, kind, text, summary, plan_id, revision, project_quote.",
                reason_code="invalid_target_link",
            )
        try:
            for field in target:
                required(target, field)
            required(target, "kind")
            if target["kind"] == "project" and "id" not in target and "project_quote" in target:
                required(target, "project_quote")
            else:
                required(target, "id")
        except ValueError as error:
            raise IntakeStepError(str(error), reason_code="invalid_target_link") from error
    return [dict(t) for t in targets]


def _history_path(root: Path, source: str, job: str) -> Path:
    return storage.inside_vault(root, f"{state_store.HISTORY_LINKS_REL_DIR}/{digest(encode([source, job]))}.json")


def _read_history(path: Path, job: Row) -> Row:
    """Expand new references and keep old or deferred full results intact."""
    data: Row = json.loads(path.read_bytes())
    if any("step" in item for item in data["items"]):
        expected = [i for i, step in job["steps"].items()
                    if "projection" in step or step["kind"] in EVENTS
                    or step["kind"] == "context" and "same_as" in job["actions"][i]]
        if not job["done"] or len(expected) != len(data["items"]):
            raise storage.ConflictError("Проверьте число завершённых шагов разбора.")
        for i, index in enumerate(expected):
            item = data["items"][i]
            if "step" in item:
                projection = job["steps"][index].get("projection")
                if type(item["step"]) is not int or item != {"step": index} or not isinstance(projection, dict):
                    raise storage.ConflictError("Проверьте связь истории с завершённым шагом разбора.")
                data["items"][i] = projection
    return data


def _evidence_location(root: Path, source: str, action: Row, cache: dict[str, list[Row]], entry: str | None) -> Row:
    card_id = action.get("project") or action["direction"]
    field = "desk" if action["kind"] == "direction_desk" else "event"
    try:
        if card_id not in cache:
            from ..core.project_layout import parse_layout
            _, _, card, _ = load_stream_card(root, card_id)
            _, rows, _ = parse_layout(card, root=root, strict=True)
            cache[card_id] = [row for row, _, _ in rows]
        matches = [e for e in cache[card_id] if (not entry or e.get("entryId") == entry) and e["field"] == field
                   and e["text"] == (action.get("text") or action["quote"])
                   and any((r["id"], r["line"], r["quote"]) == (source, action["line"], action["quote"])
                           for r in e["sources"])]
        if len(matches) == 1 and matches[0].get("entryId"):
            row = matches[0]
            return {"entryId": row["entryId"], "date": row["date"], "author": row["author"],
                    **{k: row[k] for k in ("dateEvidence", "reportedOn", "reportedEvidence",
                                           "splitParts", "splitFrom", "splitKey") if k in row},
                    "protected": bool(row.get("protected") or row["manual"])}
    except (ValueError, FileNotFoundError):
        pass
    return {"status": "needs_review"}


def evidence_rows(root: Path, source: str) -> Iterator[Row]:
    jobs = journal(root, source)
    cache: dict[str, list[Row]] = {}
    routes = receipt_routes(root, source)
    for name, job in jobs.items():
        path = _history_path(root, source, name)
        if path.is_file():
            for item in _read_history(path, job)["items"]:
                yield {"kind": "sync", **item}
        for action, step in completed_steps({name: job}):
            kind = step["kind"]
            if kind in EVENTS:
                route = routes.get(step["eventId"])
                if route:
                    action = {**action, "project": route["cardId"], "direction": route["direction"]}
                yield {"kind": kind, "eventId": step["eventId"], "factId": intake_fact_id(source, action),
                       "cardId": action.get("project") or action["direction"], "line": step["line"],
                       "initialDate": action.get("date"), "direction": action["direction"],
                       **({"initialReportedOn": action["reported_on"]} if action.get("reported_on") else {}),
                       **_evidence_location(root, source, action, cache, None if route else step.get("projection", {}).get("entryId")),
                       **({"previousCardId": route["previousCardId"]} if route else {})}
            elif kind in ("context", "triage"):
                yield {"kind": kind, "line": step["line"], "answered": ":" in name and not name.startswith("window:"),
                       **({"skipped": True} if action.get("skip") else {})}
    for row in clarification_authors(root, source):
        yield {"kind": "clarification", **row}


def project_fact(root: Path, fact: Row) -> Row:
    from .linked_history import sync_fact

    result = sync_fact(root, fact)
    result.pop("fact_id", None)
    for card in result["items"]:
        if card["history"] == "needs_review" or card["summary"] in ("manual_preserved", "needs_review"):
            requested: Row = next((t for t in fact["targets"] if t["id"] == card["id"]
                                   and t["kind"] == card["kind"] and (t["kind"] != "group"
                                   or t["plan_id"] == card["plan_id"])), {})
            card["review"] = {k: requested[k] for k in ("summary", "text") if k in requested}
    return {**result, "factId": fact["fact_id"]}


def _saved_fact(root: Path, source: str, action: Row, options: Row) -> Row:
    """Bind the saved decision to its live identity. Never re-run an old write."""
    origin = action.get("project") or action["direction"]
    try:
        _, _, card, _ = load_stream_card(root, origin)
    except FileNotFoundError as error:
        raise IntakeStepError(str(error), reason_code="invalid_target_link") from error
    if card.get("direction", card["id"]) != action["direction"] and card["id"] != action["direction"]:
        raise StepConflictError("Область карточки изменилась.", reason_code="invalid_target_link")
    text = action.get("text") or action["quote"]
    field = "desk" if action["kind"] == "direction_desk" else "event"
    entries = load_entries_state(root, card)
    fact_id = intake_fact_id(source, action)
    links = linked_facts.bindings(root, card["type"], origin)
    reserved = links.get(fact_id, {}).get("entry")
    claimed = {value["entry"] for value in links.values()}
    matches = [(key, e) for key, e in entries.items()
               if (key == reserved if reserved else key not in claimed)
               and e["field"] == field and e.get("textSnapshot") == text
               and any((r["id"], r["line"], r["quote"]) == (source, action["line"], action["quote"])
                       for r in e["sources"])]
    if len(matches) != 1:
        code: ReasonCode = "ambiguous_target" if len(matches) > 1 else "revision_conflict"
        raise StepConflictError(
            "Нет однозначной действующей записи. Сверьте архив, перенос и ручные правки.",
            reason_code=code,
        )
    entry_id, entry = matches[0]
    if entry.get("splitParts"):
        raise StepConflictError(
            "Событие разделено. Укажите отдельный факт вместо исходной записи.",
            reason_code="revision_conflict",
        )
    refs = [dict(verify_source(root, ref)) for ref in entry["sources"]]
    try:
        verify_event_visibility(root, refs)
    except StepConflictError:
        raise
    except storage.ConflictError as error:
        raise StepConflictError(str(error), reason_code="source_restricted", mask_reason=True) from error
    return {"fact_id": fact_id, "text": text, "date": entry.get("date"),
            "date_basis": entry.get("dateEvidence"), "sources": refs, "targets": validated_targets(options),
            "reported_on": entry.get("reportedOn"), "reported_basis": entry.get("reportedEvidence"),
            "origin_id": origin, "origin_entry_id": entry_id, "direction": action["direction"]}


def project_step(root: Path, source: str, action: Row, step: Row, override: Row | None = None) -> Row:
    fact = _saved_fact(root, source, action, override if override is not None else action)
    # Only the initial projection may reserve a key just because it is present.
    # A verified move attests the new entry in the receipt without editing its card.
    fact["keyed"] = override is None and "fact_key" in action
    fact["recovering"] = override is not None
    result = project_fact(root, fact)
    for card in result["items"]:
        if card["id"] == fact["origin_id"] and override is None:
            card["summary"] = step.get("summaryStatus", card["summary"])
    return {**result, "eventId": step["eventId"], "entryId": fact["origin_entry_id"], "line": action["line"]}


def _current_destination(root: Path, source: str, event: str, recorded: Row) -> Row:
    route = receipt_routes(root, source).get(event)
    if route:
        return {**recorded, "project": route["cardId"], "direction": route["direction"]}
    return recorded


def _corroborate(root: Path, source: str, options: Row, chain: _RevisionChain | None = None) -> Row:
    reference = options["same_as"]
    if options.get("reported_on") is not None or options.get("reported_basis") is not None:
        raise IntakeStepError(
            "Для даты отдельного сообщения нужна собственная запись без same_as.",
            reason_code="unconfirmed_date",
        )
    if not isinstance(reference, dict) or set(reference) != {"source_id", "event_id"}:
        raise IntakeStepError("Для same_as укажите source_id и event_id предыдущего решения.", reason_code="invalid_target_link")
    try:
        prior, event = required(reference, "source_id"), required(reference, "event_id")
        direction = required(options, "direction")
    except ValueError as error:
        raise IntakeStepError(str(error), reason_code="invalid_target_link") from error
    if options.get("visibility", "shared") != "shared":
        raise StepConflictError("Требуется общая цитата отдельного оригинала.", reason_code="source_restricted", mask_reason=True)
    if prior == source:
        raise IntakeStepError("Требуется общая цитата отдельного оригинала.", reason_code="invalid_target_link")
    try:
        jobs = journal(root, prior)
    except FileNotFoundError as error:
        raise IntakeStepError(str(error), reason_code="invalid_target_link") from error
    saved = [(name, a) for name, job in jobs.items()
             for a, s in completed_steps({name: job}) if s["kind"] in EVENTS and s["eventId"] == event]
    if len(saved) != 1:
        raise StepConflictError("Не найдено однозначное событие этого направления.", reason_code="invalid_target_link")
    job_name, recorded = saved[0]
    original = _current_destination(root, prior, event, recorded)
    if original["direction"] != direction:
        raise StepConflictError("Не найдено однозначное событие этого направления.", reason_code="invalid_target_link")
    desk = original["kind"] == "direction_desk"
    if desk and original.get("project"):
        raise StepConflictError("Проверьте назначение перенесённого пункта «На столе».", reason_code="invalid_target_link")
    fact = _saved_fact(root, prior, original, options)
    if desk:
        # A newly opened question can have the same wording and citation as a closed one.
        path = _history_path(root, prior, job_name)
        history = _read_history(path, jobs[job_name])["items"] if path.is_file() else []
        if [row.get("entryId") for row in history if row.get("eventId") == event] != [fact["origin_entry_id"]]:
            raise StepConflictError("Сверьте ID открытого пункта «На столе» с исходной квитанцией.", reason_code="revision_conflict")
    origin = fact["origin_id"]
    kind = "project" if original.get("project") else "direction"
    initial = required(options, "expected_revision")
    key = (kind, origin, initial)
    expected = chain.get(key, initial) if chain is not None else initial
    _, _, card, _ = load_stream_card(root, origin)
    if expected != card["revision"] and not any(
        ref["id"] == source and ref["line"] == options["line"] and ref["quote"] == options["quote"]
        for ref in fact["sources"]
    ):
        raise StepConflictError("Карточка изменилась. Перечитайте прежнее событие.", reason_code="revision_conflict")
    routing = Routing(root)
    rule = routing.rule(routing.direction(direction))
    permission = "desk" if desk else "event"
    if ("rule_revision" not in options or options["rule_revision"] != rule["revision"]
            or permission not in rule[kind + "_fields"]):
        raise StepConflictError("Сверьте правило направления для нового подтверждения.", reason_code="rule_conflict")
    try:
        refs, _ = event_sources(root, {"id": source}, options)
    except StepConflictError:
        raise
    except storage.ConflictError as error:
        raise StepConflictError(str(error), reason_code="source_restricted", mask_reason=True) from error
    except ValueError as error:
        raise IntakeStepError(str(error), reason_code="invalid_quote") from error
    if options.get("date") and options["date"] != fact["date"]:
        raise StepConflictError("Даты не совпадают. Сначала уточните дату прежней записи.", reason_code="unconfirmed_date")
    # Verify the original entry before allowing attribution to any other card.
    project_fact(root, {**fact, "targets": []})
    entry = fact["origin_entry_id"]
    # A redundant address can only confirm the previously verified destination.
    explicit = [t for t in fact["targets"] if t["id"] == origin]
    if explicit and explicit != [{"kind": kind, "id": origin, "revision": initial}]:
        raise IntakeStepError("Исходная карточка добавляется автоматически. Уберите её из targets.", reason_code="invalid_target_link")
    fact["targets"] = [t for t in fact["targets"] if t["id"] != origin]
    if desk:
        # A desk item is an open question. Keep its exact ID as the only destination.
        if fact["targets"]:
            raise IntakeStepError("Для подтверждения пункта «На столе» оставьте только исходное направление.", reason_code="invalid_target_link")
    else:
        fact.pop("origin_id")
        fact.pop("origin_entry_id")
        if kind == "project":
            fact["corroborating_project_id"] = origin
    fact["targets"].append({"kind": kind, "id": origin, "revision": expected})
    fact["same_as"] = True
    for ref in refs:
        if not any(all(s[k] == ref[k] for k in ("id", "line", "quote")) for s in fact["sources"]):
            fact["sources"].append(ref)
    result = project_fact(root, fact)
    if chain is not None and expected == card["revision"]:
        for item in result["items"]:
            if (item["kind"] == kind and item["id"] == origin and item["history"] == "existing"
                    and item.get("entry_id") == entry and item.get("sources_added", 0) > 0):
                chain[key] = item["revision"]
    return {**result, "eventId": event, "line": options["line"], "sameAs": reference}


def remember_projections(chain: _RevisionChain, action: Row, result: Row) -> None:
    """Only carry forward changes acknowledged by the journal of this batch."""
    versions = {(t["kind"], t["id"]): t.get("revision") for t in action.get("targets", []) if t.get("id")}
    for item in result["projection"]["items"]:
        if item["history"] != "added" and not item.get("sources_added") and item["summary"] != "updated":
            continue
        card = (item["kind"], item["id"])
        initial = versions.get(card)
        if "same_as" in action and card not in versions and item.get("sources_added"):
            # The verified original is implicit in same_as, outside the list of targets.
            initial = action["expected_revision"]
        if initial:
            chain[item["kind"], item["id"], initial] = item["revision"]


def stage_shared_event(root: Path, action: Row, source: Row, chain: _RevisionChain, effects: list[tuple[Any, ...]]) -> Row:
    """Rehearse the originating decision and every consequence together under Batch's lock."""
    targets = validated_targets(action)
    for target in targets:
        if "id" in target and "revision" in target:
            key = (target["kind"], target["id"], target["revision"])
            target["revision"] = chain.get(key, target["revision"])
    action = {**action, "targets": targets}
    with TemporaryDirectory(prefix="second-brain-shared-") as directory:
        stage = Path(directory).resolve()
        original, versions = snapshot(root, stage)
        with staged_visibility(root, stage) as visibility:
            if action["kind"] == "context":
                saved = {}
                projection = _corroborate(stage, source["id"], action, dict(chain))
            else:
                router = Routing(stage)
                project = action["kind"] == "project_event"
                saved = (router.apply_project_event_locked(action, source) if project
                         else router.apply_direction_event_locked(action, source))
                projection = project_step(stage, source["id"], action, saved)
            for item in projection["items"]:
                if item["history"] not in ("added", "existing", "linked") or item["summary"] == "needs_review":
                    reason = item.get("reason") or "Проверьте доступ и состояние всех адресатов события."
                    item_code = item.get("reasonCode")
                    if item_code in ("ambiguous_target", "invalid_target_link", "rule_conflict", "invalid_value",
                                     "unconfirmed_date", "invalid_quote"):
                        raise IntakeStepError(reason, reason_code=item_code)
                    if item_code in ("source_restricted", "source_pending", "revision_conflict"):
                        raise StepConflictError(
                            reason,
                            reason_code=item_code,
                            mask_reason=item_code == "source_restricted",
                        )
                    if item.get("history") == "closed":
                        raise IntakeStepError(reason, reason_code="invalid_target_link")
                    if item.get("history") == "not_permitted":
                        raise IntakeStepError(reason, reason_code="rule_conflict")
                    matching = next(
                        (t for t in targets if t.get("kind") == item.get("kind") and t.get("id") == item.get("id")
                         and (t.get("kind") != "group" or t.get("plan_id") == item.get("plan_id"))),
                        None,
                    )
                    if (matching and matching.get("revision") and item.get("revision") is not None
                            and matching["revision"] != item["revision"]):
                        raise StepConflictError(reason, reason_code="revision_conflict")
                    if item.get("history") == "needs_review" and "revision" not in item:
                        raise IntakeStepError(reason, reason_code="invalid_target_link")
                    if item.get("summary") == "needs_review":
                        raise IntakeStepError(
                            reason,
                            reason_code="invalid_target_link" if matching and matching.get("summary") else "invalid_value",
                        )
                    raise StepConflictError(reason, reason_code="revision_conflict")
            if saved:
                origin = action.get("project") or action["direction"]
                revision = next(i["revision"] for i in projection["items"] if i["id"] == origin)
                if saved["chain_revision"] == saved["revision"]:
                    saved["chain_revision"] = revision
                saved["revision"] = revision
        rows = intake_rows(root, stage, original, versions)
    visibility.recheck()
    # Batch publishes the final revisions in the receipt alongside every changed card.
    effects.extend(rows)
    return {**saved, "projection": projection}


def sync_intake(root: Path, result: Row) -> Row:
    """A replay resumes an interrupted projection using only the verified journal."""
    source = result["source"]["id"]
    job = result["job"]
    path = _history_path(root, source, job)
    with storage.write_lock(root):
        saved = journal(root, source)[job]
        if path.exists():
            return _read_history(path, saved)
        if not any((a.get("targets") or "same_as" in a or "fact_key" in a) and "projection" not in s
                   for a, s in completed_steps({job: saved})):
            # A primary event was already verified by Routing. No secondary writes need staging.
            out, encoded = _project_job(root, source, saved)
            storage.publish_transaction(root, [(path, None, encoded)])
            return out
        with TemporaryDirectory(prefix="second-brain-intake-") as directory:
            stage = Path(directory).resolve()
            original, versions = snapshot(root, stage)
            with staged_visibility(root, stage) as visibility:
                out, encoded = _project_job(stage, source, saved)
            rows = intake_rows(root, stage, original, versions)
        visibility.recheck()
        storage.publish_transaction(root, [*rows, (path, None, encoded)])
        return out


def _project_job(stage: Path, source: str, saved: Row) -> tuple[Row, bytes]:
    items = []
    stored: list[Row] = []
    # Primary writes have already finished. Only carry forward their checked
    # revisions and subsequent evidence additions within this one receipt.
    job = {saved["job"]: saved}
    chain: _RevisionChain = {}
    for action, step in completed_steps(job):
        if step["kind"] not in EVENTS or step["chain_revision"] != step["revision"]:
            continue
        kind = "project" if step["kind"] == "project_event" else "direction"
        if step["initial_revision"] == action.get("expected_revision") and step[kind] == action.get(kind):
            chain[kind, step[kind], step["initial_revision"]] = step["chain_revision"]
    for index, step in saved["steps"].items():
        action = saved["actions"][index]
        if "projection" in step:
            items.append(step["projection"])
            stored.append({"step": index})
            continue
        corroborate = step["kind"] == "context" and "same_as" in action
        if not corroborate and step["kind"] not in EVENTS:
            continue
        try:
            item = (_corroborate(stage, source, action, chain) if corroborate
                    else project_step(stage, source, action, step))
        except (ValueError, FileNotFoundError) as error:
            item = {"eventId": step.get("eventId"), "line": action["line"], "factId": intake_fact_id(source, action),
                    "status": "needs_review", "reason": str(error)}
        items.append(item)
        stored.append(item)
    review = sum(1 for item in items if item.get("status") == "needs_review"
                 or any("review" in row for row in item.get("items", [])))
    out = {"items": items, "needsReview": review, "facts": len({item["factId"] for item in items}),
           "cards": len({(i["id"], i.get("plan_id")) for item in items for i in item.get("items", [])})}
    return out, encode({**out, "items": stored})


def _context(root: Path, source: str, jobs: dict[str, Row], options: Row) -> Row:
    line = options.get("line")
    quote = required(options, "quote")
    direction = required(options, "direction")
    if type(line) is not int or line < 1:
        raise ValueError("Нужен номер строки первоначального контекста.")
    if (options.get("visibility", "shared") != "shared" or options.get("personal")
            or any(a.get("skip") or a.get("visibility", "shared") != "shared" or a.get("personal")
                   for a, s in completed_steps(jobs) if s["line"] == line)):
        raise storage.ConflictError("Явно пропущенную или личную строку нельзя перенести в общую историю.")
    rows = [s for _, s in completed_steps(jobs) if s["line"] == line]
    if not rows or any(s["kind"] != "context" for s in rows) or not any(quote in s["quote"] for s in rows):
        raise storage.ConflictError("Используйте только проверенный контекст без других решений и вопросов.")
    if any(line == s["line"] for name, job in jobs.items() if ":" in name and not name.startswith("window:")
           for s in job["steps"].values()):
        raise storage.ConflictError("Нельзя менять фрагмент, ранее рассмотренный владельцем.")
    for used in fragment_log(root, source).values():
        if used["line"] == line and quotes_overlap(Inbox(root).evidence(source, line)["text"], quote, used["quote"]):
            raise storage.ConflictError("Цитата уже использована при повторной сверке. Проверьте связанные записи.")
    if "same_as" in options:
        return _corroborate(root, source, options)
    if any("same_as" in a for a, s in completed_steps(jobs) if s["line"] == line):
        raise storage.ConflictError("Строка уже использована как второе подтверждение.")
    if not any(a.get("direction") == direction and s["kind"] in EVENTS for a, s in completed_steps(jobs)):
        raise ValueError("Квитанция не подтверждает общую область исходного материала.")
    rule = next((r for r in Routing(root).rules() if r["direction"] == direction), None)
    if not rule or not any("event" in rule[k] for k in ("project_fields", "direction_fields")):
        raise ValueError("Правило не разрешает добавлять события.")
    targets = validated_targets(options)
    if not targets:
        raise ValueError("Укажите подтверждённые карточки для пропущенного факта.")
    refs, info = event_sources(root, {"id": source}, options)
    return project_fact(root, {"fact_id": intake_fact_id(source, options), "text": options.get("text") or quote,
                        "date": options.get("date"), "date_basis": info.get("dateEvidence"),
                        "reported_on": info.get("reportedOn"), "reported_basis": info.get("reportedEvidence"),
                        "sources": refs, "direction": direction, "targets": targets})


def recover_fact(root: Path, action: Row) -> Row:
    source = required(action, "source_id")
    jobs = journal(root, source)
    if action["kind"] == "context":
        return _context(root, source, jobs, action)
    event = required(action, "event_id")
    matches = [(a, s) for a, s in completed_steps(jobs) if s["kind"] in EVENTS and s["eventId"] == event]
    if len(matches) != 1:
        raise storage.ConflictError("Нужна единственная завершённая запись в квитанции.")
    recorded, step = matches[0]
    recorded = _current_destination(root, source, event, recorded)
    return project_step(root, source, recorded, step, override=action)
