"""Migrate legacy Markdown HTML-comment state into canonical Settings/State/ JSON files."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re

from . import (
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
from .markdown_sections import fenced_lines, has_marker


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


def _cited_max_lines(root: Path) -> dict[str, int]:
    """Map each cited relative path to the highest 1-based line number cited anywhere in the vault."""
    cited: dict[str, int] = {}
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
                try:
                    text = path.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                if '"line"' not in text or '"path"' not in text:
                    continue
                for line in text.splitlines():
                    if '"line"' not in line or '"path"' not in line or "<!--" not in line:
                        continue
                    for match in _JSON_COMMENT_RE.finditer(line):
                        try:
                            payload = json.loads(match.group(1))
                        except ValueError:
                            continue
                        _record_citations(payload, cited)
    for _, state_path in state_store.iter_state_files(root):
        try:
            payload = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        _record_citations(payload, cited)
    return cited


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


def migrate_state(root: Path, *, apply: bool = False, strip_markdown: bool = False) -> dict:
    """Migrate legacy HTML-comment metadata into Settings/State/ JSON files.

    - apply=False: dry-run preview without modifying any files.
    - apply=True: writes canonical JSON files under Settings/State/ idempotently.
    - strip_markdown=True (with apply=True): removes migrated comment rows, empty
      managed wrappers, and empty managed sections from Markdown unless a removed
      or shifted line is cited elsewhere.
    """
    if type(apply) is not bool or type(strip_markdown) is not bool:
        raise ValueError("Параметры apply и strip_markdown должны быть логическими значениями.")
    root = Path(root).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Хранилище не найдено: {root}")

    lock = storage._write_lock(root) if apply else storage._vault_lock(root, write=False)
    with lock:
        cited_max = _cited_max_lines(root) if strip_markdown else {}
        state_writes: list[tuple[str, str, Path, dict, dict[str, int]]] = []
        strip_ops: list[tuple[str, Path, bytes, bytes, int]] = []
        strip_skipped: list[dict] = []
        domain_markers: dict[str, int] = dict.fromkeys(_ALL_DOMAINS, 0)
        migrated_entities = 0
        stripped_files = 0
        stripped_markers = 0

        for kind, path, raw, record, header in _iter_candidates(root):
            rel = path.relative_to(root).as_posix()
            existing = state_store.read_state(root, kind, record["id"]) or {}
            updates, counts = _extract_legacy_domains(kind, rel, header, record, existing)
            if updates:
                migrated_entities += 1
                for domain, count in counts.items():
                    domain_markers[domain] += count
                state_writes.append((kind, record["id"], path, updates, counts))

            if strip_markdown:
                available_domains = (set(existing.keys()) | set(updates.keys())) & set(_ALL_DOMAINS)
                has_legacy_entries = kind in ("project", "direction") and project_updates._ENTRY in record["body"]
                if available_domains or has_legacy_entries or (kind == "key_result" and okr._HISTORY_START in record["body"]):
                    newline = storage.header_newline(header)
                    max_cited = cited_max.get(rel, 0)

                    new_header = header
                    header_removed = 0
                    if kind in ("project", "direction") and "appliedInboxEvents" in available_domains:
                        cand_header, cand_removed, first_header_line = _strip_inbox_markers_from_header(header)
                        if cand_removed > 0 and cand_header != header:
                            if max_cited and first_header_line is not None and first_header_line <= max_cited:
                                strip_skipped.append({
                                    "path": rel, "reason": "cited_line", "markers": cand_removed,
                                    "firstRemovedLine": first_header_line, "maxCitedLine": max_cited,
                                })
                            else:
                                new_header = cand_header
                                header_removed = cand_removed

                    new_body = record["body"]
                    body_removed = 0
                    cand_body, cand_body_removed, first_removed = _strip_domains_from_body(
                        record["body"], available_domains, newline, kind=kind
                    )
                    if cand_body_removed > 0 and cand_body != record["body"]:
                        first_file_line = record["body_start"] + (first_removed or 0)
                        if max_cited and first_file_line <= max_cited:
                            strip_skipped.append({
                                "path": rel, "reason": "cited_line", "markers": cand_body_removed,
                                "firstRemovedLine": first_file_line, "maxCitedLine": max_cited,
                            })
                        else:
                            new_body = cand_body
                            body_removed = cand_body_removed

                    if has_legacy_entries and project_updates._ENTRY in new_body:
                        compacted_body, merged_entries, converted_count, first_legacy_idx = _convert_legacy_entries(
                            record, new_body, existing.get("entries"), newline
                        )
                        if converted_count > 0 and merged_entries is not None:
                            first_file_line = record["body_start"] + (first_legacy_idx or 0)
                            if max_cited and first_file_line <= max_cited:
                                strip_skipped.append({
                                    "path": rel, "reason": "cited_line", "markers": converted_count,
                                    "firstRemovedLine": first_file_line, "maxCitedLine": max_cited,
                                })
                            else:
                                new_body = compacted_body
                                body_removed += converted_count
                                domain_markers["entries"] += converted_count
                                if not updates:
                                    migrated_entities += 1
                                    updates = {"entries": merged_entries}
                                    counts = {"entries": converted_count}
                                    state_writes.append((kind, record["id"], path, updates, counts))
                                else:
                                    updates["entries"] = merged_entries
                                    counts["entries"] = converted_count

                    total_removed = header_removed + body_removed
                    if total_removed > 0:
                        new_raw = new_header + new_body.encode("utf-8")
                        if new_raw != raw:
                            if kind == "key_result":
                                okr._parse_key_result(path, new_raw)
                            elif kind in ("project", "direction"):
                                parsed, _ = storage._parse_record(path, new_raw, kinds=(kind,))
                                effective_entries = updates.get("entries", existing.get("entries"))
                                project_updates._layout(parsed, strict=True, root=root, state_entries=effective_entries)
                            else:
                                opt = (
                                    planning.TASK_SCALARS if kind == "task"
                                    else (cycles.CYCLE_SEAL,) if kind == "plan"
                                    else ("plan_id",) if kind == "objective"
                                    else gantt_group_cards.GROUP_FIELDS
                                )
                                storage._parse_record(path, new_raw, kinds=(kind,), optional_scalars=opt)
                            strip_ops.append((rel, path, raw, new_raw, total_removed))
                            stripped_files += 1
                            stripped_markers += total_removed

        if apply:
            for kind, entity_id, _, updates, _ in state_writes:
                state_store.write_domains(root, kind, entity_id, updates)
            for _, path, before, after, _ in strip_ops:
                storage.replace_bytes(path, before, after)

        return {
            "apply": apply,
            "stripMarkdown": strip_markdown,
            "stateFilesToWrite": len(state_writes),
            "stateFilesWritten": len(state_writes) if apply else 0,
            "entitiesMigrated": migrated_entities,
            "markersByDomain": domain_markers,
            "totalMarkers": sum(domain_markers.values()),
            "markdownFilesToStrip": stripped_files,
            "markdownFilesStripped": stripped_files if apply else 0,
            "markdownMarkersStripped": stripped_markers if apply else 0,
            "markdownMarkersToStrip": stripped_markers,
            "stripSkipped": strip_skipped,
        }
