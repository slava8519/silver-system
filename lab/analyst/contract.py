"""Offline checks for approved MCP schemas and redacted event recordings. No network I/O."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from typing import Any


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
RFC3339 = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})")
EVENT_FIELDS = {"id", "timestamp", "environment", "service", "request_id", "commit_sha"}


def encoded(data: Any) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def fingerprint(tool: dict[str, Any]) -> str:
    """Pin only the schemas, including constraints and the presence of outputSchema."""
    return sha256(encoded({k: tool[k] for k in ("inputSchema", "outputSchema") if k in tool})).hexdigest()


def inspect_operation(spec: dict[str, Any], catalog: dict[str, Any]) -> dict[str, str]:
    if set(spec) != {"source", "tool", "params", "sha256"} or not isinstance(spec["params"], dict):
        raise ValueError("Invalid operation")
    partial = {"status": "частично", "reason": "catalog_incomplete"}
    missing = {"status": "нет", "reason": "tool_missing"}
    entry = catalog.get(spec["source"])
    if entry is None:
        return {"status": "нет", "reason": "source_missing"}
    if not isinstance(entry, dict) or entry.get("error"):
        return partial
    page = entry.get("result", entry)
    if not isinstance(page, dict) or page.get("nextCursor") or page.get("isError"):
        return partial
    tools = page.get("tools")
    if not isinstance(tools, list) or not all(isinstance(t, dict) and t.get("name") for t in tools):
        return partial
    matches = [t for t in tools if t["name"] == spec["tool"]]
    if not matches:
        return missing
    if len(matches) != 1:
        return {"status": "частично", "reason": "ambiguous_tool"}
    tool = matches[0]
    digest = fingerprint(tool)
    schema = tool.get("inputSchema")
    if not isinstance(schema, dict) or schema.get("type") != "object":
        return {"status": "частично", "reason": "invalid_input_schema"}
    if "outputSchema" in tool and not isinstance(tool["outputSchema"], dict):
        return {"status": "частично", "reason": "invalid_output_schema"}
    hints = tool.get("annotations", {})
    if (not isinstance(hints, dict) or hints.get("readOnlyHint", True) is not True
            or hints.get("destructiveHint", False) is not False):
        return {"status": "частично", "reason": "read_only_conflict"}
    fields = set(spec["params"].values())
    if not fields <= set(schema.get("properties", {})) or not set(schema.get("required", [])) <= fields:
        return {"status": "частично", "reason": "parameter_mismatch", "sha256": digest}
    if digest != spec["sha256"]:
        return {"status": "частично", "reason": "schema_changed", "sha256": digest}
    return {"status": "доступна", "sha256": digest}


def check(profile: dict[str, Any], catalog: dict[str, Any]) -> dict[str, Any]:
    """Report each selected capability independently. This is not a permission check."""
    operations = profile["operations"]
    if not isinstance(operations, dict) or not operations or not isinstance(catalog, dict):
        raise ValueError("Missing selected operations or catalog")
    report = {name: inspect_operation(spec, catalog) for name, spec in operations.items()}
    return {"complete": all(row["status"] == "доступна" for row in report.values()), "operations": report}


def nanoseconds(value: Any, unit: str) -> int:
    """Parse timezone-aware RFC 3339 without floating-point rounding at half-open boundaries."""
    if unit == "ms" and type(value) is int:
        return value * 1_000_000
    match = RFC3339.fullmatch(value) if unit == "rfc3339" and isinstance(value, str) else None
    if not match:
        raise ValueError("Expected RFC 3339 with zone or integer milliseconds")
    moment, fraction, zone = match.groups()
    if zone != "Z" and (int(zone[1:3]) > 23 or int(zone[4:]) > 59):
        raise ValueError("Invalid UTC offset")
    delta = datetime.fromisoformat(moment + zone.replace("Z", "+00:00")) - EPOCH
    return (delta.days * 86400 + delta.seconds) * 10**9 + int((fraction or "").ljust(9, "0"))


def utc(nanos: int) -> str:
    seconds, fraction = divmod(nanos, 10**9)
    return (EPOCH + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S") + f".{fraction:09d}Z"


def field(record: dict[str, Any], path: str) -> Any:
    value: Any = record
    for part in path.split("."):
        value = value[part]
    return value


def replay(profile: dict[str, Any], recording: dict[str, Any]) -> dict[str, Any]:
    """Replay ordered, sanitized pages. Never return free text, opaque cursors or raw responses."""
    layout = profile["recording"]
    spec = profile["operations"]["events"]
    if set(layout["fields"]) != EVENT_FIELDS or any(recording[key] != spec[key] for key in ("source", "tool")):
        raise ValueError("Invalid recording layout or operation")
    start = nanoseconds(recording["start"], "rfc3339")
    stop = nanoseconds(recording["end"], "rfc3339")
    if not 0 < stop - start <= 1800 * 10**9:
        raise ValueError("Use a positive window of at most 30 minutes")
    events: dict[str, dict[str, str]] = {}
    seen: set[str] = set()
    cursor = None
    pages, used, duplicates = 0, 0, 0
    reason = "missing_page"
    for page in recording["pages"]:
        if page.get("cursor") != cursor:
            reason = "page_out_of_order"
            break
        if page.get("isError") or page.get("error"):
            reason = "tool_error"
            break
        used += len(encoded(page))
        rows = field(page, layout["rows"])
        if not isinstance(rows, list):
            raise ValueError("Expected an array of records")
        if pages >= 20 or used > 128 * 1024 or len(rows) > 50:
            reason = "budget"
            break
        pages += 1
        for item in rows:
            row = json.loads(field(item, layout["json"])) if "json" in layout else item
            event = {key: field(row, path) for key, path in layout["fields"].items()}
            timestamp = nanoseconds(event["timestamp"], layout["unit"])
            if event["environment"] != profile["environment"]:
                raise ValueError("Unexpected environment")
            if not start <= timestamp < stop:
                continue
            event["timestamp"] = utc(timestamp)
            if not all(isinstance(v, str) and re.fullmatch(r"[a-zA-Z0-9._:+-]{1,128}", v) for v in event.values()):
                raise ValueError("Invalid event identifiers")
            key = event["id"]
            if key in events:
                if events[key] != event:
                    raise ValueError("Conflicting event ID")
                duplicates += 1
            events[key] = event
        if page.get("truncated") or page.get("warnings"):
            reason = "source_incomplete"
            break
        if not layout.get("next"):
            limit = recording["limit"]
            if type(limit) is not int or len(rows) > limit or not 1 <= limit <= 50:
                raise ValueError("Invalid recorded limit")
            reason = "page_limit" if len(rows) == limit else ""
            break
        cursor = field(page, layout["next"])
        if cursor is None:
            reason = ""
            break
        if not isinstance(cursor, str) or not cursor:
            raise ValueError("Invalid continuation")
        if cursor in seen:
            reason = "repeated_cursor"
            break
        seen.add(cursor)
    if not reason and pages != len(recording["pages"]):
        reason = "unexpected_page"
    return {"complete": not reason, "reason": reason, "pages": pages, "duplicates": duplicates,
            "start": utc(start), "end": utc(stop), "events": sorted(events.values(), key=lambda e: (e["timestamp"], e["id"]))}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["check", "replay"])
    parser.add_argument("profile", type=Path)
    parser.add_argument("input", type=Path, help="Local tools/list catalog or sanitized recording")
    args = parser.parse_args()
    try:
        profile = json.loads(args.profile.read_bytes())
        data = json.loads(args.input.read_bytes())
        result = check(profile, data) if args.command == "check" else replay(profile, data)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        print("Invalid profile or input. Check the format in profiles/README.md.", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
