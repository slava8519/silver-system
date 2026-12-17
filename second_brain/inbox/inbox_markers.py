"""Persist and replay verified Inbox actions, including legacy Markdown markers."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Mapping

from ..core import state_store, storage
from ..core.originals import bytes_digest
from ..core.types import Record


_HEX64 = re.compile(r"[0-9a-f]{64}")
_INBOX_SUMMARY_STATUSES = frozenset(("updated", "unchanged", "manual_preserved", "older_event", "not_permitted"))
_LEGACY_EVENT_RE = re.compile(
    rb"^# inbox-event ([a-f0-9]{64}) ([a-f0-9]{64}) ([a-f0-9]{64}) "
    rb"(updated|unchanged|manual_preserved|older_event|not_permitted)$"
)
_LEGACY_CHANGE_RE = re.compile(rb"^# inbox-change ([a-f0-9]{64}) ([a-f0-9]{64}) ([a-f0-9]{64})$")


def validate_applied_inbox_events(data: object) -> dict[str, dict[str, Any]]:
    if not isinstance(data, dict):
        raise ValueError("Проверьте отметки разбора Inbox в структурированном состоянии.")
    result = {}
    for entry_id, entry in data.items():
        if not isinstance(entry_id, str) or not isinstance(entry, dict):
            raise ValueError("Проверьте запись отметки разбора Inbox в структурированном состоянии.")
        kind, _, key = entry_id.partition(":")
        if ("kind" in entry or "key" in entry) and (entry.get("kind"), entry.get("key")) != (kind, key):
            raise ValueError("Проверьте поля отметки разбора Inbox в структурированном состоянии.")
        signature = entry.get("signature")
        md_hash = entry.get("mdHash")
        if (kind not in ("event", "change")
                or not _HEX64.fullmatch(key)
                or not isinstance(signature, str) or not _HEX64.fullmatch(signature)
                or not isinstance(md_hash, str) or not _HEX64.fullmatch(md_hash)):
            raise ValueError("Проверьте поля отметки разбора Inbox в структурированном состоянии.")
        if "stateHash" in entry and (not isinstance(entry["stateHash"], str) or not _HEX64.fullmatch(entry["stateHash"])):
            raise ValueError("Проверьте контрольную сумму состояния в отметке разбора Inbox.")
        if kind == "event":
            if entry.get("summaryStatus") not in _INBOX_SUMMARY_STATUSES:
                raise ValueError("Проверьте статус сводки в отметке события Inbox.")
        elif "summaryStatus" in entry:
            raise ValueError("Лишнее поле summaryStatus в отметке поля Inbox.")
        result[entry_id] = entry
    return result


def legacy_applied_inbox_events(header: bytes) -> dict[str, dict[str, str]]:
    entries = {}
    for line in header.splitlines():
        raw = line.rstrip(b"\r\n")
        match = _LEGACY_EVENT_RE.fullmatch(raw)
        if match:
            key = match[1].decode("ascii")
            entries[f"event:{key}"] = {
                "kind": "event",
                "key": key,
                "signature": match[2].decode("ascii"),
                "mdHash": match[3].decode("ascii"),
                "summaryStatus": match[4].decode("ascii"),
            }
            continue
        match = _LEGACY_CHANGE_RE.fullmatch(raw)
        if match:
            key = match[1].decode("ascii")
            entries[f"change:{key}"] = {
                "kind": "change",
                "key": key,
                "signature": match[2].decode("ascii"),
                "mdHash": match[3].decode("ascii"),
            }
    return entries


def _state_without_entry(kind: str, entity_id: str, data: Mapping[str, Any], entry_id: str) -> str:
    cleaned = dict(data)
    applied = dict(cleaned.get("appliedInboxEvents") or {})
    applied.pop(entry_id, None)
    if applied:
        cleaned["appliedInboxEvents"] = applied
    else:
        cleaned.pop("appliedInboxEvents", None)
    return bytes_digest(state_store.serialize(kind, entity_id, cleaned))


def replayed(
    root: Path, record: Record, before: bytes, header: bytes, kind_tag: str, key: str,
    prefix: bytes, signature: str, expected_revision: str | None, *, event: bool = False,
) -> dict[str, str | bool | None] | None:
    entry_id = f"{kind_tag}:{key}"
    raw_state = state_store.read_bytes(root, record["type"], record["id"])
    state_data: Mapping[str, Any] = {}
    if raw_state is not None:
        s_path = state_store.state_path(root, record["type"], record["id"])
        state_data = state_store.parse_state(
            root, s_path, raw_state, expected_kind=record["type"], expected_id=record["id"]
        )
    applied = state_data.get("appliedInboxEvents")
    if isinstance(applied, dict) and entry_id in applied:
        validate_applied_inbox_events({entry_id: applied[entry_id]})
        entry = applied[entry_id]
        if entry["signature"] != signature:
            raise storage.ConflictError("В истории уже сохранено другое решение для этого фрагмента.")
        untouched = bytes_digest(before) == entry["mdHash"]
        if untouched and "stateHash" in entry:
            untouched = _state_without_entry(record["type"], record["id"], state_data, entry_id) == entry["stateHash"]
        revision = state_store.effective_revision(
            root, record["type"], record["id"], bytes_digest(before), state_bytes=raw_state
        )
        result = {"revision": revision, "chain_revision": revision if untouched else expected_revision, "replayed": True}
        if event:
            result["summaryStatus"] = entry["summaryStatus"]
        return result

    markers = [m for m in header.splitlines(keepends=True) if m.startswith(prefix)]
    if not markers:
        return None
    pattern = rb"([a-f0-9]{64}) ([a-f0-9]{64})"
    if event:
        pattern += rb" (updated|unchanged|manual_preserved|older_event|not_permitted)"
    match = re.fullmatch(re.escape(prefix) + pattern, markers[0].rstrip(b"\r\n"))
    if len(markers) != 1 or not match or match[1].decode() != signature:
        raise storage.ConflictError("В истории уже сохранено другое решение для этого фрагмента.")
    # Advance the next field's revision only if no other edits followed this write.
    untouched = bytes_digest(before.replace(markers[0], b"", 1)) == match[2].decode()
    revision = state_store.effective_revision(
        root, record["type"], record["id"], bytes_digest(before), state_bytes=raw_state
    )
    result = {"revision": revision, "chain_revision": revision if untouched else expected_revision, "replayed": True}
    if event:
        result["summaryStatus"] = match[3].decode("ascii")
    return result


def save_marked_state(
    root: Path, path: Path, record: Record, before: bytes, content: bytes, kind_tag: str, key: str, signature: str, *,
    summary_status: str | None = None, extra_state: Mapping[str, object] | None = None,
) -> dict[str, object]:
    existing: Mapping[str, Any] = state_store.read_state(root, record["type"], record["id"]) or {}
    applied = dict(existing.get("appliedInboxEvents") or {})
    entry_id = f"{kind_tag}:{key}"
    merged = {**existing, **(extra_state or {}), "appliedInboxEvents": applied}
    state_hash = _state_without_entry(record["type"], record["id"], merged, entry_id)
    entry = {
        "signature": signature,
        "mdHash": bytes_digest(content),
        "stateHash": state_hash,
    }
    if summary_status is not None:
        entry["summaryStatus"] = summary_status
    applied[entry_id] = entry
    updates = {**(extra_state or {}), "appliedInboxEvents": applied}
    s_path, s_before, s_after = state_store.prepare_domains(root, record["type"], record["id"], updates)
    changes: list[tuple[Path, bytes | None, bytes] | tuple[Path, bytes | None, bytes, Path]] = []
    if content != before:
        changes.append((path, before, content))
        changes.append((s_path, s_before, s_after, path))
    else:
        changes.append((s_path, s_before, s_after))
    storage.publish_transaction(root, changes)
    revision = state_store.effective_revision(root, record["type"], record["id"], bytes_digest(content), state_bytes=s_after)
    return {"revision": revision, "chain_revision": revision, "replayed": False}
