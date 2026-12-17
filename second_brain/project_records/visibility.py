"""Public Markdown views retain coordinates without disclosing withdrawn originals."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ..core import evidence, project_layout, storage
from ..people.visibility_api import resolve_event_source


def visible_originals(root: Path, sources: Sequence[Mapping[str, Any]], records: dict[Path, Any]) -> bool:
    """All originals must still authorize the derived text, including secondary citations."""
    for source in sources:
        if evidence.is_original_path(source["path"]):
            try:
                resolve_event_source(root, source, records=records)
            except (ValueError, OSError):
                return False
    return True


def _mask(text: str, hidden: set[int], start: int) -> str:
    lines = text.splitlines(keepends=True)
    for index, line in enumerate(lines, start):
        if index in hidden:
            lines[index - start] = "[…]" + line[len(line.rstrip("\r\n")):]
    return "".join(lines)


def redact_card(
    root: Path, record: Mapping[str, Any], *, records: dict[Path, Any] | None = None,
) -> dict[str, Any]:
    """Only authenticated stream ranges can restrict prose. Never match by text alone."""
    view = dict(record)
    if record.get("type") not in ("project", "direction", "project_history", "direction_history"):
        return view
    if not record.get("body") or not record.get("body_start"):
        return view
    base = int(record["body_start"])
    _, entries, _ = project_layout.parse_layout(record, root=root)
    if records is None:
        records = {}
    hidden: set[int] = set()
    for entry, first, stop in entries:
        if not visible_originals(root, entry["sources"], records):
            hidden.update(range(base + first, base + stop))
    if not hidden:
        return view
    if "archiveOrigin" in view:
        # Legacy archive metadata can contain snapshots and original lines.
        view.pop("archiveOrigin")
        hidden.update(range(1, base))
    view.update(restricted=True, body=_mask(record["body"], hidden, base))
    if "raw" in record:
        view["raw"] = _mask(record["raw"], hidden, 1)
    return view


def checked_body(root: Path, current: Mapping[str, Any], body: object) -> object:
    """Preserve masked lines on a form roundtrip, including browser newline normalization."""
    if not isinstance(body, str) or body == current["body"]:
        return body
    view = redact_card(root, current)
    if not view.get("restricted"):
        # Visibility can change without altering the project revision. A stale
        # masked form must not write placeholders back after access is restored.
        if current.get("type") in ("project", "direction") and "[…]" in body:
            lines = body.splitlines()
            _, entries, _ = project_layout.parse_layout(current, root=root)
            for entry, first, stop in entries:
                if "[…]" in lines[first:stop] and any(evidence.is_original_path(s["path"]) for s in entry["sources"]):
                    raise storage.ConflictError("Доступ к основаниям изменился. Перечитайте карточку.")
        return body
    if body == view["body"] or body == view["body"].replace("\r\n", "\n").replace("\r", "\n"):
        return current["body"]
    original = current["body"].splitlines()
    masked = view["body"].splitlines()
    lines = body.splitlines(keepends=True)
    conflict = "Нельзя менять строки с недоступными основаниями. Сверьте карточку и источники."
    for index, (old, shown) in enumerate(zip(original, masked)):
        if old != shown:
            if index >= len(lines) or lines[index].rstrip("\r\n") != shown:
                raise storage.ConflictError(conflict)
            lines[index] = old + lines[index][len(shown):]
    restored = "".join(lines)
    if redact_card(root, {**current, "body": restored})["body"] != body:
        raise storage.ConflictError(conflict)
    return restored
