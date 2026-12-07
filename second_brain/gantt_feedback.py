"""Track which version of an owner's Gantt decisions has been read by their agent."""

import hashlib
import json

from . import storage
from .dependencies import dependency_history, predecessor_ids
from .gantt_core import row_fields
from .okr_readiness import read_readings
from .okr_editing import manual_wording
from .plan_dates import read_history as due_history
from .planning import Planning
from .project_feedback import ProjectFeedback
from .schedule import schedule_history


def _snapshot(record, path, *, fields=None, root=None):
    if fields is None:
        fields = row_fields(record, all_entries=True, root=root)
    manual = [("brief", fields["brief"])] if fields["brief"]["manual"] else []
    manual.extend(("latest", entry) for entry in fields["latest"] if entry["manual"])
    decisions = []
    for field, entry in manual:
        refs = [(s["id"], s["ref"], s["quote"]) for s in entry["sources"]]
        decisions.append([field, entry.get("id"), entry.get("date"), entry["text"], refs])
    dates = [record.get("start"), record.get("due")]
    history = schedule_history(record, path, root=root)
    if history or record.get("forecast") or record.get("completed"):
        # Retain review tokens from vaults that have only the original two dates.
        dates.extend([record.get("forecast"), record.get("completed"), history[-1]["revision"] if history else None])
    snapshot = [record["id"], dates, decisions]
    deadlines = due_history(record, path, root=root)
    if deadlines:
        snapshot.append(["due", deadlines[-1]["revision"]])
    predecessors = sorted(predecessor_ids(record, root=root))
    kind = record.get("task_kind", "task")
    if predecessors or kind != "task":
        snapshot.append([kind, predecessors])
    # An add followed by a removal can restore the same set of predecessors.
    last_edit = next((e for e in reversed(dependency_history(record, path, root=root)) if e["actor"] == "manual"), None)
    if last_edit:
        snapshot.append([last_edit["updated"], last_edit["action"], last_edit["predecessor"]])
    # An acknowledged percentage is stable across unrelated edits and line shifts.
    manual_readings = [{k: v for k, v in reading.items() if k != "line"} for reading in read_readings(record, root=root)
                       if reading.get("origin") == "gantt" and reading["actor"] == "manual"]
    if manual_readings:
        snapshot.append(["readiness", manual_readings])
    wording = manual_wording(record, root=root)
    if wording:
        snapshot.append(["wording", [text for _, text in wording]])
    token = hashlib.sha256(json.dumps(snapshot, ensure_ascii=False,
                                      separators=(",", ":")).encode()).hexdigest()
    return token, len(manual) + len(manual_readings) + len(wording), bool(history or last_edit), len(predecessors), wording, len(deadlines)


def pending_task(record, relative, *, fields=None, root=None):
    token, manual_count, has_history, predecessor_count, wording, due_total = _snapshot(
        record, relative, fields=fields, root=root
    )
    previous = record.get("gantt_reviewed")
    dates = {key: record.get(key) for key in ("start", "due", "forecast", "completed")}
    kind = record.get("task_kind", "task")
    if (previous or manual_count or has_history or due_total or any(dates.values()) or predecessor_count
            or kind == "milestone") and previous != token:
        return {"id": record["id"], "title": record["title"], "path": relative,
                **({"wordingLine": wording[-1][0]} if wording and wording[-1][0] > 0 else {}),
                **({"wordingChange": wording[-1][1]} if wording else {}),
                **({"dueHistoryTotal": due_total} if due_total else {}),
                **dates, "manualEntries": manual_count, "kind": kind, "predecessorCount": predecessor_count,
                "firstReview": previous is None, "token": token}


class GanttFeedback:
    def __init__(self, root):
        self.planning = Planning(root)

    def pending(self, plan_id=None):
        yield from ProjectFeedback(self.planning.root).pending(plan_id)
        from .gantt_groups import GanttGroups
        yield from GanttGroups(self.planning.root).pending(plan_id)
        members = None
        if plan_id is not None:
            plan = self.planning.view(plan_id)
            if plan["status"] == "closed":
                return
            members = {row["id"] for row in plan["items"]}
        for path, _, record, _ in self.planning.entries("task"):
            if members is not None and record["id"] not in members:
                continue
            relative = path.relative_to(self.planning.root).as_posix()
            pending = pending_task(record, relative, root=self.planning.root)
            if pending:
                yield pending

    def acknowledge(self, task_id, token):
        if isinstance(token, str) and token.startswith("plan-projects:"):
            return ProjectFeedback(self.planning.root).acknowledge(task_id, token)
        if isinstance(token, str) and token.startswith("gantt-group:"):
            from .gantt_groups import GanttGroups
            return GanttGroups(self.planning.root).acknowledge(task_id, token)
        with storage.write_lock(self.planning.root):
            path, before, record, header = self.planning.find("task", task_id)
            current, *_ = _snapshot(record, path.relative_to(self.planning.root).as_posix(), root=self.planning.root)
            if token != current:
                raise storage.ConflictError("После чтения изменились даты, зависимости или ручные уточнения. Сверьте их снова.")
            changed = record.get("gantt_reviewed") != token
            if changed:
                header = storage.patch_header(header, record, {"gantt_reviewed": token})
                storage.replace_bytes(path, before, header + record["body"].encode())
            return {"id": task_id, "reviewed": True, "changed": changed}
