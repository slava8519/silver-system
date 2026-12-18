"""Budgeted access to Gantt reports, outcomes and metric settings."""

from __future__ import annotations

from argparse import Namespace
from pathlib import Path
from typing import Any

from ...core import api as core
from ...planning.api import Gantt, GanttReport, set_metric, set_outcome
from ..cli.gantt_report_cli import report_page
from ..cli.plan_tree import outcome_page
from . import mcp_budgets, mcp_plan_budgets
from .mcp_schemas import optional_bool, optional_str, pick_id, require_str

Row = dict[str, Any]


def _metrics(root: Path, identifier: str, result: str | None, objective: str | None, limit: int, offset: int,
             budget: int, compact: bool) -> Row:
    view = Gantt(root).view(identifier)
    rows = [r for r in view["metrics"] if (not result or r["resultId"] == result)
            and (not objective or r["objectiveId"] == objective)]
    if compact:
        histories = {"history", "baselineHistory", "targetHistory", "resolutionHistory"}
        rows = [{k: v for k, v in r.items() if k not in histories} for r in rows]
    data = {"id": identifier, "revision": view["revision"], "historical": view["status"] == "closed",
            **core.page(rows, limit, offset)}
    return mcp_plan_budgets.budget_paged_list(data, offset=offset, max_chars=budget)


def _report(data: Row, result: str | None, objective: str | None, limit: int, offset: int, budget: int, compact: bool) -> Row:
    while limit > 0:
        page = report_page(data, Namespace(result=result, objective=objective, limit=limit, offset=offset, full=not compact))
        if mcp_budgets.json_utf8_bytes(page) <= budget:
            return page
        if limit == 1:
            break
        total = max(page["rowsTotal"], page["transfersTotal"], page["snapshotsTotal"])
        limit = min(limit - 1, max(1, total - offset - 1))
    raise ValueError("Increase max_chars or request compact=true to read a complete report row.")


_READ = {"limit", "offset"}
_FIELDS = {
    "report": _READ | {"date", "snapshot_id", "result_id", "objective_id"},
    "metrics": _READ | {"result_id", "objective_id"},
    "outcomes": _READ | {"owner_key"},
    "edit_report": {"date", "revision", "cells"},
    "save_report": {"date", "revision"},
    "set_metric": {"revision", "result_id", "criterion_id", "owner", "points", "short_label"},
    "set_outcome": {"revision", "owner_key", "mode", "start", "due", "due_quarter", "completed",
                    "confirmed_on_time", "reason", "sources"},
}


def execute(root: Path, args: Row, action: str, *, limit: int, offset: int, budget: int, compact: bool) -> Row:
    identifier = pick_id(args, "id", "plan_id")
    if args.keys() - ({"action", "id", "plan_id", "compact", "max_chars", "actor"} | _FIELDS[action]):
        raise ValueError(f"Provide only fields for {action}.")
    if args.get("actor", "ai") != "ai":
        raise ValueError("Use the dashboard for manual decisions.")
    if any(args[k] != identifier for k in ("id", "plan_id") if k in args):
        raise ValueError("Provide one plan ID.")
    result = require_str(args, "result_id") if "result_id" in args else None
    objective = require_str(args, "objective_id") if "objective_id" in args else None
    if objective and result:
        raise ValueError("Select one objective or one result.")
    if action in ("outcomes", "set_outcome"):
        if action == "outcomes":
            page = outcome_page(root, identifier, optional_str(args, "owner_key"), limit=limit, offset=offset, compact=compact)
            return mcp_plan_budgets.budget_paged_list(page, offset=offset, max_chars=budget)
        outcome = set_outcome(root, identifier, require_str(args, "owner_key"), revision=require_str(args, "revision"),
                              mode=require_str(args, "mode"), due=optional_str(args, "due"), actor="ai",
                              due_quarter=optional_str(args, "due_quarter"), completed=optional_str(args, "completed"),
                              confirmed_on_time=optional_bool(args, "confirmed_on_time"),
                              reason=optional_str(args, "reason") or "", sources=args.get("sources"),
                              **({"start": optional_str(args, "start")} if "start" in args else {}))
        return {key: outcome[key] for key in ("id", "ownerKey", "revision", "changed")}
    if action == "metrics":
        return _metrics(root, identifier, result, objective, limit, offset, budget, compact)
    if action == "set_metric":
        if not isinstance(args.get("points"), list):
            raise ValueError("Provide the complete list of metric points.")
        saved = set_metric(root, identifier, require_str(args, "result_id"), require_str(args, "criterion_id"),
                           owner=require_str(args, "owner"), points=args["points"], revision=require_str(args, "revision"),
                           short_label=args.get("short_label"))
        return {key: value for key, value in saved.items() if key != "points"}

    service = GanttReport(root, legacy=True)
    if action == "report":
        data = service.view(identifier, optional_str(args, "date"), snapshot_id=optional_str(args, "snapshot_id"))
        return _report(data, result, objective, limit, offset, budget, compact)
    day, revision = require_str(args, "date"), require_str(args, "revision")
    if action == "edit_report":
        if not isinstance(args.get("cells"), list):
            raise ValueError("Provide a list of report cells.")
        data = service.edit(identifier, day, revision, args["cells"], actor="ai")
    elif action == "save_report":
        data = service.save(identifier, day, revision)
    else:
        raise ValueError("Unknown report operation.")
    return {key: data[key] for key in ("id", "revision", "planRevision", "asOf", "snapshotId")}
