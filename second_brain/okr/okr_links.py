"""Editable contextual project and task relationships on the key result itself."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any, Collection, Mapping

from .contracts import CardEntry, ResultService, StateUpdate
from ..core.types import Record
from ..core.link_sections import connections as connections
from ..core import link_sections, plan_transaction, state_store, storage
from ..work import api as plan_core
from .okr_core import check_revision, check_write_base, parse_key_result, require_line, valid_revision
from .okr_readiness import WEIGHT_MARKER, read_weights, weights_to_state
from .weight_history import exclusion_basis, link_history, partial_allocation
from ..people.api import ensure_section


_PROJECTS = ("<!-- okr-projects -->", "<!-- /okr-projects -->")
_HISTORY = ("<!-- okr-links-history -->", "<!-- /okr-links-history -->")
_GENERATED_LINK = re.compile(r"^\s*[-*+]\s+\[(?:\\.|[^\]\\])*\]\([^)]+\)\s*$")
_PROJECTS_HEADING = "## Контекстные проекты"
_TASKS_HEADING = "## Связанные работы"


def _project(
    root: Path, identifier: str, *, required: bool, catalog: storage.HeaderCatalog | None = None,
) -> dict[str, Any]:
    try:
        path = storage.find_record(root, identifier, catalog=catalog)
    except FileNotFoundError:
        if required:
            raise
    else:
        record = storage.read_record(path)
        if record["type"] == "project":
            return {"id": identifier, "title": record["title"], "path": path.relative_to(root).as_posix()}
        if required:
            raise ValueError("Выберите существующий проект для контекста КР.")
    return {"id": identifier, "title": None, "path": None, "missing": True}


def context_project_rows(
    root: Path | None, record: Mapping[str, Any], *, card_path: Path | None = None,
) -> tuple[Mapping[str, tuple[int, str | re.Match[str] | None]], tuple[int, int] | tuple[int, int, int] | None, bool]:
    """Return {project_id: (line_idx_0based, norm_rel_or_marker)} for legacy or pure-CommonMark KR."""
    body = record["body"]
    lines = body.splitlines()
    if _PROJECTS[0] in body or _PROJECTS[1] in body or "<!-- project-id:" in body:
        legacy, bounds = connections(lines, _PROJECTS, "project")
        return legacy, bounds, True
    cpath = Path(card_path) if card_path is not None else (Path(record["_path"]) if record.get("_path") else None)
    state_items = None
    if root is not None and record.get("id"):
        present, raw = state_store.get_domain(root, "key_result", record["id"], "contextProjects")
        if present:
            state_items = raw
    if root is not None and cpath is not None:
        rows, window = link_sections.read_clean_bullet_links(
            Path(root),
            cpath,
            lines,
            _PROJECTS_HEADING,
            allowed_kinds=("project",),
            target_prefixes=("Projects/",),
            state_items=state_items,
            location="карточке КР",
        )
        if window is not None:
            return rows, window, False
    if isinstance(state_items, list) and state_items:
        stored = {
            item["id"]: (-1, item.get("path"))
            for item in state_items
            if isinstance(item, dict) and item.get("id")
        }
        return stored, None, False
    return {}, None, False


def has_project_context(root: Path, path: Path, record: Mapping[str, Any], project_id: str) -> bool:
    """Require the registered project and a matching live link on this KR."""
    rows, section, legacy = context_project_rows(root, record, card_path=path)
    if project_id not in rows:
        return False
    if legacy:
        return rows[project_id][0] >= 0
    # Earlier plans keep their registered projects alongside directions in the
    # Gantt context. Only verify the existing association, never discover a new
    # one from that section or fall back from an explicitly empty current list.
    heading = _PROJECTS_HEADING if section is not None else "## Контекст Ганта"
    live, _ = link_sections.read_clean_bullet_links(
        root, path, record["body"].splitlines(), heading,
        allowed_kinds=("project",), target_prefixes=("Projects/",), location="карточке КР",
    )
    return project_id in live


def context_projects(
    root: Path, record: Mapping[str, Any], cache: dict[str, dict[str, Any]] | None = None,
    *, catalog: storage.HeaderCatalog | None = None,
) -> list[dict[str, Any]]:
    rows, _, _ = context_project_rows(root, record)
    if not rows:
        return []
    if cache is None:
        cache = {}
    for key in rows:
        if key not in cache:
            cache[key] = _project(root, key, required=False, catalog=catalog)
    return [cache[key] for key in rows]


def remove_connection(lines: list[str], row: tuple[int, re.Match[str]]) -> None:
    index, marker = row
    line = lines[index]
    before, after = line[:marker.start()], line[marker.end():]
    # Preserve a manually annotated bullet as ordinary prose.
    if _GENERATED_LINK.fullmatch(before) and not after.strip():
        lines[index] = ""
    else:
        lines[index] = before.rstrip(" \t") + after


def strip_legacy_project_markers(lines: list[str], markers: tuple[str, str]) -> None:
    out = []
    for line in lines:
        stripped = line.rstrip("\r\n")
        if stripped in markers:
            continue
        ending = line[len(stripped):]
        cleaned = re.sub(r"\s+<!-- project-id: [A-Za-z0-9._~%\-]+ -->\s*$", "", stripped)
        out.append(cleaned + ending)
    lines[:] = out


def check_initiatives(
    root: Path, plan: Mapping[str, Any], ids: Collection[str], *, added: str | None = None,
) -> None:
    """Prevent new double counting inside one KR. Older chains remain editable."""
    if len(ids) < 2:
        return
    parents = plan_core.parent_links(plan["body"], root=root, plan_id=plan["id"])
    plan_core.check_parents(parents)
    selected = set(ids)
    for task in selected:
        ancestor = task
        while ancestor in parents:
            ancestor = parents[ancestor]
            if ancestor in selected and (added is None or added in (task, ancestor)):
                raise ValueError("Работа и её родитель не могут иметь отдельные веса в одном КР. "
                                 "Сначала снимите вложенность или связь с КР.")


def prepare_connection(
    service: ResultService, entry: CardEntry, linked_id: str, *, kind: str, present: bool, revision: str,
    linked_override: Mapping[str, Any] | None = None,
) -> tuple[Path, bytes, bytes, Record, StateUpdate] | None:
    path, original, record, header = entry
    task = kind == "task"
    lines = record["body"].splitlines(keepends=True)
    if task:
        member_ids, line_by_id, end, is_legacy = plan_core.membership_lines(
            record["body"], root=service.root, record=record, card_path=path
        )
        task_lines = {tid: line_by_id[tid] for tid in member_ids if tid in line_by_id}
        existing_ids = list(member_ids)
    else:
        proj_rows, _, is_legacy = context_project_rows(service.root, record, card_path=path)
        existing_ids = list(proj_rows.keys())

    all_weights = read_weights(record, root=service.root) if task else {}
    weight = all_weights.get(("task", linked_id)) if task else None
    if present == (linked_id in existing_ids) and (present or weight is None):
        return None
    check_revision(record, revision)
    removed: dict[str, Any] = {"previousWeight": weight[1] if weight else None} if task and not present else {}
    if record.get("objective_id"):
        _, plan = service.active_plan(service.objective(record["objective_id"])["planId"])
        if task and present:
            check_initiatives(service.root, plan, [*existing_ids, linked_id], added=linked_id)
        elif task and partial_allocation(row[1] for edge, row in all_weights.items() if edge[0] == "task"):
            board = service.board(plan["id"])
            result = next((r for goal in board["objectives"] for r in goal["results"] if r["id"] == record["id"]), None)
            if result is None or result["revision"] != revision:
                raise storage.ConflictError("Ключевой результат изменился. Откройте его ещё раз.")
            removed.update(exclusion_basis(result, linked_id))
    newline = storage.header_newline(header)
    note = ("Добавлена" if present else "Снята") + (" связь с работой" if task else " связь с проектом")
    domains: dict[str, object] = {}
    if weight is not None:
        if weight[0] is not None:
            previous = lines[weight[0]].rsplit(WEIGHT_MARKER, 1)[0].removeprefix("- ")
            note += " · прежняя запись веса — " + previous
            lines[weight[0]] = ""
        else:
            note += " · прежняя запись веса — вес " + weight[1]
            remaining = {k: v for k, v in all_weights.items() if k != ("task", linked_id)}
            domains["weights"] = weights_to_state(remaining)

    extra_paths = {}
    if present:
        if linked_override is not None:
            linked = linked_override
        else:
            linked = service.planning.task(linked_id) if task else _project(service.root, linked_id, required=True)
        extra_paths[linked_id] = linked["path"]
        link = storage.markdown_link(linked["title"], service.root / linked["path"], path.parent)
        if task:
            if is_legacy:
                plan_core.strip_legacy_member_markers(lines)
            link_sections.insert_clean_link(lines, _TASKS_HEADING, f"- {link}", newline)
        else:
            if is_legacy:
                strip_legacy_project_markers(lines, _PROJECTS)
            link_sections.insert_clean_link(lines, _PROJECTS_HEADING, f"- {link}", newline)
        note += " · " + link
        new_ids = [*existing_ids, linked_id] if linked_id not in existing_ids else existing_ids
    else:
        if task:
            if linked_id in task_lines:
                idx = task_lines[linked_id]
                note += " · " + lines[idx].partition("<!-- task-id:")[0].strip().removeprefix("- ")
                plan_core.remove_member_line(service.root, path, lines, idx, legacy=is_legacy, newline=newline)
        elif linked_id in proj_rows:
            idx, marker = proj_rows[linked_id]
            if isinstance(marker, re.Match):
                note += " · " + lines[idx][:marker.start()].strip().removeprefix("- ")
                remove_connection(lines, (idx, marker))
                strip_legacy_project_markers(lines, _PROJECTS)
            elif idx >= 0:
                norm_rel = marker
                note += " · " + lines[idx].strip().removeprefix("- ")
                link_sections.remove_clean_link(lines, idx, root=service.root, card_dir=path.parent, norm_rel=norm_rel)
        new_ids = [i for i in existing_ids if i != linked_id]

    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    history = link_history(service.root, record["id"])
    history.append({"updated": stamp, "kind": kind, "id": linked_id, "present": present, "note": note, **removed})
    domains["linksHistory"] = history

    if task:
        _, existing_state = state_store.get_domain(service.root, "key_result", record["id"], "members")
        domains["members"] = plan_core.build_members_state(
            service.root, path, lines, new_ids, existing_state=existing_state, extra_paths=extra_paths
        )
    else:
        _, existing_ctx = state_store.get_domain(service.root, "key_result", record["id"], "contextProjects")
        path_by_id = {}
        if isinstance(existing_ctx, list):
            for item in existing_ctx:
                if isinstance(item, dict) and item.get("id") and item.get("path"):
                    path_by_id[item["id"]] = item["path"]
        path_by_id.update(extra_paths)
        for line in lines:
            for _, _, norm in link_sections.extract_line_links(service.root, path.parent, line.rstrip("\r\n")):
                if norm.startswith("Projects/"):
                    pid = link_sections.read_card_id(service.root, norm, ("project",))
                    if pid:
                        path_by_id[pid] = norm
        domains["contextProjects"] = [
            {"id": pid, **({"path": path_by_id[pid]} if pid in path_by_id else {})}
            for pid in dict.fromkeys(new_ids)
        ]

    state_update = state_store.prepare_domains(service.root, "key_result", record["id"], domains)
    check_write_base(service.root, entry, state_update[1])
    updated = header + "".join(lines).encode()
    saved, _ = parse_key_result(path, updated)
    return path, original, updated, saved, state_update


def set_connection(
    service: ResultService, identifier: str, linked_id: str, *, kind: str, present: bool, revision: str,
) -> dict[str, Any]:
    valid_revision(revision)
    linked_id = require_line(linked_id, "ID связи")
    if type(present) is not bool:
        raise ValueError("Укажите добавление или снятие связи.")
    with storage.write_lock(service.root):
        entry = service.find(identifier)
        path, _, record, _ = entry
        prepared = prepare_connection(service, entry, linked_id, kind=kind, present=present, revision=revision)
        if prepared is None:
            return service.summarize(path, record, detailed=True)
        path, original, updated, saved, state_update = prepared
        if state_update is not None:
            s_path, s_before, s_after = state_update
            state_store.apply_revision(service.root, saved, state_bytes=s_after)
            plan_transaction.publish(service.root, [(path, original, updated), (s_path, s_before, s_after, path)])
            result = service.summarize(path, saved, detailed=True)
        else:
            state_store.apply_revision(service.root, saved)
            result = service.summarize(path, saved, detailed=True)
            storage.replace_bytes(path, original, updated)
        return result
