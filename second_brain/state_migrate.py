"""Migrate legacy Markdown HTML-comment state into canonical Settings/State/ JSON files."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re

from . import cycles, gantt, gantt_group_cards, okr, okr_progress, plan_scope, plan_tree, planning, state_store, storage
from .markdown_sections import fenced_lines, has_marker


_MANAGED_HEADINGS = {
    "parents": "## Вложенность работ",
    "scopeHistory": "## Участие строк в плане",
    "weights": "## Веса связей",
    "readiness": "## История готовности",
    "ganttHistory": "## История Ганта",
}

_JSON_COMMENT_RE = re.compile(r"<!--\s*(?:okr-source|okr-criterion|task-readiness|brain-schedule|brain-project-entry|brain-gantt|report-source|brain-fact|second-brain)[^:]*:\s*(\{.*\})\s*-->")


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


def _strip_domains_from_body(body: str, domains: set[str], newline: str) -> tuple[str, int, int | None]:
    """Remove only migrated managed marker lines and now-empty managed headings.

    Returns (new_body, removed_marker_count, first_modified_body_index_0based_or_None).
    """
    lines = body.splitlines(keepends=True)
    fenced, _ = fenced_lines(lines, comments=True)
    fenced_plain, _ = fenced_lines(lines, comments=False)
    remove_indices: set[int] = set()
    for index, line in enumerate(lines):
        if "parents" in domains and index not in fenced and line.startswith("- ") and has_marker(line, plan_tree._PARENT):
            remove_indices.add(index)
        elif "scopeHistory" in domains and index not in fenced_plain and line.startswith("- ") and plan_scope._MARKER in line:
            remove_indices.add(index)
        elif "weights" in domains and index not in fenced and has_marker(line, okr_progress._WEIGHT):
            remove_indices.add(index)
        elif "readiness" in domains and index not in fenced and has_marker(line, okr_progress._READING):
            remove_indices.add(index)
        elif "ganttHistory" in domains and index not in fenced_plain and line.startswith(gantt._CHANGE):
            remove_indices.add(index)
    if not remove_indices:
        return body, 0, None

    kept = [(i, line) for i, line in enumerate(lines) if i not in remove_indices]
    kept_texts = [line for _, line in kept]
    target_headings = {_MANAGED_HEADINGS[d] for d in domains if d in _MANAGED_HEADINGS}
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
    return result, len(remove_indices), first_removed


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


def _extract_legacy_domains(kind: str, record: dict, existing_state: dict) -> tuple[dict, dict[str, int]]:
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

    if kind == "key_result":
        if "weights" not in existing_state and okr_progress._WEIGHT in body:
            weights = okr_progress._legacy_weights(record)
            if weights:
                updates["weights"] = okr_progress._weights_to_state(weights)
                counts["weights"] = len(weights)

    if kind == "task":
        if "readiness" not in existing_state and okr_progress._READING in body:
            readings = okr_progress._legacy_readings(record)
            if readings:
                updates["readiness"] = [okr_progress._reading_to_state(r) for r in readings]
                counts["readiness"] = len(readings)

    if "ganttHistory" not in existing_state and gantt._CHANGE in body:
        changes = gantt._changes(body.splitlines())
        if changes:
            updates["ganttHistory"] = changes
            counts["ganttHistory"] = len(changes)

    return updates, counts


def migrate_state(root: Path, *, apply: bool = False, strip_markdown: bool = False) -> dict:
    """Migrate legacy HTML-comment metadata into Settings/State/ JSON files.

    - apply=False: dry-run preview without modifying any files.
    - apply=True: writes canonical JSON files under Settings/State/ idempotently.
    - strip_markdown=True (with apply=True): removes migrated comment rows and empty
      managed sections from Markdown files unless the file is cited elsewhere.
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
        domain_markers: dict[str, int] = {
            "parents": 0, "scopeHistory": 0, "weights": 0, "readiness": 0, "ganttHistory": 0,
        }
        migrated_entities = 0
        stripped_files = 0
        stripped_markers = 0

        for kind, path, raw, record, header in _iter_candidates(root):
            rel = path.relative_to(root).as_posix()
            existing = state_store.read_state(root, kind, record["id"]) or {}
            updates, counts = _extract_legacy_domains(kind, record, existing)
            if updates:
                migrated_entities += 1
                for domain, count in counts.items():
                    domain_markers[domain] += count
                state_writes.append((kind, record["id"], path, updates, counts))

            if strip_markdown:
                available_domains = set(existing.keys()) | set(updates.keys())
                available_domains &= set(_MANAGED_HEADINGS.keys())
                if available_domains:
                    newline = storage.header_newline(header)
                    new_body, removed, first_removed = _strip_domains_from_body(record["body"], available_domains, newline)
                    if removed > 0:
                        first_file_line = record["body_start"] + (first_removed or 0)
                        max_cited = cited_max.get(rel, 0)
                        if max_cited and first_file_line <= max_cited:
                            strip_skipped.append({
                                "path": rel, "reason": "cited_line", "markers": removed,
                                "firstRemovedLine": first_file_line, "maxCitedLine": max_cited,
                            })
                        else:
                            new_raw = header + new_body.encode("utf-8")
                            if kind == "key_result":
                                okr._parse_key_result(path, new_raw)
                            else:
                                opt = (
                                    planning.TASK_SCALARS if kind == "task"
                                    else (cycles.CYCLE_SEAL,) if kind == "plan"
                                    else ("plan_id",) if kind == "objective"
                                    else gantt_group_cards.GROUP_FIELDS
                                )
                                storage._parse_record(path, new_raw, kinds=(kind,), optional_scalars=opt)
                            strip_ops.append((rel, path, raw, new_raw, removed))
                            stripped_files += 1
                            stripped_markers += removed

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
