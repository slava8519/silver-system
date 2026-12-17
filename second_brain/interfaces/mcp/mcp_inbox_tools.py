"""MCP inbox_manage and inbox_read tool handlers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ...core import api as brief
from ...inbox.api import (
    Batch,
    Capture,
    DEFAULT_MAX_PAGES,
    DEFAULT_WINDOW_SIZE,
    Inbox,
    import_file,
    MAX_INBOX_BUDGET,
    MAX_PAGES_LIMIT,
    MIN_INBOX_BUDGET,
    Routing,
    apply_chunk,
    archive_inbox,
    extract_inbox_text,
    is_extractable,
    prepare_chunk,
)
from ...vault.api import history_operation
from ..cli import intake_cli
from . import mcp_plan_budgets
from .mcp_arguments import int_arg
from .mcp_schemas import int_param, optional_bool, optional_str, pick_id, require_dict, require_str


def inbox_capture_file(root: Path, args: dict[str, Any], *, lang: str) -> dict[str, Any]:
    saved = import_file(root, Path(require_str(args, "file_path")))
    if optional_bool(args, "ocr", False) and is_extractable(saved["path"]):
        max_pages = int_arg(
            args,
            "max_pages",
            int(DEFAULT_MAX_PAGES),
            minimum=1,
            maximum=int(MAX_PAGES_LIMIT),
        )
        saved["extracted"] = extract_inbox_text(
            root,
            saved["path"],
            max_pages=max_pages,
            language=lang,
        )
    return saved


def inbox_chunk_action(root: Path, action: str, args: dict[str, Any], *, budget: int) -> dict[str, Any]:
    if action == "prepare_chunk":
        start_line = args.get("start_line")
        if start_line is not None and (type(start_line) is not int or start_line < 1):
            raise ValueError("Parameter 'start_line' must be a positive integer.")
        window_size = int_arg(args, "window_size", DEFAULT_WINDOW_SIZE, minimum=1)
        overlap = int_arg(args, "overlap", 5, minimum=0, maximum=10)
        include_catalog = args.get("include_catalog", "auto")
        return prepare_chunk(
            root,
            path=optional_str(args, "path"),
            start_line=start_line,
            window_size=window_size,
            overlap=overlap,
            direction=optional_str(args, "direction"),
            include_krs=optional_bool(args, "include_krs", True),
            include_catalog=include_catalog,
            max_chars=budget,
        )
    actions = args.get("actions")
    if not isinstance(actions, list) or not all(isinstance(item, dict) for item in actions):
        raise ValueError("Parameter 'actions' must be an array of objects.")
    suggestions = args.get("suggestions")
    if suggestions is not None and (
        not isinstance(suggestions, list) or not all(isinstance(item, dict) for item in suggestions)
    ):
        raise ValueError("Parameter 'suggestions' must be an array of objects.")
    return apply_chunk(
        root,
        chunk_id=require_str(args, "chunk_id"),
        actions=actions,
        default_context=optional_bool(args, "default_context", False),
        suggestions=suggestions,
    )


def inbox_process_or_apply(root: Path, action: str, args: dict[str, Any]) -> dict[str, Any]:
    if action == "process":
        person = require_dict(args.get("person"), "person")
        if not person:
            raise ValueError("Parameter 'person' must be a non-empty object.")
        facts = args.get("facts")
        if not isinstance(facts, list) or not all(isinstance(item, dict) for item in facts):
            raise ValueError("Parameter 'facts' must be an array of objects.")
        request: dict[str, Any] = {
            "path": require_str(args, "path"),
            "revision": require_str(args, "revision"),
            "person": person,
            "facts": facts,
        }
        remaining = optional_str(args, "remaining")
        if remaining is not None:
            request["remaining"] = remaining
        processed: dict[str, Any] = Inbox(root).process(request)
        return processed
    if action == "apply":
        actions = args.get("actions")
        if not isinstance(actions, list) or not all(isinstance(item, dict) for item in actions):
            raise ValueError("Parameter 'actions' must be an array of objects.")
        plan: dict[str, Any] = {
            "path": require_str(args, "path"),
            "revision": require_str(args, "revision"),
            "actions": actions,
        }
        triage_id = optional_str(args, "triage_id")
        if triage_id is not None:
            plan["triage_id"] = triage_id
        clarification_revision = optional_str(args, "clarification_revision")
        if clarification_revision is not None:
            plan["clarification_revision"] = clarification_revision
        applied: dict[str, Any] = Batch(root).apply(plan)
        return applied
    data: dict[str, Any] = {
        "direction": require_str(args, "direction"),
        "instructions": require_str(args, "instructions"),
    }
    if "project_fields" in args and args["project_fields"] is not None:
        data["project_fields"] = args["project_fields"]
    if "direction_fields" in args and args["direction_fields"] is not None:
        data["direction_fields"] = args["direction_fields"]
    if "person_visibilities" in args and args["person_visibilities"] is not None:
        data["person_visibilities"] = args["person_visibilities"]
    revision = optional_str(args, "revision")
    if revision is not None:
        data["expected_revision"] = revision
    saved_rule: dict[str, Any] = Routing(root).save_rule(data)
    return saved_rule


def tool_inbox_manage(
    root: Path,
    args: dict[str, Any],
    *,
    lang: str,
    default_compact: bool = False,
) -> dict[str, Any]:
    action = require_str(args, "action")
    max_limit = None if action in ("read", "original") else 100
    limit = int_arg(args, "limit", 10, minimum=1, maximum=max_limit)
    offset = int_arg(args, "offset", 0, minimum=0)
    compact = optional_bool(args, "compact", default_compact)
    max_chars = int_param(args, "max_chars", minimum=MIN_INBOX_BUDGET, maximum=MAX_INBOX_BUDGET)
    budget = max_chars if max_chars is not None else mcp_plan_budgets.DEFAULT_PLAN_MAX_CHARS
    if action.startswith("history_"):
        return history_operation(root, args)
    if action == "retry":
        actions = args.get("actions")
        if not isinstance(actions, list) or not all(isinstance(item, dict) for item in actions):
            raise ValueError("Parameter 'actions' must be an array of objects.")
        return Batch(root).retry(require_str(args, "id"), actions)
    if action == "capture_text":
        captured_text: dict[str, Any] = Capture(root).save_text(
            require_str(args, "text"),
            optional_str(args, "title"),
            request_id=require_str(args, "request_id") if "request_id" in args else None,
        )
        return captured_text
    if action == "capture_file":
        return inbox_capture_file(root, args, lang=lang)
    if action == "extract_text":
        max_pages = int_arg(
            args,
            "max_pages",
            int(DEFAULT_MAX_PAGES),
            minimum=1,
            maximum=int(MAX_PAGES_LIMIT),
        )
        extracted: dict[str, Any] = extract_inbox_text(
            root,
            require_str(args, "path"),
            force=optional_bool(args, "force", False),
            max_pages=max_pages,
            language=lang,
        )
        return extracted
    if action == "list":
        return brief.page(Inbox(root).list_items(), limit, offset)
    if action == "new":
        return brief.page(Batch(root).pending(), limit, offset)
    if action in ("read", "original"):
        start = int_arg(args, "start", 1, minimum=1)
        column = int_arg(args, "column", 1, minimum=1)
        # Even empty rows need these bytes. One extra row gives the exact next cursor.
        limit = min(limit, budget // len('{"n":1,"text":""}') + 1)
        svc = Inbox(root)
        if action == "read":
            page = svc.preview(require_str(args, "path"), start, limit)
        else:
            source_id = pick_id(args, "source_id", "id")
            read = svc.remaining if optional_bool(args, "remaining", False) else svc.original
            page = read(source_id, start, limit)
        if column > 1 and (not page["lines"] or page["lines"][0]["n"] != start):
            raise ValueError("Для продолжения укажите start исходной строки и её nextColumn.")
        visible = intake_cli.excerpt_page(root, page, column, excerpt_length=None)
        return mcp_plan_budgets.budget_inbox_excerpt(visible, max_chars=budget)
    if action in ("prepare_chunk", "apply_chunk"):
        return inbox_chunk_action(root, action, args, budget=budget)
    if action in ("process", "apply", "save_rule"):
        return inbox_process_or_apply(root, action, args)
    if action == "triage":
        return brief.page(Batch(root).triage(), limit, offset)
    if action == "resolve":
        resolved: dict[str, Any] = Batch(root).resolve(
            require_str(args, "id"),
            require_str(args, "clarification"),
            revision=optional_str(args, "revision"),
        )
        return resolved
    if action == "archive":
        apply_move = optional_bool(args, "apply", False)
        archived: dict[str, Any] = archive_inbox(root, apply=apply_move, limit=limit)
        return archived
    if action == "rules":
        direction = optional_str(args, "direction")
        rows = Routing(root).rules()
        paged = brief.page((r for r in rows if not direction or r["direction"] == direction), limit, offset)
        if compact or max_chars is not None:
            return mcp_plan_budgets.budget_inbox_rules(
                paged,
                compact=compact,
                direction_filter=direction,
                max_chars=budget,
                offset=offset,
            )
        return paged
    raise ValueError(f"Unsupported inbox_manage action '{action}'.")


def tool_inbox_read(root: Path, args: dict[str, Any], *, lang: str) -> dict[str, Any]:
    action = require_str(args, "action")
    allowed = {"list", "new", "read", "original", "triage", "rules", "prepare_chunk",
               "history_sources", "history_preview", "history_receipt"}
    if action not in allowed:
        raise ValueError(f"Action '{action}' is not read-only; use inbox_manage for writes.")
    return tool_inbox_manage(root, args, lang=lang, default_compact=True)
