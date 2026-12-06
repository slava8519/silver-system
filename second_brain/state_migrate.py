"""Migrate legacy Markdown HTML-comment state into canonical Settings/State/ and Archive/State/ JSON files."""

from __future__ import annotations

import copy
from difflib import SequenceMatcher
import hashlib
import json
import os
from pathlib import Path
import re

from . import (
    archive_reader,
    citations,
    cycle_snapshots,
    cycles,
    dependencies,
    gantt,
    gantt_group_cards,
    okr,
    okr_criteria,
    okr_editing,
    okr_progress,
    people,
    plan_dates,
    plan_scope,
    plan_tree,
    planning,
    project_feedback,
    project_updates,
    refresh_projects,
    report_sources,
    reports,
    routing,
    schedule,
    state_migrate_clean,
    state_store,
    storage,
    teams,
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
    "linkSections",
    "ganttEntries",
    "personFacts",
    "reportSources",
    "closedSnapshots",
    "receipts",
    "historyArchives",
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
    r"brain-gantt|report-source|brain-fact|second-brain)[^:{]*?(?::|\s+)\s*(\{.*\})\s*-->"
)
_DIGEST_STEM = re.compile(r"[0-9a-f]{64}\Z")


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


def _collect_state_citation_dicts(obj, out: list[dict], *, skip_keys: frozenset[str] = frozenset({"closedSnapshot"})):
    if isinstance(obj, dict):
        path_val = obj.get("path")
        line_val = obj.get("line")
        if isinstance(path_val, str) and path_val and type(line_val) is int and line_val >= 1:
            out.append(obj)
        for key, value in obj.items():
            if key in skip_keys:
                continue
            if isinstance(value, (dict, list)):
                _collect_state_citation_dicts(value, out, skip_keys=skip_keys)
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                _collect_state_citation_dicts(item, out, skip_keys=skip_keys)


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
    if kind == "person":
        record, _ = storage._parse_record(path, raw, kinds=("person",))
        return record
    if kind == "team":
        record, _ = storage._parse_record(path, raw, kinds=("team",))
        return record
    if kind == "owner":
        return {"id": "profile", "type": "owner", "body": raw.decode("utf-8"), "body_start": 1}
    if kind == "report_issue":
        record, _ = storage._parse_record(
            path, raw, kinds=("report_issue",), optional_scalars=storage.REPORT_ISSUE_FIELDS
        )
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

    Supports normal card citations (citations._line_ref + section) AND report_sources
    citations (scope='field' and sectionRef/sectionSlot).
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
    report_field_refs: dict[int, str] | None = None
    if new_record["type"] in ("project", "direction"):
        report_field_refs = report_sources._project_field_refs(
            root, path.relative_to(root).as_posix(), new_lines
        )
    report_sections = report_sources._section_index(new_lines)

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
        if src.get("scope") == "field":
            if report_field_refs is not None:
                if mapped is not None and report_field_refs.get(mapped) == ref and quote in new_lines[mapped - 1]:
                    target_line = mapped
                else:
                    matches = [n for n, fref in report_field_refs.items() if fref == ref and quote in new_lines[n - 1]]
                    if len(matches) == 1:
                        target_line = matches[0]
        else:
            if mapped is not None:
                if mapped < new_body_start:
                    hdr = header_refs.get(ref)
                    if hdr and hdr[0] == mapped and quote in hdr[1]:
                        target_line = mapped
                    elif mapped <= len(new_lines) and citations._line_ref(new_lines[mapped - 1]) == ref and quote in new_lines[mapped - 1]:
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

        if "sectionRef" in src and src.get("scope") != "field":
            sec_str, slot = report_sources._section_at(report_sections, target_line)
            if report_sources._line_ref(sec_str) != src["sectionRef"] or src.get("sectionSlot", slot) != slot:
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
    """Yield (kind, path, raw_bytes, record, header) for all stateful cards (active + closed)."""
    plan_svc = planning.Planning(root)
    okr_svc = okr.KeyResults(root)

    for path, raw, record, header in plan_svc._read_entries("plan"):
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

    for path in people.People(root).paths():
        raw = path.read_bytes()
        try:
            record, header = storage._parse_record(path, raw, kinds=("person",))
        except storage.UnmanagedMarkdown:
            continue
        yield "person", path, raw, record, header

    for path in storage.iter_markdown_paths(root, folders=("People/Groups",)):
        raw = path.read_bytes()
        try:
            record, header = storage._parse_record(path, raw, kinds=("team",))
        except storage.UnmanagedMarkdown:
            continue
        yield "team", path, raw, record, header

    owner_file = root / teams._PROFILE
    if owner_file.is_file() and not owner_file.is_symlink():
        raw = owner_file.read_bytes()
        record = {"id": "profile", "type": "owner", "body": raw.decode("utf-8"), "body_start": 1}
        yield "owner", owner_file, raw, record, b""


def _iter_report_candidates(root: Path):
    for path in storage.iter_markdown_paths(root, folders=("Reports",)):
        raw = path.read_bytes()
        try:
            record, header = storage._parse_record(
                path, raw, kinds=("report_issue",), optional_scalars=storage.REPORT_ISSUE_FIELDS
            )
        except storage.UnmanagedMarkdown:
            continue
        yield path, raw, record, header


def _iter_receipt_candidates(root: Path):
    folder = root / "Sources/Processed"
    if not folder.is_dir() or folder.is_symlink():
        return
    for path in sorted(folder.iterdir()):
        if path.name.startswith(".") or path.is_symlink() or not path.is_file():
            continue
        if path.suffix.lower() != ".md" or not _DIGEST_STEM.fullmatch(path.stem):
            continue
        yield path, path.stem, path.read_bytes()


def _iter_archived_tasks(root: Path):
    folder = root / "Archive/Tasks"
    if not folder.is_dir() or folder.is_symlink():
        return
    for path in storage.iter_markdown_paths(root, folders=("Archive/Tasks",)):
        raw = path.read_bytes()
        try:
            record, header = storage._parse_record(
                path, raw, kinds=("task",), optional_scalars=planning.TASK_SCALARS
            )
        except storage.UnmanagedMarkdown:
            continue
        yield path, raw, record, header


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
) -> tuple[bytes, int, dict, dict[str, int], list[dict], dict[tuple[str, int, str], int]]:
    """Compute pure-CommonMark stripped bytes + newly extracted state updates for one card.

    Returns (new_raw, total_removed, extra_state_updates, domain_counts, skipped_items, rebind_map).
    """
    newline = storage.header_newline(header if header else raw)
    max_blocked = blocked_max.get(rel, 0)
    skipped: list[dict] = []
    extra_updates: dict = {}
    extra_counts: dict[str, int] = {}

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

    def _apply_step(cand_body: str, cand_removed: int, first_idx: int | None) -> bool:
        nonlocal new_body, body_removed, first_applied_line
        if cand_removed <= 0 or cand_body == new_body:
            return False
        first_file_line = record["body_start"] + (first_idx or 0)
        if max_blocked and first_file_line <= max_blocked:
            skipped.append({
                "path": rel, "reason": "cited_line", "markers": cand_removed,
                "firstRemovedLine": first_file_line, "maxCitedLine": max_blocked,
            })
            return False
        new_body = cand_body
        body_removed += cand_removed
        if first_applied_line is None or first_file_line < first_applied_line:
            first_applied_line = first_file_line
        return True

    # Step A: existing structured history/weight/readiness domains
    cand_body, cand_body_removed, first_removed = _strip_domains_from_body(
        new_body, available_domains, newline, kind=kind
    )
    _apply_step(cand_body, cand_body_removed, first_removed)

    # Step B: Projects/ & Directions/ pure-CommonMark entries + historyArchives pointers
    merged_entries = updates.get("entries", existing.get("entries"))
    if kind in ("project", "direction"):
        if state_migrate_clean.has_project_entry_markers(new_body):
            c_body, c_entries, c_rem, c_idx = state_migrate_clean.strip_project_or_direction_entries(
                root, path, record, new_body, merged_entries, newline
            )
            if _apply_step(c_body, c_rem, c_idx):
                if c_entries is not None:
                    merged_entries = c_entries
                    extra_updates["entries"] = c_entries
                extra_counts["entries"] = extra_counts.get("entries", 0) + c_rem
        if archive_reader.POINTER in new_body:
            c_body, c_ptrs, c_rem, c_idx = state_migrate_clean.extract_and_strip_history_pointers(
                root, record, new_body, updates.get("historyArchives", existing.get("historyArchives")), newline
            )
            if _apply_step(c_body, c_rem, c_idx):
                if c_ptrs is not None:
                    extra_updates["historyArchives"] = c_ptrs
                extra_counts["historyArchives"] = extra_counts.get("historyArchives", 0) + c_rem

    # Step C: Gantt entries (Plans/, Objectives/, KeyResults/, Tasks/, GanttGroups/)
    if kind in ("plan", "objective", "key_result", "task", "gantt_group"):
        if state_migrate_clean.has_gantt_entry_markers(new_body):
            c_body, c_gantt, c_rem, c_idx = state_migrate_clean.extract_and_strip_gantt_entries(
                root, path, kind, record, new_body,
                updates.get("ganttEntries", existing.get("ganttEntries")), newline,
            )
            if _apply_step(c_body, c_rem, c_idx):
                if c_gantt is not None:
                    extra_updates["ganttEntries"] = c_gantt
                extra_counts["ganttEntries"] = extra_counts.get("ganttEntries", 0) + c_rem

    # Step D: Group B link sections (Plans/, Plans/OKR/, Tasks/, People/Groups/, Settings/Owner.md)
    if kind in ("plan", "key_result", "task", "team", "owner"):
        if state_migrate_clean.has_link_section_markers(kind, new_body):
            combined_existing = {**existing, **updates, **extra_updates}
            c_body, c_link_upd, c_rem, c_idx = state_migrate_clean.extract_and_strip_link_sections(
                root, path, kind, record, new_body, combined_existing, newline
            )
            if _apply_step(c_body, c_rem, c_idx):
                extra_updates.update(c_link_upd)
                extra_counts["linkSections"] = extra_counts.get("linkSections", 0) + c_rem

    # Step E: Closed plan snapshots
    if kind == "plan" and state_migrate_clean.has_closed_plan_markers(new_body):
        combined_existing = {**existing, **updates, **extra_updates}
        c_body, c_snap_upd, c_rem, c_idx = state_migrate_clean.extract_and_strip_closed_plan(
            root, path, record, new_body, combined_existing, newline
        )
        if _apply_step(c_body, c_rem, c_idx):
            extra_updates.update(c_snap_upd)
            extra_counts["closedSnapshots"] = extra_counts.get("closedSnapshots", 0) + c_rem

    # Step F: People/ cards
    if kind == "person" and state_migrate_clean.has_person_fact_markers(new_body):
        combined_existing = {**existing, **updates, **extra_updates}
        c_body, c_facts, c_rem, c_idx = state_migrate_clean.extract_and_strip_person(
            root, path, record, new_body, combined_existing, newline
        )
        if _apply_step(c_body, c_rem, c_idx):
            if c_facts is not None:
                extra_updates["facts"] = c_facts
            extra_counts["personFacts"] = extra_counts.get("personFacts", 0) + c_rem

    total_removed = header_removed + body_removed
    if total_removed <= 0:
        return raw, 0, {}, {}, skipped, {}

    new_raw = new_header + new_body.encode("utf-8")
    if new_raw == raw:
        return raw, 0, {}, {}, skipped, {}

    ok, rmap = _try_rebind(new_raw, first_applied_line or 1, merged_entries)
    if not ok:
        max_state_line = max((s["line"] for s in state_refs), default=0)
        skipped.append({
            "path": rel, "reason": "cited_line", "markers": total_removed,
            "firstRemovedLine": first_applied_line or 1, "maxCitedLine": max(max_blocked, max_state_line),
        })
        return raw, 0, {}, {}, skipped, {}

    _parse_validated_card(path, new_raw, kind, root=root, effective_entries=merged_entries)
    return new_raw, total_removed, extra_updates, extra_counts, skipped, rmap


def _upsert_state_cache(
    state_cache: dict[tuple[str, str], list],
    root: Path,
    kind: str,
    entity_id: str,
    updates: dict,
):
    if not updates:
        return
    key = (kind, entity_id)
    cached = state_cache.get(key)
    if cached is None:
        s_path = state_store.state_path(root, kind, entity_id)
        payload = {"schema_version": state_store.SCHEMA_VERSION, "kind": kind, "id": entity_id, **updates}
        state_cache[key] = [s_path, None, payload, True]
    else:
        for k, v in updates.items():
            if cached[2].get(k) != v:
                cached[2][k] = v
                cached[3] = True


def _is_strip_eligible(kind: str, record: dict, available_domains: set[str]) -> bool:
    body = record["body"]
    if available_domains:
        return True
    if kind == "key_result" and okr._HISTORY_START in body:
        return True
    if kind in ("project", "direction") and (
        state_migrate_clean.has_project_entry_markers(body) or archive_reader.POINTER in body
    ):
        return True
    if kind in ("plan", "objective", "key_result", "task", "gantt_group") and state_migrate_clean.has_gantt_entry_markers(body):
        return True
    if kind in ("plan", "key_result", "task", "team", "owner") and state_migrate_clean.has_link_section_markers(kind, body):
        return True
    if kind == "plan" and state_migrate_clean.has_closed_plan_markers(body):
        return True
    if kind == "person" and state_migrate_clean.has_person_fact_markers(body):
        return True
    return False


def migrate_state(
    root: Path,
    *,
    apply: bool = False,
    strip_markdown: bool = False,
    rebind_citations: bool = True,
) -> dict:
    """Migrate all legacy HTML-comment metadata into Settings/State/ and Archive/State/ JSON files.

    - apply=False: dry-run preview without modifying any files.
    - apply=True: writes canonical JSON files under Settings/State/ (and Archive/State/) idempotently.
    - strip_markdown=True (with apply=True): removes all migrated engine HTML comments from
      active & archived Markdown files so the vault is 100% pure CommonMark.
    - rebind_citations=True (default): atomically rebinds line numbers inside Settings/State/
      (including Reports/ sources + v2 finalized_hash re-seal) when stripping shifts cited lines.
    """
    if type(apply) is not bool or type(strip_markdown) is not bool or type(rebind_citations) is not bool:
        raise ValueError("Параметры apply, strip_markdown и rebind_citations должны быть логическими значениями.")
    root = Path(root).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Хранилище не найдено: {root}")

    lock = storage._write_lock(root) if apply else storage._vault_lock(root, write=False)
    with lock:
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
        archive_state_writes: list[tuple[Path, bytes | None, bytes]] = []

        # 1. Core + Group B + People + Closed Plans candidates
        for kind, path, raw, record, header in _iter_candidates(root):
            rel = path.relative_to(root).as_posix()
            key = (kind, record["id"])
            cached = state_cache.get(key)
            existing = cached[2] if cached is not None else {}
            updates, counts = _extract_legacy_domains(kind, rel, header, record, existing)
            # When strip_markdown=False, still extract clean-domain state for dry-run / state-only mode.
            if not strip_markdown:
                newline = storage.header_newline(header if header else raw)
                if kind in ("project", "direction") and archive_reader.POINTER in record["body"] and "historyArchives" not in existing:
                    _, ptrs, ptr_cnt, _ = state_migrate_clean.extract_and_strip_history_pointers(
                        root, record, record["body"], None, newline
                    )
                    if ptrs is not None and ptr_cnt:
                        updates["historyArchives"] = ptrs
                        counts["historyArchives"] = ptr_cnt
                if kind in ("plan", "objective", "key_result", "task", "gantt_group") and state_migrate_clean.has_gantt_entry_markers(record["body"]) and "ganttEntries" not in existing:
                    _, g_entries, g_cnt, _ = state_migrate_clean.extract_and_strip_gantt_entries(
                        root, path, kind, record, record["body"], None, newline
                    )
                    if g_entries is not None and g_cnt:
                        updates["ganttEntries"] = g_entries
                        counts["ganttEntries"] = g_cnt
                if kind in ("plan", "key_result", "task", "team", "owner") and state_migrate_clean.has_link_section_markers(kind, record["body"]):
                    _, l_upd, l_cnt, _ = state_migrate_clean.extract_and_strip_link_sections(
                        root, path, kind, record, record["body"], {**existing, **updates}, newline
                    )
                    new_l = {k: v for k, v in l_upd.items() if k not in existing}
                    if new_l and l_cnt:
                        updates.update(new_l)
                        counts["linkSections"] = l_cnt
                if kind == "plan" and state_migrate_clean.has_closed_plan_markers(record["body"]) and "closedSnapshot" not in existing:
                    _, s_upd, s_cnt, _ = state_migrate_clean.extract_and_strip_closed_plan(
                        root, path, record, record["body"], {**existing, **updates}, newline
                    )
                    if s_upd and s_cnt:
                        updates.update(s_upd)
                        counts["closedSnapshots"] = s_cnt
                if kind == "person" and state_migrate_clean.has_person_fact_markers(record["body"]) and "facts" not in existing:
                    _, p_facts, p_cnt, _ = state_migrate_clean.extract_and_strip_person(
                        root, path, record, record["body"], {**existing, **updates}, newline
                    )
                    if p_facts is not None and p_cnt:
                        updates["facts"] = p_facts
                        counts["personFacts"] = p_cnt
            if updates:
                migrated_keys.add(key)
                for domain, count in counts.items():
                    domain_markers[domain] += count
                _upsert_state_cache(state_cache, root, kind, record["id"], updates)
            candidates.append((kind, path, rel, raw, record, header, existing, updates))

        # 2. Reports/ candidates (extract sources into state_cache upfront so they participate in citation rebinding!)
        report_candidates: list[tuple[Path, str, bytes, dict, bytes, list[dict], bool, int]] = []
        clean_final_reports: dict[str, tuple[Path, bytes, dict, bytes]] = {}
        for path, raw, record, header in _iter_report_candidates(root):
            rel = path.relative_to(root).as_posix()
            rid = record["id"]
            if state_migrate_clean.has_report_markers(record["body"]):
                saved_sources, was_verified, marker_cnt = state_migrate_clean.inspect_legacy_report(root, record)
                key = ("report_issue", rid)
                cached = state_cache.get(key)
                if cached is None or "sources" not in cached[2] or cached[2].get("sources") != saved_sources:
                    _upsert_state_cache(state_cache, root, "report_issue", rid, {"sources": copy.deepcopy(saved_sources)})
                migrated_keys.add(key)
                domain_markers["reportSources"] += marker_cnt
                report_candidates.append((path, rel, raw, record, header, saved_sources, was_verified, marker_cnt))
            elif (
                record.get("editorial_status") == "final"
                and reports._approval_state(record, root=root) == "verified"
            ):
                clean_final_reports[rid] = (path, raw, record, header)

        # 3. Sources/Processed/ receipt candidates
        receipt_ops: list[tuple[str, Path, bytes, bytes, int]] = []
        for path, digest, raw in _iter_receipt_candidates(root):
            key = ("receipt", digest)
            cached = state_cache.get(key)
            existing = cached[2] if cached is not None else {}
            res = state_migrate_clean.extract_and_strip_receipt(root, digest, raw, existing)
            if res is None:
                continue
            new_raw, r_updates, r_cnt = res
            if r_updates:
                _upsert_state_cache(state_cache, root, "receipt", digest, r_updates)
            migrated_keys.add(key)
            domain_markers["receipts"] += r_cnt
            if strip_markdown and new_raw != raw:
                receipt_ops.append((path.relative_to(root).as_posix(), path, raw, new_raw, r_cnt))

        # 4. Archived tasks (Archive/Tasks/**/*.md -> Archive/State/tasks/<id>.json)
        archived_task_ops: list[tuple[str, Path, bytes, bytes, int]] = []
        for path, raw, record, header in _iter_archived_tasks(root):
            rel = path.relative_to(root).as_posix()
            tid = record["id"]
            existing_arc = state_store.read_archive_state(root, "task", tid) or {}
            t_updates, t_counts = _extract_legacy_domains("task", rel, header, record, existing_arc)
            newline = storage.header_newline(header)
            cur_body = record["body"]
            removed_total = 0
            avail = set(existing_arc.keys()) | set(t_updates.keys())
            if strip_markdown and avail:
                c_body, c_rem, _ = _strip_domains_from_body(cur_body, avail, newline, kind="task")
                if c_rem > 0:
                    cur_body = c_body
                    removed_total += c_rem
            if state_migrate_clean.has_gantt_entry_markers(cur_body):
                c_body, g_entries, g_cnt, _ = state_migrate_clean.extract_and_strip_gantt_entries(
                    root, path, "task", record, cur_body, existing_arc.get("ganttEntries"), newline
                )
                if g_cnt > 0:
                    if g_entries is not None:
                        t_updates["ganttEntries"] = g_entries
                    t_counts["ganttEntries"] = t_counts.get("ganttEntries", 0) + g_cnt
                    if strip_markdown:
                        cur_body = c_body
                        removed_total += g_cnt
            if state_migrate_clean.has_link_section_markers("task", cur_body):
                c_body, l_upd, l_cnt, _ = state_migrate_clean.extract_and_strip_link_sections(
                    root, path, "task", record, cur_body, {**existing_arc, **t_updates}, newline
                )
                if l_cnt > 0:
                    t_updates.update(l_upd)
                    t_counts["linkSections"] = t_counts.get("linkSections", 0) + l_cnt
                    if strip_markdown:
                        cur_body = c_body
                        removed_total += l_cnt
            if t_updates:
                migrated_keys.add(("archived_task", tid))
                for d, c in t_counts.items():
                    domain_markers[d] += c
                a_path, a_before, a_after = state_store.prepare_archive_state(root, "task", tid, t_updates)
                if a_after != a_before:
                    archive_state_writes.append((a_path, a_before, a_after))
            if strip_markdown and removed_total > 0:
                new_raw = header + cur_body.encode("utf-8")
                if new_raw != raw:
                    archived_task_ops.append((rel, path, raw, new_raw, removed_total))

        strip_ops: list[tuple[str, Path, bytes, bytes, int]] = []
        strip_skipped: list[dict] = []
        stripped_files = 0
        stripped_markers = 0
        citations_rebound = 0

        # 5. Pre-plan History archives (Archive/ProjectHistory/ & Archive/DirectionHistory/)
        #    We commit an owner's archive-history migrations ONLY if that owner card is not skipped!
        planned_archive_by_owner: dict[tuple[str, str], tuple[list, list, dict, list[dict], int]] = {}
        if strip_markdown:
            for kind, path, rel, raw, record, header, existing, updates in candidates:
                if kind not in ("project", "direction"):
                    continue
                ptrs = archive_reader.pointers(record, root=root)
                if not ptrs:
                    continue
                owner_arc_ops = []
                owner_arc_states = []
                owner_rebinds = {}
                updated_ptr_map: dict[str, dict] = {}
                owner_arc_markers = 0
                for arc_rel, ptr in ptrs.items():
                    arc_res = state_migrate_clean.migrate_one_archive_history(root, path, record, arc_rel, ptr)
                    if arc_res is None:
                        continue
                    old_md, new_md, new_ptr, arc_st, old_to_new, m_cnt = arc_res
                    owner_arc_ops.append((arc_rel, storage._inside(root, arc_rel), old_md, new_md, m_cnt))
                    if arc_st["after"] != arc_st["before"]:
                        owner_arc_states.append((arc_st["path"], arc_st["before"], arc_st["after"]))
                    updated_ptr_map[arc_rel] = new_ptr
                    owner_rebinds[arc_rel] = (old_md, new_md, old_to_new, new_ptr)
                    owner_arc_markers += m_cnt
                if updated_ptr_map:
                    final_ptr_list = [updated_ptr_map.get(r, p) for r, p in ptrs.items()]
                    planned_archive_by_owner[(kind, record["id"])] = (
                        owner_arc_ops, owner_arc_states, owner_rebinds, final_ptr_list, owner_arc_markers
                    )

        if strip_markdown:
            # Build list of all Settings/State/ citation dicts grouped by target relative path
            # (excluding receipt journals whose step.line refers to Sources/Originals/, and closedSnapshot).
            state_refs_by_target: dict[str, list[dict]] = {}
            state_cited_max: dict[str, int] = {}
            for (s_kind, _), (_, _, payload, _) in state_cache.items():
                if s_kind == "receipt":
                    continue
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
                cached = state_cache.get((kind, record["id"]))
                eff_existing = cached[2] if cached is not None else existing
                available_domains = (set(eff_existing.keys()) | set(updates.keys())) & set(_ALL_DOMAINS)
                if _is_strip_eligible(kind, record, available_domains):
                    eligible.append((kind, path, rel, raw, record, header, eff_existing, updates, available_domains))

            # Seed optimistic overrides with ALL stripped Markdown files so migrated legacy
            # comments (Reports/, Sources/Processed/, Archive/*, Tasks/, Plans/, etc.) do not falsely block other cards!
            proposed_overrides: dict[str, bytes] = {}
            for path, rel, raw, record, header, saved_sources, was_verified, _ in report_candidates:
                opt_rep, _ = state_migrate_clean.render_clean_report(
                    root, path, record, header, saved_sources, was_verified
                )
                proposed_overrides[rel] = opt_rep
            for rel, _, _, new_raw, _ in (*receipt_ops, *archived_task_ops):
                proposed_overrides[rel] = new_raw
            for owner_arc_ops, _, _, _, _ in planned_archive_by_owner.values():
                for rel, _, _, new_raw, _ in owner_arc_ops:
                    proposed_overrides[rel] = new_raw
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
                    new_raw, total_removed, extra_upd, extra_cnts, skipped, rmap = _evaluate_strip_candidate(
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
                    final_results.append((item, new_raw, total_removed, extra_upd, extra_cnts, skipped, rmap))

                if not changed_overrides:
                    break

            combined_rebind_map: dict[tuple[str, int, str], int] = {}
            skipped_paths: set[str] = set()
            for item, new_raw, total_removed, extra_upd, extra_cnts, skipped, rmap in final_results:
                kind, path, rel, raw, record, header, existing, updates, _ = item
                strip_skipped.extend(skipped)
                if skipped:
                    skipped_paths.add(rel)
                if total_removed > 0 and new_raw != raw:
                    strip_ops.append((rel, path, raw, new_raw, total_removed))
                    stripped_files += 1
                    stripped_markers += total_removed
                    combined_rebind_map.update(rmap)
                    if extra_upd:
                        key = (kind, record["id"])
                        migrated_keys.add(key)
                        _upsert_state_cache(state_cache, root, kind, record["id"], extra_upd)
                    for d, c in extra_cnts.items():
                        domain_markers[d] += c

            # Now commit planned history-archive migrations ONLY for owners whose card was NOT skipped!
            archive_history_ops: list[tuple[str, Path, bytes, bytes, int]] = []
            archive_history_rebinds: dict[str, tuple[bytes, bytes, dict[int, int], dict]] = {}
            owner_paths_by_key = {(k, r["id"]): rel for k, _, rel, _, r, _, _, _ in candidates if k in ("project", "direction")}
            for owner_key, (o_ops, o_states, o_rebinds, final_ptr_list, o_markers) in planned_archive_by_owner.items():
                if owner_paths_by_key.get(owner_key) in skipped_paths:
                    continue
                archive_history_ops.extend(o_ops)
                archive_state_writes.extend(o_states)
                archive_history_rebinds.update(o_rebinds)
                _upsert_state_cache(state_cache, root, owner_key[0], owner_key[1], {"historyArchives": final_ptr_list})
                for arc_rel in o_rebinds:
                    migrated_keys.add(("archive_history", arc_rel))
                domain_markers["historyArchives"] += o_markers

            # Include verified archive-history line shifts in combined_rebind_map!
            if rebind_citations and archive_history_rebinds:
                for arc_rel, (_, new_md, old_to_new, _) in archive_history_rebinds.items():
                    arc_refs = state_refs_by_target.get(arc_rel, [])
                    for src in arc_refs:
                        old_ln = src["line"]
                        new_ln = old_to_new.get(old_ln)
                        if new_ln is not None and new_ln != old_ln:
                            combined_rebind_map[(arc_rel, old_ln, src.get("ref"))] = new_ln

            # Add receipts, archived tasks, and history archives to strip_ops
            for op in (*receipt_ops, *archived_task_ops, *archive_history_ops):
                strip_ops.append(op)
                stripped_files += 1
                stripped_markers += op[4]

            # Apply citation rebinds across ALL Settings/State/ files (excluding receipt journals)
            rebound_report_ids: set[str] = set()
            if combined_rebind_map:
                for (s_kind, s_id), entry in state_cache.items():
                    if s_kind == "receipt":
                        continue
                    refs = []
                    _collect_state_citation_dicts(entry[2], refs)
                    for ref in refs:
                        old_ln = ref["line"]
                        r_key = (ref["path"], old_ln, ref.get("ref"))
                        new_line = combined_rebind_map.get(r_key)
                        if new_line is not None and new_line != old_ln:
                            ref["line"] = new_line
                            if isinstance(ref.get("href"), str) and f"line={old_ln}&" in ref["href"]:
                                ref["href"] = ref["href"].replace(f"line={old_ln}&", f"line={new_line}&", 1)
                            entry[3] = True
                            citations_rebound += 1
                            if s_kind == "report_issue":
                                rebound_report_ids.add(s_id)

            # Render final clean Reports/*.md AFTER rebinds so visible links & v2 finalized_hash are 100% consistent!
            handled_reports: set[str] = set()
            for path, rel, raw, record, header, _, was_verified, _ in report_candidates:
                rid = record["id"]
                handled_reports.add(rid)
                final_sources = state_cache[("report_issue", rid)][2].get("sources", [])
                new_rep_raw, rep_removed = state_migrate_clean.render_clean_report(
                    root, path, record, header, final_sources, was_verified
                )
                if new_rep_raw != raw:
                    strip_ops.append((rel, path, raw, new_rep_raw, rep_removed))
                    stripped_files += 1
                    stripped_markers += rep_removed

            # Re-seal any already-clean verified-final report whose State sources were rebound!
            for rid in sorted(rebound_report_ids - handled_reports):
                info = clean_final_reports.get(rid)
                if info is None:
                    continue
                path, raw, record, header = info
                final_sources = state_cache[("report_issue", rid)][2].get("sources", [])
                new_rep_raw, _ = state_migrate_clean.render_clean_report(
                    root, path, record, header, final_sources, True
                )
                if new_rep_raw != raw:
                    strip_ops.append((path.relative_to(root).as_posix(), path, raw, new_rep_raw, 0))

        dirty_states = [(k, v) for k, v in state_cache.items() if v[3]]
        total_state_writes = len(dirty_states) + len(archive_state_writes)
        if apply and (dirty_states or archive_state_writes or strip_ops):
            tx_changes = []
            for (s_kind, s_id), (s_path, before_bytes, payload, _) in dirty_states:
                after_bytes = state_store.serialize(s_kind, s_id, payload)
                if after_bytes != before_bytes:
                    tx_changes.append((s_path, before_bytes, after_bytes))
            for a_path, a_before, a_after in archive_state_writes:
                if a_after != a_before:
                    tx_changes.append((a_path, a_before, a_after))
            for _, path, before, after, _ in strip_ops:
                if after != before:
                    tx_changes.append((path, before, after))
            if tx_changes:
                storage.publish_transaction(root, tx_changes)

        return {
            "apply": apply,
            "stripMarkdown": strip_markdown,
            "rebindCitations": rebind_citations,
            "stateFilesToWrite": total_state_writes,
            "stateFilesWritten": total_state_writes if apply else 0,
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
