"""Attributed wording changes on the original cards and creation of linked initiatives."""

from datetime import datetime, timezone
import uuid

from . import planning, state_store, storage
from .okr import _check_revision, _text, _valid_revision
from .teams import _bounds, _ensure_section


_HISTORY = ("<!-- okr-wording-history -->", "<!-- /okr-wording-history -->")
_MANUAL_MARK = " <!-- okr-wording: manual -->"


def manual_wording(record):
    """Older unmarked entries labelled every writer as the owner; their actor is unknown."""
    if _MANUAL_MARK not in record["body"]:
        return []
    lines = record["body"].splitlines()
    bounds = _bounds(lines, _HISTORY)
    if not bounds:
        return []
    return [(record["body_start"] + n, lines[n][:-len(_MANUAL_MARK)])
            for n in range(bounds[0] + 1, bounds[1]) if lines[n].endswith(_MANUAL_MARK)]


def _active_result(service, result_id):
    entry = service._find(result_id)
    parent = entry[2].get("objective_id")
    if parent:
        service._active_plan(service._objective(parent)["planId"])
    return entry


def _receipt(root, path, record):
    return {"id": record["id"], "title": record["title"], "path": path.relative_to(root).as_posix(),
            "revision": record["revision"], "titleLine": record["field_lines"]["title"]}


def rename(service, identifier, *, kind, title, revision, result_id=None, actor="manual"):
    if actor not in ("manual", "ai"):
        raise ValueError("Укажите автора изменения формулировки.")
    title = _text(title, "новую формулировку")
    _valid_revision(revision)
    with storage._write_lock(service.root):
        if kind == "objective":
            goal = service._objective(identifier)
            service._active_plan(goal["planId"])
            path = storage._inside(service.root, goal["path"])
            original = path.read_bytes()
            record, header = storage._parse_record(path, original, kinds=("objective",))
            state_store.apply_revision(service.root, record)
        elif kind == "key_result":
            path, original, record, header = _active_result(service, identifier)
        elif kind == "task":
            result = _active_result(service, _text(result_id, "ID ключевого результата"))[2]
            if identifier not in planning._membership(result["body"])[0]:
                raise ValueError("Выберите инициативу этого КР.")
            path, original, record, header = service.planning._find("task", identifier)
        else:
            raise ValueError("Выберите цель, КР или инициативу.")
        old = record["title"]
        if old == title:
            return _receipt(service.root, path, record)
        if revision != record["revision"]:
            raise storage.ConflictError("Формулировка или карточка изменилась. Перечитайте её.")
        newline = storage.markdown_newline(record["body"], header)
        lines = record["body"].splitlines(keepends=True)
        # Update the generated heading only when the owner kept it in sync with the title.
        first = next((i for i, line in enumerate(lines) if line.strip()), None)
        if first is not None and lines[first].rstrip("\r\n") in ("# " + old, "# " + storage.markdown_label(old)):
            lines[first] = "# " + storage.markdown_label(title) + newline
        position = _ensure_section(lines, _bounds(lines, _HISTORY), "## История формулировок", _HISTORY, newline)
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        author = "Владелец" if actor == "manual" else "ИИ"
        mark = _MANUAL_MARK if actor == "manual" else " <!-- okr-wording: ai -->"
        lines.insert(position, f"- {stamp} · {author} · {storage.markdown_label(old)} → {storage.markdown_label(title)}{mark}{newline}")
        updated = storage._patch_header(header, record, {"title": title}) + "".join(lines).encode()
        saved, _ = storage._parse_record(path, updated, kinds=(kind,))
        state_store.apply_revision(service.root, saved)
        storage.replace_bytes(path, original, updated)
        return _receipt(service.root, path, saved)


def create_initiative(service, result_id, *, title, revision, request_id, project=None):
    """A retry reuses the same task, including after an interrupted create-and-link."""
    title = _text(title, "название инициативы")
    _valid_revision(revision)
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
        raise ValueError("Укажите ключ запроса на создание инициативы.")
    result_id = _text(result_id, "ID ключевого результата")
    key = str(uuid.uuid5(uuid.NAMESPACE_URL, "second-brain/initiative/" + result_id + "/" + request_id))
    task_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "second-brain/task/" + key))
    with storage._write_lock(service.root):
        record = _active_result(service, result_id)[2]
        members, end = planning._membership(record["body"])
        if end is None:
            raise ValueError("Проверьте границы списка связанных работ в карточке КР.")
        if task_id not in members:
            _check_revision(record, revision)
        try:
            service.planning._find("task", task_id)
            existed = True
        except FileNotFoundError:
            existed = False
        task = service.planning.create_task(title, project=project, direction=None if project else record["direction"],
                                            request_id=key)
        try:
            result = service.link(result_id, task["id"], revision)
        except Exception:
            if not existed:
                path = storage._inside(service.root, task["path"])
                actual, _ = storage._parse_record(path, path.read_bytes(), kinds=("task",))
                state_store.apply_revision(service.root, actual)
                if actual["revision"] == task["revision"]:
                    path.unlink()
            raise
        return {"id": task["id"], "title": task["title"], "path": task["path"], "revision": task["revision"],
                "resultId": result_id, "resultRevision": result["revision"]}
