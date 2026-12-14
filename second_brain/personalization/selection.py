"""Resolve each key independently and abstain on conflicts at the selected level."""
from __future__ import annotations

import json
from typing import Iterable

from .model import CONTRACT, KEYS, TOOLS, Row, fields, label, normalized, slot, utc
from .repository import Book

# A plan describes the source selection and evidence checks. No executable
# strings, URLs or card-supplied arguments cross this boundary.
CHECKS = {
    "scope": ("current_ids", "confirmed_membership"),
    "arrivals": ("scoped_materials", "dated_receipts"),
    "search": ("current_question_in_scope", "matching_paths"),
    "sources": ("permitted_matches", "source_lines"),
    "review": ("verified_facts", "claims_with_citations"),
}


def validate_query(request: Row) -> None:
    op = request.get("operation")
    extra = {"term"} if op == "glossary" else {"name"} if op == "workflow" else set()
    fields(request, {"operation", "audience"} | extra,
           {"direction_id", "project_id", "override_keys", "without_personalization"})
    if not isinstance(op, str) or op not in KEYS or type(request.get("without_personalization", False)) is not bool:
        raise ValueError("invalid_fields")
    if request["audience"] not in ("unknown", "third_party", "owner"):
        raise ValueError("invalid_fields")
    for key in extra:
        label(request[key])
    for key in ("direction_id", "project_id"):
        if key in request:
            label(request[key], 160)
    overrides = request.get("override_keys", [])
    if not isinstance(overrides, list) or any(k not in KEYS[op] for k in overrides) or len(set(overrides)) != len(overrides):
        raise ValueError("invalid_fields")


def empty(status: str) -> Row:
    return {"status": status, "complete": status not in ("partial", "invalid_scope"), "selected": [], "omitted": []}


def _choice(book: Book, group: list[Row], tools: set[str]) -> tuple[Row, str]:
    item = min(group, key=lambda i: i["id"])
    rule = item["rule"]
    if len({(i["rule"]["value"], tuple(i["rule"].get("steps", []))) for i in group}) > 1:
        return {}, "conflict"
    value = dict(id=item["id"], revision=book.revisions[item["id"]], key=rule["key"],
                 value=rule["value"], reason=rule["scope"])
    if "steps" in rule:
        if (any(i.get("contract") != CONTRACT for i in group)
                or any(TOOLS[s] not in tools for s in rule["steps"] if s in TOOLS)):
            return {}, "incompatible"
        value.update(steps=rule["steps"], contract=CONTRACT,
                     checks=[dict(tool=TOOLS.get(s), inputs=CHECKS[s][0], requires=CHECKS[s][1]) for s in rule["steps"]],
                     stop_on=["missing_evidence", "unavailable_tool", "scope_mismatch"])
    if any(i["id"] in book.review for i in group):
        return {}, "needs_review"
    if "term" in rule:
        value["term"] = rule["term"]
    if len(group) > 1:
        value["duplicate"] = True
    return value, ""


def resolve(book: Book, request: Row, available_tools: Iterable[str] = TOOLS.values()) -> Row:
    if request["audience"] != "owner" or request.get("without_personalization") or not book.control["enabled"]:
        return empty("disabled")
    if book.fatal:
        return empty("partial")
    try:
        direction = book.catalog.direction(request)
    except ValueError:
        return empty("invalid_scope")
    op = request["operation"]
    if op in ("glossary", "workflow") and not direction:
        return empty("invalid_scope")
    name = normalized(str(request.get("term", request.get("name", ""))))
    scopes = {"vault": None, "direction": direction, "project": request.get("project_id")}
    groups: dict[tuple[str, str], list[Row]] = {}
    now = utc(book.now)
    for item in book.items.values():
        rule = item["rule"]
        if (item["status"] != "active" or rule["operation"] != op or rule.get("scope_id") != scopes[rule["scope"]]
                or name != slot(rule)[-1]):
            continue
        if (utc(item["created_at"]) > now or utc(item["approved_at"]) > now
                or "valid_until" in rule and utc(rule["valid_until"]) <= now):
            continue
        groups.setdefault((rule["key"], rule["scope"]), []).append(item)
    result = empty("none")
    tools = set(available_tools)
    for key in KEYS[op]:
        if key in request.get("override_keys", []):
            result["omitted"].append(dict(key=key, reason="current_request"))
            continue
        for scope in ("project", "direction", "vault"):
            group = groups.get((key, scope))
            if group:
                value, issue = _choice(book, group, tools)
                if issue:
                    result["omitted"].append(dict(key=key, reason=issue))
                    result["complete"] = False
                else:
                    result["selected"].append(value)
                break
    if not result["complete"]:
        result["status"] = "partial"
    elif result["selected"]:
        result["status"] = "ok"
    while len(json.dumps(result, ensure_ascii=False).encode()) > 2048:
        result.update(status="partial", complete=False)
        result["omitted"].append(dict(key=result["selected"].pop()["key"], reason="budget"))
    return result
