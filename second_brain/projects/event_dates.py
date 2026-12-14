"""In-place recovery of missing event dates on a revision-checked working copy."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from ..core import evidence, state_store, storage
from ..core.entry_dates import validate_due
from ..core.types import Record
from ..inbox.api import (
    Inbox, additional_event_source, calendar_witnesses, confirmed_date_basis, verify_event_visibility,
)
from ..project_records import api as records


def _merged_sources(
    root: Path, record: Record, event: Mapping[str, Any], sources: list[dict[str, Any]], basis: Any,
) -> list[dict[str, Any]]:
    if not isinstance(sources, list) or len(sources) > 8:
        raise ValueError("Для поправки нужны проверяемые основания даты.")
    # Keep every saved reference, including its original section binding and fingerprint.
    refs: list[dict[str, Any]] = list(event["sources"])
    for ref in refs:
        records.verify_source(root, ref)
    verify_event_visibility(root, refs)
    if not refs:
        raise storage.ConflictError("У события нет подтверждённого источника.")
    direction = record["id"] if record["type"] == "direction" else record.get("direction")
    originals = {ref["id"] for ref in refs[:1] if evidence.is_original_path(ref["path"])}
    for raw in sources:
        checked = additional_event_source(Inbox(root), raw, originals, direction,
                                          calendar_witnesses=calendar_witnesses(basis, raw, refs))
        if checked["id"] == record["id"]:
            raise ValueError("Нужно независимое основание даты события.")
        if not any(all(ref[k] == checked[k] for k in ("id", "line", "ref", "quote")) for ref in refs):
            refs.append(checked)
    if len(refs) > 8:
        raise ValueError("Сохраните все прежние ссылки. У события может быть не более восьми оснований.")
    return refs


def set_event_date(
    root: Path | str, card_id: str, entry_id: str, date: str, sources: list[dict[str, Any]], revision: str, *,
    date_basis: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Recover a missing date on an existing live entry. The caller owns the correction log."""
    root = Path(root).resolve()
    if not validate_due(date) or not isinstance(entry_id, str) or not entry_id:
        raise ValueError("Нужны ID события и подтверждённая дата.")
    with storage.write_lock(root):
        path, before, record, header = records.load_stream_card(root, card_id)
        if record["revision"] != revision:
            raise storage.ConflictError("Карточка изменилась. Перечитайте запись и обновите предпросмотр.")
        entries = records.load_entries_state(root, record)
        event = entries.get(entry_id)
        if not event or event["field"] != "event":
            raise storage.ConflictError("Событие отсутствует в рабочей карточке.")
        if event.get("date") and event["date"] != date:
            raise storage.ConflictError("Событие уже датировано. Сверьте расхождение.")
        if date_basis is not None and event.get("dateEvidence") not in (None, date_basis):
            raise storage.ConflictError("У события уже есть другое основание даты.")
        selected = event.get("dateEvidence") if date_basis is None else date_basis
        refs = _merged_sources(root, record, event, sources, selected)
        basis = confirmed_date_basis(root, date, refs, selected)
        body, state = records.redate_event(root, path, record, entries, entry_id, date, refs, date_basis=basis)
        after = header + body.encode("utf-8")
        state_path, old, updated = state_store.prepare_domains(root, record["type"], card_id, {"entries": state})
        changed = before != after or old != updated
        if changed:
            storage.publish_transaction(root, [(path, before, after), (state_path, old, updated, path)])
        _, _, saved, _ = records.load_stream_card(root, card_id)
        return {"id": card_id, "path": path.relative_to(root).as_posix(), "entryId": entry_id,
                "date": date, "revision": saved["revision"], "changed": changed,
                **({"dateEvidence": basis} if basis else {})}
