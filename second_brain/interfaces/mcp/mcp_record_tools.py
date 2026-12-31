"""MCP record_get, record_write, and record_lifecycle tool handlers."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Iterator

from ...core import api as core
from ..record_access import full_record, sliced_record, validate_section_query
from ...search import api as search_index
from ...vault import api as vault_api
from . import mcp_budgets
from .mcp_arguments import int_arg, required_int_arg
from .mcp_plan_budgets import budget_paged_list
from .mcp_schemas import int_param, optional_bool, optional_str, require_str


def tool_record_get(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    # A misspelled source_key must never silently return a full note instead.
    if "source_key" in args:
        if args.keys() - {"id", "source_key", "limit", "offset"}:
            raise ValueError("Use source_key only with id and optional limit and offset.")
        limit = (required_int_arg(args, "limit", minimum=1, maximum=core.MAX_LIMIT)
                 if "limit" in args else core.DEFAULT_LIMIT)
        offset = required_int_arg(args, "offset", minimum=0) if "offset" in args else 0
        selection = vault_api.source_contexts(
            root, require_str(args, "id"), require_str(args, "source_key"), limit=limit, offset=offset,
        )
        return budget_paged_list(selection, offset=offset)
    if args.keys() - {
        "id", "brief", "compact", "max_chars", "line_start", "line_end", "section",
        "type", "direction", "match", "limit", "offset",
    }:
        raise ValueError("Unknown record_get argument. Use source_key to read environment source contexts.")
    record_id = optional_str(args, "id")
    compact = optional_bool(args, "compact", False)
    max_chars = int_param(
        args,
        "max_chars",
        None,
        minimum=mcp_budgets.MIN_BUDGET_CHARS,
        maximum=mcp_budgets.MAX_BUDGET_CHARS,
    )
    line_start = int_param(args, "line_start", None, minimum=1)
    line_end = int_param(args, "line_end", None, minimum=1)
    section = optional_str(args, "section")
    if section is not None:
        validate_section_query(section)
    has_slice_args = (
        compact
        or max_chars is not None
        or line_start is not None
        or line_end is not None
        or section is not None
    )
    if record_id is not None:
        if optional_bool(args, "brief", False):
            if has_slice_args:
                raise ValueError("Cannot combine brief=true with compact, max_chars, line_start, line_end, or section.")
            return core.record(vault_api.Workspace(root).get_record(record_id, current=True))
        if not has_slice_args:
            return full_record(root, record_id)
        return sliced_record(
            root,
            record_id,
            compact=compact,
            max_chars=max_chars,
            line_start=line_start,
            line_end=line_end,
            section=section,
        )
    if has_slice_args:
        raise ValueError("Parameters compact, max_chars, line_start, line_end, and section require 'id'.")

    kind = optional_str(args, "type")
    if kind is not None and kind not in core.KINDS:
        raise ValueError(f"Unsupported record type '{kind}'.")
    direction = optional_str(args, "direction")
    match_raw = optional_str(args, "match")
    match = None
    if match_raw is not None:
        match = core.normalize(match_raw.strip())
        if not match:
            raise ValueError("Укажите фрагмент названия или алиаса.")
    limit = int_arg(args, "limit", 10, minimum=1, maximum=100)
    offset = int_arg(args, "offset", 0, minimum=0)

    def candidates(records: Iterable[tuple[Path, Any]]) -> Iterator[dict[str, Any]]:
        for rec_path, rec in records:
            if direction and rec["direction"] != direction:
                continue
            if kind and rec["type"] != kind:
                continue
            if match and not any(
                match in core.normalize(name) for name in (rec["title"], *rec["aliases"])
            ):
                continue
            yield {
                "id": rec["id"],
                "type": rec["type"],
                "title": rec["title"],
                "direction": rec["direction"],
                "path": rec_path.relative_to(root).as_posix(),
            }

    with search_index.optional(root, allow_sync=False) as db:
        if direction:
            if db is None:
                parent: Any = core.read_record(core.find_record(root, direction))
            else:
                parent = search_index.find(db, direction)
            if parent["type"] != "direction":
                raise ValueError("Для --direction требуется ID направления.")
        records: Iterable[tuple[Path, Any]] = (
            search_index.records(root, db, kind=kind, direction=direction)
            if db is not None
            else core.iter_records(root)
        )
        result = core.page(candidates(records), limit, offset)
        for item in result["items"]:
            core.clip_fields(item, ("title",))
        return result


def tool_record_write(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    action = require_str(args, "action")
    ws = vault_api.Workspace(root)
    field_map = (
        ("title", "title"),
        ("body", "body"),
        ("aliases", "aliases"),
        ("direction", "direction"),
        ("status", "status"),
        ("due", "due"),
        ("project_start", "projectStart"),
        ("next_step", "nextStep"),
    )
    append_text: str | None = None
    if action == "create":
        if "append" in args:
            raise ValueError("Parameter 'append' is only supported for action='edit'.")
        payload: dict[str, Any] = {"type": require_str(args, "type"), "title": require_str(args, "title")}
        for src_key, dst_key in field_map:
            if src_key != "title" and src_key in args and args[src_key] is not None:
                payload[dst_key] = args[src_key]
        if "request_id" in args and args["request_id"] is not None:
            payload["requestId"] = args["request_id"]
        record: dict[str, Any] = ws.create_record(payload)
    elif action == "edit":
        payload = {"id": require_str(args, "id"), "revision": require_str(args, "revision")}
        changed = False
        for src_key, dst_key in field_map:
            if src_key in args:
                payload[dst_key] = args[src_key]
                changed = True
        if "append" in args:
            append_text = require_str(args, "append")
            if changed:
                raise ValueError("Добавляйте абзац отдельно от изменения полей.")
        if not changed and append_text is None:
            raise ValueError("Укажите, какое поле карточки обновить.")
        record = ws.edit_record(payload, append=append_text)
    else:
        raise ValueError(f"Unsupported record_write action '{action}'.")

    receipt: dict[str, Any] = {key: record[key] for key in ("id", "type", "title", "direction", "path", "revision")}
    if append_text is not None:
        receipt.update(changed=record["changed"], line=record["line"])
    body_arg = args.get("body")
    if record["type"] == "note" and isinstance(body_arg, str):
        saved = record["body"]
        receipt["bodyMatches"] = isinstance(saved, str) and (
            saved.replace("\r\n", "\n").replace("\r", "\n")
            == body_arg.replace("\r\n", "\n").replace("\r", "\n")
        )
    warnings = record.get("projectUpdates", {}).get("warnings")
    if warnings:
        receipt["warnings"] = warnings
    return receipt


def tool_record_lifecycle(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    action = require_str(args, "action")
    dry_run = optional_bool(args, "dry_run", False)
    force = optional_bool(args, "force", False)
    if action == "find_references":
        record_id = require_str(args, "id")
        refs = vault_api.find_references(root, record_id)
        return {"id": record_id, "references": refs, "total": len(refs)}
    if action == "archive":
        return vault_api.archive_record(
            root,
            require_str(args, "id"),
            require_str(args, "revision"),
            force=force,
            dry_run=dry_run,
        )
    if action == "delete":
        return vault_api.delete_record(
            root,
            require_str(args, "id"),
            require_str(args, "revision"),
            force=force,
            dry_run=dry_run,
        )
    if action == "rename":
        return vault_api.rename_record(
            root,
            require_str(args, "id"),
            require_str(args, "revision"),
            require_str(args, "new_title"),
            dry_run=dry_run,
        )
    if action == "merge_people":
        return vault_api.merge_people(
            root,
            require_str(args, "keep_id"),
            require_str(args, "merge_id"),
            require_str(args, "keep_revision"),
            require_str(args, "merge_revision"),
            dry_run=dry_run,
        )
    if action == "promote_to_project":
        title = optional_str(args, "title") or optional_str(args, "new_title")
        if not title:
            raise ValueError("Parameter 'title' is required for promote_to_project.")
        return vault_api.promote_to_project(
            root,
            require_str(args, "id"),
            require_str(args, "revision"),
            title,
            entry_ids=args.get("entry_ids"),
            desk_texts=args.get("desk_texts"),
            summary=optional_str(args, "summary"),
            status=optional_str(args, "status"),
            due=optional_str(args, "due"),
            project_start=optional_str(args, "project_start"),
            next_step=optional_str(args, "next_step"),
            close_desk_items=optional_bool(args, "close_desk_items", True),
            dry_run=dry_run,
            request_id=optional_str(args, "request_id"),
        )
    raise ValueError(f"Unsupported record_lifecycle action '{action}'.")
