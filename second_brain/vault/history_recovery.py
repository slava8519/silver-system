"""Reviewed corrections over immutable Inbox evidence. No requeue and no command replay."""

from __future__ import annotations

from itertools import chain
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Iterator

from ..core import brief, storage
from ..reports.api import affected_citations
from ..project_records.api import load_entries_state, load_stream_card
from ..projects.api import set_event_date, split_event
from ..inbox.api import (
    Batch, correct_clarification_author, HISTORY_EVENTS, completed_steps, evidence_rows, fragment_rows,
    recover_fact, recover_fragment, register_fragment_refs, history_field as required, recovery_store as store,
    window_remaining,
)

Row = dict[str, Any]
READS = ("history_preview", "history_sources", "history_receipt")
WRITES = ("history_apply", "history_undo")


def _source_rows(root: Path) -> Iterator[Row]:
    for source, jobs, questions, remainder in Batch(root).receipts():
        steps = [step for _, step in completed_steps(jobs)]
        path = next((job.get("path") for job in jobs.values() if job.get("path")), None)
        yield {"sourceId": source, "path": path, "events": sum(s["kind"] in HISTORY_EVENTS for s in steps),
               "context": sum(s["kind"] == "context" for s in steps), "questions": len(questions),
               "remaining": bool(remainder or window_remaining(jobs) or any(not j["done"] for j in jobs.values())),
               "damaged": any(q.get("status") == "damaged" for q in questions.values())}


def _date(root: Path, action: Row) -> Row:
    card_id, entry_id = required(action, "card_id"), required(action, "entry_id")
    _, _, card, _ = load_stream_card(root, card_id)
    entry = load_entries_state(root, card).get(entry_id)
    if not entry or entry["field"] != "event":
        raise storage.ConflictError("Нет действующего события. Сверьте архив и ручные поправки.")
    sources = action.get("sources", [])
    if not isinstance(sources, list) or not all(isinstance(s, dict) for s in sources):
        raise ValueError("Укажите список проверяемых оснований даты.")
    result = set_event_date(
        root, card_id, entry_id, action.get("date"), sources, card["revision"],
        date_basis=action.get("date_basis"), reported_on=action.get("reported_on"),
        reported_basis=action.get("reported_basis"),
    )
    register_fragment_refs(root, card, sources, entry_id)
    return {"id": card_id, "entryId": entry_id, "before": entry.get("date"), "after": result["date"],
            "changed": result["changed"], "path": result["path"], "sources": sources,
            **({"beforeReportedOn": entry.get("reportedOn")} if "reportedOn" in result else {}),
            **{k: result[k] for k in ("dateEvidence", "reportedOn", "reportedEvidence") if k in result}}


def _execute(root: Path, action: Row) -> Row:
    kind = required(action, "kind")
    reason = required(action, "reason")
    if len(reason.splitlines()) != 1 or len(reason) > 600:
        raise ValueError("Укажите основание одной строкой до 600 символов.")
    if kind == "date":
        return _date(root, action)
    if kind == "split":
        return split_event(root, action)
    if kind == "fragment":
        return recover_fragment(root, action)
    if kind == "clarification":
        return correct_clarification_author(root, required(action, "id"),
                                            required(action, "clarification_revision"), reason=reason)
    if kind in ("promotion", "copy"):
        from .lifecycle.attribution import correct_promotion_author, link_promotion_copy
        card_id, entry = required(action, "card_id"), required(action, "entry_id")
        if kind == "copy":
            return link_promotion_copy(root, card_id, entry, required(action, "source_entry_id"), reason=reason)
        return correct_promotion_author(root, card_id, entry, reason=reason, sources=action.get("sources"))
    if kind == "route":
        from ..inbox.api import link_existing_route
        return link_existing_route(root, required(action, "source_id"), required(action, "event_id"),
                                   required(action, "card_id"), required(action, "entry_id"), reason=reason)
    if kind in ("fact", "context"):
        return recover_fact(root, action)
    if kind == "triage":
        return store.recover_triage(root, action)
    raise ValueError("Укажите date, clarification, promotion, copy, route, fact, context, fragment, split или triage.")


def _citations(root: Path, stage: Path, names: set[str]) -> Row:
    # Metadata alone can change whether a generated summary is supported by its sources.
    paths = {name for name in names if name.endswith(".md")}
    streams = {Path(n).stem for n in names if n.startswith(("Settings/State/projects/", "Settings/State/directions/"))}
    for identifier in streams:
        paths.add(storage.find_record(root, identifier).relative_to(root).as_posix())
    return affected_citations(root, stage, paths)


def _undo(root: Path, request: str, revision: str) -> Row:
    if not store.log_path(root, request, undo=True).exists():
        images = store.undo_images(root, request, revision)
        with TemporaryDirectory(prefix="second-brain-undo-") as directory:
            stage = Path(directory).resolve()
            store.snapshot(root, stage)
            for name, previous in images.items():
                target = storage.inside_vault(stage, name)
                if previous is None:
                    target.unlink()
                else:
                    target.write_bytes(previous)
            citations = _citations(root, stage, set(images))
            if citations["lost"] or citations["unreadable"]:
                raise storage.ConflictError("Отмена повредит основание выпуска. Проверьте связанные документы.")
    return store.reverse(root, request, revision)


def _rehearse(root: Path, actions: list[Row], payload: str) -> store.Patch:
    with TemporaryDirectory(prefix="second-brain-preview-") as directory:
        stage = Path(directory).resolve()
        originals, version = store.snapshot(root, stage)
        items: list[Row] = []
        with store.staged_visibility(root, stage) as visibility:
            for index, action in enumerate(actions):
                row = {"index": index, "kind": action.get("kind"), "reason": action.get("reason")}
                try:
                    result = _execute(stage, action)
                except (ValueError, FileNotFoundError) as error:
                    items.append({**row, "conflict": str(error)})
                else:
                    item: Row = {**row, **result}
                    if any(c.get("history") == "needs_review" or c.get("summary") == "needs_review"
                           for c in result.get("items", [])):
                        item["conflict"] = "Одна из связанных карточек требует сверки."
                    items.append(item)
        changed = store.changes(stage, originals)
        # Rehearsal creates fresh entry IDs and timestamps. Bind the token to all inputs,
        # observed outcomes and destinations, not generated IDs that have yet to be issued.
        outcomes = [(i["kind"], i.get("conflict"), i.get("changed"),
                     [(c.get("id"), c.get("history"), c.get("summary")) for c in i.get("items", [])])
                    for i in items]
        citations = _citations(root, stage, set(changed))
        token = store.digest(store.encode([1, payload, version, sorted(changed), outcomes, citations]))
        return store.Patch(originals, changed, items, token, citations, visibility)


def _correct(root: Path, data: Row, *, apply: bool) -> Row:
    actions = data.get("actions")
    if not isinstance(actions, list) or not 1 <= len(actions) <= 100 or not all(isinstance(a, dict) for a in actions):
        raise ValueError("Укажите от 1 до 100 поправок одной группы.")
    payload = store.digest(store.encode(actions))
    if apply:
        request, expected = required(data, "request_id"), required(data, "revision")
        if store.log_path(root, request).exists():
            return store.receipt(root, request, preview=expected, payload=payload)
    patch = _rehearse(root, actions, payload)
    conflicts = (sum("conflict" in row for row in patch.items)
                 + len(patch.citations["lost"]) + len(patch.citations["unreadable"]))
    if apply:
        if conflicts or patch.revision != expected:
            raise storage.ConflictError("Группа изменилась или содержит конфликт. Повторите предпросмотр.")
        return patch.publish(root, request, payload)
    return {"status": "preview", "revision": patch.revision, "applicable": not conflicts,
            "conflicts": conflicts, "citations": patch.citations, "changed": bool(patch.updated), "files": sorted(patch.updated),
            "items": patch.items}


def history_operation(root: str | Path, data: Row) -> Row:
    """Shared MCP, CLI and local dashboard entry point, with bounded output."""
    root = Path(root).resolve()
    action = required(data, "action")
    offset, limit = data.get("offset", 0), data.get("limit", 10)
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Проверьте смещение и размер страницы 1–100.")
    if action not in READS + WRITES:
        raise ValueError("Неизвестная операция с историей.")
    with storage.write_lock(root) if action in WRITES else storage.vault_lock(root, write=False):
        if action == "history_sources":
            source = required(data, "source_id") if "source_id" in data else None
            if source:
                result: Row = {"items": chain(evidence_rows(root, source), fragment_rows(root, source))}
            else:
                result = {"items": _source_rows(root)}
        elif action == "history_receipt":
            result = store.receipt(root, required(data, "request_id"))
        elif action == "history_undo":
            result = _undo(root, required(data, "request_id"), required(data, "revision"))
        else:
            result = _correct(root, data, apply=action == "history_apply")
        page = brief.page(result["items"], limit, offset)
    return {**result, **page, "offset": offset,
            "nextOffset": offset + len(page["items"]) if page["truncated"] else None}


def history_preview(root: str | Path, actions: list[Row], *, limit: int = 10, offset: int = 0) -> Row:
    """Preview a batch of history recovery actions without mutating the vault."""
    return history_operation(root, {"action": "history_preview", "actions": actions, "limit": limit, "offset": offset})


def history_apply(
    root: str | Path, request_id: str, revision: str, actions: list[Row], *, limit: int = 10, offset: int = 0,
) -> Row:
    """Apply a previewed batch of history recovery actions atomically."""
    return history_operation(root, {
        "action": "history_apply", "request_id": request_id, "revision": revision,
        "actions": actions, "limit": limit, "offset": offset,
    })


def history_undo(root: str | Path, request_id: str, revision: str, *, limit: int = 10, offset: int = 0) -> Row:
    """Reverse a published history recovery receipt using stored rollback images."""
    return history_operation(root, {
        "action": "history_undo", "request_id": request_id, "revision": revision, "limit": limit, "offset": offset,
    })
