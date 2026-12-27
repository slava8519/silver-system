"""Resolve a pair of existing public card lines and execute one approved operation."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Callable

from ..core import evidence, project_layout, state_store, storage
from ..core.citations import line_ref
from ..core.entry_dates import validate_due
from ..core.environment_notes import NOTE_MARKERS
from ..core.intake_rules import IntakeRules
from ..core.markdown_sections import quote_is_visible
from ..core.note_paragraph import append_paragraph
from ..planning.api import Planning, Schedule, date_entries, redact_task
from ..project_records import api as streams


def phrase(value: Any, limit: int = 1000) -> str:
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
            or value.splitlines() != [value] or any(ord(c) < 32 for c in value)):
        raise ValueError(f"Введите одну непустую строку до {limit} символов.")
    return value.strip()


def reference(source: dict[str, Any]) -> dict[str, Any]:
    return {key: source[key] for key in ("path", "line", "quote")}


def _line(root: Path, ref: dict[str, Any], outcome: dict[str, Any]) -> dict[str, Any]:
    identifier = phrase(ref.get("id"), 240)
    quote = phrase(ref.get("quote"), 600)
    number = ref.get("line")
    if type(number) is not int or number < 1:
        raise ValueError("Укажите строку карточки.")
    try:
        path = storage.find_record(root, identifier)
    except FileNotFoundError:
        path, raw, task, header = Planning(root).find("task", identifier)
        view = redact_task(root, {**task, "raw": raw.decode("utf-8")})
        # A separate Gantt acknowledgement updates only the read marker.
        # For a completed review, prove the exact old generation including
        # structured history. Never allow this exception for pending writes.
        if outcome and task.get("gantt_reviewed") != ref.get("reviewed"):
            previous = storage.patch_header(header, task, {"gantt_reviewed": ref.get("reviewed")})
            digest = hashlib.sha256(previous + raw[len(header):]).hexdigest()
            view["revision"] = state_store.effective_revision(root, "task", identifier, digest)
            if number > len(previous.splitlines()) and outcome.get("targetId") != identifier:
                number += len(header.splitlines()) - len(previous.splitlines())
    else:
        card = state_store.apply_revision(root, storage.read_record(path, include_raw=True))
        view = streams.redact_card(root, card)
    kind = view["type"]
    relative = path.relative_to(root)
    if (view["id"] != identifier or view.get("restricted") or path.stat().st_nlink != 1
            or relative.parts[0] != {**storage.KINDS, "task": "Tasks"}.get(kind)
            or (kind == "note" and set(NOTE_MARKERS).intersection(view["aliases"]))):
        raise ValueError("Для сверки нужны две доступные карточки с открытыми строками.")
    changed = outcome.get("targetId") == identifier and outcome.get("revision") != ref["revision"]
    expected = outcome["revision"] if changed else ref.get("revision")
    matches = expected == view["revision"]
    if (not matches and changed and kind == "task" and ref.get("field") == "forecast"
            and outcome.get("action") == "forecast" and outcome.get("dateRevision")):
        # A later summary edit leaves a resolved forecast verifiable through
        # its own journal. Replacement or removal of that decision fails closed.
        journal = date_entries(root, view, relative.as_posix(), "forecast")
        matches = bool(journal and journal[-1]["revision"] == outcome["dateRevision"]
                       and journal[-1]["ownerConfirmed"] and journal[-1]["after"] == view.get("forecast"))
    if (not matches or ref.get("path", relative.as_posix()) != relative.as_posix() or ref.get("type", kind) != kind):
        raise storage.ConflictError("Основания изменились. Сверьте обе карточки.")
    fields = view["field_lines"]
    lines = view["raw"].splitlines()
    result = dict(id=identifier, revision=ref["revision"], line=number, quote=quote,
                  title=view["title"], type=kind, path=relative.as_posix())
    if changed:
        result.update(changed=True)
        if kind == "task":
            current = fields.get("forecast") or fields.get("title") or fields["id"]
            result.update(currentLine=current, currentRef=line_ref(lines[current - 1]))
        if not streams.visible_originals(root, ref.get("origins", []), {}):
            raise ValueError("Основания больше недоступны.")
        return result
    if number > len(lines) or not quote_is_visible(lines, number, quote):
        raise ValueError("Не найдена открытая цитата на выбранной строке.")
    result.update(ref=line_ref(lines[number - 1]))
    if kind == "task":
        if number < view["body_start"] and not any(fields.get(k) == number for k in (
                "status", "due", "forecast", "completed", "start", "baseline")):
            raise ValueError("Выберите строку задачи или её даты.")
        for field in ("forecast", "completed", "start", "baseline"):
            if fields.get(field) != number:
                continue
            result.update(field=field)
            dates = date_entries(root, view, relative.as_posix(), field)
            if dates and dates[-1]["after"] == view.get(field):
                origins = [s for s in dates[-1]["sources"] if evidence.is_original_path(s["path"])]
                if not streams.visible_originals(root, origins, {}):
                    raise ValueError("Основания даты больше недоступны.")
                if origins:
                    result.update(origins=origins)
        if view.get("gantt_reviewed"):
            result.update(reviewed=view["gantt_reviewed"])
        result.update(action="forecast")
    else:
        streams.verify_source(root, reference(result))
        if kind == "note":
            result.update(action="append")
        else:
            # After replacing a brief, its old source permissions still govern the quoted text.
            _, entries, _ = project_layout.parse_layout(view, root=root)
            origins = [s for row, start, end in entries if start <= number - view["body_start"] < end
                       for s in row["sources"] if evidence.is_original_path(s["path"])]
            if origins:
                result.update(origins=origins)
            direction = identifier if kind == "direction" else view.get("direction")
            rules = IntakeRules(root)
            if not direction or "summary" in rules.rule(rules.direction(direction))[kind + "_fields"]:
                result.update(action="brief")
    return result


def sources(root: Path, refs: Any, outcome: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    if not isinstance(refs, list) or len(refs) != 2 or not all(isinstance(s, dict) for s in refs):
        raise ValueError("Укажите ровно два основания.")
    if outcome is None and any(set(s) != {"id", "line", "quote", "revision"} for s in refs):
        raise ValueError("Для каждого основания нужны id, line, quote и revision.")
    pair = [_line(root, ref, outcome or {}) for ref in refs]
    if pair[0]["id"] == pair[1]["id"]:
        raise ValueError("Укажите две разные карточки.")
    for target, other in (pair, pair[::-1]):
        # A plain paragraph cannot be withdrawn later. A citation of a derived
        # summary does not carry its original's permission into the next card.
        if target.get("action") in ("brief", "append") and (other["type"] == "task" or other.get("origins")):
            target["action"] = None
    return pair


def approval(pair: list[dict[str, Any]], change: Any) -> dict[str, Any]:
    if not isinstance(change, dict) or set(change) != {"action", "target", "value"}:
        raise ValueError("Укажите действие, карточку и точное значение.")
    target = next((s for s in pair if s["id"] == change["target"]), None)
    if not target or not target.get("action") or target["action"] != change["action"]:
        raise storage.ConflictError("Такая правка недоступна для этой карточки.")
    value = change["value"]
    return {**change, "value": validate_due(value) if change["action"] == "forecast" else phrase(value, 600)}


def execute(
    root: Path, identifier: str, pair: list[dict[str, Any]], change: dict[str, Any],
    receipt: Callable[[str, str | None], tuple[Path, bytes | None, bytes]],
) -> None:
    def card_receipt(revision: str) -> tuple[Path, bytes | None, bytes]:
        return receipt(revision, None)

    target, other = pair if pair[0]["id"] == change["target"] else pair[::-1]
    revision, key, value = target["revision"], target["id"], change["value"]
    if change["action"] == "brief":
        current = streams.read_updates(root, key)["brief"]
        manual = (current["manual"] or current.get("protected")) if current else streams.has_brief_history(root, target)
        streams.write_update(root, key, field="brief", text=value, actor="ai", revision=revision,
                             sources=[reference(other)], accepted_manual_revision=revision if manual else None,
                             owner_question=identifier, receipt=card_receipt)
    elif change["action"] == "append":
        path = storage.find_record(root, key)
        note, header = storage.parse_record(path, path.read_bytes())
        if note["revision"] != revision or note["type"] != "note":
            raise storage.ConflictError("Заметка изменилась.")
        body, _ = append_paragraph(note["body"], header, value)
        storage.edit(root, key, revision, {"body": body}, receipt=card_receipt)
    elif change["action"] == "forecast":
        schedule = Schedule(root)
        reason = "Решение владельца во Входящих · " + identifier
        # Owner confirmation authorizes a different date, but never turns a
        # contradictory line or an unrelated deadline into forecast evidence.
        refs = []
        if value and other["type"] != "task" and not other.get("origins"):
            verified, _ = evidence.verify_source_line(root, reference(other))
            if evidence.dated_quote(value, [verified]) is not None:
                refs.append(reference(other))
        preview = schedule.preview(key, "forecast", value, actor="ai", reason=reason,
                                   owner_confirmed=True, sources=refs)
        if preview["taskRevision"] != revision:
            raise storage.ConflictError("Задача изменилась.")
        schedule.apply(key, "forecast", value, preview["revision"], actor="ai",
                       reason=reason, owner_confirmed=True, sources=refs,
                       receipt=lambda rev: receipt(rev, preview["revision"]))
    else:
        raise ValueError("Неизвестное действие.")
