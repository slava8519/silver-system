"""Read plan timelines and edit sourced row details on their canonical Markdown task."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from datetime import datetime, timezone

from ..core import plan_transaction, state_store, storage
from .cycle_snapshots import SNAPSHOT_ROW, closed_metadata, frozen_rows
from .dependencies import predecessor_line
from ..core.evidence import linked_source, require_event_date, verify_sources
from .gantt_metrics import plan_metrics
from .gantt_core import (
    CHANGE_MARKER,
    GANTT_END,
    HEADINGS,
    MAX_HISTORY,
    MAX_LATEST,
    GANTT_OPEN,
    REFS_MARKER,
    STRUCTURAL_ROW,
    render_block,
    parse_changes,
    changes_for,
    deleted_brief,
    text_digest,
    empty_brief,
    read_entries,
    initial_empty_brief,
    journal_regions,
    parse_payload,
    prepare_history,
    row_fields,
    source_keys,
    normalize_lines,
    section_window,
    write_entry,
)
from ..okr.api import KeyResults, current_readiness, current_resolution, visible_snapshot
from .plan_core import TASK_SCALARS, current_field, validate_due
from .plan_tree_core import outline as plan_outline
from .planning import Planning
from .schedule import resolved_history, schedule_history


class Gantt:
    def __init__(self, root: str | Path) -> None:
        self.planning = Planning(root)
        self.root = self.planning.root

    def view(self, plan_id: str, *, include_metrics: bool = True) -> dict[str, Any]:
        board = KeyResults(self.root).board(plan_id, metric_history=include_metrics)
        outline = [{**{k: goal[k] for k in ("id", "title", "direction", "directionTitle", "exclusion", "outcome") if k in goal},
                    "results": [{k: kr[k] for k in ("id", "title", "taskIds", "exclusion", "revision", "outcome") if k in kr}
                                for kr in goal["results"]]}
                   for goal in board["objectives"]]
        return {**board["plan"], "items": board["items"], "objectives": outline, "tree": plan_outline(board),
                **({"metrics": plan_metrics(board)} if include_metrics else {}),
                "progress": board.get("progress"), "hierarchyRecorded": board["hierarchyRecorded"]}

    def detail(self, task_id: str, *, all_entries: bool = False) -> dict[str, Any]:
        path, _, record, _ = self.planning.find("task", task_id)
        return self._detail(path, record, all_entries=all_entries)

    def row_source(self, kind: str, identifier: str, member: str) -> dict[str, Any]:
        """Resolve the current Markdown line by stable row or dependency IDs."""
        if kind == "snapshot":
            path, raw, record, _ = self.planning.find("plan", identifier)
            meta = closed_metadata(record)
            rows = frozen_rows(record, meta) if meta else []
            line = next((row["snapshotLine"] for row in rows if row["id"] == member), None)
        elif kind == "dependency":
            path, raw, record, _ = self.planning.find("task", identifier)
            line = predecessor_line(record, member, root=self.root)
        else:
            raise ValueError("Неизвестный источник строки Ганта.")
        if line is None:
            raise FileNotFoundError("Строка больше не найдена в записи.")
        text = raw.decode("utf-8").splitlines()[line - 1]
        if kind == "snapshot":  # Old plans embedded unfiltered machine state after the visible row.
            text = text.partition(SNAPSHOT_ROW)[0]
        return {"title": record["title"], "path": path.relative_to(self.root).as_posix(),
                "start": line, "text": text}

    def _detail(self, path: Path, record: Mapping[str, Any], *, all_entries: bool = False) -> dict[str, Any]:
        dates = schedule_history(record, path.relative_to(self.root).as_posix(), root=self.root)
        resolution = current_resolution(self.root, record)
        return {**self.planning.task_summary(path, record, self.planning.project_directions([record])),
                "readiness": current_readiness(self.root, record),
                **({"resolution": resolution} if resolution else {}),
                "scheduleHistory": list(resolved_history(self.root, reversed(dates[-8:]))), "scheduleHistoryTotal": len(dates),
                **visible_snapshot(self.root, row_fields(record, all_entries=all_entries, root=self.root))}

    def edit(self, data: dict[str, Any], *, accepted_manual_revision: str | None = None, distinct: bool = False) -> dict[str, Any]:
        if not isinstance(data, dict) or data.get("actor") not in ("ai", "manual"):
            raise ValueError("Укажите автора правки: manual или ai.")
        field, actor = data.get("field"), data["actor"]
        if field not in (*HEADINGS, "start"):
            raise ValueError("Выберите поле brief, latest или start.")
        task_id = data.get("id", "")
        with storage.write_lock(self.root):
            path, before, record, header = self.planning.find("task", task_id)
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
            state_out: dict[str, Any] = {}
            change: dict[str, Any] | None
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
                    current_field(record, header, "start")
                if start == previous_start:
                    return current
                header = storage.patch_header(header, record, {"start": start})
                change = {"before": previous_start, "after": start}
            else:
                change = write_entry(self.root, path, data, lines, newline, updated, accepted_manual_revision,
                                     record=record, state_out=state_out, distinct=distinct)
            if change is None:
                return current
            history_entry = {**change, "field": field, "actor": actor, "updated": updated}
            s_path, s_before, s_after = prepare_history(
                self.root, record, lines, history_entry, gantt_entries=state_out.get("ganttEntries")
            )
            after = header + "".join(lines).encode()
            saved, _ = storage.parse_record(path, after, kinds=("task",), optional_scalars=TASK_SCALARS)
            plan_transaction.publish(self.root, [(path, before, after), (s_path, s_before, s_after, path)])
            state_store.apply_revision(self.root, saved, state_bytes=s_after)
            return self._detail(path, saved)
