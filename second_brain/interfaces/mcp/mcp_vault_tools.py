"""MCP vault overview, search, read_lines, check, and inspect tool handlers."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from . import mcp_budgets
from ..web import web_language
from ...core import api as core
from ...inbox import api as inbox_activity
from .mcp_arguments import int_arg, required_int_arg
from .mcp_schemas import format_error, int_param, optional_bool, optional_str, require_bool, require_str
from ...people.api import owner_context
from ...projects import api as direction_overview
from ...search import api as search
from ...search.api import RelationMap, WorkspaceQuery
from ...vault import api as vault_api


def overview_map(root: Path, args: dict[str, Any], *, limit: int | None, offset: int) -> dict[str, Any]:
    map_action = optional_str(args, "map_action") or "home"
    service = RelationMap(root)
    if map_action == "source":
        if args.get("group") is not None or args.get("query") is not None:
            raise ValueError("Parameters 'group' and 'query' are not supported for map_action='source'.")
        source_out: dict[str, Any] = service.read_source(
            require_str(args, "id"),
            required_int_arg(args, "line", minimum=1),
            optional_str(args, "revision"),
        )
        return source_out
    if args.get("line") is not None or args.get("revision") is not None:
        raise ValueError("Parameters 'line' and 'revision' require map_action='source'.")
    map_limit = limit or core.DEFAULT_LIMIT
    if map_action == "search":
        if args.get("id") is not None or args.get("group") is not None:
            raise ValueError("Parameters 'id' and 'group' are not supported for map_action='search'.")
        search_out: dict[str, Any] = service.query(
            action="search",
            query=require_str(args, "query"),
            limit=map_limit,
            offset=offset,
        )
        return search_out
    if map_action == "focus":
        if args.get("group") is not None or args.get("query") is not None:
            raise ValueError("Parameters 'group' and 'query' are not supported for map_action='focus'.")
        focus_out: dict[str, Any] = service.query(
            action="focus",
            id=require_str(args, "id"),
            limit=map_limit,
            offset=offset,
        )
        return focus_out
    if map_action == "group":
        group_out: dict[str, Any] = service.query(
            action="group",
            id=optional_str(args, "id"),
            group=require_str(args, "group"),
            query=optional_str(args, "query") or "",
            limit=map_limit,
            offset=offset,
        )
        return group_out
    if map_action == "home":
        if args.get("id") is not None or args.get("group") is not None:
            raise ValueError("Parameters 'id' and 'group' are not supported for map_action='home'.")
        home_out: dict[str, Any] = service.query(
            action="home",
            query=optional_str(args, "query") or "",
            limit=map_limit,
            offset=offset,
        )
        return home_out
    raise ValueError(f"Unsupported map_action '{map_action}'.")


def tool_vault_overview(
    root: Path,
    args: dict[str, Any],
    *,
    server_diagnostics: Callable[[], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    mode = optional_str(args, "mode") or "brief"
    arrival_keys = ("project_id", "materials", "as_of", "received_from", "received_to", "meeting_from",
                    "meeting_to", "resume", "arrival_view", "direction_title", "project_title")
    for field in arrival_keys:
        if mode != "arrivals" and field in args:
            raise ValueError(f"Parameter '{field}' requires mode='arrivals'.")
    direction = optional_str(args, "direction")
    kind = optional_str(args, "kind")
    day = optional_str(args, "day")
    limit = int_param(args, "limit", None, minimum=1, maximum=100)
    offset = int_arg(args, "offset", 0, minimum=0)
    map_keys = ("map_action", "id", "group", "query", "line", "revision")
    if mode != "map" and any(args.get(k) is not None for k in map_keys):
        raise ValueError("Parameters 'map_action', 'id', 'group', 'query', 'line', and 'revision' require mode='map'.")
    if mode == "brief":
        if kind is not None or day is not None:
            raise ValueError("Parameters 'kind' and 'day' require mode='arrivals'.")
        return core.overview(vault_api.Workspace(root).overview(), direction)
    if mode == "attention":
        if direction is not None or kind is not None or day is not None or offset != 0:
            raise ValueError("Attention overview only accepts optional limit.")
        return {
            **vault_api.overview_attention(root, upcoming_limit=limit or 5),
            "server": server_diagnostics() if server_diagnostics is not None else {},
        }
    if mode == "states":
        if kind is not None or day is not None:
            raise ValueError("Parameters 'kind' and 'day' require mode='arrivals'.")
        states_out: dict[str, Any] = direction_overview.direction_overview(
            root,
            direction=direction,
            limit=limit or core.DEFAULT_LIMIT,
            offset=offset,
        )
        return states_out
    if mode == "arrivals":
        allowed = {"mode", "direction", "kind", "day", "limit", "offset", "dry_run", *arrival_keys}
        if args.keys() - allowed:
            raise ValueError("Unsupported arrivals parameter. Use direction/project_id or one exact title with arrival_view.")
        arrivals_out: dict[str, Any] = inbox_activity.inbox_activity(
            root,
            direction=require_str(args, "direction") if "direction" in args else None,
            project_id=require_str(args, "project_id") if "project_id" in args else None,
            direction_title=require_str(args, "direction_title") if "direction_title" in args else None,
            project_title=require_str(args, "project_title") if "project_title" in args else None,
            kind=kind,
            day=day,
            materials=require_bool(args, "materials") if "materials" in args else False,
            arrival_view=require_str(args, "arrival_view") if "arrival_view" in args else None,
            as_of=require_str(args, "as_of") if "as_of" in args else None,
            received_from=require_str(args, "received_from") if "received_from" in args else None,
            received_to=require_str(args, "received_to") if "received_to" in args else None,
            meeting_from=require_str(args, "meeting_from") if "meeting_from" in args else None,
            meeting_to=require_str(args, "meeting_to") if "meeting_to" in args else None,
            resume=require_bool(args, "resume") if "resume" in args else False,
            limit=limit,
            offset=offset,
        )
        return arrivals_out
    if mode == "folders":
        if direction is not None or kind is not None or day is not None:
            raise ValueError("Folder listing only accepts limit and offset.")
        return core.page(
            vault_api.Workspace(root).overview()["folders"],
            limit or core.DEFAULT_LIMIT,
            offset,
        )
    if mode == "map":
        if direction is not None or kind is not None or day is not None:
            raise ValueError("Parameters 'direction', 'kind', and 'day' are not supported for mode='map'.")
        return overview_map(root, args, limit=limit, offset=offset)
    raise ValueError(f"Unsupported overview mode '{mode}'.")


def tool_vault_search(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    query = require_str(args, "query")
    mode = optional_str(args, "mode") or "search"
    if mode != "search":
        raise ValueError(f"Unsupported search mode '{mode}'. Use mode='search'.")
    direction = optional_str(args, "direction")
    directions = args.get("directions")
    if direction is not None and directions is not None:
        raise ValueError("Specify either 'direction' or 'directions', not both.")
    if directions is not None:
        if (
            not isinstance(directions, list)
            or not directions
            or not all(isinstance(d, str) and d.strip() for d in directions)
        ):
            raise ValueError("Parameter 'directions' must be a non-empty array of strings.")
    raw_history = args.get("history", "exclude")
    history = "exclude" if raw_history is None else raw_history
    match_mode = optional_str(args, "match_mode") or "any"
    with_owner_context = optional_bool(args, "with_owner_context", False)
    compact = optional_bool(args, "compact", True)
    include_snapshots = optional_bool(args, "include_snapshots", False)
    path_filter = optional_str(args, "path")
    path_prefix = optional_str(args, "path_prefix")
    scopes = args.get("scopes")
    limit = int_arg(args, "limit", 10, minimum=1, maximum=100)
    offset = int_arg(args, "offset", 0, minimum=0)
    default_hpf = 5 if path_filter is not None else 1
    hits_per_file = int_arg(args, "hits_per_file", default_hpf, minimum=1, maximum=10)
    max_chars = int_param(
        args,
        "max_chars",
        None,
        minimum=mcp_budgets.MIN_BUDGET_CHARS,
        maximum=mcp_budgets.MAX_BUDGET_CHARS,
    )
    warnings: list[Any] = []
    page = search.unified_search_page(
        root,
        query,
        limit=limit,
        offset=offset,
        scopes=scopes,
        direction=direction,
        directions=directions,
        history=history,
        match_mode=match_mode,
        path=path_filter,
        path_prefix=path_prefix,
        hits_per_file=hits_per_file,
        include_snapshots=include_snapshots,
        warnings=warnings,
    )
    owner_payload = (
        core.owner_context(owner_context(root, limit=min(limit, 20)))
        if with_owner_context
        else None
    )
    return mcp_budgets.compact_search_response(
        page,
        query,
        compact=compact,
        max_chars=max_chars,
        warnings=warnings or None,
        owner_context_payload=owner_payload,
    )


def _excerpt(root: Path, path: str, start: int, end: int, numbered: bool, char_offset: int) -> dict[str, Any]:
    item = search.read_lines(root, path, start, end, numbered=numbered)
    if char_offset:
        if char_offset >= len(item["text"].partition("\n")[0]):
            raise ValueError("char_offset must point inside the first requested line.")
        item.update(text=item["text"][char_offset:], charOffset=char_offset)
    return item


def tool_read_lines(root: Path, args: dict[str, Any], *, lang: str) -> dict[str, Any]:
    items = args.get("items")
    numbered = optional_bool(args, "numbered", True)
    max_chars = int_param(
        args,
        "max_chars",
        None,
        minimum=mcp_budgets.MIN_BUDGET_CHARS,
        maximum=mcp_budgets.MAX_BUDGET_CHARS,
    )
    has_single = any(args.get(k) is not None for k in ("path", "start", "end", "char_offset"))
    if items is not None:
        if has_single:
            raise ValueError("Specify either 'items' or ('path', 'start', 'end'), not both.")
        if not isinstance(items, list) or not 1 <= len(items) <= 15:
            raise ValueError("Parameter 'items' must be a list of 1 to 15 read requests.")
        offset = int_arg(args, "offset", 0, minimum=0, maximum=len(items) - 1)
        parsed: list[tuple[str, int, int, int]] = []
        total_requested = 0
        for idx, entry in enumerate(items):
            if not isinstance(entry, dict):
                raise ValueError(f"Item #{idx + 1} in 'items' must be an object.")
            path = require_str(entry, "path")
            start = required_int_arg(entry, "start", minimum=1)
            end = required_int_arg(entry, "end", minimum=1)
            if end < start:
                raise ValueError(f"Item #{idx + 1}: 'end' must be >= 'start'.")
            total_requested += end - start + 1
            parsed.append((path, start, end, int_arg(entry, "char_offset", 0, minimum=0)))
        if total_requested > 600:
            raise ValueError("Total requested lines across batch 'items' must not exceed 600.")
        results: list[dict[str, Any]] = []
        errors = 0
        for path, start, end, char_offset in parsed[offset:]:
            try:
                results.append(_excerpt(root, path, start, end, numbered, char_offset))
            except (ValueError, FileNotFoundError, OSError, UnicodeError) as exc:
                errors += 1
                results.append({
                    "path": path,
                    "start": start,
                    "end": end,
                    "error": format_error(exc, lang),
                })
        return mcp_budgets.apply_read_lines_budget(
            {"items": results, "total": len(results), "errors": errors},
            max_chars=max_chars,
            is_batch=True,
            offset=offset,
        )
    if args.get("offset") is not None:
        raise ValueError("offset applies only to batch items. Use char_offset for a single line.")
    path = require_str(args, "path")
    start = required_int_arg(args, "start", minimum=1)
    end = required_int_arg(args, "end", minimum=1)
    single_out = _excerpt(root, path, start, end, numbered, int_arg(args, "char_offset", 0, minimum=0))
    return mcp_budgets.apply_read_lines_budget(single_out, max_chars=max_chars, is_batch=False)


def _check_quote(item: dict[str, Any], quote: str, actual: str, lang: str) -> None:
    normalized = " ".join(quote.split())
    matched = bool(normalized) and normalized in " ".join(actual.split())
    item["quoteMatched"] = matched
    if not matched:
        item["available"] = False
        item["error"] = (
            "Saved quotation does not match the current line text."
            if lang == "en"
            else "Сохранённая цитата не совпадает с текущим текстом строки."
        )


def verify_card_citation(reader: Any, index: int, raw: dict[str, Any], *, lang: str) -> dict[str, Any]:
    try:
        record, source = reader.open_citation(raw)
        item: dict[str, Any] = {
            "index": index,
            "available": True,
            "kind": "card",
            "id": record["id"],
            "title": record["title"],
            "path": source["path"],
            "start": source["start"],
            "end": source.get("end", source["start"]),
            "lines": source["lines"],
        }
        if "evidence" in source:
            item["evidence"] = source["evidence"]
        quote = optional_str(raw, "quote")
        if quote is not None:
            # A card fragment also contains neighboring lines. Only the line
            # resolved by the fingerprint may substantiate the quotation.
            actual = next((row["text"] for row in source["lines"] if row["n"] == source["start"]), "")
            _check_quote(item, quote, actual, lang)
        return item
    except (ValueError, FileNotFoundError, OSError, UnicodeError) as exc:
        return {
            "index": index,
            "available": False,
            "kind": "card",
            "id": raw.get("id"),
            "line": raw.get("line"),
            "error": format_error(exc, lang),
        }


def verify_path_citation(root: Path, index: int, raw: dict[str, Any], *, lang: str) -> dict[str, Any]:
    try:
        rel_path = require_str(raw, "path")
        line = required_int_arg(raw, "line", minimum=1)
        quote_text = optional_str(raw, "quote")
        excerpt = search.read_lines(root, rel_path, line, line)
        actual = excerpt["text"]
        item: dict[str, Any] = {
            "index": index,
            "available": True,
            "kind": "path",
            "path": excerpt["path"],
            "line": excerpt["start"],
            "text": actual,
        }
        if quote_text is not None:
            _check_quote(item, quote_text, actual, lang)
        return item
    except (ValueError, FileNotFoundError, OSError, UnicodeError) as exc:
        return {
            "index": index,
            "available": False,
            "kind": "path",
            "path": raw.get("path"),
            "line": raw.get("line"),
            "error": format_error(exc, lang),
        }


def verify_citations(root: Path, citations: Any, *, lang: str) -> dict[str, Any]:
    if not isinstance(citations, list) or not 1 <= len(citations) <= 20:
        raise ValueError("Parameter 'citations' must be a list of 1 to 20 citation objects.")
    reader = None
    results: list[dict[str, Any]] = []
    verified = 0
    failed = 0
    for index, raw in enumerate(citations):
        if not isinstance(raw, dict):
            failed += 1
            results.append({"index": index, "available": False, "error": "Citation entry must be an object."})
            continue
        has_card = raw.get("id") is not None or raw.get("ref") is not None
        has_path = raw.get("path") is not None
        if has_card and has_path:
            failed += 1
            results.append({
                "index": index,
                "available": False,
                "error": "Provide either ('id', 'line', 'ref') or ('path', 'line', optional 'quote'), not both.",
            })
            continue
        if has_card:
            if reader is None:
                reader = WorkspaceQuery(root)
            item = verify_card_citation(reader, index, raw, lang=lang)
        elif has_path:
            item = verify_path_citation(root, index, raw, lang=lang)
        else:
            failed += 1
            results.append({
                "index": index,
                "available": False,
                "error": "Citation must specify either ('id', 'line', 'ref') or ('path', 'line').",
            })
            continue
        if item["available"]:
            verified += 1
        else:
            failed += 1
        results.append(item)
    return {
        "items": results,
        "total": len(results),
        "verified": verified,
        "failed": failed,
        "allVerified": failed == 0,
    }


def tool_vault_check(
    root: Path,
    args: dict[str, Any],
    *,
    default_lang: str | None,
    effective_lang: str,
) -> dict[str, Any]:
    action = optional_str(args, "action") or "check"
    limit = int_arg(args, "limit", core.DEFAULT_LIMIT, minimum=1, maximum=100)
    offset = int_arg(args, "offset", 0, minimum=0)
    if action == "check":
        check_out: dict[str, Any] = vault_api.check_vault(
            root,
            limit=limit,
            offset=offset,
            snapshot=optional_str(args, "snapshot"),
            links=optional_bool(args, "links", False),
        )
        return check_out
    if action == "refresh_all":
        refreshed: dict[str, Any] = vault_api.refresh_all(root, limit=limit, offset=offset)
        return refreshed
    if action == "rebuild":
        search.rebuild(root)
        return {"vault": str(root), "index": "rebuilt"}
    if action == "init":
        lang = optional_str(args, "language")
        if lang is not None and lang not in web_language.LANGUAGES:
            raise ValueError("Parameter 'language' must be 'ru' or 'en'.")
        core.initialize(root, language=lang or default_lang)
        payload: dict[str, Any] = {
            "vault": str(root),
            "initialized": True,
            "language": core.vault_language(root),
        }
        if optional_bool(args, "with_skills", False):
            payload["skills"] = vault_api.install_skills(
                root,
                language=lang or default_lang,
                force=optional_bool(args, "force", False),
            )
        return payload
    if action == "install_skills":
        lang = optional_str(args, "language")
        if lang is not None and lang not in web_language.LANGUAGES:
            raise ValueError("Parameter 'language' must be 'ru' or 'en'.")
        installed: dict[str, Any] = vault_api.install_skills(
            root,
            language=lang or default_lang,
            force=optional_bool(args, "force", False),
        )
        return installed
    if action == "verify_citations":
        return verify_citations(root, args.get("citations"), lang=effective_lang)
    raise ValueError(f"Unsupported vault_check action '{action}'.")


def tool_vault_inspect(
    root: Path,
    args: dict[str, Any],
    *,
    default_lang: str | None,
    effective_lang: str,
) -> dict[str, Any] | list[dict[str, Any]]:
    action = optional_str(args, "action") or "check"
    if action in ("rename_preview", "delete_preview"):
        fields = {"action", "id", "revision"}
        if action == "rename_preview":
            fields.add("new_title")
        if args.keys() - fields:
            raise ValueError("Unexpected option for a read-only lifecycle preview.")
        record_id, revision = require_str(args, "id"), require_str(args, "revision")
        if action == "rename_preview":
            return vault_api.rename_record(root, record_id, revision, require_str(args, "new_title"), dry_run=True)
        return vault_api.delete_record(root, record_id, revision, dry_run=True)
    if {"revision", "new_title"} & args.keys():
        raise ValueError("Revision and new_title are only for lifecycle previews.")
    if action == "check":
        snapshot = optional_str(args, "snapshot")
        if snapshot == "new":
            raise ValueError("Creating a check snapshot writes to disk; omit snapshot or use vault_check.")
        return tool_vault_check(
            root,
            {**args, "action": "check"},
            default_lang=default_lang,
            effective_lang=effective_lang,
        )
    if action == "verify_citations":
        return verify_citations(root, args.get("citations"), lang=effective_lang)
    if action == "find_references":
        return vault_api.find_references(root, require_str(args, "id"))
    raise ValueError(f"Unsupported vault_inspect action '{action}'.")
