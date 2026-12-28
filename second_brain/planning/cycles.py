"""Close a plan by publishing one dated, readable Markdown snapshot in the plan."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping
from ..work.api import (
    CYCLE_SEAL as CYCLE_SEAL,
    SNAPSHOT_DATES,
    SNAPSHOT_DIVIDER,
    SNAPSHOT_END,
    SNAPSHOT_META,
    SNAPSHOT_ROW,
    SNAPSHOT_TABLE,
    CardEntry,
    FileChange,
    closed_metadata as closed_metadata,
    frozen_rows as frozen_rows,
    okr_lines,
    project_lines,
    row_cells,
    snapshot_digest,
)

from datetime import datetime, timezone
import hashlib
import re

from ..core import state_store, storage
from ..core.types import PLAN_SCALARS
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
        if self.planning.plan_summary(path, plan, None).get("status") == "draft":
            raise storage.ConflictError(
                "Нельзя закрыть черновик плана. Сначала утвердите план через plan-activate или удалите черновик через plan-delete."
            )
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

    def prepare_close(
        self,
        plan_id: str,
        revision: str | None = None,
        *,
        as_of: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        if as_of is not None and storage.iso_date(as_of) is None:
            raise ValueError("Укажите дату закрытия в формате ГГГГ-ММ-ДД.")
        if request_id is not None and (
            not isinstance(request_id, str)
            or not request_id.strip()
            or len(request_id) > 128
            or request_id.splitlines() != [request_id]
            or "\0" in request_id
        ):
            raise ValueError("Некорректный идентификатор запроса request_id.")
        if revision is not None and (not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{64}", revision)):
            raise ValueError("Укажите версию предварительного итога.")

        entry = self.planning.find("plan", plan_id)
        path, original, plan, header = entry
        closed = closed_metadata(plan)
        if closed is None and self.planning.plan_summary(path, plan, None).get("status") == "draft":
            raise storage.ConflictError(
                "Нельзя закрыть черновик плана. Сначала утвердите план через plan-activate или удалите черновик через plan-delete."
            )
        if revision is not None:
            preview = self._confirmed(entry, revision)
        else:
            preview = self._preview(entry)
            revision = preview["revision"]
        req_fp = snapshot_digest(["plan.close", plan_id, revision, as_of])
        if preview["status"] == "closed":
            return {
                "tx_ops": [],
                "entries": [],
                "guards": [],
                "target_kind": "plan",
                "target_id": plan_id,
                "summary": {"action": "plan.close", "targetKind": "plan", "targetId": plan_id, "title": plan["title"]},
                "result": {**preview, "replayed": True},
                "request_fingerprint": req_fp,
            }

        rows = preview["items"]
        instant = datetime.now(timezone.utc)
        # Keep the same reporting day as measurements, due changes and
        # confirmations made around local midnight. The instant is unchanged.
        closed_at = instant.isoformat(timespec="microseconds")
        closed_day = as_of if as_of is not None else instant.astimezone().date().isoformat()
        meta = {"version": 1, "id": plan_id, "title": plan["title"], "revision": revision,
                "closedAt": closed_at, "closedDay": closed_day,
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
        record, _ = storage.parse_record(path, saved, kinds=("plan",), optional_scalars=PLAN_SCALARS)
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

        plan_rel = path.relative_to(self.planning.root).as_posix()
        state_rel = s_path.relative_to(self.planning.root).as_posix()
        tx_ops: list[FileChange] = [(path, original, saved)]
        entries: list[dict[str, Any]] = [{
            "relPath": plan_rel,
            "recordKind": "plan",
            "recordId": plan_id,
            "action": "update",
            "beforeBytes": original,
            "afterBytes": saved,
            "pairedPath": None,
        }]
        if s_after != s_before:
            tx_ops.append((s_path, s_before, s_after, path))
            entries.append({
                "relPath": state_rel,
                "recordKind": "plan",
                "recordId": plan_id,
                "action": "create" if s_before is None else "update",
                "beforeBytes": s_before,
                "afterBytes": s_after,
                "pairedPath": plan_rel,
            })

        guards = _build_close_guards(
            self.planning.root,
            plan_id=plan_id,
            plan_rel=plan_rel,
            state_rel=state_rel,
            rows=rows,
            preview=preview,
            entries=entries,
        )
        return {
            "tx_ops": tx_ops,
            "entries": entries,
            "guards": guards,
            "target_kind": "plan",
            "target_id": plan_id,
            "summary": {
                "action": "plan.close",
                "targetKind": "plan",
                "targetId": plan_id,
                "title": plan["title"],
                "closedAt": closed_at,
            },
            "result": {**result, "revision": revision, "replayed": False},
            "request_fingerprint": req_fp,
        }

    def close(self, plan_id: str, revision: str) -> dict[str, Any]:
        if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{64}", revision):
            raise ValueError("Укажите версию предварительного итога.")
        with storage.write_lock(self.planning.root):
            prepared = self.prepare_close(plan_id, revision)
            if prepared["tx_ops"]:
                storage.publish_transaction(self.planning.root, prepared["tx_ops"])
            return dict(prepared["result"])


def _build_close_guards(
    root: Path,
    *,
    plan_id: str,
    plan_rel: str,
    state_rel: str,
    rows: list[dict[str, Any]],
    preview: Mapping[str, Any],
    entries: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    guards: list[dict[str, Any]] = [
        {
            "guard_type": "file_sha256",
            "target_kind": e["recordKind"],
            "target_id": e["recordId"],
            "rel_path": e["relPath"],
            "expected": {
                "sha256": hashlib.sha256(e["afterBytes"]).hexdigest(),
                "byteLen": len(e["afterBytes"]),
            },
        }
        for e in entries
        if e["afterBytes"] is not None
    ]
    snapshot_task_revisions = {
        row["id"]: row["revision"]
        for row in rows
        if row.get("id") and not row.get("missing") and row.get("revision")
    }
    objectives = preview.get("okr", {}).get("objectives", [])
    snapshot_kr_revisions = {
        kr["id"]: kr["revision"]
        for goal in objectives
        for kr in goal.get("results", ())
        if kr.get("id") and kr.get("revision")
    }
    affected_paths = list(dict.fromkeys([
        plan_rel,
        state_rel,
        *(goal["path"] for goal in objectives if goal.get("path")),
        *(kr["path"] for goal in objectives for kr in goal.get("results", ()) if kr.get("path")),
        *(row["path"] for row in rows if row.get("path")),
    ]))
    _, gantt_reports = state_store.get_domain(root, "plan", plan_id, "ganttReports")
    snapshots = gantt_reports.get("snapshots", []) if isinstance(gantt_reports, Mapping) else []
    guards.append({
        "guard_type": "plan_state",
        "target_kind": "plan",
        "target_id": plan_id,
        "rel_path": plan_rel,
        "expected": {
            "kind": "plan_close",
            "planId": plan_id,
            "snapshotTaskRevisions": snapshot_task_revisions,
            "snapshotKrRevisions": snapshot_kr_revisions,
            "snapshotAffectedPaths": affected_paths,
            "reportSnapshotsCount": len(snapshots),
        },
    })
    return guards


def prepare_close(
    root: Path | str,
    identifier: str,
    revision: str | None = None,
    *,
    as_of: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Stage plan closure under caller's write_lock."""
    return Cycles(root).prepare_close(identifier, revision, as_of=as_of, request_id=request_id)


def resolve_active_plan_id(root: Path, identifier: str | None = None) -> str:
    """Return identifier if provided; otherwise auto-select the single active plan or raise an actionable error."""
    if isinstance(identifier, str) and identifier.strip():
        return identifier.strip()
    planning = Planning(root)
    active: list[tuple[str, str]] = []
    drafts: list[tuple[str, str]] = []
    for path, _, plan, _ in planning.entries("plan"):
        status = planning.plan_summary(path, plan, closed_metadata(plan)).get("status")
        if status == "active":
            active.append((plan["id"], plan["title"]))
        elif status == "draft":
            drafts.append((plan["id"], plan["title"]))
    if len(active) == 1:
        return active[0][0]
    if not active:
        if drafts:
            choices = ", ".join(f"{pid} ({title})" for pid, title in drafts[:5])
            raise ValueError(
                f"Нет активного плана; найдены черновики ({len(drafts)}): {choices}. "
                "Укажите plan_id или утвердите черновик через plan-activate."
            )
        raise ValueError("Нет активного плана; укажите plan_id закрытого плана.")
    choices = ", ".join(f"{pid} ({title})" for pid, title in active[:5])
    raise ValueError(f"Найдено несколько активных планов ({len(active)}); укажите plan_id: {choices}.")
