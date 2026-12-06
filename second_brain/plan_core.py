"""Shared low-level task/plan constants, date validation, and plan-membership parsing."""

from datetime import date
import re
from urllib.parse import unquote

from . import storage


FOLDERS = {"task": "Tasks", "plan": "Plans"}
TASK_SCALARS = ("project", "task_kind", "start", "baseline", "forecast", "completed", "gantt_reviewed", "resolution")
_MEMBER = re.compile(r"^\s*[-*+]\s+.+\s+<!-- task-id: ([A-Za-z0-9._~%\-]+) -->\s*$")
_BEGIN, _END = "<!-- plan-members -->", "<!-- /plan-members -->"


def validate_due(value):
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Срок задачи задаётся датой ГГГГ-ММ-ДД.")
    try:
        date.fromisoformat(value)
    except ValueError as error:
        raise ValueError("Укажите существующую календарную дату.") from error
    return value


def _current_field(record, header, field):
    return validate_due(storage.editable_scalar(record, header, field))


def _membership(body):
    """Read only the plan's editable membership section; preserve all other prose."""
    lines = body.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == _BEGIN]
    ends = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == _END]
    if not starts and not ends:
        return [], None
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise ValueError("Проверьте границы списка задач в файле плана.")
    ids = []
    seen = set()
    for line in lines[starts[0] + 1:ends[0]]:
        if "<!-- task-id:" not in line:
            continue
        match = _MEMBER.fullmatch(line)
        if not match:
            raise ValueError("Проверьте ссылку и ID задачи в списке плана.")
        identifier = unquote(match[1], errors="strict")
        if identifier in seen:
            raise ValueError(f"Задача дважды указана в плане: {identifier}")
        ids.append(identifier)
        seen.add(identifier)
    return ids, ends[0]


def _insert_task(lines, end, task, target, plan_path, newline):
    link = storage.markdown_link(task["title"], target, plan_path.parent)
    member = f"- {link} {storage.id_marker('task', task['id'])}{newline}"
    if end is None:
        lines.extend([newline, _BEGIN + newline, member, _END + newline])
    else:
        lines.insert(end, member)
