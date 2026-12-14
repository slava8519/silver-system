"""MCP people_manage and people_read tool handlers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import mcp_budgets, mcp_compact
from ...core import api as brief
from ...inbox import api as inbox
from .mcp_arguments import int_arg
from .mcp_schemas import optional_bool, optional_str, request_id, require_bool, require_str
from ...people import api as people_api
from ...projects import api as direction_analytics


def people_person_action(root: Path, action: str, args: dict[str, Any]) -> dict[str, Any]:
    if action == "list":
        limit = int_arg(args, "limit", 20, minimum=1, maximum=100)
        offset = int_arg(args, "offset", 0, minimum=0)
        listed: dict[str, Any] = people_api.list_people(
            root,
            match=optional_str(args, "match") or "",
            direction_id=optional_str(args, "direction"),
            team_id=optional_str(args, "team_id"),
            subtree=optional_bool(args, "subtree", False),
            placement=optional_str(args, "placement"),
            status=optional_str(args, "status") or "active",
            leads_only=optional_bool(args, "leads_only", False),
            limit=limit,
            offset=offset,
        )
        return listed
    if action == "show":
        limit = int_arg(args, "limit", 10, minimum=1, maximum=100)
        offset = int_arg(args, "offset", 0, minimum=0)
        direction = optional_str(args, "direction")
        personal = optional_bool(args, "personal", False)
        include_history = optional_bool(args, "history", False)
        card = people_api.People(root).detail(require_str(args, "id"), personal=personal)
        facts = (f for f in card["facts"] if not direction or f["direction"] == direction)
        page = brief.page(facts, limit, offset)
        card["sharedSummary"] = people_api.People.shared_summary(page["items"])
        displayed: list[dict[str, Any]] = []
        for fact in page["items"]:
            item = dict(fact)
            if not include_history:
                item.pop("history", None)
            brief.clip_fields(item, ("text", "quote"))
            displayed.append(item)
        return {**card, "facts": displayed, "total": page["total"], "truncated": page["truncated"],
                "personalIncluded": personal, "availability": "notChecked",
                **({"nextOffset": offset + len(displayed)} if page["truncated"] else {})}
    if action == "evidence":
        evidence_out: dict[str, Any] = inbox.Inbox(root).fact_evidence(
            require_str(args, "id"),
            require_str(args, "fact_id"),
            optional_bool(args, "personal", False),
        )
        return evidence_out
    if action == "correct":
        updated = people_api.People(root).correct(
            {
                "id": require_str(args, "id"),
                "factId": require_str(args, "fact_id"),
                "revision": require_str(args, "revision"),
                "text": require_str(args, "text"),
                "personal": optional_bool(args, "personal", False),
            }
        )
        return brief.named_card({key: updated[key] for key in ("id", "name", "path", "revision")})
    changes = {
        key: args[key]
        for key in ("role", "focus", "contacts", "manager", "status", "aliases", "external_id", "name")
        if key in args
    }
    updated = people_api.People(root).update(
        require_str(args, "id"),
        require_str(args, "revision"),
        **changes,
    )
    return brief.named_card(
        {
            k: updated[k]
            for k in (
                "id",
                "name",
                "path",
                "placement",
                "status",
                "role",
                "focus",
                "contacts",
                "manager",
                "aliases",
                "externalId",
                "revision",
            )
            if k in updated
        }
    )


def people_org_action(
    root: Path,
    action: str,
    args: dict[str, Any],
    *,
    default_compact: bool,
) -> dict[str, Any]:
    if action == "org_tree":
        depth = int_arg(args, "depth", 3, minimum=1, maximum=12)
        compact = optional_bool(args, "compact", default_compact)
        tree: dict[str, Any] = people_api.org_tree(
            root,
            root_id=optional_str(args, "root_id"),
            depth=depth,
            include_members=optional_bool(args, "include_members", False),
            include_inactive=optional_bool(args, "include_inactive", False),
        )
        if compact:
            compacted_tree: dict[str, Any] = mcp_compact.compact_org_tree(tree)
            return compacted_tree
        return tree
    if action == "org_chain":
        compact = optional_bool(args, "compact", default_compact)
        chain: dict[str, Any] = people_api.org_chain(
            root,
            require_str(args, "id"),
            include_peers=optional_bool(args, "include_peers", False),
        )
        if compact:
            compacted_chain: dict[str, Any] = mcp_compact.compact_org_chain(chain)
            return compacted_chain
        return chain
    if action == "org_sync":
        compact = optional_bool(args, "compact", True)
        synced = people_api.org_sync(
            root,
            units=args.get("units"),
            people_items=args.get("people"),
            payload_path=optional_str(args, "payload_path"),
            mode=optional_str(args, "mode"),
            default_placement=optional_str(args, "default_placement"),
            source_path=optional_str(args, "source_path"),
            dry_run=optional_bool(args, "dry_run", True),
            plan_hash=optional_str(args, "plan_hash"),
        )
        return mcp_budgets.compact_org_sync_response(synced, compact=compact)
    limit = int_arg(args, "limit", 20, minimum=1, maximum=100)
    compact = optional_bool(args, "compact", default_compact)
    offset = int_arg(args, "offset", 0, minimum=0)
    budget = int_arg(args, "max_chars", 12000, minimum=mcp_budgets.MIN_BUDGET_CHARS,
                     maximum=mcp_budgets.MAX_BUDGET_CHARS)
    pkt = direction_analytics.person_review_packet(
        root,
        require_str(args, "id"),
        start=optional_str(args, "start"),
        end=optional_str(args, "end"),
        personal=optional_bool(args, "personal", False),
        limit=limit, offset=offset,
    )
    return _fit_review(mcp_compact.compact_review_packet(pkt) if compact else pkt, budget)


def _fit_review(packet: dict[str, Any], budget: int) -> dict[str, Any]:
    """Trim aligned pages as a unit so the same offset works for every section."""
    if mcp_budgets.json_utf8_bytes(packet) <= budget:
        return packet
    sections = ("facts", "undatedFacts", "projects", "tasks", "directionEvents")
    low, high = 1, max(len(packet[key]) for key in sections) - 1
    best = None
    while low <= high:
        n = (low + high) // 2
        page = {**packet, **{key: packet[key][:n] for key in sections},
                "budgetTruncated": True, "truncated": True, "nextOffset": packet["offset"] + n}
        if mcp_budgets.json_utf8_bytes(page) <= budget:
            best, low = page, n + 1
        else:
            high = n - 1
    if best is None:
        raise ValueError("Increase max_chars to fit one complete review_packet row per section.")
    return best


def people_team_action(root: Path, action: str, args: dict[str, Any]) -> dict[str, Any]:
    service = people_api.Teams(root)
    if action == "create":
        kind = optional_str(args, "kind") or "person"
        if kind not in ("person", "team"):
            raise ValueError("Parameter 'kind' must be 'person' or 'team'.")
        name = require_str(args, "name")
        req_id = request_id(args)
        if kind == "person":
            created = service.create_person(
                name,
                request_id=req_id,
                placement=optional_str(args, "placement") or "root",
                role=optional_str(args, "role"),
                focus=optional_str(args, "focus"),
                contacts=args.get("contacts"),
                status=optional_str(args, "status"),
                external_id=optional_str(args, "external_id"),
                aliases=args.get("aliases"),
                manager=optional_str(args, "manager"),
            )
        else:
            created = service.create(
                name,
                request_id=req_id,
                group_kind=optional_str(args, "group_kind"),
                summary=optional_str(args, "summary"),
                parent=optional_str(args, "parent"),
                leads=args.get("leads"),
                status=optional_str(args, "status"),
                aliases=args.get("aliases"),
                external_id=optional_str(args, "external_id"),
            )
        return brief.named_card(
            {k: created[k] for k in ("id", "name", "path", "placement", "status", "groupKind", "revision") if k in created}
        )
    if action == "teams":
        limit = int_arg(args, "limit", 20, minimum=1, maximum=100)
        offset = int_arg(args, "offset", 0, minimum=0)
        person_id = optional_str(args, "person")
        match = optional_str(args, "match") or ""
        page = (
            service.for_person(person_id, match=match, limit=limit, offset=offset)
            if person_id is not None
            else service.list(match=match, limit=limit, offset=offset)
        )
        return {**page, "items": [brief.named_card(t) for t in page["items"]]}
    if action == "team_show":
        limit = int_arg(args, "limit", 20, minimum=1, maximum=100)
        offset = int_arg(args, "offset", 0, minimum=0)
        team = service.show(require_str(args, "id"), limit=limit, offset=offset)
        return {**brief.named_card(team), "members": [brief.named_card(m) for m in team["members"]]}
    if action == "team_member":
        result = service.member(
            require_str(args, "id"),
            require_str(args, "person"),
            present=require_bool(args, "present"),
            revision=require_str(args, "revision"),
        )
        return brief.named_card({k: result[k] for k in ("id", "name", "path", "revision", "total") if k in result})
    if action == "team_rename":
        result = service.rename(
            require_str(args, "id"),
            require_str(args, "name"),
            require_str(args, "revision"),
        )
        return brief.named_card({k: result[k] for k in ("id", "name", "path", "revision", "total") if k in result})
    if action == "team_update":
        changes = {
            key: args[key]
            for key in ("parent", "leads", "group_kind", "summary", "status", "aliases", "external_id", "name")
            if key in args
        }
        result = service.update(
            require_str(args, "id"),
            require_str(args, "revision"),
            **changes,
        )
        return brief.named_card(
            {
                k: result[k]
                for k in (
                    "id",
                    "name",
                    "path",
                    "groupKind",
                    "status",
                    "summary",
                    "parent",
                    "leads",
                    "aliases",
                    "externalId",
                    "revision",
                    "total",
                )
                if k in result
            }
        )
    if action == "owner_context":
        limit = int_arg(args, "limit", 10, minimum=1, maximum=100)
        offset = int_arg(args, "offset", 0, minimum=0)
        changes = {key: args[key] for key in ("owner", "team") if key in args}
        if changes:
            revision = require_str(args, "revision")
            result = service.set_context(revision=revision, **changes)
            receipt = {
                k: result[k] for k in ("owner", "team", "ownerLine", "teamLine", "path", "revision", "total")
            }
            return brief.owner_context(receipt)
        return brief.owner_context(people_api.owner_context(root, limit=limit, offset=offset))
    raise ValueError(f"Unsupported people_manage action '{action}'.")


def tool_people_manage(root: Path, args: dict[str, Any], *, default_compact: bool = False) -> dict[str, Any]:
    action = require_str(args, "action")
    if "max_chars" in args and action != "review_packet":
        raise ValueError("max_chars applies only to review_packet.")
    if action in ("list", "show", "evidence", "correct", "person_update"):
        return people_person_action(root, action, args)
    if action in ("org_tree", "org_chain", "org_sync", "review_packet"):
        return people_org_action(root, action, args, default_compact=default_compact)
    if action in ("create", "teams", "team_show", "team_member", "team_rename", "team_update", "owner_context"):
        return people_team_action(root, action, args)
    raise ValueError(f"Unsupported people_manage action '{action}'.")


def tool_people_read(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    action = require_str(args, "action")
    allowed = {"list", "show", "teams", "team_show", "org_tree", "org_chain", "owner_context", "evidence", "review_packet"}
    if action not in allowed:
        raise ValueError(f"Action '{action}' is not read-only; use people_manage for writes.")
    if action == "owner_context" and ({"owner", "team", "revision"} & args.keys()):
        raise ValueError("Modifying owner context is not allowed in people_read; use people_manage.")
    return tool_people_manage(root, args, default_compact=True)
