"""Incoming reference scanning across vault cards, state files, and owner profile."""

from __future__ import annotations

from contextlib import suppress
import json
import os
from pathlib import Path
import re
from typing import Any, Iterator, Mapping
from urllib.parse import unquote

from ...core import state_store, storage
from ...planning import api as cycle_snapshots
from ...planning import api as plan_scope_rules
from ...planning import api as plan_tree_core
from ...core.markdown_sections import fenced_lines
from ...people import api as people_api
from ...reports import api as reports
from ...core.types import Record
from ...core.api import note_references
from .gantt_links import plan_reference_reasons as base_plan_reference_reasons
from .common import (
    ALL_CARD_FOLDERS,
    LINKS_WITH_WIKI,
    NAVIGATION_SOURCES,
    extract_heading,
    iter_md_files,
    locate_card_in_vault,
    match_wiki_target,
    parse_any_card,
    points_to,
    protected_body_lines,
    raw_header_scalars,
    resolve_relative_link,
    split_frontmatter,
    validate_single_line,
    vault_root,
)


_ID_MARKER = re.compile(
    r"<!-- (task|predecessor|member|person|team|owner|project|objective)-id: ([A-Za-z0-9._~%\-]+) -->"
)
_INLINE_CODE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)")
_SOURCE_COMMENTS: dict[str, str] = {
    "<!-- okr-source: ": "single",
    "<!-- okr-criterion: ": "source_nested",
    "<!-- task-readiness: ": "source_nested",
    "<!-- brain-schedule: ": "sources_list",
    "<!-- brain-project-entry: ": "sources_list",
    "<!-- brain-gantt: ": "sources_list",
}


def _comment_json_payload(line: str, prefix: str) -> dict[str, Any] | None:
    if not line.endswith(" -->"):
        return None
    idx = line.rfind(prefix)
    if idx < 0:
        return None
    try:
        parsed = json.loads(line[idx + len(prefix):-4])
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _source_comment_matches(line: str, record_id: str) -> bool:
    for prefix, mode in _SOURCE_COMMENTS.items():
        if prefix not in line:
            continue
        payload = _comment_json_payload(line, prefix)
        if payload is None:
            continue
        if mode == "single" and payload.get("id") == record_id:
            return True
        if mode == "source_nested" and isinstance(payload.get("source"), dict) and payload["source"].get("id") == record_id:
            return True
        if mode == "sources_list" and any(isinstance(s, dict) and s.get("id") == record_id for s in payload.get("sources") or ()):
            return True
    return False


def _extract_card_header_info(
    src_path: Path,
    text: str,
    header_bytes: bytes,
    record: Record | None,
    *,
    is_owner_profile: bool,
) -> tuple[str | None, str, str, Mapping[str, Any]]:
    if is_owner_profile:
        return None, "owner_profile", extract_heading(text) or "Профиль владельца", {}
    if record is not None:
        return record["id"], record["type"], record["title"], record
    header_fields = raw_header_scalars(header_bytes) if header_bytes else {}
    card_id = header_fields.get("id")
    card_type = header_fields.get("type") or "markdown"
    card_title = header_fields.get("title") or extract_heading(text) or src_path.stem
    return card_id, card_type, card_title, header_fields


def _scan_yaml_reasons(header_fields: Mapping[str, Any], record_id: str, reasons: list[str]) -> None:
    for field in ("direction", "project", "objective_id", "plan_id"):
        if header_fields.get(field) == record_id:
            reasons.append(f"YAML {field}")
    if header_fields.get("group_key") in (f"project/{record_id}", f"direction/{record_id}"):
        reasons.append("YAML group_key")


def _scan_plan_markers(
    root: Path,
    record: Record | None,
    body_text: str,
    lines: list[str],
    fenced: set[int],
    record_id: str,
    reasons: list[str],
) -> None:
    matched_parent: bool | None = None
    if record is not None and record["type"] == "plan":
        try:
            parents = plan_tree_core.parent_links(record["body"], root=root, plan_id=record["id"])
            matched_parent = record_id in parents or record_id in parents.values()
        except ValueError:
            matched_parent = None
        if matched_parent is True:
            reasons.append("marker brain-plan-parent")
    if (record is None or record["type"] != "plan" or matched_parent is None) and plan_tree_core.PARENT_MARKER in body_text:
        for index, line in enumerate(lines):
            if index not in fenced and plan_tree_core.PARENT_MARKER in line:
                meta = _comment_json_payload(line, plan_tree_core.PARENT_MARKER)
                if meta and (meta.get("child") == record_id or meta.get("parent") == record_id):
                    reasons.append("marker brain-plan-parent")
                    break

    matched_scope: bool | None = None
    if record is not None and record["type"] == "plan":
        try:
            decisions = plan_scope_rules.last_decisions(record, root=root)
            matched_scope = any(d["id"] == record_id and d["reason"] is not None for d in decisions.values())
        except storage.ConflictError:
            matched_scope = None
        if matched_scope is True:
            reasons.append("marker plan-scope")
    if (record is None or record["type"] != "plan" or matched_scope is None) and plan_scope_rules.SCOPE_MARKER in body_text:
        for index, line in enumerate(lines):
            if index not in fenced and plan_scope_rules.SCOPE_MARKER in line:
                meta = _comment_json_payload(line, plan_scope_rules.SCOPE_MARKER)
                if meta and meta.get("id") == record_id and meta.get("reason") is not None:
                    reasons.append("marker plan-scope")
                    break


def _scan_body_references(
    root: Path,
    src_path: Path,
    body_text: str,
    record: Record | None,
    record_id: str,
    target_rel: str | None,
    target_path: Path | None,
    reasons: list[str],
) -> None:
    if record is not None and record_id in body_text and record_id in note_references(record):
        reasons.append("environment link")
    lines = body_text.splitlines()
    fenced, _ = fenced_lines(lines, comments=False)
    protected = protected_body_lines(lines, fenced=fenced) if target_rel and "[[" in body_text else set()
    wiki_found = False
    in_history = False
    for index, line in enumerate(lines):
        if index in fenced:
            continue
        stripped = line.rstrip("\r\n")
        if stripped == "<!-- people-history -->":
            in_history = True
            continue
        if in_history:
            if stripped == "<!-- /people-history -->":
                in_history = False
            continue

        clean = _INLINE_CODE.sub("", line)
        for marker_match in _ID_MARKER.finditer(clean):
            with suppress(ValueError, UnicodeDecodeError):
                if unquote(marker_match[2], errors="strict") == record_id:
                    reasons.append(f"marker {marker_match[1]}-id")

        if people_api.FACT_MARKER in line:
            fact_meta = _comment_json_payload(line, people_api.FACT_MARKER)
            if fact_meta and fact_meta.get("direction") == record_id:
                reasons.append("fact direction")

        if " <!-- okr-edge-weight: " in line:
            weight_meta = _comment_json_payload(line, " <!-- okr-edge-weight: ")
            if weight_meta and weight_meta.get("id") == record_id:
                reasons.append("marker okr-edge-weight")

        if cycle_snapshots.SNAPSHOT_ROW in line:
            row_meta = _comment_json_payload(line, cycle_snapshots.SNAPSHOT_ROW)
            if row_meta and row_meta.get("id") == record_id:
                reasons.append("closed plan snapshot")

        if _source_comment_matches(line, record_id):
            reasons.append("source citation")

        if target_path is not None and target_rel is not None:
            for link_match in LINKS_WITH_WIKI.finditer(line):
                if link_match.group("ticks") is not None:
                    continue
                if link_match["wiki"]:
                    if (not wiki_found and index not in protected
                            and match_wiki_target(root, src_path.parent, link_match["wiki"], target_rel)):
                        wiki_found = True
                        reasons.append("wiki link")
                    continue
                bracketed = link_match.group("bracketed")
                plain = link_match.group("plain")
                raw_url = (bracketed[1:-1] if bracketed else plain).strip()
                resolved = resolve_relative_link(root, src_path.parent, raw_url)
                if resolved and points_to(root, resolved[0], target_rel, target_path):
                    reasons.append("markdown link")

    _scan_plan_markers(root, record, body_text, lines, fenced, record_id, reasons)


def plan_reference_reasons(state: Mapping[str, Any], identifier: str) -> Iterator[str]:
    """Scan plan state domains including scopeHistory, planOrder, and baselineComposition."""
    yield from base_plan_reference_reasons(state, identifier)
    scope_hist = state.get("scopeHistory")
    if isinstance(scope_hist, list) and any(
        isinstance(entry, Mapping) and entry.get("id") == identifier and entry.get("reason") is not None
        for entry in scope_hist
    ):
        yield "state scopeHistory"
    plan_order = state.get("planOrder")
    if isinstance(plan_order, Mapping):
        obj_order = plan_order.get("objectiveOrder")
        res_order = plan_order.get("resultOrder")
        in_obj = isinstance(obj_order, list) and identifier in obj_order
        in_res = isinstance(res_order, Mapping) and (
            identifier in res_order
            or any(isinstance(ids, list) and identifier in ids for ids in res_order.values())
        )
        if in_obj or in_res:
            yield "state planOrder"
    baseline = state.get("baselineComposition")
    if isinstance(baseline, Mapping):
        objs = baseline.get("objectives")
        if isinstance(objs, Mapping) and (
            identifier in objs
            or any(isinstance(ids, list) and identifier in ids for ids in objs.values())
        ):
            yield "state baselineComposition"


def _scan_state_references(
    root: Path,
    record: Record | None,
    record_id: str,
    *,
    is_owner_profile: bool,
    reasons: list[str],
) -> None:
    if record is not None and record["type"] == "key_result":
        present, raw_weights = state_store.get_domain(root, "key_result", record["id"], "weights")
        if present and isinstance(raw_weights, dict):
            if any(isinstance(raw_weights.get(k), dict) and record_id in raw_weights[k] for k in ("objective", "task")):
                reasons.append("marker okr-edge-weight")

    if record is not None and record["type"] in state_store.BUCKETS:
        state_data = None
        with suppress(storage.ConflictError, ValueError, OSError):
            state_data = state_store.read_state(root, record["type"], record["id"])
        if isinstance(state_data, dict):
            if record["type"] == "plan":
                reasons.extend(plan_reference_reasons(state_data, record_id))
            for single_domain in ("readiness", "measurements", "criteriaEvents"):
                rows = state_data.get(single_domain)
                if isinstance(rows, list):
                    for row in rows:
                        src = row.get("source") if isinstance(row, dict) else None
                        if isinstance(src, dict) and src.get("id") == record_id:
                            reasons.append("source citation")
                            break
            for list_domain, keys in (("ganttHistory", ("sources", "beforeSources")), ("scheduleHistory", ("sources",)), ("dueHistory", ("sources",))):
                entries = state_data.get(list_domain)
                if isinstance(entries, list):
                    found_hist = False
                    for entry in entries:
                        if not isinstance(entry, dict):
                            continue
                        for key in keys:
                            refs = entry.get(key)
                            if isinstance(refs, list) and any(isinstance(s, dict) and s.get("id") == record_id for s in refs):
                                reasons.append("source citation")
                                found_hist = True
                                break
                        if found_hist:
                            break
            brief_entries = state_data.get("briefHistory")
            if isinstance(brief_entries, list):
                for entry in brief_entries:
                    prev = entry.get("before") if isinstance(entry, dict) else None
                    refs = prev.get("sources") if isinstance(prev, dict) else None
                    if isinstance(refs, list) and any(isinstance(s, dict) and s.get("id") == record_id for s in refs):
                        reasons.append("source citation")
                        break
            compact_entries = state_data.get("entries")
            if isinstance(compact_entries, dict):
                for entry in compact_entries.values():
                    refs = entry.get("sources") if isinstance(entry, dict) else None
                    if isinstance(refs, list) and any(isinstance(s, dict) and s.get("id") == record_id for s in refs):
                        reasons.append("source citation")
                        break
            res_entry = state_data.get("resolution")
            if isinstance(res_entry, dict):
                res_src = res_entry.get("source")
                if isinstance(res_src, dict) and res_src.get("id") == record_id:
                    reasons.append("source citation")
            for rel_domain in ("members", "contextProjects", "includedProjects", "predecessors"):
                rel_items = state_data.get(rel_domain)
                if isinstance(rel_items, list) and any(isinstance(it, dict) and it.get("id") == record_id for it in rel_items):
                    reasons.append(f"state {rel_domain}")
    if is_owner_profile:
        owner_state = None
        with suppress(storage.ConflictError, ValueError, OSError):
            owner_state = state_store.read_state(root, "owner", "profile")
        if isinstance(owner_state, dict):
            for key in ("owner", "team"):
                entry = owner_state.get(key)
                if isinstance(entry, dict) and entry.get("id") == record_id:
                    reasons.append(f"state {key}")


def _scan_file_references(
    root: Path,
    src_path: Path,
    record_id: str,
    target_rel: str | None,
    target_path: Path | None,
    *,
    is_owner_profile: bool = False,
) -> dict[str, Any] | None:
    raw = src_path.read_bytes()
    text = raw.removeprefix(storage.BOM_UTF8).decode("utf-8", errors="replace")
    header_bytes, body_bytes = split_frontmatter(raw)
    body_text = body_bytes.decode("utf-8", errors="replace") if header_bytes else text
    record = None if is_owner_profile else parse_any_card(src_path, raw)
    reasons: list[str] = []

    card_id, card_type, card_title, header_fields = _extract_card_header_info(
        src_path, text, header_bytes, record, is_owner_profile=is_owner_profile
    )
    _scan_yaml_reasons(header_fields, record_id, reasons)
    _scan_body_references(root, src_path, body_text, record, record_id, target_rel, target_path, reasons)
    if record is not None and record["type"] == "report_issue":
        try:
            _, sources = reports.issue_content(record, root=root)
        except (ValueError, OSError):
            # A damaged appendix must not silently permit deletion of a possible source.
            reasons.append("report evidence unreadable")
        else:
            if any(ref.get("id") == record_id or (target_rel and ref.get("path") == target_rel) for ref in sources):
                reasons.append("report evidence")
    else:
        _scan_state_references(root, record, record_id, is_owner_profile=is_owner_profile, reasons=reasons)

    if not reasons:
        return None
    return {
        "path": src_path.relative_to(root).as_posix(),
        "id": card_id,
        "type": card_type,
        "title": card_title,
        "reason": "; ".join(dict.fromkeys(reasons)),
    }


def find_references(root: Path, record_id: str) -> list[dict[str, Any]]:
    """Scan cards (including Plans/ and Plans/OKR/), reports, navigation pages, and owner profile."""
    root = vault_root(root)
    record_id = validate_single_line(record_id, "ID записи")
    with storage.vault_lock(root, write=False):
        targets = locate_card_in_vault(root, record_id)
        if len(targets) > 1:
            raise storage.ConflictError(storage.duplicate_message([p.relative_to(root) for p, _, _, _ in targets]))
        target_path = targets[0][0] if targets else None
        target_rel = target_path.relative_to(root).as_posix() if target_path is not None else None

        references: list[dict[str, Any]] = []
        scan_folders = tuple(dict.fromkeys((*ALL_CARD_FOLDERS, "Plans", "Plans/OKR", "Reports", *NAVIGATION_SOURCES)))
        seen_paths: set[Path] = set()
        for src_path in iter_md_files(root, scan_folders):
            if src_path in seen_paths:
                continue
            seen_paths.add(src_path)
            if target_path is not None and (src_path == target_path or os.path.samefile(src_path, target_path)):
                continue
            item = _scan_file_references(root, src_path, record_id, target_rel, target_path)
            if item is not None:
                references.append(item)

        owner_path = storage.inside_vault(root, people_api.OWNER_PROFILE_PATH)
        if owner_path.is_file():
            item = _scan_file_references(
                root, owner_path, record_id, target_rel, target_path, is_owner_profile=True
            )
            if item is not None:
                references.append(item)

    references.sort(key=lambda entry: (entry["path"], entry["id"] or ""))
    return references
