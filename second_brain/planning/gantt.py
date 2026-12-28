"""Read plan timelines and edit sourced row details on their canonical Markdown task."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from datetime import date, datetime, timezone
import inspect

from ..core import plan_transaction, state_store, storage
from ..work.api import (
    SNAPSHOT_ROW,
    TASK_SCALARS,
    closed_metadata,
    current_field,
    frozen_rows,
    outline as plan_outline,
    task_terminal_state,
)
from .dependencies import predecessor_line
from ..core.evidence import linked_source, require_event_date, verify_sources
from .gantt_metrics import plan_metrics, metric_window
from .gantt_outcomes import delivery_context
from .delivery_projection import decisions_for, placement, plan_day, work_summary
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
from .planning import Planning
from .schedule import resolved_history, schedule_history, validate_start


class Gantt:
    def __init__(self, root: str | Path) -> None:
        self.planning = Planning(root)
        self.root = self.planning.root

    def view(
        self, plan_id: str, *, include_metrics: bool = True, as_of: str | None = None,
        metric_month: str | None = None, raw_metrics: bool = False,
    ) -> dict[str, Any]:
        if as_of is not None and not storage.iso_date(as_of):
            raise ValueError("Укажите дату среза в формате ГГГГ-ММ-ДД.")
        with storage.vault_lock(self.root, write=False), state_store.read_snapshot():
            board = KeyResults(self.root).board(plan_id, metric_history=include_metrics, as_of=as_of)
            plan = board["plan"]
            frozen = closed_metadata(self.planning.find("plan", plan_id)[2]) if plan["status"] == "closed" else None
            if frozen:
                context = visible_snapshot(self.root, frozen.get("deliveryContext", {}))
            else:
                context = delivery_context(self.root, plan_id, board["objectives"])
            plan_order: dict[str, Any] | None = None
            if not frozen:
                has_order, raw_order = state_store.get_domain(self.root, "plan", plan_id, "planOrder")
                if has_order and isinstance(raw_order, Mapping) and (
                    raw_order.get("objectiveOrder") or raw_order.get("resultOrder")
                ):
                    plan_order = dict(raw_order)
        today = (frozen.get("closedDay") or plan["closedAt"][:10]) if frozen else date.today().isoformat()
        day = as_of or today
        tree = plan_outline(board, plan_order=plan_order)
        tasks = {t["id"]: t for t in board["items"]}
        outline = []
        by_key: dict[str, dict[str, Any]] = {}
        for goal in board["objectives"]:
            results = []
            for kr in goal["results"]:
                kr_fields = ("id", "title", "taskIds", "exclusion", "revision", "outcome", "krKind", "weight")
                summary = {**work_summary(kr, tasks, today), **placement(kr.get("outcome"))}
                results.append({**{k: kr[k] for k in kr_fields if k in kr}, **summary})
                result_meta = {k: kr[k] for k in ("krKind", "weight") if k in kr}
                by_key["result/" + kr["id"]] = {**summary, **result_meta}
            count = context.get("composition", {}).get(goal["id"], {})
            summary = {**work_summary(goal, tasks, today), "composition": count}
            included = [r for r in results if not r.get("exclusion")]
            if included and all(r["planned"] for r in included) and summary["workReadiness"] is None:
                summary["planned"] = True
            by_key["objective/" + goal["id"]] = summary
            goal_fields = ("id", "title", "direction", "directionTitle", "exclusion", "outcome")
            outline.append({**{k: goal[k] for k in goal_fields if k in goal}, **summary, "results": results})
        for row in tree:
            row.update(by_key.get(row["key"], {}))
            if row["kind"] == "task":
                task = tasks.get(row["id"], {})
                row["planned"] = bool(task.get("start") and task["start"] > today
                                      and not task.get("completed") and not task.get("readiness"))
        result = {**plan, "items": board["items"], "objectives": outline, "tree": tree,
                  "composition": context.get("composition", {}),
                  "decisions": decisions_for(outline, context.get("transfers", []), plan_id, today, tasks),
                  "progress": board.get("progress"), "hierarchyRecorded": board["hierarchyRecorded"],
                  **({"planOrder": plan_order} if plan_order is not None else {})}
        if include_metrics:
            metrics = plan_metrics(board)
            month = (day[:7] if as_of is not None else plan_day(plan, day)[:7]) if metric_month is None else metric_month
            result["metrics"] = metrics if raw_metrics else metric_window(metrics, min(day, today), month)
            result["metricMonth"] = month
        return result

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
        fields = row_fields(record, all_entries=all_entries, root=self.root)
        for index, event in enumerate(fields["history"]):
            if event.get("field") in ("start", "baseline") and event.get("sources"):
                fields["history"][index] = next(resolved_history(self.root, [event]))
        summary = self.planning.task_summary(path, record, self.planning.project_directions([record]))
        if resolution is not None:
            summary["terminalState"] = task_terminal_state({**record, "resolution": resolution})
        return {**summary,
                "readiness": current_readiness(self.root, record),
                **({"resolution": resolution} if resolution else {}),
                "scheduleHistory": list(resolved_history(self.root, reversed(dates[-8:]))), "scheduleHistoryTotal": len(dates),
                **visible_snapshot(self.root, fields)}

    def edit(
        self,
        data: dict[str, Any],
        *,
        accepted_manual_revision: str | None = None,
        distinct: bool = False,
        entry_kind: str | None = None,
    ) -> dict[str, Any]:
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
                start = validate_start(record, data["value"])
                previous_start = record.get("start")
                if previous_start is None:
                    # The reader also returns None for opaque, owner-defined YAML values.
                    current_field(record, header, "start")
                if start == previous_start:
                    return current
                header = storage.patch_header(header, record, {"start": start})
                change = {"before": previous_start, "after": start}
            else:
                entry_payload = data if entry_kind is None or "entryKind" in data else {**data, "entryKind": entry_kind}
                write_kwargs: dict[str, Any] = {"record": record, "state_out": state_out, "distinct": distinct}
                if entry_kind is not None and "entry_kind" in inspect.signature(write_entry).parameters:
                    write_kwargs["entry_kind"] = entry_kind
                change = write_entry(
                    self.root, path, entry_payload, lines, newline, updated, accepted_manual_revision, **write_kwargs
                )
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
