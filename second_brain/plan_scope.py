"""Owner decisions about which rows count in one period's readiness."""

from datetime import datetime, timezone
import hashlib
import json

from . import storage
from .markdown_sections import fenced_lines
from .okr import KeyResults, _text, _valid_revision


_MARKER = " <!-- plan-scope: "
_KINDS = ("task", "key_result", "objective", "group")
_HEADING = "## Участие строк в плане"


def _reason(value):
    if value is not None:
        value = _text(value, "причину исключения")
        if len(value) > 240:
            raise ValueError("Укажите причину длиной до 240 символов.")
    return value


def _last_decisions(plan):
    body = plan["body"]
    if _MARKER not in body:
        return {}
    lines = body.splitlines()
    protected, _ = fenced_lines(lines)
    current = {}
    for index, line in enumerate(lines):
        if index in protected or not line.startswith("- ") or _MARKER not in line:
            continue
        try:
            encoded = line.rsplit(_MARKER, 1)[1]
            if not encoded.endswith(" -->"):
                raise ValueError
            event = json.loads(encoded[:-4])
            kind, identifier, reason = event["kind"], _text(event["id"], "ID строки"), _reason(event["reason"])
            title = _text(event.get("title", identifier), "название строки")
            if kind not in _KINDS:
                raise ValueError
        except (TypeError, KeyError, ValueError) as error:
            raise storage.ConflictError(f'Проверьте решение об участии в плане в строке {plan["body_start"] + index}.') from error
        current[kind, identifier] = {"kind": kind, "id": identifier, "reason": reason, "title": title}
    return current


def decisions(plan):
    return [{k: event[k] for k in ("kind", "id", "reason")}
            for event in _last_decisions(plan).values() if event["reason"] is not None]


def _row_title(service, path, plan, kind, identifier):
    if kind == "task":
        if identifier in service.planning.member_ids(plan):
            try:
                return service.planning.task(identifier)["title"]
            except FileNotFoundError:
                return identifier  # The membership remains visible for a missing card.
    elif kind == "group":
        from .gantt_group_cards import group_title
        from .plan_tree import outline
        if identifier == "outside":
            board = service.board(plan["id"])
            return group_title(identifier, board["items"], any(row["kind"] == "outside" for row in outline(board)))
        view = service.planning._view(path, plan)
        service.planning._group_titles(view)
        return group_title(identifier, view["items"], False)
    else:
        goals = {g["id"]: g for g in service._objectives({plan["id"]})}
        if kind == "objective" and identifier in goals:
            return goals[identifier]["title"]
        if kind == "key_result":
            for _, _, kr, _ in service._entries(goals):
                if kr["id"] == identifier:
                    return kr["title"]
    raise ValueError("Выберите строку этого плана.")


def set_scope(root, plan_id, kind, row_id, reason, revision):
    from .cycles import closed_metadata

    _valid_revision(revision)
    if kind not in _KINDS:
        raise ValueError("Выберите работу, КР, цель или группу плана.")
    row_id = _text(row_id, "ID строки")
    reason = _reason(reason)
    service = KeyResults(root)
    with storage._write_lock(service.root):
        path, original, plan, header = service.planning._find("plan", plan_id)
        if closed_metadata(plan):
            raise storage.ConflictError("Участие строк зафиксировано в снимке закрытого плана.")
        previous = _last_decisions(plan).get((kind, row_id))
        result = {"id": plan_id, "kind": kind, "rowId": row_id, "reason": reason, "revision": plan["revision"]}
        if previous and previous["reason"] == reason:
            return result
        if revision != plan["revision"]:
            raise storage.ConflictError("План изменился. Откройте его ещё раз перед изменением участия строки.")
        if reason is None and previous:
            # The last project task may have moved since exclusion. Restoration is still valid.
            title = previous["title"]
        else:
            title = _row_title(service, path, plan, kind, row_id)
            if reason is None:
                return result
        when = datetime.now(timezone.utc).isoformat(timespec="seconds")
        event = {"kind": kind, "id": row_id, "title": title, "reason": reason, "updated": when, "actor": "manual"}
        label = "Исключено · " + reason if reason is not None else "Возвращено в расчёт"
        text = f"- {when} · {storage.markdown_label(title)} · {storage.markdown_label(label)}{_MARKER}{storage.comment_json(event)} -->"
        lines = plan["body"].splitlines(keepends=True)
        protected, end = fenced_lines(lines)
        heading = next((n for n in range(end) if n not in protected and lines[n].rstrip() == _HEADING), None)
        newline = "\r\n" if header.startswith(b"---\r\n") else "\n"
        if heading is None:
            addition = newline + _HEADING + newline * 2 + text
        else:
            end = next((n for n in range(heading + 1, end) if n not in protected and lines[n].startswith(("# ", "## "))), end)
            addition = text
        if end and not lines[end - 1].endswith(("\r", "\n")):
            addition = newline + addition
        lines.insert(end, addition + newline)
        saved = header + "".join(lines).encode()
        storage.replace_bytes(path, original, saved)
        return {**result, "revision": hashlib.sha256(saved).hexdigest()}


def mark_rows(view, structure):
    """Mark explicit and grouped tasks before calculating which branches contribute."""
    entries = {(d["kind"], d["id"]): d for d in view["exclusions"]}
    outside = set()
    if ("group", "outside") in entries:
        from .plan_tree import outline
        outside = {e["id"] for e in outline({**structure, "items": view["items"]})
                   if e["kind"] == "task" and not e["resultId"] and not e["contextOnly"]}
    for row in view["items"]:
        keys = [("task", row["id"]), ("group", "project/" + (row.get("project") or "")),
                ("group", "direction/" + (row.get("direction") or ""))]
        if row["id"] in outside:
            keys.append(("group", "outside"))
        decision = next((entries[key] for key in keys if key in entries), None)
        if decision:
            row["exclusion"] = decision
    for goal in structure["objectives"]:
        if ("objective", goal["id"]) in entries:
            goal["exclusion"] = entries["objective", goal["id"]]
        for result in goal["results"]:
            if ("key_result", result["id"]) in entries:
                result["exclusion"] = entries["key_result", result["id"]]


def propagate_exclusions(view, structure):
    """A shared task stays in the plan whenever at least one of its branches participates."""
    from .plan_tree import outline
    for goal in structure["objectives"]:
        if goal.get("exclusion"):
            for result in goal["results"]:
                result.setdefault("exclusion", goal["exclusion"])
    occurrences = {}
    tree = outline({"items": view["items"], **structure})
    for entry in tree:
        if entry["kind"] == "task" and not entry.get("contextOnly"):
            occurrences.setdefault(entry["id"], []).append(entry.get("exclusion"))
    for row in view["items"]:
        branches = occurrences.get(row["id"], [])
        if branches and all(branches):
            row.setdefault("exclusion", branches[0] if all(b == branches[0] for b in branches)
                           else {"kind": "children", "id": row["id"], "reason": "Все ветви работы исключены из расчёта"})
