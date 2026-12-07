"""Editable contextual project and task relationships on the key result itself."""

from datetime import datetime, timezone
from pathlib import Path
import re
from urllib.parse import unquote

from ..core import link_sections, plan_transaction, state_store, storage
from ..planning import plan_core
from .okr_core import check_revision, parse_key_result, require_line, valid_revision
from .okr_readiness import WEIGHT_MARKER, read_weights, weights_to_state
from ..people.api import marker_bounds, ensure_section


_PROJECTS = ("<!-- okr-projects -->", "<!-- /okr-projects -->")
_HISTORY = ("<!-- okr-links-history -->", "<!-- /okr-links-history -->")
_GENERATED_LINK = re.compile(r"^\s*[-*+]\s+\[(?:\\.|[^\]\\])*\]\([^)]+\)\s*$")
_PROJECTS_HEADING = "## Контекстные проекты"
_TASKS_HEADING = "## Связанные работы"


def connections(lines, markers, kind, *, location="карточке КР"):
    bounds = marker_bounds(lines, markers)
    rows = {}
    if bounds:
        prefix = f"<!-- {kind}-id:"
        pattern = re.compile(r"(?<=\s)" + re.escape(prefix) + r" ([A-Za-z0-9._~%\-]+) -->")
        for index in range(bounds[0] + 1, bounds[1]):
            line = lines[index]
            marker = pattern.search(line)
            if prefix in line and (not marker or line.count(prefix) != 1):
                raise storage.ConflictError(f"Проверьте ID связи в {location}.")
            if marker:
                identifier = require_line(unquote(marker[1], errors="strict"), "ID связи")
                if identifier in rows:
                    raise storage.ConflictError(f"Одна связь дважды указана в {location}.")
                rows[identifier] = (index, marker)
    return rows, bounds


def _project(root, identifier, *, required):
    try:
        path = storage.find_record(root, identifier)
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


def context_project_rows(root, record, *, card_path=None):
    """Return {project_id: (line_idx_0based, norm_rel_or_marker)} for legacy or pure-CommonMark KR."""
    body = record["body"]
    lines = body.splitlines()
    if _PROJECTS[0] in body or _PROJECTS[1] in body or "<!-- project-id:" in body:
        rows, bounds = connections(lines, _PROJECTS, "project")
        return rows, bounds, True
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
        rows = {
            item["id"]: (-1, item.get("path"))
            for item in state_items
            if isinstance(item, dict) and item.get("id")
        }
        return rows, None, False
    return {}, None, False


def context_projects(root, record, cache=None):
    rows, _, _ = context_project_rows(root, record)
    if not rows:
        return []
    if cache is None:
        cache = {}
    for key in rows:
        if key not in cache:
            cache[key] = _project(root, key, required=False)
    return [cache[key] for key in rows]


def remove_connection(lines, row):
    index, marker = row
    line = lines[index]
    before, after = line[:marker.start()], line[marker.end():]
    # Preserve a manually annotated bullet as ordinary prose.
    if _GENERATED_LINK.fullmatch(before) and not after.strip():
        lines[index] = ""
    else:
        lines[index] = before.rstrip(" \t") + after


def strip_legacy_project_markers(lines, markers):
    out = []
    for line in lines:
        stripped = line.rstrip("\r\n")
        if stripped in markers:
            continue
        ending = line[len(stripped):]
        cleaned = re.sub(r"\s+<!-- project-id: [A-Za-z0-9._~%\-]+ -->\s*$", "", stripped)
        out.append(cleaned + ending)
    lines[:] = out


def _links_history_state(root, record):
    present, raw = state_store.get_domain(root, "key_result", record["id"], "linksHistory")
    if present and isinstance(raw, list):
        return list(raw)
    return []


def prepare_connection(service, entry, linked_id, *, kind, present, revision, linked_override=None):
    path, original, record, header = entry
    task = kind == "task"
    lines = record["body"].splitlines(keepends=True)
    if task:
        member_ids, line_by_id, end, is_legacy = plan_core.membership_lines(
            record["body"], root=service.root, record=record, card_path=path
        )
        rows = {tid: line_by_id[tid] for tid in member_ids if tid in line_by_id}
        existing_ids = list(member_ids)
    else:
        proj_rows, _, is_legacy = context_project_rows(service.root, record, card_path=path)
        rows = proj_rows
        existing_ids = list(proj_rows.keys())

    all_weights = read_weights(record, root=service.root) if task else {}
    weight = all_weights.get(("task", linked_id)) if task else None
    if present == (linked_id in existing_ids) and (present or weight is None):
        return None
    check_revision(record, revision)
    if record.get("objective_id"):
        service.active_plan(service.objective(record["objective_id"])["planId"])
    newline = storage.header_newline(header)
    note = ("Добавлена" if present else "Снята") + (" связь с работой" if task else " связь с проектом")
    domains = {}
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
        if linked_id in rows:
            if task:
                idx = rows[linked_id]
                if is_legacy:
                    legacy_rows, _ = connections(lines, (plan_core.MEMBERS_BEGIN, plan_core.MEMBERS_END), "task")
                    if linked_id in legacy_rows:
                        lidx, lmark = legacy_rows[linked_id]
                        note += " · " + lines[lidx][:lmark.start()].strip().removeprefix("- ")
                        remove_connection(lines, legacy_rows[linked_id])
                    plan_core.strip_legacy_member_markers(lines)
                else:
                    clean_links = link_sections.extract_line_links(service.root, path.parent, lines[idx].rstrip("\r\n"))
                    norm_rel = next((n for _, _, n in clean_links if n.startswith("Tasks/")), None)
                    note += " · " + lines[idx].strip().removeprefix("- ")
                    link_sections.remove_clean_link(lines, idx, root=service.root, card_dir=path.parent, norm_rel=norm_rel)
            else:
                if is_legacy:
                    lidx, lmark = rows[linked_id]
                    note += " · " + lines[lidx][:lmark.start()].strip().removeprefix("- ")
                    remove_connection(lines, rows[linked_id])
                    strip_legacy_project_markers(lines, _PROJECTS)
                else:
                    idx, norm_rel = rows[linked_id]
                    if idx >= 0:
                        note += " · " + lines[idx].strip().removeprefix("- ")
                        link_sections.remove_clean_link(lines, idx, root=service.root, card_dir=path.parent, norm_rel=norm_rel)
        new_ids = [i for i in existing_ids if i != linked_id]

    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    history = _links_history_state(service.root, record)
    history.append({"updated": stamp, "kind": kind, "id": linked_id, "present": present, "note": note})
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
    updated = header + "".join(lines).encode()
    saved, _ = parse_key_result(path, updated)
    return path, original, updated, saved, state_update


def set_connection(service, identifier, linked_id, *, kind, present, revision):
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
