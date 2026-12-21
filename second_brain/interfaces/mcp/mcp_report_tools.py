"""MCP project_updates, report_manage, and report_read tool handlers."""

from __future__ import annotations

from pathlib import Path
import sqlite3
from typing import Any

from . import mcp_compact
from ...core import api as brief
from ..cli import report_cli
from .mcp_arguments import int_arg, required_int_arg
from .mcp_schemas import int_param, optional_bool, optional_str, pick_id, require_str
from ...projects import api as projects_api
from ...reports import api as reports
from ...vault import api as vault_api


def tool_project_updates(root: Path, args: dict[str, Any], *, default_compact: bool = False) -> dict[str, Any]:
    action = require_str(args, "action")
    project_id = require_str(args, "id")
    if action == "read":
        limit = int_arg(args, "limit", 5, minimum=1, maximum=100)
        offset = int_arg(args, "offset", 0, minimum=0)
        include_archived = optional_bool(args, "include_archived", True)
        compact = optional_bool(args, "compact", default_compact)
        result: dict[str, Any] = projects_api.read_updates(
            root,
            project_id,
            limit=limit,
            offset=offset,
            start=optional_str(args, "start"),
            end=optional_str(args, "end"),
            include_archived=include_archived,
        )
        if compact:
            compacted: dict[str, Any] = mcp_compact.compact_project_updates(result)
            return compacted
    elif action == "write":
        result = projects_api.write_update(
            root,
            project_id,
            field=require_str(args, "field"),
            revision=require_str(args, "revision"),
            text=require_str(args, "text"),
            actor=optional_str(args, "actor") or "ai",
            sources=args.get("sources"),
            date=optional_str(args, "date"),
            accepted_manual_revision=optional_str(args, "accepted_manual_revision"),
        )
    elif action == "close_desk":
        result = projects_api.close_desk(
            root,
            project_id,
            revision=require_str(args, "revision"),
            entry_id=optional_str(args, "entry_id"),
            text=optional_str(args, "text"),
            actor=optional_str(args, "actor") or "ai",
            resolution=optional_str(args, "resolution"),
            date=optional_str(args, "date"),
            sources=args.get("sources"),
            record_event=optional_bool(args, "record_event", True),
        )
    elif action == "archive_history":
        archived: dict[str, Any] = vault_api.rotate(
            root,
            project_id,
            as_of=optional_str(args, "as_of"),
            apply=optional_str(args, "apply"),
            reviewed_links=args.get("reviewed_links"),
            auto_archive=optional_bool(args, "auto_archive", False),
        )
        return archived
    else:
        raise ValueError(f"Unsupported project_updates action '{action}'.")

    for row in [result["brief"], *result.get("desk", ()), *result["events"]]:
        if row:
            brief.clip_fields(row, ("text",))
    return result


def report_templates_or_series(
    root: Path,
    action: str,
    args: dict[str, Any],
    *,
    language: str | None,
    limit: int,
    offset: int,
) -> dict[str, Any]:
    if action == "templates":
        body = optional_str(args, "body")
        if body is not None:
            saved_tpl: dict[str, Any] = reports.save_template(
                root,
                title=require_str(args, "title"),
                audience=require_str(args, "audience"),
                guidance=require_str(args, "guidance"),
                body=body,
                id=optional_str(args, "id"),
                revision=optional_str(args, "revision"),
                request_id=optional_str(args, "request_id"),
                language=language,
            )
            return saved_tpl
        template_id = optional_str(args, "id")
        if template_id is not None:
            got_tpl: dict[str, Any] = reports.get_template(
                root,
                template_id,
                version=int_param(args, "version", None, minimum=1),
                language=language,
            )
            return got_tpl
        tpl_list: dict[str, Any] = reports.list_templates(
            root,
            origin=optional_str(args, "origin"),
            match=optional_str(args, "match"),
            language=language,
            limit=limit,
            offset=offset,
        )
        return tpl_list
    title = optional_str(args, "title")
    if title is not None:
        created_series: dict[str, Any] = reports.create_series(
            root,
            title=title,
            template_id=require_str(args, "template_id"),
            cadence=require_str(args, "cadence"),
            start=require_str(args, "start"),
            request_id=optional_str(args, "request_id"),
            language=language,
        )
        return created_series
    series_id = optional_str(args, "id")
    if series_id is not None:
        got_series: dict[str, Any] = reports.get_series(root, series_id)
        return got_series
    series_list: dict[str, Any] = reports.list_series(
        root,
        due_on=optional_str(args, "due_on"),
        limit=limit,
        offset=offset,
    )
    return series_list


def tool_report_manage(root: Path, args: dict[str, Any], *, default_compact: bool = False) -> dict[str, Any]:
    action = require_str(args, "action")
    limit = int_arg(args, "limit", 20, minimum=1, maximum=100)
    offset = int_arg(args, "offset", 0, minimum=0)
    language = optional_str(args, "language")
    if action == "list":
        issues: dict[str, Any] = reports.list_issues(
            root,
            series_id=optional_str(args, "series_id"),
            match=optional_str(args, "match"),
            status=optional_str(args, "status"),
            limit=limit,
            offset=offset,
        )
        return issues
    if action == "show":
        issue: dict[str, Any] = reports.get_issue(root, require_str(args, "id"))
        if optional_bool(args, "brief", False):
            receipt: dict[str, Any] = report_cli.issue_receipt(issue)
            return receipt
        return issue
    if action == "source":
        src_out: dict[str, Any] = reports.read_issue_source(
            root,
            require_str(args, "id"),
            required_int_arg(args, "index", minimum=0),
        )
        return src_out
    if action == "save":
        saved: dict[str, Any] = reports.save_issue(
            root,
            title=require_str(args, "title"),
            template_id=require_str(args, "template_id"),
            template_version=required_int_arg(args, "template_version", minimum=1),
            body=require_str(args, "body"),
            sources=args.get("sources"),
            series_id=optional_str(args, "series_id"),
            start=optional_str(args, "start"),
            end=optional_str(args, "end"),
            as_of=optional_str(args, "as_of"),
            request_id=optional_str(args, "request_id"),
            template_revision=optional_str(args, "template_revision"),
            draft=optional_bool(args, "draft", False),
            language=language,
        )
        return saved
    if action == "edit":
        edited: dict[str, Any] = reports.edit_issue(
            root,
            require_str(args, "id"),
            revision=require_str(args, "revision"),
            body=require_str(args, "body"),
            sources=args.get("sources"),
        )
        return edited
    if action == "finalize":
        finalized: dict[str, Any] = reports.finalize_issue(
            root,
            require_str(args, "id"),
            revision=require_str(args, "revision"),
            reviewed_unavailable=args.get("reviewed_unavailable"),
        )
        return finalized
    if action in ("templates", "series"):
        return report_templates_or_series(
            root,
            action,
            args,
            language=language,
            limit=limit,
            offset=offset,
        )
    if action == "weekly_review":
        draft_id = optional_str(args, "draft_id")
        generation = int_param(args, "generation", None, minimum=0)
        if generation is not None and draft_id is None:
            raise ValueError("Parameter 'generation' requires 'draft_id'.")
        if draft_id is not None:
            if generation is None:
                raise ValueError("Missing required integer parameter 'generation' when 'draft_id' is provided.")
            if optional_bool(args, "warnings_only", False):
                raise ValueError("Parameter 'warnings_only' is not supported when staging a weekly review draft.")
            try:
                return vault_api.stage_weekly_review_draft(
                    root,
                    pick_id(args, "plan_id", "id"),
                    draft_id=draft_id,
                    generation=generation,
                    start=optional_str(args, "start"),
                    end=optional_str(args, "end"),
                    timezone_name=optional_str(args, "timezone") or "UTC",
                    gantt_url=optional_str(args, "gantt_url"),
                    previous=optional_str(args, "previous"),
                )
            except vault_api.OpLogVisibilityError as exc:
                raise ValueError(str(exc)) from exc
            except (ValueError, FileNotFoundError, OSError, sqlite3.Error, UnicodeError, TypeError):
                raise
            except Exception as exc:
                raise OSError(str(exc)) from exc
        limit_wr = int_arg(args, "limit", brief.DEFAULT_LIMIT, minimum=1, maximum=100)
        review_out: dict[str, Any] = reports.weekly_review(
            root,
            pick_id(args, "plan_id", "id"),
            start=optional_str(args, "start"),
            end=optional_str(args, "end"),
            timezone_name=optional_str(args, "timezone") or "UTC",
            gantt_url=optional_str(args, "gantt_url"),
            previous=optional_str(args, "previous"),
            save=optional_bool(args, "save", False),
            warnings_only=optional_bool(args, "warnings_only", False),
            limit=limit_wr,
            offset=offset,
        )
        return review_out
    if action == "period_events":
        compact = optional_bool(args, "compact", default_compact)
        res = projects_api.period_events(
            root,
            start=require_str(args, "start"),
            end=require_str(args, "end"),
            direction=optional_str(args, "direction"),
            include_directions=optional_bool(args, "include_directions", True),
            include_projects=optional_bool(args, "include_projects", True),
            include_desk=optional_bool(args, "include_desk", False),
            date_field=optional_str(args, "date_field") or "event",
            limit=limit,
            offset=offset,
        )
        if optional_bool(args, "include_quotes", False):
            # Use the same fully checked sources as the legacy full response, once per group.
            return {key: value for key, value in res.items() if key != "items"}
        if compact:
            compacted_events: dict[str, Any] = mcp_compact.compact_period_events(res)
            return compacted_events
        return res
    raise ValueError(f"Unsupported report_manage action '{action}'.")


def tool_report_read(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    action = require_str(args, "action")
    allowed = {"list", "show", "source", "templates", "series", "weekly_review", "period_events"}
    if action not in allowed:
        raise ValueError(f"Action '{action}' is not read-only; use report_manage for writes.")
    if action == "templates" and args.get("body") is not None:
        raise ValueError("Saving a report template is not allowed in report_read; use report_manage.")
    if action == "series" and args.get("title") is not None:
        raise ValueError("Creating a report series is not allowed in report_read; use report_manage.")
    if action == "weekly_review" and ("draft_id" in args or "generation" in args):
        raise ValueError("Staging a weekly review draft is not allowed in report_read; use report_manage.")
    if action == "weekly_review" and optional_bool(args, "save", False):
        raise ValueError("Saving a weekly review is not allowed in report_read; use report_manage.")
    clean = {**args, "save": False} if action == "weekly_review" else args
    return tool_report_manage(root, clean)
