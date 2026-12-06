"""Migrate legacy Markdown HTML-comment state into canonical Settings/State/ JSON files."""

from __future__ import annotations

import copy
from difflib import SequenceMatcher
import hashlib
import json
import os
from pathlib import Path
import re

from . import (
    citations,
    cycles,
    dependencies,
    gantt,
    gantt_group_cards,
    okr,
    okr_criteria,
    okr_editing,
    okr_progress,
    plan_dates,
    plan_scope,
    plan_tree,
    planning,
    project_feedback,
    project_updates,
    refresh_projects,
    routing,
    schedule,
    state_store,
    storage,
)
from .markdown_sections import fenced_lines, has_marker, same_section, section_fingerprint, section_index


_ALL_DOMAINS = (
    "parents",
    "scopeHistory",
    "projectChanges",
    "weights",
    "measurements",
    "criteriaEvents",
    "readiness",
    "scheduleHistory",
    "dueHistory",
    "dependencyHistory",
    "wordingHistory",
    "ganttHistory",
    "refreshState",
    "appliedInboxEvents",
    "briefHistory",
    "entries",
)

_MANAGED_HEADINGS = {
    "parents": "## Вложенность работ",
    "scopeHistory": "## Участие строк в плане",
    "projectChanges": "## История выбора проектов и работ",
    "weights": "## Веса связей",
    "measurements": "## Измерения",
    "criteriaEvents": "## Критерии результата",
    "readiness": "## История готовности",
    "scheduleHistory": "## История дат",
    "dueHistory": "## История сроков",
    "dependencyHistory": "## История связей",
    "wordingHistory": "## История формулировок",
    "ganttHistory": "## История Ганта",
    "briefHistory": project_updates._HISTORY_TITLE,
}

_WRAPPED_BLOCKS = {
    "measurements": (okr._HISTORY_START, okr._HISTORY_END),
    "criteriaEvents": (okr_criteria._BEGIN, okr_criteria._END),
    "wordingHistory": okr_editing._HISTORY,
}

_JSON_COMMENT_RE = re.compile(
    r"<!--\s*(?:okr-source|okr-criterion|task-readiness|brain-schedule|brain-project-entry|"
    r"brain-gantt|report-source|brain-fact|second-brain)[^:]*:\s*(\{.*\})\s*-->"
)


def _record_citations(obj, cited: dict[str, int]):
    if isinstance(obj, dict):
        path_val = obj.get("path")
        line_val = obj.get("line")
        if isinstance(path_val, str) and path_val and type(line_val) is int and line_val >= 1:
            if line_val > cited.get(path_val, 0):
                cited[path_val] = line_val
        for value in obj.values():
            if isinstance(value, (dict, list)):
                _record_citations(value, cited)
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                _record_citations(item, cited)


def _scan_markdown_text_citations(text: str, cited: dict[str, int]):
    if '"line"' not in text or '"path"' not in text:
        return
    for line in text.splitlines():
        if '"line"' not in line or '"path"' not in line or "<!--" not in line:
            continue
        for match in _JSON_COMMENT_RE.finditer(line):
            try:
                payload = json.loads(match.group(1))
            except ValueError:
                continue
            _record_citations(payload, cited)


def _external_markdown_cited_max(root: Path, *, overrides: dict[str, bytes] | None = None) -> dict[str, int]:
    """Map each cited relative path to the highest 1-based line cited in Markdown files."""
    cited: dict[str, int] = {}
    overrides = overrides or {}
    scan_folders = (*storage.KINDS.values(), "Tasks", "Plans", "People", "Reports", "Archive", "Sources")
    for folder in scan_folders:
        start = root / folder
        if not start.is_dir() or start.is_symlink():
            continue
        for current, dirs, files in os.walk(start):
            cur = Path(current)
            dirs[:] = [d for d in dirs if not d.startswith(".") and not (cur / d).is_symlink()]
            for name in files:
                if name.startswith(".") or not name.lower().endswith(".md"):
                    continue
                path = cur / name
                if path.is_symlink() or not path.is_file():
                    continue
                rel = path.relative_to(root).as_posix()
                try:
                    if rel in overrides:
                        text = overrides[rel].decode("utf-8", errors="ignore")
                    else:
                        text = path.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                _scan_markdown_text_citations(text, cited)
    return cited


def _collect_state_citation_dicts(obj, out: list[dict]):
    if isinstance(obj, dict):
        path_val = obj.get("path")
        line_val = obj.get("line")
        if isinstance(path_val, str) and path_val and type(line_val) is int and line_val >= 1:
            out.append(obj)
        for value in obj.values():
            if isinstance(value, (dict, list)):
                _collect_state_citation_dicts(value, out)
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                _collect_state_citation_dicts(item, out)


def _cited_max_lines(root: Path) -> dict[str, int]:
    """Map each cited relative path to the highest 1-based line number cited anywhere in the vault."""
    cited = _external_markdown_cited_max(root)
    for _, state_path in state_store.iter_state_files(root):
        try:
            payload = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        _record_citations(payload, cited)
    return cited


def _parse_validated_card(path: Path, raw: bytes, kind: str, *, root: Path, effective_entries=None) -> dict:
    if kind == "key_result":
        record, _ = okr._parse_key_result(path, raw)
        return record
    if kind in ("project", "direction"):
        record, _ = storage._parse_record(path, raw, kinds=(kind,))
        project_updates._layout(record, strict=True, root=root, state_entries=effective_entries)
        return record
    opt = (
        planning.TASK_SCALARS if kind == "task"
        else (cycles.CYCLE_SEAL,) if kind == "plan"
        else ("plan_id",) if kind == "objective"
        else gantt_group_cards.GROUP_FIELDS
    )
    record, _ = storage._parse_record(path, raw, kinds=(kind,), optional_scalars=opt)
    return record


def _plan_citation_rebinds(
    root: Path,
    path: Path,
    raw: bytes,
    new_raw: bytes,
    new_record: dict,
    state_refs: list[tuple[tuple[str, str], dict]],
) -> list[tuple[tuple[str, str], dict, int]] | None:
    """Compute SHA-256 verified line rebinds for Settings/State/ citations pointing to path.

    Returns a list of (state_key, citation_dict, new_line) if every affected citation
    rebinds cleanly with an exact ref+quote(+section) match, or None if any citation
    cannot be safely verified.
    """
    if not state_refs:
        return []
    old_lines = raw.decode("utf-8").splitlines()
    new_lines = new_raw.decode("utf-8").splitlines()

    old_to_new: dict[int, int] = {}
    matcher = SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                old_to_new[i1 + offset + 1] = j1 + offset + 1

    new_body_start = new_record["body_start"]
    new_body_lines = new_record["body"].splitlines()
    new_sections = section_index(new_body_lines)
    new_raw_record = {**new_record, "raw": new_raw.decode("utf-8")}
    header_refs: dict[str, tuple[int, str]] = {}
    if new_record["type"] in ("project", "direction"):
        for _, frag in citations._state_sources(root, path, new_raw_record):
            header_refs[frag["ref"]] = (frag["start"], frag["lines"][0]["text"])

    body_refs: dict[str, list[int]] = {}
    for offset, text in enumerate(new_body_lines):
        body_refs.setdefault(citations._line_ref(text), []).append(new_body_start + offset)

    planned: list[tuple[tuple[str, str], dict, int]] = []
    for state_key, src in state_refs:
        old_line = src["line"]
        ref = src.get("ref")
        quote = src.get("quote")
        if not isinstance(ref, str) or not re.fullmatch(r"[0-9a-f]{64}", ref):
            return None
        if not isinstance(quote, str) or not quote.strip():
            return None

        target_line: int | None = None
        mapped = old_to_new.get(old_line)
        if mapped is not None:
            if mapped < new_body_start:
                hdr = header_refs.get(ref)
                if hdr and hdr[0] == mapped and quote in hdr[1]:
                    target_line = mapped
            elif mapped <= len(new_lines):
                cand_text = new_lines[mapped - 1]
                if citations._line_ref(cand_text) == ref and quote in cand_text:
                    target_line = mapped

        if target_line is None:
            hdr = header_refs.get(ref)
            if hdr and quote in hdr[1]:
                target_line = hdr[0]
            else:
                matches = [
                    n for n in body_refs.get(ref, ())
                    if quote in new_lines[n - 1]
                ]
                if len(matches) == 1:
                    target_line = matches[0]
                elif len(matches) > 1:
                    return None

        if target_line is None:
            return None

        if "section" in src and target_line >= new_body_start:
            new_sec = section_fingerprint(new_sections, target_line - new_body_start)
            if not isinstance(src["section"], str) or not same_section(src["section"], new_sec):
                return None

        if target_line != old_line:
            planned.append((state_key, src, target_line))

    return planned


def _strip_domains_from_body(
    body: str,
    domains: set[str],
    newline: str,
    *,
    kind: str | None = None,
) -> tuple[str, int, int | None]:
    """Remove only migrated managed marker lines, empty wrappers, and now-empty managed headings.

    Returns (new_body, removed_marker_count, first_modified_body_index_0based_or_None).
    """
    lines = body.splitlines(keepends=True)
    plain_lines = [line.rstrip("\r\n") for line in lines]
    fenced, _ = fenced_lines(lines, comments=True)
    fenced_plain, _ = fenced_lines(lines, comments=False)
    remove_indices: set[int] = set()
    removed_markers = 0

    def _bounds_for(start_mark: str, end_mark: str) -> tuple[int, int] | None:
        starts = [i for i, s in enumerate(plain_lines) if i not in fenced_plain and s == start_mark]
        ends = [i for i, s in enumerate(plain_lines) if i not in fenced_plain and s == end_mark]
        if len(starts) == 1 and len(ends) == 1 and starts[0] < ends[0]:
            return starts[0], ends[0]
        return None

    m_bounds = _bounds_for(okr._HISTORY_START, okr._HISTORY_END) if kind == "key_result" else None
    c_bounds = _bounds_for(okr_criteria._BEGIN, okr_criteria._END) if "criteriaEvents" in domains else None
    w_bounds = _bounds_for(*okr_editing._HISTORY) if "wordingHistory" in domains else None
    refresh_idx = refresh_projects._state_line(body)[0] if "refreshState" in domains else None

    for index, line in enumerate(lines):
        stripped = plain_lines[index]
        if "parents" in domains and index not in fenced and line.startswith("- ") and has_marker(line, plan_tree._PARENT):
            remove_indices.add(index)
            removed_markers += 1
        elif "scopeHistory" in domains and index not in fenced_plain and line.startswith("- ") and plan_scope._MARKER in line:
            remove_indices.add(index)
            removed_markers += 1
        elif "projectChanges" in domains and index not in fenced_plain and line.startswith("- ") and project_feedback._MARK in line:
            remove_indices.add(index)
            removed_markers += 1
        elif "weights" in domains and index not in fenced and has_marker(line, okr_progress._WEIGHT):
            remove_indices.add(index)
            removed_markers += 1
        elif "readiness" in domains and index not in fenced and has_marker(line, okr_progress._READING):
            remove_indices.add(index)
            removed_markers += 1
        elif "ganttHistory" in domains and index not in fenced_plain and line.startswith(gantt._CHANGE):
            remove_indices.add(index)
            removed_markers += 1
        elif "scheduleHistory" in domains and index not in fenced_plain and line.startswith("- ") and schedule._MARK in line:
            remove_indices.add(index)
            removed_markers += 1
        elif "dueHistory" in domains and index not in fenced_plain and plan_dates._ENTRY.fullmatch(stripped):
            remove_indices.add(index)
            removed_markers += 1
        elif "dependencyHistory" in domains and index not in fenced_plain and line.startswith("- ") and dependencies._CHANGE in line:
            remove_indices.add(index)
            removed_markers += 1
        elif "measurements" in domains and m_bounds and m_bounds[0] < index < m_bounds[1] and okr._SOURCE in stripped:
            remove_indices.add(index)
            removed_markers += 1
        elif "criteriaEvents" in domains and c_bounds and c_bounds[0] < index < c_bounds[1] and okr_criteria._PREFIX in stripped:
            remove_indices.add(index)
            removed_markers += 1
        elif "wordingHistory" in domains and w_bounds and w_bounds[0] < index < w_bounds[1] and (
            stripped.endswith(okr_editing._MANUAL_MARK) or stripped.endswith(okr_editing._AI_MARK)
        ):
            remove_indices.add(index)
            removed_markers += 1
        elif refresh_idx is not None and index == refresh_idx:
            remove_indices.add(index)
            removed_markers += 1
        elif "briefHistory" in domains and index not in fenced_plain and line.startswith(project_updates._HISTORY):
            remove_indices.add(index)
            removed_markers += 1

    # Remove wrapper marker pairs whose interior is now empty (including empty legacy okr-measurements).
    wrapper_domains: set[str] = set()
    for domain, bounds in (("measurements", m_bounds), ("criteriaEvents", c_bounds), ("wordingHistory", w_bounds)):
        if bounds is None:
            continue
        start_i, end_i = bounds
        if all(i in remove_indices or not plain_lines[i].strip() for i in range(start_i + 1, end_i)):
            for i in range(start_i, end_i + 1):
                remove_indices.add(i)
            wrapper_domains.add(domain)

    if not remove_indices:
        return body, 0, None

    kept = [(i, line) for i, line in enumerate(lines) if i not in remove_indices]
    kept_texts = [line for _, line in kept]
    target_headings = {_MANAGED_HEADINGS[d] for d in (domains | wrapper_domains) if d in _MANAGED_HEADINGS}
    kept_fenced, _ = fenced_lines(kept_texts, comments=False)

    # Remove managed headings whose section now contains only blank lines.
    heading_removes: set[int] = set()
    i = 0
    while i < len(kept_texts):
        if i not in kept_fenced and kept_texts[i].rstrip("\r\n") in target_headings:
            j = i + 1
            while j < len(kept_texts) and not kept_texts[j].strip():
                j += 1
            if j == len(kept_texts) or (j not in kept_fenced and re.match(r"^#{1,2}\s", kept_texts[j])):
                for k in range(i, j):
                    heading_removes.add(k)
                if i > 0 and not kept_texts[i - 1].strip():
                    heading_removes.add(i - 1)
                i = j
                continue
        i += 1

    all_removed_original = set(remove_indices) | {kept[idx][0] for idx in heading_removes}
    first_removed = min(all_removed_original)

    final_lines = [line for idx, line in enumerate(kept_texts) if idx not in heading_removes]
    # Trim excess consecutive blank lines at EOF down to single trailing newline.
    while len(final_lines) >= 2 and not final_lines[-1].strip() and not final_lines[-2].strip():
        final_lines.pop()
    result = "".join(final_lines)
    if result and not result.endswith(("\n", "\r")):
        result += newline
    effective_removed = removed_markers if removed_markers > 0 else len(wrapper_domains)
    return result, effective_removed, first_removed


def _strip_inbox_markers_from_header(header: bytes) -> tuple[bytes, int, int | None]:
    """Remove migrated # inbox-event and # inbox-change comment lines from YAML frontmatter."""
    lines = header.splitlines(keepends=True)
    kept = []
    removed = 0
    first_removed = None
    for index, raw in enumerate(lines, 1):
        stripped = raw.rstrip(b"\r\n")
        if routing._LEGACY_EVENT_RE.fullmatch(stripped) or routing._LEGACY_CHANGE_RE.fullmatch(stripped):
            removed += 1
            if first_removed is None:
                first_removed = index
            continue
        kept.append(raw)
    if not removed:
        return header, 0, None
    return b"".join(kept), removed, first_removed


def _iter_candidates(root: Path):
    """Yield (kind, path, raw_bytes, record, header) for all active stateful cards."""
    plan_svc = planning.Planning(root)
    okr_svc = okr.KeyResults(root)

    for path, raw, record, header in plan_svc._read_entries("plan"):
        if cycles.closed_metadata(record) is not None:
            continue
        yield "plan", path, raw, record, header

    for path, raw, record, header in okr_svc._entries():
        yield "key_result", path, raw, record, header

    for path, raw, record, header in plan_svc._read_entries("task"):
        yield "task", path, raw, record, header

    for path in storage.iter_markdown_paths(root, folders=okr._KINDS.values()):
        raw = path.read_bytes()
        try:
            record, header = storage._parse_record(path, raw, kinds=okr._OBJECTIVE_KINDS, optional_scalars=("plan_id",))
        except storage.UnmanagedMarkdown:
            continue
        yield "objective", path, raw, record, header

    for path in storage.iter_markdown_paths(root, folders=(gantt_group_cards.GROUP_FOLDER,)):
        raw = path.read_bytes()
        try:
            record, header = storage._parse_record(
                path, raw, kinds=("gantt_group",), optional_scalars=gantt_group_cards.GROUP_FIELDS
            )
        except storage.UnmanagedMarkdown:
            continue
        yield "gantt_group", path, raw, record, header

    for kind in ("project", "direction"):
        for path in storage.iter_markdown_paths(root, folders=(storage.KINDS[kind],)):
            raw = path.read_bytes()
            try:
                record, header = storage._parse_record(path, raw, kinds=(kind,))
            except storage.UnmanagedMarkdown:
                continue
            yield kind, path, raw, record, header


def _extract_legacy_domains(kind: str, rel: str, header: bytes, record: dict, existing_state: dict) -> tuple[dict, dict[str, int]]:
    """Return (domain_updates_to_write, marker_counts_per_domain) for one card."""
    body = record["body"]
    updates: dict = {}
    counts: dict[str, int] = {}

    if kind == "plan":
        if "parents" not in existing_state and plan_tree._PARENT in body:
            parents = plan_tree._legacy_parent_links(body)
            plan_tree.check_parents(parents)
            updates["parents"] = dict(sorted(parents.items()))
            counts["parents"] = sum(
                1 for line in body.splitlines() if line.startswith("- ") and has_marker(line, plan_tree._PARENT)
            )
        if "scopeHistory" not in existing_state and plan_scope._MARKER in body:
            events = plan_scope._legacy_events(record)
            if events:
                updates["scopeHistory"] = events
                counts["scopeHistory"] = len(events)
        if "projectChanges" not in existing_state and project_feedback._MARK in body:
            events = list(project_feedback._legacy_history(record, rel))
            if events:
                updates["projectChanges"] = [
                    {k: v for k, v in item.items() if k not in ("path", "line")} for item in events
                ]
                counts["projectChanges"] = len(events)

    if kind == "key_result":
        if "weights" not in existing_state and okr_progress._WEIGHT in body:
            weights = okr_progress._legacy_weights(record)
            if weights:
                updates["weights"] = okr_progress._weights_to_state(weights)
                counts["weights"] = len(weights)
        if "measurements" not in existing_state and okr._SOURCE in body:
            rows, _ = okr._legacy_ledger(record)
            if rows:
                chronological = [okr._measurement_to_state(row) for _, row in reversed(rows)]
                updates["measurements"] = chronological
                counts["measurements"] = len(chronological)
        if "criteriaEvents" not in existing_state and okr_criteria._PREFIX in body:
            _, _, events = okr_criteria._legacy_read_events(record)
            if events:
                updates["criteriaEvents"] = events
                counts["criteriaEvents"] = len(events)

    if kind == "task":
        if "readiness" not in existing_state and okr_progress._READING in body:
            readings = okr_progress._legacy_readings(record)
            if readings:
                updates["readiness"] = [okr_progress._reading_to_state(r) for r in readings]
                counts["readiness"] = len(readings)
        if "scheduleHistory" not in existing_state and schedule._MARK in body:
            entries = schedule._legacy_entries(record, rel)
            if entries:
                updates["scheduleHistory"] = [schedule._entry_to_state(e) for e in entries]
                counts["scheduleHistory"] = len(entries)
        if "dueHistory" not in existing_state and "<!-- brain-due:" in body:
            changes = plan_dates._legacy_history(record, rel)
            if changes:
                updates["dueHistory"] = [plan_dates._change_to_state(c) for c in changes]
                counts["dueHistory"] = len(changes)
        if "dependencyHistory" not in existing_state and dependencies._CHANGE in body:
            entries = dependencies._legacy_dependency_history(record, rel)
            if entries:
                updates["dependencyHistory"] = [dependencies._change_to_state(e) for e in entries]
                counts["dependencyHistory"] = len(entries)

    if kind in ("objective", "key_result", "task"):
        if "wordingHistory" not in existing_state and (
            okr_editing._MANUAL_MARK in body or okr_editing._AI_MARK in body
        ):
            entries = okr_editing._legacy_wording_entries(record)
            if entries:
                updates["wordingHistory"] = [{"actor": e["actor"], "text": e["text"]} for e in entries]
                counts["wordingHistory"] = len(entries)

    if kind in ("plan", "objective", "key_result", "task", "gantt_group"):
        if "ganttHistory" not in existing_state and gantt._CHANGE in body:
            changes = gantt._changes(body.splitlines())
            if changes:
                updates["ganttHistory"] = changes
                counts["ganttHistory"] = len(changes)

    if kind == "project":
        if "refreshState" not in existing_state:
            state, source_kind = refresh_projects._legacy_refresh_state(header, record)
            if source_kind is not None:
                updates["refreshState"] = state
                counts["refreshState"] = 1

    if kind in ("project", "direction"):
        if "appliedInboxEvents" not in existing_state:
            inbox_events = routing.legacy_applied_inbox_events(header)
            if inbox_events:
                updates["appliedInboxEvents"] = inbox_events
                counts["appliedInboxEvents"] = len(inbox_events)
        if "briefHistory" not in existing_state and project_updates._HISTORY in body:
            brief_entries = project_updates.legacy_brief_history(record)
            if brief_entries:
                updates["briefHistory"] = brief_entries
                counts["briefHistory"] = len(brief_entries)

    return updates, counts


def _convert_legacy_entries(
    record: dict,
    body: str,
    existing_entries: dict | None,
    newline: str,
) -> tuple[str, dict | None, int, int | None]:
    """Convert untouched legacy <!-- brain-project-entry --> blocks into compact entries."""
    if project_updates._ENTRY not in body:
        return body, None, 0, None
    _, rows, _ = project_updates._layout(
        {**record, "body": body}, strict=False, state_entries=existing_entries
    )
    body_lines = body.splitlines(keepends=True)
    convertible = []
    for entry, begin, end in rows:
        if entry.get("compact") or entry["updated"] is None:
            continue
        if not entry.get("text") or "\n" in entry["text"]:
            continue
        if begin >= len(body_lines) or not body_lines[begin].startswith(project_updates._ENTRY):
            continue
        raw_meta = body_lines[begin].rstrip("\r\n")
        if not raw_meta.endswith(" -->"):
            continue
        meta = json.loads(raw_meta[len(project_updates._ENTRY):-4])
        slice_stripped = [row.rstrip("\r\n") for row in body_lines[begin:end]]
        if project_updates._LINKS not in slice_stripped or project_updates._END not in slice_stripped:
            continue
        refs_rel = slice_stripped.index(project_updates._LINKS)
        end_rel = slice_stripped.index(project_updates._END, refs_rel + 1)
        actual_footer = "\n".join(slice_stripped[refs_rel + 1:end_rel])
        if "\n" in actual_footer:
            continue
        convertible.append((entry, begin, end, meta, actual_footer))
    if not convertible:
        return body, None, 0, None
    merged_entries = dict(existing_entries or {})
    first_begin = min(begin for _, begin, _, _, _ in convertible)
    for entry, begin, end, meta, actual_footer in reversed(convertible):
        prefix = {"brief": "br", "desk": "dk", "event": "ev"}[entry["field"]]
        seed = json.dumps([entry["field"], entry["updated"], meta["digest"], begin], ensure_ascii=False).encode("utf-8")
        eid = f"{prefix}_{hashlib.sha256(seed).hexdigest()[:12]}"
        counter = 1
        while eid in merged_entries:
            eid = f"{prefix}_{hashlib.sha256(seed + str(counter).encode()).hexdigest()[:12]}"
            counter += 1
        compact_meta = {
            "field": entry["field"],
            "author": meta["author"],
            "updated": meta["updated"],
            "date": meta.get("date"),
            "sources": meta.get("sources", []),
            "footer": actual_footer,
            "digest": meta["digest"],
        }
        if meta.get("acceptedByOwner"):
            compact_meta["acceptedByOwner"] = True
        merged_entries[eid] = compact_meta
        visible_line = ("- " + entry["text"]) if entry["field"] == "desk" else entry["text"]
        block = [project_updates._COMPACT_ENTRY + eid + " -->", visible_line]
        if actual_footer:
            block.append(actual_footer)
        body_lines[begin:end] = [row + newline for row in block]
    return "".join(body_lines), merged_entries, len(convertible), first_begin


def _evaluate_strip_candidate(
    root: Path,
    kind: str,
    path: Path,
    rel: str,
    raw: bytes,
    record: dict,
    header: bytes,
    existing: dict,
    updates: dict,
    available_domains: set[str],
    blocked_max: dict[str, int],
    *,
    rebind_citations: bool,
    state_refs: list[dict],
) -> tuple[bytes, int, dict | None, int, list[dict], dict[tuple[str, int, str], int]]:
    """Compute strippable bytes for one card against current citation blockers.

    Returns (new_raw, total_removed, merged_entries_or_None, converted_entries_count,
             skipped_items, rebind_map_for_this_file).
    """
    newline = storage.header_newline(header)
    max_blocked = blocked_max.get(rel, 0)
    skipped: list[dict] = []

    def _try_rebind(cand_raw: bytes, first_line: int, eff_entries) -> tuple[bool, dict[tuple[str, int, str], int]]:
        if not rebind_citations:
            return True, {}
        affected = [s for s in state_refs if s["line"] >= first_line]
        if not affected:
            return True, {}
        try:
            cand_rec = _parse_validated_card(path, cand_raw, kind, root=root, effective_entries=eff_entries)
        except Exception:
            return False, {}
        planned = _plan_citation_rebinds(
            root, path, raw, cand_raw, cand_rec, [(("", ""), s) for s in affected]
        )
        if planned is None:
            return False, {}
        rmap: dict[tuple[str, int, str], int] = {}
        for _, src, new_line in planned:
            key = (rel, src["line"], src["ref"])
            prev = rmap.get(key)
            if prev is not None and prev != new_line:
                return False, {}
            rmap[key] = new_line
        return True, rmap

    new_header = header
    header_removed = 0
    first_applied_line: int | None = None
    if kind in ("project", "direction") and "appliedInboxEvents" in available_domains:
        cand_header, cand_removed, first_header_line = _strip_inbox_markers_from_header(header)
        if cand_removed > 0 and cand_header != header:
            if max_blocked and first_header_line is not None and first_header_line <= max_blocked:
                skipped.append({
                    "path": rel, "reason": "cited_line", "markers": cand_removed,
                    "firstRemovedLine": first_header_line, "maxCitedLine": max_blocked,
                })
            else:
                new_header = cand_header
                header_removed = cand_removed
                first_applied_line = first_header_line

    new_body = record["body"]
    body_removed = 0
    cand_body, cand_body_removed, first_removed = _strip_domains_from_body(
        record["body"], available_domains, newline, kind=kind
    )
    if cand_body_removed > 0 and cand_body != record["body"]:
        first_file_line = record["body_start"] + (first_removed or 0)
        if max_blocked and first_file_line <= max_blocked:
            skipped.append({
                "path": rel, "reason": "cited_line", "markers": cand_body_removed,
                "firstRemovedLine": first_file_line, "maxCitedLine": max_blocked,
            })
        else:
            new_body = cand_body
            body_removed = cand_body_removed
            if first_applied_line is None or first_file_line < first_applied_line:
                first_applied_line = first_file_line

    merged_entries: dict | None = None
    converted_entries = 0
    has_legacy_entries = kind in ("project", "direction") and project_updates._ENTRY in new_body
    if has_legacy_entries:
        compacted_body, cand_entries, cand_converted, first_legacy_idx = _convert_legacy_entries(
            record, new_body, existing.get("entries"), newline
        )
        if cand_converted > 0 and cand_entries is not None:
            first_file_line = record["body_start"] + (first_legacy_idx or 0)
            if max_blocked and first_file_line <= max_blocked:
                skipped.append({
                    "path": rel, "reason": "cited_line", "markers": cand_converted,
                    "firstRemovedLine": first_file_line, "maxCitedLine": max_blocked,
                })
            else:
                new_body = compacted_body
                body_removed += cand_converted
                merged_entries = cand_entries
                converted_entries = cand_converted
                if first_applied_line is None or first_file_line < first_applied_line:
                    first_applied_line = first_file_line

    total_removed = header_removed + body_removed
    if total_removed <= 0:
        return raw, 0, None, 0, skipped, {}

    new_raw = new_header + new_body.encode("utf-8")
    if new_raw == raw:
        return raw, 0, None, 0, skipped, {}

    eff_entries = merged_entries if merged_entries is not None else updates.get("entries", existing.get("entries"))
    ok, rmap = _try_rebind(new_raw, first_applied_line or 1, eff_entries)
    if not ok:
        max_state_line = max((s["line"] for s in state_refs), default=0)
        skipped.append({
            "path": rel, "reason": "cited_line", "markers": total_removed,
            "firstRemovedLine": first_applied_line or 1, "maxCitedLine": max(max_blocked, max_state_line),
        })
        return raw, 0, None, 0, skipped, {}

    _parse_validated_card(path, new_raw, kind, root=root, effective_entries=eff_entries)
    return new_raw, total_removed, merged_entries, converted_entries, skipped, rmap


def migrate_state(
    root: Path,
    *,
    apply: bool = False,
    strip_markdown: bool = False,
    rebind_citations: bool = True,
) -> dict:
    """Migrate legacy HTML-comment metadata into Settings/State/ JSON files.

    - apply=False: dry-run preview without modifying any files.
    - apply=True: writes canonical JSON files under Settings/State/ idempotently.
    - strip_markdown=True (with apply=True): removes migrated comment rows, empty
      managed wrappers, and empty managed sections from Markdown.
    - rebind_citations=True (default): when strip_markdown shifts lines cited only
      inside managed Settings/State/ files, atomically rebinds those line numbers
      with SHA-256 ref verification instead of skipping the file.
    """
    if type(apply) is not bool or type(strip_markdown) is not bool or type(rebind_citations) is not bool:
        raise ValueError("Параметры apply, strip_markdown и rebind_citations должны быть логическими значениями.")
    root = Path(root).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Хранилище не найдено: {root}")

    lock = storage._write_lock(root) if apply else storage._vault_lock(root, write=False)
    with lock:
        # Preload existing Settings/State/ JSON files so extraction and citation rebinds share one view.
        state_cache: dict[tuple[str, str], list] = {}
        for s_kind, s_path in state_store.iter_state_files(root):
            try:
                before_bytes = s_path.read_bytes()
                parsed = state_store.parse_state(root, s_path, before_bytes, expected_kind=s_kind)
            except (OSError, storage.ConflictError):
                continue
            state_cache[(s_kind, parsed["id"])] = [s_path, before_bytes, copy.deepcopy(parsed), False]

        candidates: list[tuple[str, Path, str, bytes, dict, bytes, dict, dict]] = []
        domain_markers: dict[str, int] = dict.fromkeys(_ALL_DOMAINS, 0)
        migrated_keys: set[tuple[str, str]] = set()

        for kind, path, raw, record, header in _iter_candidates(root):
            rel = path.relative_to(root).as_posix()
            key = (kind, record["id"])
            cached = state_cache.get(key)
            existing = cached[2] if cached is not None else {}
            updates, counts = _extract_legacy_domains(kind, rel, header, record, existing)
            if updates:
                migrated_keys.add(key)
                for domain, count in counts.items():
                    domain_markers[domain] += count
                if cached is None:
                    s_path = state_store.state_path(root, kind, record["id"])
                    payload = {"schema_version": state_store.SCHEMA_VERSION, "kind": kind, "id": record["id"], **updates}
                    state_cache[key] = [s_path, None, payload, True]
                else:
                    cached[2].update(updates)
                    cached[3] = True
            candidates.append((kind, path, rel, raw, record, header, existing, updates))

        strip_ops: list[tuple[str, Path, bytes, bytes, int]] = []
        strip_skipped: list[dict] = []
        stripped_files = 0
        stripped_markers = 0
        citations_rebound = 0

        if strip_markdown:
            # Build list of all Settings/State/ citation dicts grouped by target relative path.
            state_refs_by_target: dict[str, list[dict]] = {}
            state_cited_max: dict[str, int] = {}
            for _, _, payload, _ in state_cache.values():
                refs: list[dict] = []
                _collect_state_citation_dicts(payload, refs)
                for ref in refs:
                    t_rel = ref["path"]
                    state_refs_by_target.setdefault(t_rel, []).append(ref)
                    if ref["line"] > state_cited_max.get(t_rel, 0):
                        state_cited_max[t_rel] = ref["line"]

            # Prepare eligible strip candidates.
            eligible = []
            for kind, path, rel, raw, record, header, existing, updates in candidates:
                available_domains = (set(existing.keys()) | set(updates.keys())) & set(_ALL_DOMAINS)
                has_legacy_entries = kind in ("project", "direction") and project_updates._ENTRY in record["body"]
                if available_domains or has_legacy_entries or (kind == "key_result" and okr._HISTORY_START in record["body"]):
                    eligible.append((kind, path, rel, raw, record, header, existing, updates, available_domains))

            # Fixed-point convergence: strip optimistically first so stripped legacy comments
            # do not falsely block other cards, then re-verify against remaining Markdown comments.
            proposed_overrides: dict[str, bytes] = {}
            for kind, path, rel, raw, record, header, existing, updates, available_domains in eligible:
                opt_raw, opt_removed, _, _, _, _ = _evaluate_strip_candidate(
                    root, kind, path, rel, raw, record, header, existing, updates, available_domains,
                    {}, rebind_citations=False, state_refs=[],
                )
                if opt_removed > 0 and opt_raw != raw:
                    proposed_overrides[rel] = opt_raw

            final_results: list[tuple] = []
            while True:
                blocked_max = _external_markdown_cited_max(root, overrides=proposed_overrides)
                if not rebind_citations:
                    for t_rel, max_ln in state_cited_max.items():
                        if max_ln > blocked_max.get(t_rel, 0):
                            blocked_max[t_rel] = max_ln

                changed_overrides = False
                final_results = []
                for item in eligible:
                    kind, path, rel, raw, record, header, existing, updates, available_domains = item
                    new_raw, total_removed, merged_entries, converted_entries, skipped, rmap = _evaluate_strip_candidate(
                        root, kind, path, rel, raw, record, header, existing, updates, available_domains,
                        blocked_max,
                        rebind_citations=rebind_citations,
                        state_refs=state_refs_by_target.get(rel, []),
                    )
                    if total_removed > 0 and new_raw != raw:
                        if proposed_overrides.get(rel) != new_raw:
                            proposed_overrides[rel] = new_raw
                            changed_overrides = True
                    else:
                        if rel in proposed_overrides:
                            del proposed_overrides[rel]
                            changed_overrides = True
                    final_results.append((item, new_raw, total_removed, merged_entries, converted_entries, skipped, rmap))

                if not changed_overrides:
                    break

            combined_rebind_map: dict[tuple[str, int, str], int] = {}
            for item, new_raw, total_removed, merged_entries, converted_entries, skipped, rmap in final_results:
                kind, path, rel, raw, record, header, existing, updates, _ = item
                strip_skipped.extend(skipped)
                if total_removed > 0 and new_raw != raw:
                    strip_ops.append((rel, path, raw, new_raw, total_removed))
                    stripped_files += 1
                    stripped_markers += total_removed
                    combined_rebind_map.update(rmap)
                    if merged_entries is not None and converted_entries > 0:
                        key = (kind, record["id"])
                        migrated_keys.add(key)
                        domain_markers["entries"] += converted_entries
                        cached = state_cache.get(key)
                        if cached is None:
                            s_path = state_store.state_path(root, kind, record["id"])
                            payload = {
                                "schema_version": state_store.SCHEMA_VERSION,
                                "kind": kind,
                                "id": record["id"],
                                "entries": merged_entries,
                            }
                            state_cache[key] = [s_path, None, payload, True]
                        else:
                            cached[2]["entries"] = merged_entries
                            cached[3] = True

            if combined_rebind_map:
                for key, entry in state_cache.items():
                    refs = []
                    _collect_state_citation_dicts(entry[2], refs)
                    for ref in refs:
                        r_key = (ref["path"], ref["line"], ref.get("ref"))
                        new_line = combined_rebind_map.get(r_key)
                        if new_line is not None and new_line != ref["line"]:
                            ref["line"] = new_line
                            entry[3] = True
                            citations_rebound += 1

        dirty_states = [(k, v) for k, v in state_cache.items() if v[3]]
        if apply and (dirty_states or strip_ops):
            tx_changes = []
            for (s_kind, s_id), (s_path, before_bytes, payload, _) in dirty_states:
                after_bytes = state_store.serialize(s_kind, s_id, payload)
                if after_bytes != before_bytes:
                    tx_changes.append((s_path, before_bytes, after_bytes))
            for _, path, before, after, _ in strip_ops:
                tx_changes.append((path, before, after))
            if tx_changes:
                storage.publish_transaction(root, tx_changes)

        return {
            "apply": apply,
            "stripMarkdown": strip_markdown,
            "rebindCitations": rebind_citations,
            "stateFilesToWrite": len(dirty_states),
            "stateFilesWritten": len(dirty_states) if apply else 0,
            "entitiesMigrated": len(migrated_keys),
            "markersByDomain": domain_markers,
            "totalMarkers": sum(domain_markers.values()),
            "markdownFilesToStrip": stripped_files,
            "markdownFilesStripped": stripped_files if apply else 0,
            "markdownMarkersStripped": stripped_markers if apply else 0,
            "markdownMarkersToStrip": stripped_markers,
            "citationsToRebind": citations_rebound,
            "citationsRebound": citations_rebound if apply else 0,
            "stripSkipped": strip_skipped,
        }
