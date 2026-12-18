"""Render project and direction stream edits while retaining Markdown and citation positions."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import secrets
from typing import Any, Mapping, Sequence

from ..core import entry_matcher, evidence, storage
from ..core.markdown_sections import fenced_lines
from ..core.project_layout import MAX_STREAM_SOURCES, SECTION_HEADINGS, entry_digest, parse_layout
from ..people.visibility_api import require_shared_sources

_ID_PREFIX = {"brief": "br", "desk": "dk", "event": "ev"}


def _new_entry_id(field: str, existing_entries: Mapping[str, Any]) -> str:
    prefix = _ID_PREFIX[field]
    while True:
        candidate = f"{prefix}_{secrets.token_hex(6)}"
        if candidate not in existing_entries:
            return candidate


def _format_footer(
    root: Path, path: Path, field: str, date: str | None, sources: Sequence[Mapping[str, Any]],
) -> str:
    raw_footer = " · ".join(filter(None, [date, *(storage.markdown_link(
        f"Источник, строка {s['line']}", root / s["path"], path.parent) for s in sources)]))
    if field == "desk" and raw_footer:
        return "  " + raw_footer
    return raw_footer


def _entry_metadata(
    value: str, footer: str, sources: Sequence[Mapping[str, Any]], base_dir: str,
) -> dict[str, Any]:
    return {
        "sources": sources,
        "footer": footer,
        "footerLinks": entry_matcher.extract_footer_links(footer, base_dir=base_dir),
        "digest": entry_digest(value + "\0" + footer),
        "textDigest": entry_matcher.text_digest(value, footer),
        "textSnapshot": value,
    }


def update_source_labels(
    root: Path, path: Path, record: Mapping[str, Any], lines: list[str], moved: Mapping[int, int],
    newline: str, *, entries_state: dict[str, Any] | None = None,
) -> bool:
    """Relocate same-card citations using the original lines retained by this edit."""
    _, entries, _ = parse_layout(
        {**record, "body": "".join(lines)}, strict=True, root=root, state_entries=entries_state
    )
    records: dict[Path, Any] = {}
    state_changed = False
    for entry, begin, end in reversed(entries):
        changed = False
        for index, source in enumerate(entry["sources"]):
            if source["id"] != record["id"]:
                continue
            try:
                # Check the section and any rotations against the pre-edit revision.
                # A line hash alone cannot distinguish the same wording in another section.
                resolved = evidence.resolve_source(root, source, records=records, bind_section=True)
            except (OSError, ValueError):
                continue
            if resolved["id"] != record["id"]:
                continue
            updated = {**source, "path": resolved["path"], "line": moved.get(resolved["line"], resolved["line"])}
            if resolved.get("archivePlan"):
                updated["archivePlan"] = resolved["archivePlan"]
            else:
                updated.pop("archivePlan", None)
            if "section" in source and "section" in resolved:
                updated["section"] = resolved["section"]
            if source != updated:
                entry["sources"][index] = updated
                changed = True
        if changed:
            footer = _format_footer(root, path, entry["field"], entry["date"], entry["sources"])
            base_dir = path.parent.relative_to(root).as_posix()
            base_dir = "" if base_dir == "." else base_dir
            if entry.get("entryId") and entries_state is not None and entry["entryId"] in entries_state:
                entry_id = entry["entryId"]
                meta = dict(entries_state[entry_id])
                old_footer = meta.get("footer", "")
                meta.update(_entry_metadata(entry["text"], footer, entry["sources"], base_dir))
                entries_state[entry_id] = meta
                min_lines_with_footer = 3 if entry.get("compact") else 2
                if old_footer and end - begin >= min_lines_with_footer:
                    lines[end - 1] = footer + newline
                elif footer:
                    lines.insert(end, footer + newline)
                state_changed = True
    return state_changed


@dataclass(frozen=True)
class StreamEdit:
    root: Path
    path: Path
    actor: str
    date: str | None
    sources: Sequence[Mapping[str, Any]]
    accepted: bool
    stamp: str
    newline: str
    promotion: Mapping[str, Any] | None = None
    date_basis: Mapping[str, Any] | None = None
    reported_on: str | None = None
    reported_basis: Mapping[str, Any] | None = None
    owner_question: str | None = None

    def _block(self, field: str, value: str, next_entries: dict[str, Any]) -> list[str]:
        entry_id = _new_entry_id(field, next_entries)
        footer = _format_footer(self.root, self.path, field, self.date, self.sources)
        base = self.path.parent.relative_to(self.root).as_posix()
        meta = _entry_metadata(value, footer, self.sources, "" if base == "." else base)
        meta.update(field=field, author=self.actor, updated=self.stamp, date=self.date)
        if self.date_basis and field != "brief":
            meta["dateEvidence"] = dict(self.date_basis)
        if self.reported_on and field != "brief":
            meta["reportedOn"] = self.reported_on
            if self.reported_basis:
                meta["reportedEvidence"] = dict(self.reported_basis)
        if self.promotion is not None:
            meta.update(provenance=dict(self.promotion),
                        protected=field == "brief" or self.actor == "manual" or bool(self.promotion.get("protected")))
        if (self.accepted or self.owner_question) and field == "brief":
            meta["acceptedByOwner"] = True
        next_entries[entry_id] = meta
        block = ["- " + value if field == "desk" else value]
        if footer:
            block.append(footer)
        return [line + self.newline for line in block]

    def render(
        self, record: Mapping[str, Any], changes: Mapping[str, str], sections: Mapping[str, int | None],
        entries: Sequence[tuple[dict[str, Any], int, int]], entries_state: Mapping[str, Any],
    ) -> tuple[str, dict[str, Any]]:
        # Edit from bottom to top so each parsed offset still refers to the original body.
        lines = record["body"].splitlines(keepends=True)
        first = record["body_start"]
        origins: list[int | None] = list(range(first, first + len(lines)))
        next_entries = dict(entries_state)
        newline = self.newline

        def replace(start: int, end: int, rows: list[str]) -> None:
            lines[start:end] = rows
            origins[start:end] = [None] * len(rows)

        positions = [(at, field) for field, at in sections.items() if field in changes and at is not None]
        for at, field in sorted(positions, reverse=True):
            block = self._block(field, changes[field], next_entries)
            spans = [(a, b) for e, a, b in entries if e["field"] == "brief"] if field == "brief" else []
            if spans:
                for entry, _, _ in entries:
                    if entry["field"] == "brief" and entry.get("entryId"):
                        next_entries.pop(entry["entryId"], None)
                for a, b in reversed(spans[1:]):
                    replace(a, b, [])
                a, b = spans[0]
                replace(a, b, block)
            else:
                pos = at + 1
                separate = pos < len(lines) and bool(lines[pos].strip()) and not lines[pos].startswith(("# ", "## "))
                replace(pos, pos, [newline, *block, *([newline] if separate else [])])

        missing = []
        for field in ("brief", "desk", "event"):
            if field in changes and field not in sections:
                block = self._block(field, changes[field], next_entries)
                missing.extend([newline, SECTION_HEADINGS[field] + newline, newline, *block])
        if missing:
            _, append_at = fenced_lines(lines, comments=True)
            if append_at and not lines[append_at - 1].endswith(("\n", "\r")):
                lines[append_at - 1] += newline
            replace(append_at, append_at, missing)
        moved = {old: first + i for i, old in enumerate(origins) if old is not None and old != first + i}
        update_source_labels(self.root, self.path, record, lines, moved, newline, entries_state=next_entries)
        return "".join(lines), next_entries


def redate_event(
    root: Path, path: Path, record: Mapping[str, Any], entries_state: Mapping[str, Any],
    entry_id: str, date: str | None, sources: Sequence[Mapping[str, Any]], *,
    date_basis: Mapping[str, Any] | None = None,
    reported_on: str | None = None, reported_basis: Mapping[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Patch the date and evidence of an event, never a desk item."""
    return _patch_footer(root, path, record, entries_state, entry_id, "event", date, sources,
                         date_basis=date_basis, reported_on=reported_on, reported_basis=reported_basis)


def append_desk_sources(
    root: Path, path: Path, record: Mapping[str, Any], entries_state: Mapping[str, Any],
    entry_id: str, additional: Sequence[Mapping[str, Any]],
) -> tuple[str, dict[str, Any]]:
    """Render extra evidence on one open direction item. The caller checks revision and publishes."""
    meta = entries_state.get(entry_id)
    if (record.get("type") != "direction" or not meta or meta.get("field") != "desk"
            or not meta.get("sources") or meta.get("deleted") or meta.get("protected")):
        raise storage.ConflictError("Проверьте открытый пункт «На столе» и его основания.")
    sources = list(meta["sources"])
    for existing in sources:
        evidence.verify_source_line(root, existing, allow_originals=True, bind_section=True)
    for candidate in additional:
        if not isinstance(candidate, dict) or not candidate.get("quote"):
            raise ValueError("Укажите точную цитату для пункта «На столе».")
        checked, _ = evidence.verify_source_line(root, candidate, allow_originals=True, bind_section=True)
        if checked["id"] == record["id"]:
            raise ValueError("Укажите независимое основание для пункта «На столе».")
        if not any(all(old[k] == checked.get(k) for k in ("id", "line", "ref", "quote")) for old in sources):
            sources.append(checked)
        if len(sources) > MAX_STREAM_SOURCES:
            raise ValueError(f"У пункта «На столе» может быть не более {MAX_STREAM_SOURCES} оснований.")
    require_shared_sources(root, sources)
    return _patch_footer(root, path, record, entries_state, entry_id, "desk", meta.get("date"), sources)


def _patch_footer(
    root: Path, path: Path, record: Mapping[str, Any], entries_state: Mapping[str, Any],
    entry_id: str, field: str, date: str | None, sources: Sequence[Mapping[str, Any]], *,
    date_basis: Mapping[str, Any] | None = None,
    reported_on: str | None = None, reported_basis: Mapping[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Patch one owned footer in place. Never replace user prose or allocate a new ID."""
    _, rows, _ = parse_layout(record, root=root, state_entries=entries_state, strict=True)
    matches = [(row, end) for row, _, end in rows if row.get("entryId") == entry_id]
    if len(matches) != 1 or matches[0][0]["field"] != field:
        raise storage.ConflictError("Не удалось однозначно определить событие в рабочей карточке.")
    row, end = matches[0]
    meta = entries_state[entry_id]
    if (meta.get("date") and date != meta["date"]) or any(s not in sources for s in meta["sources"]):
        raise storage.ConflictError("Сохраните прежнюю дату и все основания события.")
    if reported_basis is not None and not reported_on:
        raise ValueError("Для основания сообщения укажите его дату.")
    if reported_on and (meta.get("reportedOn") not in (None, reported_on) or
                        reported_basis is not None and meta.get("reportedEvidence") not in (None, reported_basis)):
        raise storage.ConflictError("У сообщения уже есть другая дата или основание.")
    lines = record["body"].splitlines(keepends=True)
    previous = meta.get("footer")
    if (row["manual"] or row.get("protected") or meta.get("deleted") or meta["author"] != "ai"
            or not previous or previous != lines[end - 1].rstrip("\r\n")
            or meta["digest"] != entry_digest(row["text"] + "\0" + previous)):
        raise storage.ConflictError("У события есть ручная правка или изменено основание. Нужна сверка.")
    if field == "desk":
        extra = sources[len(meta["sources"]):]
        if not extra:
            return record["body"], dict(entries_state)
        footer = previous + " · " + _format_footer(root, path, field, None, extra).lstrip()
    else:
        footer = _format_footer(root, path, field, date, sources)
    base_dir = path.parent.relative_to(root).as_posix()
    metadata = _entry_metadata(row["text"], footer, sources, "" if base_dir == "." else base_dir)
    lines[end - 1] = footer + lines[end - 1][len(previous):]
    body = "".join(lines)
    evidence_fields: dict[str, Any] = {}
    if date_basis is not None:
        evidence_fields["dateEvidence"] = dict(date_basis)
    if reported_on:
        evidence_fields["reportedOn"] = reported_on
        if reported_basis is not None:
            evidence_fields["reportedEvidence"] = dict(reported_basis)
    metadata.update(evidence_fields)
    state = {**entries_state, entry_id: {**meta, **metadata, "date": date}}
    _, checked, _ = parse_layout({**record, "body": body}, strict=True, root=root, state_entries=state)
    if len(rows) != len(checked):
        raise storage.ConflictError("При смене даты изменилась структура карточки.")
    for (before, _, _), (after, _, _) in zip(rows, checked):
        expected = {**before, "date": date, "sources": sources, **evidence_fields} if before.get("entryId") == entry_id else before
        if after != expected:
            raise storage.ConflictError("После сверки изменилось соответствие между текстом и ID событий.")
    return body, state
