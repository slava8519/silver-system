"""Budgeted access to Gantt reports, outcomes and metric settings."""

from __future__ import annotations

from argparse import Namespace
from pathlib import Path
from typing import Any

from ...core import api as core
from ...planning.api import Gantt, GanttReport, set_metric
from ...vault import api as vault_api
from ..cli.gantt_report_cli import report_page
from ..cli.plan_tree import outcome_page
from . import mcp_budgets, mcp_plan_budgets
from .mcp_schemas import optional_bool, optional_str, pick_id, require_str

Row = dict[str, Any]


def _metrics(root: Path, identifier: str, result: str | None, objective: str | None, limit: int, offset: int,
             budget: int, compact: bool, *, as_of: str | None = None, metric_month: str | None = None) -> Row:
    view = Gantt(root).view(identifier, as_of=as_of, metric_month=metric_month)
    rows = [r for r in view["metrics"] if (not result or r["resultId"] == result)
            and (not objective or r["objectiveId"] == objective)]
    if compact:
        histories = {"history", "baselineHistory", "targetHistory", "resolutionHistory"}
        rows = [{k: v for k, v in r.items() if k not in histories} for r in rows]
    data = {"id": identifier, "revision": view["revision"], "historical": view["status"] == "closed",
            **({"metricMonth": view["metricMonth"]} if "metricMonth" in view else {}),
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
    "report": _READ | {"date", "as_of", "snapshot_id", "result_id", "objective_id", "legacy", "metric_month"},
    "metrics": _READ | {"result_id", "objective_id", "as_of", "metric_month"},
    "outcomes": _READ | {"owner_key"},
    "edit_report": {"date", "revision", "cells", "legacy"},
    "edit_brief": {"date", "revision", "fragments", "metric_month"},
    "save_report": {"date", "revision", "legacy", "metric_month"},
    "set_metric": {"revision", "result_id", "criterion_id", "owner", "points", "short_label"},
    "set_outcome": {"revision", "owner_key", "mode", "start", "due", "due_quarter", "due_month",
                    "proposed_month", "clear_proposal", "clear_deadline", "customer_decision",
                    "completed", "confirmed_on_time", "owner_confirmed", "reason", "sources"},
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
        extra: dict[str, Any] = {}
        if "start" in args:
            extra["start"] = optional_str(args, "start")
        if "completed" in args:
            extra["completed"] = optional_str(args, "completed")
        outcome = vault_api.gantt_outcome(
            root, identifier, require_str(args, "owner_key"), revision=require_str(args, "revision"),
            mode=require_str(args, "mode"), due=optional_str(args, "due"), actor="ai",
            due_quarter=optional_str(args, "due_quarter"),
            due_month=optional_str(args, "due_month"),
            proposed_month=optional_str(args, "proposed_month"),
            clear_proposal=optional_bool(args, "clear_proposal", False),
            clear_deadline=optional_bool(args, "clear_deadline", False),
            customer_decision=optional_bool(args, "customer_decision", False),
            confirmed_on_time=optional_bool(args, "confirmed_on_time", False),
            owner_confirmed=optional_bool(args, "owner_confirmed", False),
            reason=optional_str(args, "reason") or "", sources=args.get("sources"),
            interface="mcp", **extra,
        )
        return {key: outcome[key] for key in ("id", "ownerKey", "revision", "changed")}
    metric_month = optional_str(args, "metric_month")
    if action == "metrics":
        return _metrics(root, identifier, result, objective, limit, offset, budget, compact,
                        as_of=optional_str(args, "as_of"), metric_month=metric_month)
    if action == "set_metric":
        if not isinstance(args.get("points"), list):
            raise ValueError("Provide the complete list of metric points.")
        saved = set_metric(root, identifier, require_str(args, "result_id"), require_str(args, "criterion_id"),
                           owner=require_str(args, "owner"), points=args["points"], revision=require_str(args, "revision"),
                           short_label=args.get("short_label"))
        return {key: value for key, value in saved.items() if key != "points"}

    legacy = optional_bool(args, "legacy", False)
    service = GanttReport(root, legacy=legacy, metric_month=metric_month)
    if action == "report":
        snapshot_id = optional_str(args, "snapshot_id")
        if snapshot_id is not None and metric_month is not None:
            raise ValueError("Снимок сохраняет исходный период измерения.")
        day_arg = optional_str(args, "date")
        as_of_arg = optional_str(args, "as_of")
        if day_arg is not None and as_of_arg is not None and day_arg != as_of_arg:
            raise ValueError("Specify either 'date' or 'as_of', not differing values.")
        data = service.view(identifier, day_arg if day_arg is not None else as_of_arg, snapshot_id=snapshot_id)
        return _report(data, result, objective, limit, offset, budget, compact)
    day, revision = require_str(args, "date"), require_str(args, "revision")
    if action == "edit_report":
        if not isinstance(args.get("cells"), list):
            raise ValueError("Provide a list of report cells.")
        data = service.edit(identifier, day, revision, args["cells"], actor="ai")
    elif action == "edit_brief":
        if not isinstance(args.get("fragments"), list):
            raise ValueError("Provide a list of report fragments.")
        data = service.brief(identifier, day, revision, args["fragments"], actor="ai")
    elif action == "save_report":
        data = service.save(identifier, day, revision)
    else:
        raise ValueError("Unknown report operation.")
    return {key: data[key] for key in ("id", "revision", "planRevision", "asOf", "snapshotId")}
