"""Small closed contracts. Labels and definitions are data, never tool arguments."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any
import unicodedata
import uuid

from ..core import storage

Row = dict[str, Any]
KEYS = {
    "ask": ("answer.detail",),
    "arrivals": ("answer.detail", "arrivals.basis"),
    "retrospective": ("answer.detail", "retrospective.order"),
    "glossary": ("glossary.term",),
    "workflow": ("workflow.steps",),
}
VALUES = {
    "answer.detail": ("brief", "standard", "detailed"),
    "arrivals.basis": ("meeting_first", "received_first", "both"),
    "retrospective.order": ("chronological", "risks_first", "decisions_first"),
}
RULE = {"operation", "key", "scope", "value"}
OPTIONAL = {"scope_id", "valid_until"}
CONTRACT = 1
TOOLS = {"scope": "record_get", "arrivals": "vault_overview", "search": "vault_search", "sources": "read_lines"}
DIRECTORY = {"glossary": "Glossary", "workflow": "Workflows"}


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def utc(value: Any) -> datetime:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z", value):
        try:
            return datetime.fromisoformat(value[:-1] + "+00:00")
        except ValueError:
            pass
    raise ValueError("invalid_date")


def validate_id(value: Any) -> None:
    try:
        if isinstance(value, str) and str(uuid.UUID(value, version=4)) == value:
            return
    except ValueError:
        pass
    raise ValueError("invalid_value")


def digest(value: Any) -> str:
    if not isinstance(value, bytes):
        value = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(value).hexdigest()


def fields(data: Row, required: set[str], optional: set[str] | None = None) -> None:
    if not isinstance(data, dict) or required - data.keys() or data.keys() - required - (optional or set()):
        raise ValueError("invalid_fields")


def label(value: Any, limit: int = 48) -> str:
    if (not isinstance(value, str) or not 1 <= len(value) <= limit or value != value.strip()
            or not value.isprintable() or not any(c.isalnum() for c in value)):
        raise ValueError("invalid_value")
    return value


def vocabulary(value: Any, limit: int = 48) -> None:
    text = label(value, limit)
    if re.search(r"(?i)(?:[a-z][a-z0-9+.-]*://|www\.|[<>\[\]`]|\S+@\S+|(?:^|\s)(?:/|~[/]))", text):
        raise ValueError("invalid_value")


def normalized(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def slot(rule: Row) -> tuple[str, ...]:
    name = rule.get("term", rule["value"] if rule["operation"] == "workflow" else "")
    return (rule["scope"], rule.get("scope_id", ""), rule["operation"], rule["key"], normalized(str(name)))


def validate_rule(rule: Row, *, basic: bool = False) -> None:
    op = rule.get("operation")
    extra = {"term"} if op == "glossary" else {"steps"} if op == "workflow" else set()
    fields(rule, RULE | extra, OPTIONAL)
    if not isinstance(op, str) or op not in KEYS or rule["key"] not in KEYS[op] or basic and extra:
        raise ValueError("invalid_value")
    if rule["scope"] == "vault":
        if extra or "scope_id" in rule:
            raise ValueError("invalid_scope")
    elif rule["scope"] in ("project", "direction"):
        label(rule.get("scope_id"), 160)
    else:
        raise ValueError("invalid_scope")
    if "valid_until" in rule:
        utc(rule["valid_until"])
    if op == "workflow":
        vocabulary(rule["value"])
        steps = rule["steps"]
        if (not isinstance(steps, list) or not 2 <= len(steps) <= 5 or steps[0] != "scope" or steps[-1] != "review"
                or any(not isinstance(s, str) or s not in (*TOOLS, "review") for s in steps)
                or len(set(steps)) != len(steps)
                or ("search" in steps and ("sources" not in steps or steps.index("search") > steps.index("sources")))):
            raise ValueError("invalid_steps")
    elif op == "glossary":
        vocabulary(rule["term"])
        vocabulary(rule["value"], 160)
    elif rule["value"] not in VALUES[rule["key"]]:
        raise ValueError("invalid_value")


def context(rule: Row) -> Row:
    request: Row = {"operation": rule["operation"], "audience": "owner"}
    if rule["scope"] != "vault":
        request[rule["scope"] + "_id"] = rule["scope_id"]
    if rule["operation"] == "glossary":
        request["term"] = rule["term"]
    if rule["operation"] == "workflow":
        request["name"] = rule["value"]
    return request


@dataclass
class Catalogue:
    directions: dict[str, str] = field(default_factory=dict)
    projects: dict[str, Row] = field(default_factory=dict)
    ambiguous: set[str] = field(default_factory=set)

    def direction(self, request: Row) -> str | None:
        direction = request.get("direction_id")
        if "project_id" in request:
            project = self.projects.get(request["project_id"])
            if not project or not project["direction_id"] or direction and project["direction_id"] != direction:
                raise ValueError("invalid_scope")
            direction = project["direction_id"]
        if direction is not None and direction not in self.directions:
            raise ValueError("invalid_scope")
        return direction

    def binding(self, rule: Row) -> str | None:
        direction = self.direction(context(rule))
        if "term" in rule:
            term = normalized(rule["term"])
            for p in self.projects.values():
                if p["direction_id"] == direction and term in p["aliases"]:
                    raise ValueError("alias_exists")
        return direction


def catalogue(root: Path, versions: storage.PreviousVersions) -> Catalogue:
    result = Catalogue()
    seen: set[str] = set()
    for path in storage.versioned_paths(root, ("Directions", "Projects", "Notes"), versions):
        try:
            header = storage.read_version(path, versions) if path in versions else storage.read_header(path)
            record, _ = storage.parse_record(path, header)
        except (ValueError, FileNotFoundError):
            continue
        identifier = record["id"]
        if identifier in seen:
            result.ambiguous.add(identifier)
            result.directions.pop(identifier, None)
            result.projects.pop(identifier, None)
        elif record["type"] == "direction":
            result.directions[identifier] = record["title"]
        elif record["type"] == "project":
            result.projects[identifier] = dict(title=record["title"], direction_id=record.get("direction"),
                                               aliases=[normalized(x) for x in [record["title"], *record["aliases"]]])
        seen.add(identifier)
    return result
