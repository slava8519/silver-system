"""Read plan timelines and edit sourced row details on their canonical Markdown task."""

from datetime import datetime, timezone

from . import plan_transaction, state_store, storage
from .cycle_snapshots import closed_metadata, frozen_rows
from .dependencies import predecessor_line
from .evidence import linked_source, require_event_date, verify_sources
from .gantt_core import (
    _CHANGE,
    _END,
    _HEADINGS,
    _MAX_HISTORY,
    _MAX_LATEST,
    _OPEN,
    _REFS,
    _STRUCTURAL_ROW,
    _block,
    _changes,
    _changes_for,
    _deleted,
    _digest,
    _empty,
    _entries,
    _initial_empty_brief,
    _journal_regions,
    _payload,
    _prepare_history,
    _row_fields,
    _source_keys,
    _text,
    _window,
    _write_history,
    write_entry,
)
from .okr import KeyResults
from .okr_readiness import current_readiness
from .plan_core import TASK_SCALARS, _current_field, validate_due
from .plan_tree_core import outline as plan_outline
from .planning import Planning
from .schedule import resolved_history, schedule_history


class Gantt:
    def __init__(self, root):
        self.planning = Planning(root)
        self.root = self.planning.root

    def view(self, plan_id):
        board = KeyResults(self.root).board(plan_id)
        outline = [{**{k: goal[k] for k in ("id", "title", "exclusion") if k in goal},
                    "results": [{k: kr[k] for k in ("id", "title", "taskIds", "exclusion") if k in kr}
                                for kr in goal["results"]]}
                   for goal in board["objectives"]]
        return {**board["plan"], "items": board["items"], "objectives": outline, "tree": plan_outline(board),
                "progress": board.get("progress")}

    def detail(self, task_id, *, all_entries=False):
        path, _, record, _ = self.planning._find("task", task_id)
        return self._detail(path, record, all_entries=all_entries)

    def row_source(self, kind, identifier, member):
        """Resolve the current Markdown line by stable row or dependency IDs."""
        if kind == "snapshot":
            path, raw, record, _ = self.planning._find("plan", identifier)
            meta = closed_metadata(record)
            rows = frozen_rows(record, meta) if meta else []
            line = next((row["snapshotLine"] for row in rows if row["id"] == member), None)
        elif kind == "dependency":
            path, raw, record, _ = self.planning._find("task", identifier)
            line = predecessor_line(record, member, root=self.root)
        else:
            raise ValueError("Неизвестный источник строки Ганта.")
        if line is None:
            raise FileNotFoundError("Строка больше не найдена в записи.")
        return {"title": record["title"], "path": path.relative_to(self.root).as_posix(),
                "start": line, "text": raw.decode("utf-8").splitlines()[line - 1]}

    def _detail(self, path, record, *, all_entries=False):
        dates = schedule_history(record, path.relative_to(self.root).as_posix(), root=self.root)
        return {**self.planning._task_summary(path, record, self.planning._project_directions([record])),
                "readiness": current_readiness(self.root, record),
                "scheduleHistory": list(resolved_history(self.root, reversed(dates[-8:]))), "scheduleHistoryTotal": len(dates),
                **_row_fields(record, all_entries=all_entries, root=self.root)}

    def edit(self, data, *, accepted_manual_revision=None):
        if not isinstance(data, dict) or data.get("actor") not in ("ai", "manual"):
            raise ValueError("Укажите автора правки: manual или ai.")
        field, actor = data.get("field"), data["actor"]
        if field not in (*_HEADINGS, "start"):
            raise ValueError("Выберите поле brief, latest или start.")
        task_id = data.get("id")
        with storage._write_lock(self.root):
            path, before, record, header = self.planning._find("task", task_id)
            if record["revision"] != data.get("revision"):
                raise storage.ConflictError("Карточка изменилась. Перечитайте выбранную задачу.")
            if accepted_manual_revision is not None and (
                actor != "ai" or field == "start" or accepted_manual_revision != record["revision"]
            ):
                raise storage.ConflictError("Согласие владельца должно относиться к текущей версии исправляемого текста.")
            current = self._detail(path, record)
            newline = storage.header_newline(header)
            lines = record["body"].splitlines(keepends=True)
            updated = datetime.now(timezone.utc).isoformat(timespec="microseconds")
            state_out = {}
            if field == "start":
                if actor != "manual" or "value" not in data:
                    raise ValueError("Укажите начало задачи вручную, датой или null.")
                start = validate_due(data["value"])
                if start and current["kind"] == "milestone":
                    raise ValueError("У вехи одна точка на шкале. Укажите её срок или прогноз.")
                due = validate_due(record.get("due"))
                if start and due and start > due:
                    raise ValueError("Начало задачи позже её срока.")
                previous_start = record.get("start")
                if previous_start is None:
                    # The reader also returns None for opaque, owner-defined YAML values.
                    _current_field(record, header, "start")
                if start == previous_start:
                    return current
                header = storage._patch_header(header, record, {"start": start})
                change = {"before": previous_start, "after": start}
            else:
                change = write_entry(self.root, path, data, lines, newline, updated, accepted_manual_revision,
                                     record=record, state_out=state_out)
            if change is None:
                return current
            history_entry = {**change, "field": field, "actor": actor, "updated": updated}
            s_path, s_before, s_after = _prepare_history(
                self.root, record, lines, history_entry, gantt_entries=state_out.get("ganttEntries")
            )
            after = header + "".join(lines).encode()
            saved, _ = storage._parse_record(path, after, kinds=("task",), optional_scalars=TASK_SCALARS)
            plan_transaction.publish(self.root, [(path, before, after), (s_path, s_before, s_after, path)])
            state_store.apply_revision(self.root, saved, state_bytes=s_after)
            return self._detail(path, saved)
