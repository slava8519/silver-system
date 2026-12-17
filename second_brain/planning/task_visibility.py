"""Read-only views of managed task passages after their original's visibility changed."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from ..core import evidence, storage
from ..core.markdown_sections import fenced_lines, has_marker
from ..okr.api import observation_reference
from .gantt_core import CHANGE_MARKER, HEADINGS, journal_regions, parse_payload, read_entries


def _restricted(root: Path, entry: Mapping[str, Any], records: dict[Path, Any]) -> bool:
    refs = [*entry.get("sources", ()), *entry.get("beforeSources", ())]
    if entry.get("source"):
        refs.append(entry["source"])
    for ref in refs:
        if evidence.is_original_path(ref["path"]):
            linked = evidence.linked_source(ref, allow_originals=True)
            if observation_reference(root, linked, records=records).get("unavailable"):
                return True
    return False


def redact_task(
    root: Path, record: Mapping[str, Any], *, records: dict[Path, Any] | None = None,
) -> dict[str, Any]:
    """Return a display copy. Never write a restricted view back as Markdown."""
    out = dict(record)
    if record.get("type") != "task":
        return out
    base = int(record.get("body_start", 1))
    raw = record.get("raw")
    body = record.get("body")
    if body is None and isinstance(raw, str):
        body = "".join(raw.splitlines(keepends=True)[base - 1:])
    if not body:
        return out
    lines = body.splitlines(keepends=True)
    records = {} if records is None else records
    hidden: set[int] = set()
    code, _ = journal_regions(lines)
    for field in HEADINGS:
        entries = read_entries(lines, field, code=code, base=base, record=record, root=root)
        for entry, start, end in entries:
            if _restricted(root, entry, records):
                hidden.update(range(start, end))
    # Legacy task histories can embed the entire citation on the change line.
    markers = (CHANGE_MARKER, " <!-- task-readiness: ", " <!-- brain-schedule: ")
    if any(marker in body for marker in markers):
        fenced, _ = fenced_lines(lines)
        for n, line in enumerate(lines):
            if n in fenced:
                continue
            for marker in markers:
                matches = line.startswith(marker) if marker == CHANGE_MARKER else has_marker(line, marker)
                if matches:
                    payload = parse_payload(marker + line.rsplit(marker, 1)[1].rstrip(), marker, base + n)
                    if _restricted(root, payload, records):
                        hidden.add(n)
    if not hidden:
        return out
    for n in hidden:
        lines[n] = "[…]" + lines[n][len(lines[n].rstrip("\r\n")):]
    out.update(body="".join(lines), restricted=True)
    if isinstance(raw, str):
        parts = raw.splitlines(keepends=True)
        for n in hidden:
            index = n + base - 1
            if index >= len(parts) or index < 0:
                raise storage.ConflictError("Проверьте границы текста задачи.")
            parts[index] = "[…]" + parts[index][len(parts[index].rstrip("\r\n")):]
        out["raw"] = "".join(parts)
    return out
