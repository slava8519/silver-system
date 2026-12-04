"""Editable contextual project and task relationships on the key result itself."""

from datetime import datetime, timezone
import re
from urllib.parse import unquote

from . import plan_core, plan_transaction, state_store, storage
from .okr_core import _check_revision, _parse_key_result, _text, _valid_revision
from .okr_readiness import _WEIGHT, _weights, _weights_to_state
from .teams import _bounds, _ensure_section


_PROJECTS = ("<!-- okr-projects -->", "<!-- /okr-projects -->")
_HISTORY = ("<!-- okr-links-history -->", "<!-- /okr-links-history -->")
_GENERATED_LINK = re.compile(r"^\s*[-*+]\s+\[(?:\\.|[^\]\\])*\]\([^)]+\)\s*$")


def _connections(lines, markers, kind, *, location="карточке КР"):
    bounds = _bounds(lines, markers)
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
                identifier = _text(unquote(marker[1], errors="strict"), "ID связи")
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


def context_projects(root, record, cache=None):
    if _PROJECTS[0] not in record["body"] and _PROJECTS[1] not in record["body"]:
        return []
    rows, _ = _connections(record["body"].splitlines(), _PROJECTS, "project")
    if cache is None:
        cache = {}
    for key in rows:
        if key not in cache:
            cache[key] = _project(root, key, required=False)
    return [cache[key] for key in rows]


def _remove(lines, row):
    index, marker = row
    line = lines[index]
    before, after = line[:marker.start()], line[marker.end():]
    # Preserve a manually annotated bullet as ordinary prose.
    if _GENERATED_LINK.fullmatch(before) and not after.strip():
        lines[index] = ""
    else:
        lines[index] = before.rstrip(" \t") + after


def _prepare_connection(service, entry, linked_id, *, kind, present, revision, linked_override=None):
    path, original, record, header = entry
    task = kind == "task"
    markers = (plan_core._BEGIN, plan_core._END) if task else _PROJECTS
    lines = record["body"].splitlines(keepends=True)
    if task:
        # Keep the same validation rules as every reader of a plan/KR membership.
        _, end = plan_core._membership(record["body"])
        if end is None:
            raise ValueError("Проверьте границы списка связанных работ в карточке.")
    rows, bounds = _connections(lines, markers, kind)
    all_weights = _weights(record, root=service.root) if task else {}
    weight = all_weights.get(("task", linked_id)) if task else None
    if present == (linked_id in rows) and (present or weight is None):
        return None
    _check_revision(record, revision)
    if record.get("objective_id"):
        service._active_plan(service._objective(record["objective_id"])["planId"])
    newline = storage.header_newline(header)
    note = ("Добавлена" if present else "Снята") + (" связь с работой" if task else " связь с проектом")
    state_update = None
    if weight is not None:
        # Also clear an orphaned weight if the owner removed the membership
        # in Obsidian and later links that task again through the app.
        if weight[0] is not None:
            previous = lines[weight[0]].rsplit(_WEIGHT, 1)[0].removeprefix("- ")
            note += " · прежняя запись веса — " + previous
            lines[weight[0]] = ""
        else:
            note += " · прежняя запись веса — вес " + weight[1]
            remaining = {k: v for k, v in all_weights.items() if k != ("task", linked_id)}
            state_update = state_store.prepare_domains(
                service.root, "key_result", record["id"], {"weights": _weights_to_state(remaining)}
            )
    if present:
        if linked_override is not None:
            linked = linked_override
        else:
            linked = service.planning.task(linked_id) if task else _project(service.root, linked_id, required=True)
        link = storage.markdown_link(linked["title"], service.root / linked["path"], path.parent)
        position = _ensure_section(lines, bounds, "## Контекстные проекты", markers, newline)
        lines.insert(position, f"- {link} {storage.id_marker(kind, linked_id)}{newline}")
        note += " · " + link
    elif linked_id in rows:
        index, marker = rows[linked_id]
        note += " · " + lines[index][:marker.start()].strip().removeprefix("- ")
        _remove(lines, rows[linked_id])
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    position = _ensure_section(lines, _bounds(lines, _HISTORY), "## История связей", _HISTORY, newline)
    lines.insert(position, f"- {stamp} · {note} · {storage.markdown_label(linked_id)}{newline}")
    updated = header + "".join(lines).encode()
    saved, _ = _parse_key_result(path, updated)
    return path, original, updated, saved, state_update


def set_connection(service, identifier, linked_id, *, kind, present, revision):
    _valid_revision(revision)
    linked_id = _text(linked_id, "ID связи")
    if type(present) is not bool:
        raise ValueError("Укажите добавление или снятие связи.")
    with storage._write_lock(service.root):
        entry = service._find(identifier)
        path, _, record, _ = entry
        prepared = _prepare_connection(service, entry, linked_id, kind=kind, present=present, revision=revision)
        if prepared is None:
            return service._summarize(path, record, detailed=True)
        path, original, updated, saved, state_update = prepared
        if state_update is not None:
            s_path, s_before, s_after = state_update
            state_store.apply_revision(service.root, saved, state_bytes=s_after)
            plan_transaction.publish(service.root, [(path, original, updated), (s_path, s_before, s_after, path)])
            result = service._summarize(path, saved, detailed=True)
        else:
            state_store.apply_revision(service.root, saved)
            result = service._summarize(path, saved, detailed=True)
            storage.replace_bytes(path, original, updated)
        return result
