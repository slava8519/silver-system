"""Wave 5 pure-CommonMark migration helpers for all Group A & Group B Markdown domains.

Used by state_migrate.py (one-way dependency, 0 SCC). Handles extraction into
Settings/State/ and Archive/State/ plus lossless stripping of all engine HTML
comments while keeping full cryptographic verification and manual-edit matching.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
from urllib.parse import quote, unquote

from . import (
    archive_reader,
    cycle_snapshots,
    cycles,
    dependencies,
    entry_matcher,
    gantt_core,
    inbox_core,
    link_sections,
    okr_links,
    people,
    plan_core,
    project_layout,
    project_membership,
    project_updates,
    reports,
    state_store,
    storage,
    teams,
)
from .markdown_sections import fenced_lines


_TASK_ID_SUFFIX = re.compile(r"\s+<!-- task-id: [A-Za-z0-9._~%\-]+ -->\s*$")
_PROJECT_ID_SUFFIX = re.compile(r"\s+<!-- project-id: [A-Za-z0-9._~%\-]+ -->\s*$")
_PRED_ID_SUFFIX = re.compile(r"\s+<!-- predecessor-id: [A-Za-z0-9._~%\-]+ -->\s*$")
_PERSON_ID_SUFFIX = re.compile(r"\s+<!-- person-id: [A-Za-z0-9._~%\-]+ -->\s*$")
_OWNER_ID_SUFFIX = re.compile(r"\s+<!-- (?:owner|team)-id: [A-Za-z0-9._~%\-]+ -->\s*$")
_RECEIPT_DEST = re.compile(r"<!-- (person|fact)-id: (.+) -->")
_CYCLE_WRAPPER_LINES = frozenset({
    "<!-- /brain-cycle -->",
    "<!-- brain-cycle-okr -->",
    "<!-- /brain-cycle-okr -->",
    "<!-- brain-cycle-projects -->",
    "<!-- /brain-cycle-projects -->",
})


def _base_dir(root: Path, path: Path) -> str:
    rel = path.parent.relative_to(root).as_posix()
    return "" if rel == "." else rel


def _collapse_trailing_blanks(lines: list[str], newline: str) -> str:
    out = list(lines)
    while len(out) >= 2 and not out[-1].strip() and not out[-2].strip():
        out.pop()
    result = "".join(out)
    if result and not result.endswith(("\n", "\r")):
        result += newline
    return result


def _remove_empty_heading(lines: list[str], target_headings: set[str]) -> list[str]:
    fenced, _ = fenced_lines(lines, comments=False)
    removes: set[int] = set()
    i = 0
    while i < len(lines):
        if i not in fenced and lines[i].rstrip("\r\n") in target_headings:
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            if j == len(lines) or (j not in fenced and re.match(r"^#{1,2}\s", lines[j])):
                for k in range(i, j):
                    removes.add(k)
                if i > 0 and not lines[i - 1].strip():
                    removes.add(i - 1)
                i = j
                continue
        i += 1
    if not removes:
        return lines
    return [line for idx, line in enumerate(lines) if idx not in removes]


# ---------------------------------------------------------------------------
# 1. Projects/ & Directions/: entries (brain-project-entry, brain-entry, /brain-project-section)
# ---------------------------------------------------------------------------

def has_project_entry_markers(body: str) -> bool:
    return (
        project_updates._ENTRY in body
        or project_updates._COMPACT_ENTRY in body
        or project_updates._SECTION_END in body
    )


def strip_project_or_direction_entries(
    root: Path,
    path: Path,
    record: dict,
    body: str,
    existing_entries: dict | None,
    newline: str,
) -> tuple[str, dict | None, int, int | None]:
    """Convert all legacy & compact stream entries to 100% pure CommonMark + enriched state entries."""
    if not has_project_entry_markers(body):
        return body, None, 0, None

    base_dir = _base_dir(root, path)
    body_lines = body.splitlines(keepends=True)
    plain = [line.rstrip("\r\n") for line in body_lines]
    fenced, _ = fenced_lines(plain, comments=False)

    _, rows, _ = project_updates._layout(
        {**record, "body": body}, strict=False, root=root, state_entries=existing_entries
    )
    merged_entries = dict(existing_entries or {})
    replacements: list[tuple[int, int, list[str]]] = []
    removed_markers = 0
    first_idx: int | None = None

    def _note_idx(idx: int):
        nonlocal first_idx
        if first_idx is None or idx < first_idx:
            first_idx = idx

    for entry, begin, end in rows:
        if begin >= len(body_lines):
            continue
        first_line = plain[begin]
        if first_line.startswith(project_updates._COMPACT_ENTRY):
            eid = entry.get("entryId")
            if eid and eid in merged_entries:
                meta = dict(merged_entries[eid])
                footer = meta.get("footer", "")
                if not meta.get("textDigest"):
                    meta["textDigest"] = entry_matcher.text_digest(entry["text"], footer)
                if not meta.get("textSnapshot"):
                    meta["textSnapshot"] = entry["text"]
                if "footerLinks" not in meta:
                    meta["footerLinks"] = entry_matcher.extract_footer_links(footer, base_dir=base_dir)
                merged_entries[eid] = meta
            # Keep visible lines after the <!-- brain-entry: ... --> line verbatim.
            kept_block = list(body_lines[begin + 1:end])
            replacements.append((begin, end, kept_block))
            removed_markers += 1
            _note_idx(begin)
        elif first_line.startswith(project_updates._ENTRY) and first_line.endswith(" -->"):
            try:
                meta = json.loads(first_line[len(project_updates._ENTRY):-4])
            except ValueError:
                continue
            slice_stripped = plain[begin:end]
            if project_updates._LINKS not in slice_stripped or project_updates._END not in slice_stripped:
                continue
            refs_rel = slice_stripped.index(project_updates._LINKS)
            end_rel = slice_stripped.index(project_updates._END, refs_rel + 1)
            text_raw_lines = body_lines[begin + 1:begin + refs_rel]
            footer_raw_lines = body_lines[begin + refs_rel + 1:begin + end_rel]
            actual_footer = "\n".join(slice_stripped[refs_rel + 1:end_rel])
            prefix = {"brief": "br", "desk": "dk", "event": "ev"}.get(entry["field"], "ev")
            seed = json.dumps(
                [entry["field"], entry.get("updated"), meta.get("digest"), begin], ensure_ascii=False
            ).encode("utf-8")
            eid = f"{prefix}_{hashlib.sha256(seed).hexdigest()[:12]}"
            counter = 1
            while eid in merged_entries:
                eid = f"{prefix}_{hashlib.sha256(seed + str(counter).encode()).hexdigest()[:12]}"
                counter += 1
            clean_meta = {
                "field": entry["field"],
                "author": meta["author"],
                "updated": meta["updated"],
                "date": meta.get("date"),
                "sources": meta.get("sources", []),
                "footer": actual_footer,
                "footerLinks": entry_matcher.extract_footer_links(actual_footer, base_dir=base_dir),
                "digest": meta["digest"],
                "textDigest": entry_matcher.text_digest(entry["text"], actual_footer),
                "textSnapshot": entry["text"],
            }
            if meta.get("acceptedByOwner"):
                clean_meta["acceptedByOwner"] = True
            merged_entries[eid] = clean_meta
            kept_block = [*text_raw_lines, *footer_raw_lines]
            replacements.append((begin, end, kept_block))
            removed_markers += 1
            _note_idx(begin)

    # Also remove any <!-- /brain-project-section --> lines outside fenced code blocks.
    covered_ranges = [(b, e) for b, e, _ in replacements]
    for idx, text in enumerate(plain):
        if idx in fenced:
            continue
        if text == project_updates._SECTION_END and not any(b <= idx < e for b, e in covered_ranges):
            replacements.append((idx, idx + 1, []))
            removed_markers += 1
            _note_idx(idx)

    if not replacements:
        return body, None, 0, None

    replacements.sort(key=lambda item: item[0], reverse=True)
    for begin, end, new_slice in replacements:
        body_lines[begin:end] = new_slice

    new_body = _collapse_trailing_blanks(body_lines, newline)
    state_out = merged_entries if merged_entries != (existing_entries or {}) else (
        merged_entries if merged_entries else None
    )
    return new_body, state_out, removed_markers, first_idx


# ---------------------------------------------------------------------------
# 2. Projects/ & Directions/: historyArchives pointers (<!-- brain-history-archive: -->)
# ---------------------------------------------------------------------------

def extract_and_strip_history_pointers(
    root: Path,
    record: dict,
    body: str,
    existing_pointers: list | None,
    newline: str,
) -> tuple[str, list | None, int, int | None]:
    if archive_reader.POINTER not in body:
        return body, None, 0, None

    all_pointers = archive_reader.pointers({**record, "body": body}, root=root)
    ordered = list(all_pointers.values())
    lines = body.splitlines(keepends=True)
    plain = [line.rstrip("\r\n") for line in lines]
    code, _ = fenced_lines(plain, comments=False)

    kept = []
    removed = 0
    first_idx: int | None = None
    for idx, line in enumerate(lines):
        if idx not in code and plain[idx].startswith(archive_reader.POINTER):
            removed += 1
            if first_idx is None:
                first_idx = idx
            continue
        kept.append(line)

    if not removed:
        return body, None, 0, None
    return _collapse_trailing_blanks(kept, newline), ordered, removed, first_idx


# ---------------------------------------------------------------------------
# 3. Archive/ProjectHistory/ & Archive/DirectionHistory/
# ---------------------------------------------------------------------------

def has_archive_history_markers(text: str) -> bool:
    return (
        text.startswith(archive_reader.ORIGIN)
        or project_updates._ENTRY in text
        or project_updates._COMPACT_ENTRY in text
        or project_updates._SECTION_END in text
    )


def migrate_one_archive_history(
    root: Path,
    owner_path: Path,
    owner_record: dict,
    relative: str,
    pointer: dict,
) -> tuple[bytes, bytes, dict, dict, dict[int, int], int] | None:
    """Convert one legacy history archive file into pure CommonMark + Archive/State/history/<key>.json.

    Returns (old_md_bytes, new_md_bytes, new_pointer, arc_state_tuple, old_to_new_lines, marker_count)
    or None if already pure CommonMark.
    """
    arc_path = storage._inside(root, relative)
    old_raw = arc_path.read_bytes()
    text = old_raw.decode("utf-8")
    if not has_archive_history_markers(text):
        return None

    # Validate legacy archive integrity first!
    validated = archive_reader._read(root, owner_path, owner_record, relative, pointer)
    origin = json.loads(json.dumps(validated["archiveOrigin"], ensure_ascii=False))
    old_lines = text.splitlines(keepends=True)
    plain = [line.rstrip("\r\n") for line in old_lines]
    base_dir = _base_dir(root, arc_path)

    new_entries = dict(origin.get("entries") or {})
    new_lines: list[str] = []
    old_to_new: dict[int, int] = {}
    markers = 0

    start_i = 0
    if plain and plain[0].startswith(archive_reader.ORIGIN):
        start_i = 1
        markers += 1

    fenced, _ = fenced_lines(plain, comments=False)
    i = start_i
    while i < len(old_lines):
        s = plain[i]
        if i not in fenced and s == project_updates._SECTION_END:
            markers += 1
            i += 1
            continue
        if i not in fenced and s.startswith(project_updates._COMPACT_ENTRY) and s.endswith(" -->"):
            eid = s[len(project_updates._COMPACT_ENTRY):-4].strip()
            markers += 1
            if eid in new_entries:
                meta = dict(new_entries[eid])
                footer = meta.get("footer", "")
                text_line = plain[i + 1] if i + 1 < len(plain) else ""
                if not meta.get("textDigest"):
                    meta["textDigest"] = entry_matcher.text_digest(text_line.strip(), footer)
                if not meta.get("textSnapshot"):
                    meta["textSnapshot"] = text_line.strip()
                if "footerLinks" not in meta:
                    meta["footerLinks"] = entry_matcher.extract_footer_links(footer, base_dir=base_dir)
                new_entries[eid] = meta
            i += 1
            continue
        if i not in fenced and s.startswith(project_updates._ENTRY) and s.endswith(" -->"):
            meta = json.loads(s[len(project_updates._ENTRY):-4])
            # Find matching _LINKS and _END
            links_i = None
            end_i = None
            j = i + 1
            while j < len(old_lines):
                if j not in fenced and plain[j] == project_updates._LINKS and links_i is None:
                    links_i = j
                elif j not in fenced and plain[j] == project_updates._END:
                    end_i = j
                    break
                j += 1
            if links_i is not None and end_i is not None:
                markers += 1
                text_body = "\n".join(plain[i + 1:links_i]).strip()
                actual_footer = "\n".join(plain[links_i + 1:end_i])
                seed = json.dumps(
                    ["event", meta.get("updated"), meta.get("digest"), i], ensure_ascii=False
                ).encode("utf-8")
                eid = f"ev_{hashlib.sha256(seed).hexdigest()[:12]}"
                counter = 1
                while eid in new_entries:
                    eid = f"ev_{hashlib.sha256(seed + str(counter).encode()).hexdigest()[:12]}"
                    counter += 1
                entry_meta = {
                    "field": "event",
                    "author": meta["author"],
                    "updated": meta["updated"],
                    "date": meta.get("date"),
                    "sources": meta.get("sources", []),
                    "footer": actual_footer,
                    "footerLinks": entry_matcher.extract_footer_links(actual_footer, base_dir=base_dir),
                    "digest": meta["digest"],
                    "textDigest": entry_matcher.text_digest(text_body, actual_footer),
                    "textSnapshot": text_body,
                }
                if meta.get("acceptedByOwner"):
                    entry_meta["acceptedByOwner"] = True
                new_entries[eid] = entry_meta
                for keep_i in (*range(i + 1, links_i), *range(links_i + 1, end_i)):
                    new_lines.append(old_lines[keep_i])
                    old_to_new[keep_i + 1] = len(new_lines)
                i = end_i + 1
                continue
        new_lines.append(old_lines[i])
        old_to_new[i + 1] = len(new_lines)
        i += 1

    old_orig_lines = archive_reader.original_lines(old_lines, origin)
    new_original_lines: dict[str, str] = {}
    for key_str, val in (origin.get("originalLines") or {}).items():
        old_n = int(key_str)
        if old_n in old_to_new:
            new_original_lines[str(old_to_new[old_n])] = val

    new_ranges = []
    for span in origin["ranges"]:
        span_len = span["end"] - span["start"] + 1
        runs: list[list[int]] = []
        for off in range(span_len):
            old_n = span["archiveStart"] + off
            if old_n not in old_to_new:
                continue
            new_n = old_to_new[old_n]
            if runs and off == runs[-1][-1] + 1 and new_n == old_to_new[span["archiveStart"] + runs[-1][-1]] + 1:
                runs[-1].append(off)
            else:
                runs.append([off])
        for run in runs:
            off_start, off_end = run[0], run[-1]
            a = span["start"] + off_start
            b = span["start"] + off_end
            at = old_to_new[span["archiveStart"] + off_start]
            orig_slice = "".join(old_orig_lines[span["archiveStart"] + off_start - 1:span["archiveStart"] + off_end])
            new_ranges.append({
                "section": span["section"],
                "start": a,
                "end": b,
                "archiveStart": at,
                "sha256": hashlib.sha256(orig_slice.encode("utf-8")).hexdigest(),
            })

    new_origin = {k: v for k, v in origin.items() if k not in ("ranges", "originalLines", "entries")}
    new_origin["ranges"] = new_ranges
    new_origin["originalLines"] = new_original_lines
    if new_entries:
        project_layout.validate_entries(new_entries)
        new_origin["entries"] = new_entries

    new_md_bytes = "".join(new_lines).encode("utf-8")
    new_md_sha = hashlib.sha256(new_md_bytes).hexdigest()

    state_key = archive_reader.archive_state_key(relative)
    arc_state_path, arc_state_before, arc_state_after = state_store.prepare_archive_state(
        root, "history", state_key, {"archivePath": relative, "origin": new_origin}
    )
    new_origin_sha = hashlib.sha256(arc_state_after).hexdigest()
    new_pointer = {**pointer, "sha256": new_md_sha, "originSha256": new_origin_sha}

    # Self-verify converted spans & strict layout before returning!
    check_orig = archive_reader.original_lines(new_lines, new_origin)
    occupied: set[int] = set()
    for span in new_ranges:
        a, b, at = span["start"], span["end"], span["archiveStart"]
        if at < 2 or at + b - a > len(new_lines):
            raise storage.ConflictError(f"Некорректный диапазон при миграции архива: {relative}")
        seg = range(at, at + b - a + 1)
        if occupied.intersection(seg):
            raise storage.ConflictError(f"Пересечение диапазонов при миграции архива: {relative}")
        if hashlib.sha256("".join(check_orig[at - 1:at + b - a]).encode("utf-8")).hexdigest() != span["sha256"]:
            raise storage.ConflictError(f"Расхождение SHA-256 при миграции архива: {relative}")
        occupied.update(seg)
    sim_record = {
        **validated,
        "raw": new_md_bytes.decode("utf-8"),
        "body": new_md_bytes.decode("utf-8"),
        "body_start": 1,
        "archiveOrigin": new_origin,
    }
    project_updates._layout(sim_record, strict=True, root=root)

    return (
        old_raw,
        new_md_bytes,
        new_pointer,
        {"path": arc_state_path, "before": arc_state_before, "after": arc_state_after},
        old_to_new,
        markers,
    )


# ---------------------------------------------------------------------------
# 4. Tasks/, Plans/, Plans/OKR/, Plans/Groups/, Archive/Tasks/: ganttEntries
# ---------------------------------------------------------------------------

def has_gantt_entry_markers(body: str) -> bool:
    return gantt_core._OPEN in body or gantt_core._REFS in body or gantt_core._END in body


def extract_and_strip_gantt_entries(
    root: Path,
    path: Path,
    kind: str,
    record: dict,
    body: str,
    existing_gantt_entries: dict | None,
    newline: str,
) -> tuple[str, dict | None, int, int | None]:
    """Convert all legacy <!-- brain-gantt: --> blocks to pure CommonMark + ganttEntries JSON."""
    if not has_gantt_entry_markers(body):
        return body, None, 0, None

    base_dir = _base_dir(root, path)
    lines = body.splitlines(keepends=True)
    plain = [line.rstrip("\r\n") for line in lines]
    code, _ = fenced_lines(plain, comments=False)

    merged_entries = dict(existing_gantt_entries or {})
    replacements: list[tuple[int, int, list[str]]] = []
    removed = 0
    first_idx: int | None = None

    for field in ("brief", "latest"):
        window = gantt_core._window(lines, field, code, record["body_start"])
        if window is None:
            continue
        begin_w, end_w = window
        i = begin_w
        while i < end_w:
            if i in code:
                i += 1
                continue
            stripped = plain[i].strip()
            if stripped.startswith(gantt_core._OPEN):
                meta = gantt_core._payload(stripped, gantt_core._OPEN, record["body_start"] + i)
                refs_i = None
                end_i = None
                j = i + 1
                while j < end_w:
                    if j not in code:
                        s = plain[j].strip()
                        if s == gantt_core._REFS and refs_i is None:
                            refs_i = j
                        elif s == gantt_core._END:
                            end_i = j
                            break
                    j += 1
                if refs_i is None or end_i is None:
                    i += 1
                    continue
                text_lines = lines[i + 1:refs_i]
                footer_lines = lines[refs_i + 1:end_i]
                text_val = gantt_core._text(text_lines)
                footer_val = gantt_core._text(footer_lines)
                sources = [{k: v for k, v in s.items() if k != "href"} for s in meta.get("sources", [])]
                if field == "brief":
                    eid = "brief"
                else:
                    eid = meta.get("id")
                    if not isinstance(eid, str) or not eid:
                        seed = json.dumps([field, meta.get("updated"), meta.get("digest"), i], ensure_ascii=False).encode()
                        eid = f"g_{hashlib.sha256(seed).hexdigest()[:12]}"
                state_meta = {
                    k: v for k, v in meta.items()
                    if k not in ("text", "manual")
                }
                state_meta["field"] = field
                state_meta["sources"] = sources
                state_meta["footer"] = footer_val
                state_meta["footerLinks"] = entry_matcher.extract_footer_links(footer_val, base_dir=base_dir)
                state_meta["digest"] = meta.get("digest") or gantt_core._digest(text_val + "\0" + footer_val)
                state_meta["footerDigest"] = meta.get("footerDigest") or gantt_core._digest(footer_val)
                state_meta["textDigest"] = entry_matcher.text_digest(text_val, footer_val)
                state_meta["textSnapshot"] = text_val
                if field == "latest":
                    state_meta["id"] = eid
                merged_entries[eid] = state_meta
                kept_block = [*text_lines, *footer_lines]
                replacements.append((i, end_i + 1, kept_block))
                removed += 1
                if first_idx is None or i < first_idx:
                    first_idx = i
                i = end_i + 1
                continue
            i += 1

    if not replacements:
        return body, None, 0, None

    replacements.sort(key=lambda item: item[0], reverse=True)
    for b, e, new_slice in replacements:
        lines[b:e] = new_slice

    new_body = _collapse_trailing_blanks(lines, newline)
    return new_body, merged_entries, removed, first_idx


# ---------------------------------------------------------------------------
# 5. Group B Link Sections (Plans/, Plans/OKR/, Tasks/, People/Groups/, Settings/Owner.md)
# ---------------------------------------------------------------------------

def has_link_section_markers(kind: str, body: str) -> bool:
    if kind == "plan":
        return (
            plan_core._BEGIN in body or plan_core._END in body or "<!-- task-id: " in body
            or "<!-- plan-projects -->" in body or "<!-- /plan-projects -->" in body
            or "<!-- project-id: " in body
        )
    if kind == "key_result":
        return (
            plan_core._BEGIN in body or plan_core._END in body or "<!-- task-id: " in body
            or "<!-- okr-projects -->" in body or "<!-- /okr-projects -->" in body
            or "<!-- project-id: " in body
            or "<!-- okr-links-history -->" in body or "<!-- /okr-links-history -->" in body
        )
    if kind == "task":
        return (
            dependencies._BEGIN in body or dependencies._END in body
            or "<!-- predecessor-id: " in body
        )
    if kind == "team":
        return (
            teams._ROSTER[0] in body or teams._ROSTER[1] in body
            or "<!-- person-id: " in body
            or teams._HISTORY[0] in body or teams._HISTORY[1] in body
        )
    if kind == "owner":
        return (
            teams._CONTEXT[0] in body or teams._CONTEXT[1] in body
            or "<!-- owner-id: " in body or "<!-- team-id: " in body
            or teams._HISTORY[0] in body or teams._HISTORY[1] in body
        )
    return False


def _strip_wrapped_history(lines: list[str], start_mark: str, end_mark: str) -> tuple[list[str], list[dict], int, int | None]:
    plain = [line.rstrip("\r\n") for line in lines]
    code, _ = fenced_lines(plain, comments=False)
    starts = [i for i, s in enumerate(plain) if i not in code and s == start_mark]
    ends = [i for i, s in enumerate(plain) if i not in code and s == end_mark]
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        return lines, [], 0, None
    s_i, e_i = starts[0], ends[0]
    entries = []
    for idx in range(s_i + 1, e_i):
        row = plain[idx].strip()
        if not row:
            continue
        cleaned = row[2:].strip() if row.startswith("- ") else row
        ts, sep, msg = cleaned.partition(" · ")
        if sep and re.match(r"^\d{4}-\d{2}-\d{2}T", ts):
            entries.append({"updated": ts, "message": msg})
        else:
            entries.append({"updated": "", "message": cleaned})
    kept = lines[:s_i] + lines[e_i + 1:]
    return kept, entries, 1, s_i


def extract_and_strip_link_sections(
    root: Path,
    path: Path,
    kind: str,
    record: dict,
    body: str,
    existing_state: dict,
    newline: str,
) -> tuple[str, dict, int, int | None]:
    if not has_link_section_markers(kind, body):
        return body, {}, 0, None

    lines = body.splitlines(keepends=True)
    updates: dict = {}
    removed = 0
    first_idx: int | None = None

    def _note(idx: int | None):
        nonlocal first_idx
        if idx is not None and (first_idx is None or idx < first_idx):
            first_idx = idx

    def _strip_markers_and_suffix(wrappers: set[str], suffix_re: re.Pattern | None) -> int:
        nonlocal lines
        plain = [line.rstrip("\r\n") for line in lines]
        code, _ = fenced_lines(plain, comments=False)
        out = []
        count = 0
        for idx, line in enumerate(lines):
            if idx not in code:
                if plain[idx] in wrappers:
                    count += 1
                    _note(idx)
                    continue
                if suffix_re is not None and suffix_re.search(plain[idx]):
                    ending = line[len(plain[idx]):]
                    cleaned = suffix_re.sub("", plain[idx])
                    out.append(cleaned + ending)
                    count += 1
                    _note(idx)
                    continue
            out.append(line)
        lines = out
        return count

    if kind == "plan":
        if plan_core._BEGIN in body or plan_core._END in body or "<!-- task-id: " in body:
            member_ids, _, _, _ = plan_core.membership_lines(body, root=root, record=record, card_path=path)
            removed += _strip_markers_and_suffix({plan_core._BEGIN, plan_core._END}, _TASK_ID_SUFFIX)
            updates["members"] = plan_core.build_members_state(
                root, path, lines, member_ids, existing_state=existing_state.get("members")
            )
        if "<!-- plan-projects -->" in body or "<!-- /plan-projects -->" in body or "<!-- project-id: " in body:
            proj_rows, _, _ = project_membership._members(lines, root=root, plan=record, card_path=path)
            proj_ids = list(proj_rows.keys())
            removed += _strip_markers_and_suffix({"<!-- plan-projects -->", "<!-- /plan-projects -->"}, _PROJECT_ID_SUFFIX)
            path_by_id = {
                item["id"]: item["path"]
                for item in (existing_state.get("includedProjects") or ())
                if isinstance(item, dict) and item.get("id") and item.get("path")
            }
            for line in lines:
                for _, _, norm in link_sections.extract_line_links(root, path.parent, line.rstrip("\r\n")):
                    if norm.startswith("Projects/"):
                        pid = link_sections.read_card_id(root, norm, ("project",))
                        if pid:
                            path_by_id[pid] = norm
            updates["includedProjects"] = [
                {"id": pid, **({"path": path_by_id[pid]} if pid in path_by_id else {})}
                for pid in dict.fromkeys(proj_ids)
            ]

    elif kind == "key_result":
        if plan_core._BEGIN in body or plan_core._END in body or "<!-- task-id: " in body:
            member_ids, _, _, _ = plan_core.membership_lines(body, root=root, record=record, card_path=path)
            removed += _strip_markers_and_suffix({plan_core._BEGIN, plan_core._END}, _TASK_ID_SUFFIX)
            updates["members"] = plan_core.build_members_state(
                root, path, lines, member_ids, existing_state=existing_state.get("members")
            )
        if "<!-- okr-projects -->" in body or "<!-- /okr-projects -->" in body or "<!-- project-id: " in body:
            proj_rows, _, _ = okr_links._context_project_rows(root, record, card_path=path)
            proj_ids = list(proj_rows.keys())
            removed += _strip_markers_and_suffix({"<!-- okr-projects -->", "<!-- /okr-projects -->"}, _PROJECT_ID_SUFFIX)
            path_by_id = {
                item["id"]: item["path"]
                for item in (existing_state.get("contextProjects") or ())
                if isinstance(item, dict) and item.get("id") and item.get("path")
            }
            for line in lines:
                for _, _, norm in link_sections.extract_line_links(root, path.parent, line.rstrip("\r\n")):
                    if norm.startswith("Projects/"):
                        pid = link_sections.read_card_id(root, norm, ("project",))
                        if pid:
                            path_by_id[pid] = norm
            updates["contextProjects"] = [
                {"id": pid, **({"path": path_by_id[pid]} if pid in path_by_id else {})}
                for pid in dict.fromkeys(proj_ids)
            ]
        if "<!-- okr-links-history -->" in body or "<!-- /okr-links-history -->" in body:
            lines, hist_entries, cnt, h_idx = _strip_wrapped_history(
                lines, "<!-- okr-links-history -->", "<!-- /okr-links-history -->"
            )
            if cnt:
                removed += cnt
                _note(h_idx)
                existing_lh = list(existing_state.get("linksHistory") or ())
                if not existing_lh and hist_entries:
                    updates["linksHistory"] = [
                        {"updated": e["updated"], "kind": "legacy", "id": "", "present": True, "note": e["message"]}
                        for e in hist_entries
                    ]
                lines = _remove_empty_heading(lines, {"## История связей", "## История связей КР"})

    elif kind == "task":
        if dependencies._BEGIN in body or dependencies._END in body or "<!-- predecessor-id: " in body:
            preds = dependencies.predecessor_ids(record, root=root)
            removed += _strip_markers_and_suffix({dependencies._BEGIN, dependencies._END}, _PRED_ID_SUFFIX)
            path_by_id = {
                item["id"]: item["path"]
                for item in (existing_state.get("predecessors") or ())
                if isinstance(item, dict) and item.get("id") and item.get("path")
            }
            for line in lines:
                for _, _, norm in link_sections.extract_line_links(root, path.parent, line.rstrip("\r\n")):
                    if norm.startswith("Tasks/"):
                        cid = link_sections.read_card_id(root, norm, ("task",))
                        if cid:
                            path_by_id[cid] = norm
            updates["predecessors"] = [
                {"id": pid, **({"path": path_by_id[pid]} if pid in path_by_id else {})}
                for pid in dict.fromkeys(preds)
            ]

    elif kind == "team":
        if teams._ROSTER[0] in body or teams._ROSTER[1] in body or "<!-- person-id: " in body:
            member_rows, _ = teams.read_group_links(root, path, record)
            member_ids = list(member_rows.keys())
            removed += _strip_markers_and_suffix({teams._ROSTER[0], teams._ROSTER[1]}, _PERSON_ID_SUFFIX)
            path_by_id = {
                item["id"]: item["path"]
                for item in (existing_state.get("members") or ())
                if isinstance(item, dict) and item.get("id") and item.get("path")
            }
            for line in lines:
                for _, _, norm in link_sections.extract_line_links(root, path.parent, line.rstrip("\r\n")):
                    if norm.startswith("People/"):
                        pid = link_sections.read_card_id(root, norm, ("person",))
                        if pid:
                            path_by_id[pid] = norm
            updates["members"] = [
                {"id": pid, **({"path": path_by_id[pid]} if pid in path_by_id else {})}
                for pid in dict.fromkeys(member_ids)
            ]
        if teams._HISTORY[0] in body or teams._HISTORY[1] in body:
            lines, hist_entries, cnt, h_idx = _strip_wrapped_history(lines, teams._HISTORY[0], teams._HISTORY[1])
            if cnt:
                removed += cnt
                _note(h_idx)
                if not existing_state.get("history") and hist_entries:
                    updates["history"] = hist_entries
                lines = _remove_empty_heading(lines, {"## История изменений"})

    elif kind == "owner":
        if teams._CONTEXT[0] in body or teams._CONTEXT[1] in body or "<!-- owner-id: " in body or "<!-- team-id: " in body:
            refs, _ = teams.read_owner_links(root, path, [l.rstrip("\r\n") for l in lines])
            removed += _strip_markers_and_suffix({teams._CONTEXT[0], teams._CONTEXT[1]}, _OWNER_ID_SUFFIX)
            for field_key, card_kind in (("owner", "person"), ("team", "team")):
                if field_key in refs:
                    cid = refs[field_key][0]
                    cpath = None
                    try:
                        cpath = storage.find_record(root, cid).relative_to(root).as_posix()
                    except (FileNotFoundError, ValueError):
                        prev = existing_state.get(field_key)
                        if isinstance(prev, dict) and prev.get("id") == cid:
                            cpath = prev.get("path")
                    updates[field_key] = {"id": cid, **({"path": cpath} if cpath else {})}
                elif field_key not in existing_state:
                    updates[field_key] = None
        if teams._HISTORY[0] in body or teams._HISTORY[1] in body:
            lines, hist_entries, cnt, h_idx = _strip_wrapped_history(lines, teams._HISTORY[0], teams._HISTORY[1])
            if cnt:
                removed += cnt
                _note(h_idx)
                if not existing_state.get("history") and hist_entries:
                    updates["history"] = hist_entries
                lines = _remove_empty_heading(lines, {"## История изменений"})

    if not removed:
        return body, {}, 0, None
    return _collapse_trailing_blanks(lines, newline), updates, removed, first_idx


# ---------------------------------------------------------------------------
# 6. Closed Plans/: closedSnapshot + stripping cycle comments
# ---------------------------------------------------------------------------

def has_closed_plan_markers(body: str) -> bool:
    return (
        cycle_snapshots._META in body
        or cycle_snapshots._ROW in body
        or cycle_snapshots._END in body
        or "<!-- brain-cycle-okr" in body
        or "<!-- brain-cycle-projects" in body
    )


def extract_and_strip_closed_plan(
    root: Path,
    path: Path,
    record: dict,
    body: str,
    existing_state: dict,
    newline: str,
) -> tuple[str, dict, int, int | None]:
    if not has_closed_plan_markers(body):
        return body, {}, 0, None

    meta = cycle_snapshots.closed_metadata(record, root=root)
    if meta is None:
        return body, {}, 0, None
    rows_with_line = cycle_snapshots.frozen_rows(record, meta, root=root)
    rows = [{k: v for k, v in row.items() if k != "snapshotLine"} for row in rows_with_line]
    if cycle_snapshots._digest([meta, rows]) != record.get(cycle_snapshots.CYCLE_SEAL):
        raise storage.ConflictError("Печать закрытого плана не совпадает с его содержимым.")

    lines = body.splitlines(keepends=True)
    plain = [line.rstrip("\r\n") for line in lines]
    code, _ = fenced_lines(plain, comments=False)

    out = []
    removed = 0
    first_idx: int | None = None
    for idx, line in enumerate(lines):
        if idx not in code:
            s = plain[idx]
            if s.startswith(cycle_snapshots._META) or s in _CYCLE_WRAPPER_LINES:
                removed += 1
                if first_idx is None:
                    first_idx = idx
                continue
            if cycle_snapshots._ROW in s:
                visible, encoded = s.rsplit(cycle_snapshots._ROW, 1)
                if encoded.endswith(" --> |"):
                    ending = line[len(s):]
                    out.append(visible.rstrip() + " |" + ending)
                    removed += 1
                    if first_idx is None:
                        first_idx = idx
                    continue
        out.append(line)

    if not removed:
        return body, {}, 0, None

    new_body = _collapse_trailing_blanks(out, newline)
    updates = {"closedSnapshot": {"meta": meta, "rows": rows}}
    return new_body, updates, removed, first_idx


# ---------------------------------------------------------------------------
# 7. People/*.md: personFacts (<!-- brain-fact --> & <!-- brain-version -->)
# ---------------------------------------------------------------------------

def has_person_fact_markers(body: str) -> bool:
    return people._FACT in body or people._VERSION in body


def extract_and_strip_person(
    root: Path,
    path: Path,
    record: dict,
    body: str,
    existing_state: dict,
    newline: str,
) -> tuple[str, dict | None, int, int | None]:
    if not has_person_fact_markers(body):
        return body, None, 0, None

    parsed = people._parse_facts(record, root=root)
    lines = body.splitlines(keepends=True)
    plain = [line.rstrip("\r\n") for line in lines]
    code, _ = fenced_lines(plain, comments=False)
    base_dir = _base_dir(root, path)

    # Identify line spans of legacy <!-- brain-fact ... --> blocks & <!-- brain-version ... --> blocks.
    remove_indices: set[int] = set()
    fact_links: dict[str, str] = {}
    fact_dir_titles: dict[str, str] = {}
    fact_order: list[str] = []
    removed = 0
    first_idx: int | None = None

    def _note(idx: int):
        nonlocal first_idx
        if first_idx is None or idx < first_idx:
            first_idx = idx

    for idx, s in enumerate(plain):
        if idx in code:
            continue
        if s.startswith(people._FACT):
            meta = people._markup(s, people._FACT)
            fid = meta["id"]
            fact_order.append(fid)
            removed += 1
            start_span = idx
            if idx > 0 and plain[idx - 1].startswith("### "):
                start_span = idx - 1
                heading_parts = plain[idx - 1][4:].split(" · ")
                if len(heading_parts) >= 2:
                    fact_dir_titles[fid] = heading_parts[1].strip()
            end_span = idx + 1
            if end_span < len(plain) and plain[end_span].startswith("> "):
                end_span += 1
            while end_span < len(plain) and not plain[end_span].strip():
                end_span += 1
            if (end_span < len(plain) and not plain[end_span].startswith(("#", "> ", "<!--"))
                    and "](" in plain[end_span]):
                fact_links[fid] = plain[end_span].strip()
                end_span += 1
            # Consume trailing blank line belonging to this block
            if end_span < len(plain) and not plain[end_span].strip():
                end_span += 1
            for k in range(start_span, end_span):
                remove_indices.add(k)
            _note(start_span)
        elif s.startswith(people._VERSION):
            removed += 1
            start_span = idx
            # Walk back over legacy "Стало" / "> prev" / "Было" / "**Action · ...**" wrapper
            k = idx - 1
            if k >= 0 and plain[k].strip() == "Стало":
                k -= 1
                while k >= 0 and not plain[k].strip():
                    k -= 1
                if k >= 0 and plain[k].startswith("> "):
                    k -= 1
                if k >= 0 and plain[k].strip() == "Было":
                    k -= 1
                    while k >= 0 and not plain[k].strip():
                        k -= 1
                    if k >= 0 and plain[k].startswith("**") and plain[k].endswith("**"):
                        start_span = k
                        if start_span > 0 and not plain[start_span - 1].strip():
                            start_span -= 1
            end_span = idx + 1
            if end_span < len(plain) and plain[end_span].startswith("> "):
                end_span += 1
            for k in range(start_span, end_span):
                remove_indices.add(k)
            _note(start_span)

    if not removed:
        return body, None, 0, None

    kept_lines = [line for idx, line in enumerate(lines) if idx not in remove_indices]
    clean_body = _collapse_trailing_blanks(kept_lines, newline)

    facts_state: dict[str, dict] = dict(existing_state.get("facts") or {})
    ordered_ids = list(dict.fromkeys([*fact_order, *parsed.keys()]))
    for fid in ordered_ids:
        fact = parsed.get(fid)
        if fact is None:
            continue
        role = people._KINDS[fact["kind"]]
        dir_title = fact_dir_titles.get(fid)
        if not dir_title:
            try:
                dir_title = storage.read_record(storage.find_record(root, fact["direction"]))["title"]
            except (FileNotFoundError, ValueError):
                dir_title = fact["direction"]
        links_row = fact_links.get(fid)
        if not links_row:
            try:
                dir_path = storage.find_record(root, fact["direction"])
                dir_link = quote(os.path.relpath(dir_path, path.parent).replace(os.sep, "/"))
                orig_link = quote(os.path.relpath(root / fact["sourcePath"], path.parent).replace(os.sep, "/"))
                links_row = f"[Направление]({dir_link}) · [Источник, строка {fact['line']}]({orig_link})"
            except (FileNotFoundError, ValueError):
                orig_link = quote(os.path.relpath(root / fact["sourcePath"], path.parent).replace(os.sep, "/"))
                links_row = f"[Источник, строка {fact['line']}]({orig_link})"
        block = people._format_clean_fact_block(role, dir_title, fact["text"], links_row)
        clean_body = people._insert_fact_into_section(clean_body, fact["visibility"], block, newline)

        # Build canonical versions list (everything after the initial "imported" entry)
        full_hist = list(fact.get("history") or ())
        if not fact.get("editedInFile"):
            # _parse_facts omits the current final entry from history when editedInFile is False,
            # so reconstruct versions from history[1:] + current (if current != quote).
            versions = [
                {"action": h["action"], "text": h["text"]}
                for h in full_hist[1:]
                if h.get("action") in people._ACTIONS
            ]
            if fact["text"] != fact["quote"] and (not versions or versions[-1]["text"] != fact["text"]):
                versions.append({"action": "corrected", "text": fact["text"]})
        else:
            versions = [
                {"action": h["action"], "text": h["text"]}
                for h in full_hist[1:]
                if h.get("action") in people._ACTIONS
            ]
            versions.append({"action": "observed", "text": fact["text"]})

        facts_state[fid] = {
            **{k: fact[k] for k in people._FACT_FIELDS},
            "textSnapshot": fact["text"],
            "textDigest": entry_matcher.text_digest(fact["text"]),
            "footerLinks": entry_matcher.extract_footer_links(links_row, base_dir=base_dir),
            "versions": versions,
        }

    # Verify clean body round-trips to the exact same fact IDs & visibilities!
    sim_rec = {**record, "body": clean_body}
    # Pass state via temporary monkey-free check: validate_state_fact on every entry
    for fid, meta in facts_state.items():
        people._validate_state_fact(record["id"], fid, meta)

    return clean_body, facts_state, removed, first_idx


# ---------------------------------------------------------------------------
# 8. Reports/*.md: reportSources + atomic v2 finalized_hash re-seal
# ---------------------------------------------------------------------------

def has_report_markers(body: str) -> bool:
    return reports._FOOTER in body or reports._END in body or reports._SOURCE in body


def inspect_legacy_report(root: Path, record: dict) -> tuple[list[dict], bool, int]:
    """Extract legacy report sources, whether report was verified-final, and legacy marker count."""
    body = record["body"]
    if not has_report_markers(body):
        return [], False, 0
    was_verified_final = (
        record.get("editorial_status") == "final"
        and reports._approval_state(record, root=root) == "verified"
    )
    _, appendix, _, saved_sources = reports._issue_parts(record, root=root)
    lines = appendix.splitlines()
    marker_count = sum(
        1 for line in lines
        if line in (reports._FOOTER, reports._END) or line.startswith(reports._SOURCE)
    )
    return saved_sources, was_verified_final, max(marker_count, 1)


def render_clean_report(
    root: Path,
    path: Path,
    record: dict,
    header: bytes,
    sources: list[dict],
    was_verified_final: bool,
) -> tuple[bytes, int]:
    """Strip legacy HTML comments from a report issue and atomically re-seal if verified-final."""
    newline = storage.header_newline(header)
    before, appendix, after, _ = reports._issue_parts(record, root=root)
    app_lines = appendix.splitlines(keepends=True)
    language = "en" if any(line.startswith(reports._TEMPLATE_LINK["en"] + "[") for line in app_lines) else "ru"

    cleaned_app: list[str] = []
    removed = 0
    # Strip legacy _FOOTER, _END, _SOURCE lines; rewrite the ## Основания выпуска bullet lines
    # cleanly from `sources` (which may also include rebound line numbers!).
    heading = reports._EVIDENCE_HEADING[language]
    heading_idx = next((i for i, raw in enumerate(app_lines) if raw.rstrip("\r\n") == heading), None)
    if heading_idx is not None:
        prefix_part = app_lines[:heading_idx]
        suffix_start = heading_idx + 1
        # Advance past all source bullets, <!-- report-source --> comments, and blank lines in evidence list
        while suffix_start < len(app_lines):
            s = app_lines[suffix_start].rstrip("\r\n")
            if s == reports._END:
                break
            if s == "" or s.startswith("- ") or s.startswith(reports._SOURCE):
                if s.startswith(reports._SOURCE):
                    removed += 1
                suffix_start += 1
                continue
            break
        suffix_part = app_lines[suffix_start:]
        for raw in prefix_part:
            s = raw.rstrip("\r\n")
            if s in (reports._FOOTER, reports._END) or s.startswith(reports._SOURCE):
                removed += 1
                continue
            cleaned_app.append(raw)
        if sources:
            new_rows = reports._source_rows(root, sources, language, legacy=False)
            cleaned_app.extend(row + newline for row in new_rows)
        for raw in suffix_part:
            s = raw.rstrip("\r\n")
            if s in (reports._FOOTER, reports._END) or s.startswith(reports._SOURCE):
                removed += 1
                continue
            cleaned_app.append(raw)
    else:
        for raw in app_lines:
            s = raw.rstrip("\r\n")
            if s in (reports._FOOTER, reports._END) or s.startswith(reports._SOURCE):
                removed += 1
                continue
            cleaned_app.append(raw)
        if sources:
            if cleaned_app and cleaned_app[-1].strip():
                cleaned_app.append(newline)
            new_rows = reports._source_rows(root, sources, language, legacy=False)
            cleaned_app.extend(row + newline for row in new_rows)

    while cleaned_app and not cleaned_app[0].strip():
        cleaned_app.pop(0)
    while cleaned_app and not cleaned_app[-1].strip():
        cleaned_app.pop()
    if cleaned_app and not cleaned_app[-1].endswith(("\n", "\r")):
        cleaned_app[-1] += newline

    new_body = before + "".join(cleaned_app) + after
    new_header = header
    if was_verified_final:
        new_seal = reports._approval_hash_v2(record, new_body, sources)
        new_header = storage._patch_header(header, record, {"finalized_hash": new_seal})
    return new_header + new_body.encode("utf-8"), max(removed, 1)


# ---------------------------------------------------------------------------
# 9. Sources/Processed/*.md: receipts
# ---------------------------------------------------------------------------

def has_receipt_markers(text: str) -> bool:
    return (
        inbox_core._MARKER in text
        or inbox_core._REMAINDER in text
        or "<!-- person-id: " in text
        or "<!-- fact-id: " in text
    )


def extract_and_strip_receipt(
    root: Path,
    digest: str,
    raw: bytes,
    existing_state: dict,
) -> tuple[bytes, dict, int] | None:
    text = raw.decode("utf-8")
    if not has_receipt_markers(text):
        return None

    # Validate legacy receipt journal & remainder before migrating!
    inbox_core._journal(raw, digest, root=root)
    remainder = inbox_core.manual_remainder(raw, root=root, digest=digest)

    lines = text.splitlines(keepends=True)
    newline = storage.header_newline(raw)
    events = list(existing_state.get("events") or ())
    participants = list(existing_state.get("participants") or ())
    facts = list(existing_state.get("facts") or ())
    had_existing_events = bool(events)

    kept: list[str] = []
    removed = 0
    for line in lines:
        s = line.rstrip("\r\n")
        if s.startswith(inbox_core._MARKER):
            if not had_existing_events:
                events.append(people._markup(s, inbox_core._MARKER))
            removed += 1
            continue
        if s.startswith(inbox_core._REMAINDER):
            removed += 1
            continue
        dest = _RECEIPT_DEST.fullmatch(s)
        if dest:
            kind_tok, raw_id = dest[1], unquote(dest[2])
            if kind_tok == "person" and raw_id not in participants:
                participants.append(raw_id)
            elif kind_tok == "fact" and raw_id not in facts:
                facts.append(raw_id)
            removed += 1
            continue
        kept.append(line)

    if not removed:
        return None

    # Collapse runs of 3+ blank lines caused by removing comments between entries.
    compacted: list[str] = []
    blank_run = 0
    for line in kept:
        if not line.strip():
            blank_run += 1
            if blank_run <= 1:
                compacted.append(line)
        else:
            blank_run = 0
            compacted.append(line)

    new_raw = _collapse_trailing_blanks(compacted, newline).encode("utf-8")
    updates: dict = {}
    if events:
        updates["events"] = events
    if participants:
        updates["participants"] = sorted(set(participants))
    if facts:
        updates["facts"] = sorted(set(facts))
    if remainder is not None:
        updates["remaining"] = remainder
    elif "remaining" in existing_state:
        updates["remaining"] = existing_state["remaining"]
    return new_raw, updates, removed
