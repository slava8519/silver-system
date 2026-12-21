"""Small closed contracts. Labels and definitions are data, never tool arguments."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
from typing import Any, Mapping
import unicodedata
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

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
SCHEDULE_POLICY_PATH = "Settings/Schedule.md"
SCHEDULE_POLICY_TYPE = "schedule_policy"
SCHEDULE_SCHEMA_VERSION = 1
EGRESS_MODES = ("local_only", "opt_in")
SCHEDULE_JOBS = ("health-check", "weekly-review", "nightly-inbox")
_SCHEDULE_TOP_KEYS = frozenset({
    "schema_version", "type", "policy_version", "egress_mode", "timezone",
    "jobs", "allow_general_inbox", "tagged_sources", "opt_in_recipients",
})
_JOB_ALLOWED_KEYS = frozenset({"enabled", "plan_id", "period", "allow_external", "recipient", "include_links"})
_JOB_PERIODS = frozenset({"day", "week"})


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


def default_schedule_policy() -> Row:
    return {
        "schema_version": SCHEDULE_SCHEMA_VERSION,
        "type": SCHEDULE_POLICY_TYPE,
        "policy_version": 1,
        "egress_mode": "local_only",
        "timezone": "UTC",
        "allow_general_inbox": False,
        "tagged_sources": [],
        "opt_in_recipients": [],
        "jobs": {
            "health-check": {"enabled": True, "include_links": False, "period": "day", "allow_external": False},
            "weekly-review": {"enabled": True, "period": "week", "allow_external": False},
            "nightly-inbox": {"enabled": True, "period": "day", "allow_external": False},
        },
    }


def _validate_zone(tz_name: Any) -> str:
    if not isinstance(tz_name, str) or not tz_name.strip() or len(tz_name) > 100 or "\0" in tz_name:
        raise ValueError("invalid_timezone")
    clean = tz_name.strip()
    if clean != "UTC":
        try:
            ZoneInfo(clean)
        except (ValueError, KeyError, ZoneInfoNotFoundError) as exc:
            raise ValueError("invalid_timezone") from exc
    return clean


def _validate_tagged_sources(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        raise ValueError("invalid_tagged_sources")
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str) or not item.strip() or len(item) > 240 or "\0" in item or item.splitlines() != [item]:
            raise ValueError("invalid_tagged_sources")
        clean = item.strip().replace("\\", "/").lstrip("./")
        rel = PurePosixPath(clean)
        if not clean or rel.is_absolute() or ".." in rel.parts or any(p.startswith(".") for p in rel.parts):
            raise ValueError("invalid_tagged_sources")
        if clean not in seen:
            out.append(clean)
            seen.add(clean)
    return out


def _validate_recipients(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        raise ValueError("invalid_recipients")
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str) or not item.strip() or len(item) > 120 or "\0" in item or item.splitlines() != [item]:
            raise ValueError("invalid_recipients")
        clean = item.strip()
        if clean not in seen:
            out.append(clean)
            seen.add(clean)
    return out


def _validate_schedule_jobs(raw: Any) -> dict[str, Row]:
    if not isinstance(raw, Mapping):
        raise ValueError("invalid_jobs")
    base = default_schedule_policy()["jobs"]
    out: dict[str, Row] = {k: dict(v) for k, v in base.items()}
    for job_name, cfg in raw.items():
        if job_name not in SCHEDULE_JOBS or not isinstance(cfg, Mapping):
            raise ValueError("invalid_jobs")
        if set(cfg.keys()) - _JOB_ALLOWED_KEYS:
            raise ValueError("invalid_jobs")
        merged = dict(out[job_name])
        for bk in ("enabled", "allow_external", "include_links"):
            if bk in cfg:
                if type(cfg[bk]) is not bool:
                    raise ValueError("invalid_jobs")
                merged[bk] = cfg[bk]
        if "period" in cfg:
            if not isinstance(cfg["period"], str) or cfg["period"] not in _JOB_PERIODS:
                raise ValueError("invalid_jobs")
            merged["period"] = cfg["period"]
        for sk in ("plan_id", "recipient"):
            if sk in cfg:
                val = cfg[sk]
                if val is not None and (not isinstance(val, str) or not val.strip() or len(val) > 160 or val.splitlines() != [val]):
                    raise ValueError("invalid_jobs")
                merged[sk] = val.strip() if isinstance(val, str) else None
        out[job_name] = merged
    return out


def validate_schedule_policy(data: Mapping[str, Any], *, strict_egress: bool = True) -> Row:
    """Validate and normalize Settings/Schedule.md policy data (fail-closed)."""
    if not isinstance(data, Mapping):
        raise ValueError("invalid_fields")
    if set(data.keys()) - _SCHEDULE_TOP_KEYS:
        raise ValueError("invalid_fields")
    schema_ver = data.get("schema_version", SCHEDULE_SCHEMA_VERSION)
    if type(schema_ver) is not int or schema_ver != SCHEDULE_SCHEMA_VERSION:
        raise ValueError("invalid_schema_version")
    pol_type = data.get("type", SCHEDULE_POLICY_TYPE)
    if pol_type != SCHEDULE_POLICY_TYPE:
        raise ValueError("invalid_type")
    pol_ver = data.get("policy_version", 1)
    if type(pol_ver) is not int or pol_ver < 1:
        raise ValueError("invalid_policy_version")
    egress_mode = data.get("egress_mode", "local_only")
    if egress_mode is None or egress_mode == "":
        egress_mode = "local_only"
    if not isinstance(egress_mode, str) or (strict_egress and egress_mode not in EGRESS_MODES):
        raise ValueError("invalid_egress_mode")
    allow_general = data.get("allow_general_inbox", False)
    if type(allow_general) is not bool:
        raise ValueError("invalid_allow_general_inbox")
    tz_name = _validate_zone(data.get("timezone", "UTC"))
    tagged = _validate_tagged_sources(data.get("tagged_sources", []))
    recipients = _validate_recipients(data.get("opt_in_recipients", []))
    jobs = _validate_schedule_jobs(data.get("jobs", {}))
    return {
        "schema_version": SCHEDULE_SCHEMA_VERSION,
        "type": SCHEDULE_POLICY_TYPE,
        "policy_version": pol_ver,
        "egress_mode": egress_mode,
        "timezone": tz_name,
        "allow_general_inbox": allow_general,
        "tagged_sources": tagged,
        "opt_in_recipients": recipients,
        "jobs": jobs,
    }
