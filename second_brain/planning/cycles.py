"""Close a plan by publishing one dated, readable Markdown snapshot in the plan."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from ..work.api import CardEntry, FileChange

from datetime import datetime, timezone
import re

from ..core import state_store, storage
from .cycle_snapshots import (
    CYCLE_SEAL as CYCLE_SEAL,
    SNAPSHOT_DATES,
    SNAPSHOT_DIVIDER,
    SNAPSHOT_END,
    SNAPSHOT_META,
    SNAPSHOT_ROW,
    SNAPSHOT_TABLE,
    row_cells,
    snapshot_digest,
    okr_lines,
    project_lines,
    closed_metadata as closed_metadata,
    frozen_rows as frozen_rows,
)
from .cycle_facts import freeze_event_links
from .gantt_groups import GanttGroups
from .gantt_report import freeze_report_edits, freeze_report_fragments
from .gantt_outcomes import delivery_context
from .report_months import freeze_report_events
from ..okr.api import KeyResults
from .planning import Planning
from ..project_records.api import included_projects


class Cycles:
    def __init__(self, root: str | Path) -> None:
        self.planning = Planning(root)

    def _preview(self, entry: CardEntry) -> dict[str, Any]:
        path, _, plan, _ = entry
        closed = closed_metadata(plan)
        if closed is not None:
            return {**self.planning.plan_view(path, plan), "revision": closed["revision"]}
        view, structure = KeyResults(self.planning.root).active_board(path, plan, validate_dates=True, metric_history=True)
        included = included_projects(self.planning.root, plan)
        if included:
            view["includedProjects"] = included
        journals = GanttGroups(self.planning.root).snapshot(entry)
        if journals:
            view["groupJournals"] = journals
        view["eventLinks"] = freeze_event_links(self.planning, view["items"])
        view["reportEvents"] = freeze_report_events(self.planning.root, view, structure)
        view["deliveryContext"] = delivery_context(self.planning.root, plan["id"], structure["objectives"])
        view["reportFragments"] = freeze_report_fragments(self.planning.root, plan["id"])
        view["reportEdits"] = freeze_report_edits(self.planning.root, plan["id"])
        return {**view, "okr": structure, "revision": snapshot_digest(["close-plan-okr", view, structure])}

    def preview(self, plan_id: str) -> dict[str, Any]:
        with storage.vault_lock(self.planning.root, write=False):
            view = self._preview(self.planning.find("plan", plan_id))
            if "includedProjects" in view:
                view["includedProjectCount"] = len(view.pop("includedProjects"))
            view.pop("groupJournals", None)
            view.pop("eventLinks", None)
            view.pop("reportEvents", None)
            view.pop("reportEdits", None)
            view.pop("reportFragments", None)
            view.pop("deliveryContext", None)
            structure = view.pop("okr", None)
            if structure and structure["objectives"]:
                goals = structure["objectives"]
                view["okrCounts"] = {"objectives": len(goals), "results": sum(len(g["results"]) for g in goals)}
            return view

    def _confirmed(self, entry: CardEntry, revision: str) -> dict[str, Any]:
        try:
            preview = self._preview(entry)
        except (ValueError, FileNotFoundError) as error:
            raise storage.ConflictError(f"Повторите предпросмотр закрытия. {error}") from error
        if preview["revision"] != revision:
            raise storage.ConflictError("Итог плана изменился. Повторите предпросмотр закрытия.")
        return preview

    def close(self, plan_id: str, revision: str) -> dict[str, Any]:
        if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{64}", revision):
            raise ValueError("Укажите версию предварительного итога.")
        with storage.write_lock(self.planning.root):
            entry = self.planning.find("plan", plan_id)
            path, original, plan, header = entry
            preview = self._confirmed(entry, revision)
            if preview["status"] == "closed":
                return {**preview, "replayed": True}

            rows = preview["items"]
            instant = datetime.now(timezone.utc)
            # Keep the same reporting day as measurements, due changes and
            # confirmations made around local midnight. The instant is unchanged.
            closed_at = instant.isoformat(timespec="microseconds")
            meta = {"version": 1, "id": plan_id, "title": plan["title"], "revision": revision,
                    "closedAt": closed_at, "closedDay": instant.astimezone().date().isoformat(),
                    "eventLinks": preview["eventLinks"], "deliveryContext": preview["deliveryContext"],
                    "reportFragments": preview["reportFragments"],
                    "okr": preview["okr"], "reportEvents": preview["reportEvents"], "reportEdits": preview["reportEdits"]}
            if preview.get("exclusions"):
                meta["exclusions"] = preview["exclusions"]
            if preview.get("groupJournals"):
                meta["groupJournals"] = preview["groupJournals"]
            if preview.get("includedProjects"):
                meta["includedProjects"] = preview["includedProjects"]
            if preview["okr"]["objectives"]:
                meta["path"] = path.relative_to(self.planning.root).as_posix()
            newline = storage.header_newline(header)
            lines = ["", "## Итог цикла", "", "План — " + storage.markdown_label(plan["title"]), "",
                     "Момент закрытия (UTC) — " + closed_at, "",
                     *project_lines(meta), *okr_lines(meta, rows),
                     SNAPSHOT_TABLE, SNAPSHOT_DIVIDER]
            for row in rows:
                link = (storage.markdown_link("Открыть", self.planning.root / row["path"], path.parent)
                        if row["path"] else "—")
                lines.append(row_cells(row) + link + " |")
            lines.append("")
            body = plan["body"]
            if body and not body.endswith(("\n", "\r")):
                body += newline
            header = storage.patch_header(header, plan, {CYCLE_SEAL: snapshot_digest([meta, rows])})
            saved = header + (body + newline.join(lines)).encode()
            record, _ = storage.parse_record(path, saved, kinds=("plan",), optional_scalars=(CYCLE_SEAL,))
            snapshot_payload = {"meta": meta, "rows": rows}
            record["_closed_snapshot"] = snapshot_payload
            s_path, s_before, s_after = state_store.prepare_domains(
                self.planning.root, "plan", plan_id, {"closedSnapshot": snapshot_payload}
            )
            state_store.apply_revision(self.planning.root, record, state_bytes=s_after)
            result = self.planning.plan_view(path, record)
            # Native Markdown editors do not take the CLI lock. Recheck the other
            # files once the snapshot is ready; publish_transaction guards the plan itself.
            self._confirmed(entry, revision)
            tx: list[FileChange] = [(path, original, saved)]
            if s_after != s_before:
                tx.append((s_path, s_before, s_after, path))
            storage.publish_transaction(self.planning.root, tx)
            return {**result, "revision": revision, "replayed": False}


def resolve_active_plan_id(root: Path, identifier: str | None = None) -> str:
    """Return identifier if provided; otherwise auto-select the single active plan or raise an actionable error."""
    if isinstance(identifier, str) and identifier.strip():
        return identifier.strip()
    active = []
    for _, _, plan, _ in Planning(root).entries("plan"):
        if closed_metadata(plan) is None:
            active.append((plan["id"], plan["title"]))
    if len(active) == 1:
        return active[0][0]
    if not active:
        raise ValueError("Нет активного плана; укажите plan_id закрытого плана.")
    choices = ", ".join(f"{pid} ({title})" for pid, title in active[:5])
    raise ValueError(f"Найдено несколько активных планов ({len(active)}); укажите plan_id: {choices}.")
