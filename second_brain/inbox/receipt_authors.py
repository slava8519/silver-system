"""Append attribution corrections without changing a replayed step or answer hash."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any

from ..core import state_store, storage
from . import inbox_core
from .inbox_markers import validate_applied_inbox_events


def _receipt(root: Path, source_id: str) -> tuple[Path, bytes]:
    if not isinstance(source_id, str) or not re.fullmatch(r"[a-f0-9]{64}", source_id):
        raise ValueError("Укажите ID оригинала.")
    path = inbox_core.receipt_path(root, source_id)
    raw = inbox_core.receipt_bytes(path, source_id)
    if raw is None:
        raise FileNotFoundError("Квитанция не найдена.")
    return path, raw


def verified_desk_event(root: Path, direction_id: str, event_id: str, source_id: str) -> dict[str, Any]:
    """Recover a legacy single-source desk decision by its stable Inbox marker, never by text alone."""
    _, raw = _receipt(root, source_id)
    if inbox_core.file_digest(inbox_core.original_path(root, source_id))[0] != source_id:
        raise storage.ConflictError("Оригинал изменился.")
    jobs, _ = inbox_core.read_journal(raw, source_id, root=root)
    actions = [job["actions"][index] for job in jobs.values() if job["done"]
               for index, result in job["steps"].items()
               if result["kind"] == "direction_desk" and result["eventId"] == event_id
               and result.get("direction") == direction_id]
    if len(actions) != 1:
        raise storage.ConflictError("В квитанции нет единственного подтверждённого пункта направления.")
    action = actions[0]
    if (action["direction"] != direction_id or action.get("visibility", "shared") != "shared"
            or action.get("sources") or action.get("fact_key")):
        raise storage.ConflictError("Для этого пункта нужна отдельная сверка происхождения.")
    # Match the exact pre-multi-source key and the signature recorded on the direction.
    line, quote = action["line"], action["quote"]
    text, date = action.get("text") or quote, action.get("date")
    key = inbox_core.bytes_digest(json.dumps([source_id, line, quote, direction_id, "direction_desk"]).encode())
    signature = inbox_core.bytes_digest(json.dumps([direction_id, "direction_desk", date, text, None]).encode())
    _, applied = state_store.get_domain(root, "direction", direction_id, "appliedInboxEvents")
    marker = validate_applied_inbox_events(applied).get("event:" + key)
    if event_id != key or not marker or marker["signature"] != signature:
        raise storage.ConflictError("Отметка направления не совпала с исходным решением в квитанции.")
    return {"text": text, "date": date, "line": line, "quote": quote, "signature": signature}


def _answers(root: Path, source_id: str, raw: bytes) -> list[dict[str, Any]]:
    jobs, _ = inbox_core.read_journal(raw, source_id, root=root)
    questions = {
        step["id"]: (job["actions"][index], step)
        for job in jobs.values() for index, step in job["steps"].items()
        if step["kind"] == "triage"
    }
    answers: dict[tuple[str, str], dict[str, Any]] = {}
    for event, original in inbox_core.journal_rows(raw, source_id, root=root):
        if event["op"] not in ("clarify", "correct"):
            continue
        identifier = event["id"]
        revision = inbox_core.bytes_digest(original)
        action, step = questions[identifier]
        if "triageKind" in step:
            code = step.get("reasonCode") if step["triageKind"] == "technical" else None
        elif "reasonCode" in step:
            code = step["reasonCode"]
        else:
            code = inbox_core.retry_code(action, step["reason"]) if action.get("kind") != "triage" else None
        review = jobs.get(identifier, {})
        done = bool(review.get("done"))
        # A legacy answer used to confirm a structured field, a new owner
        # response or a still pending question needs separate human review.
        safe = done and all(s["kind"] in ("project_event", "direction_event", "direction_desk", "context")
                            for s in review.get("steps", {}).values())
        answers[identifier, revision] = {
            "id": identifier, "clarification_revision": revision, "line": step["line"],
            "author": event.get("author", "owner"), "reasonCode": code, "done": done,
            "eligible": bool(safe and code and not event.get("author")),
        }
    corrections = (inbox_core.load_receipt_state(root, source_id) or {}).get("authorCorrections", [])
    if not isinstance(corrections, list):
        raise storage.ConflictError("Повреждён журнал поправок авторства.")
    for item in corrections:
        if not isinstance(item, dict):
            raise storage.ConflictError("Повреждена поправка авторства.")
        key = str(item.get("id")), str(item.get("clarification_revision"))
        answer = answers.get(key)
        if (not answer or not answer["eligible"] or item.get("before") != answer["author"]
                or item.get("after") != "ai" or item.get("line") != answer["line"]
                or item.get("reasonCode") != answer["reasonCode"] or not item.get("reason")
                or not item.get("updated") or item.get("actor") != "ai"):
            raise storage.ConflictError("Поправка авторства не соответствует исходному уточнению.")
        answer.update(author=item["after"], eligible=False, corrected=True)
    return list(answers.values())


def clarification_authors(root: Path | str, source_id: str) -> list[dict[str, Any]]:
    """Return original answer identities and effective authors, without private answer text."""
    root = Path(root).resolve()
    _, raw = _receipt(root, source_id)
    return _answers(root, source_id, raw)


def correct_clarification_author(
    root: Path | str, identifier: str, clarification_revision: str, *, reason: str,
) -> dict[str, Any]:
    """Record an independently verified AI retry in an already completed legacy receipt."""
    if not isinstance(identifier, str) or not re.fullmatch(r"[a-f0-9]{64}:[a-f0-9]{20}", identifier):
        raise ValueError("Укажите ID вопроса.")
    if (not isinstance(reason, str) or not reason.strip() or reason.splitlines() != [reason]
            or "\0" in reason or len(reason) > 600):
        raise ValueError("Укажите основание сверки авторства одной строкой до 600 символов.")
    source_id = identifier.split(":")[0]
    root = Path(root).resolve()
    with storage.write_lock(root):
        path, raw = _receipt(root, source_id)
        if inbox_core.file_digest(inbox_core.original_path(root, source_id))[0] != source_id:
            raise storage.ConflictError("Оригинал изменился.")
        answers = _answers(root, source_id, raw)
        row = next((a for a in answers if a["id"] == identifier and
                    a["clarification_revision"] == clarification_revision), None)
        if not row:
            raise storage.ConflictError("Не найдена указанная ревизия ответа.")
        result = {"id": identifier, "clarification_revision": clarification_revision,
                  "path": path.relative_to(root).as_posix(), "before": row["author"], "after": "ai"}
        if row.get("corrected"):
            return {**result, "changed": False}
        if not row["eligible"]:
            raise storage.ConflictError("Этот ответ нельзя считать техническим повтором ИИ.")
        history = (inbox_core.load_receipt_state(root, source_id) or {}).get("authorCorrections", [])
        change = {**result, "reasonCode": row["reasonCode"], "line": row["line"], "reason": reason,
                  "actor": "ai", "updated": datetime.now(timezone.utc).isoformat()}
        state_path, before, after = state_store.prepare_domains(
            root, "receipt", source_id, {"authorCorrections": [*history, change]},
        )
        label = (f'- Поправка авторства к строке {row["line"]} (ответ {clarification_revision[:12]}). '
                 f'Техническая сверка ИИ. Прежняя подпись «Уточнение владельца» ошибочна. '
                 f'{storage.markdown_label(reason)}')
        newline = storage.header_newline(raw).encode()
        updated = raw + newline + label.encode() + newline
        storage.publish_transaction(root, [(path, raw, updated), (state_path, before, after, path)])
        return {**result, "changed": True}
