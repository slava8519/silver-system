"""Inspect redacted tools/list exports and compare selected schemas offline."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import Future, TimeoutError as FutureTimeout
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time
from typing import Any


def _unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate JSON key")
    return result


def _invalid_number(value: str) -> None:
    raise ValueError("Expected finite JSON number")


def _load(path: Path) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected local file")
    data = json.loads(path.read_bytes(), object_pairs_hook=_unique, parse_constant=_invalid_number)
    if not isinstance(data, dict):
        raise ValueError("Expected JSON object")
    return data


def _name(value: Any) -> bool:
    # These are the only strings from the input that may be rendered in reports.
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", value) is not None


def fingerprint(tool: dict[str, Any]) -> str:
    """Keep constraints and nested fields, including any declared output schema."""
    schemas = {key: tool[key] for key in ("inputSchema", "outputSchema") if key in tool}
    encoded = json.dumps(schemas, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(encoded.encode("utf-8")).hexdigest()


def _tools(entry: Any) -> list[dict[str, Any]] | None:
    if not isinstance(entry, dict):
        return None
    page = entry.get("result", entry)
    if not isinstance(page, dict) or ("result" in entry and "tools" in entry):
        return None
    for data in (entry, page):
        if (data.get("resultType", "complete") != "complete"
                or data.get("nextCursor") is not None or data.get("error") is not None
                or data.get("truncated") or data.get("isError") or data.get("warnings")):
            return None
    tools = page.get("tools")
    if not isinstance(tools, list) or not all(isinstance(t, dict) and _name(t.get("name")) for t in tools):
        return None
    return tools


def _problem(tool: dict[str, Any]) -> str:
    schema = tool.get("inputSchema")
    if not isinstance(schema, dict) or schema.get("type") != "object":
        return "invalid_input_schema"
    fields, required = schema.get("properties", {}), schema.get("required", [])
    if (not isinstance(fields, dict) or not all(_name(key) for key in fields)
            or not all(isinstance(value, (dict, bool)) for value in fields.values())
            or not isinstance(required, list) or not all(_name(key) for key in required)
            or len(set(required)) != len(required) or not set(required) <= fields.keys()):
        return "invalid_input_schema"
    if "outputSchema" in tool and not isinstance(tool["outputSchema"], dict):
        return "invalid_output_schema"
    annotations = tool.get("annotations", {})
    if (not isinstance(annotations, dict) or annotations.get("readOnlyHint", True) is not True
            or annotations.get("destructiveHint", False) is not False):
        return "read_only_conflict"
    return ""


def _parameters(schema: dict[str, Any]) -> dict[str, Any]:
    # Never echo default values or arbitrary strings found in the schema.
    kinds = ("array", "boolean", "integer", "null", "number", "object", "string")
    result = {}
    for key, definition in schema.get("properties", {}).items():
        field = definition if isinstance(definition, dict) else {}
        value = field.get("type")
        allowed = value if isinstance(value, list) else [value]
        result[key] = dict(types=[kind for kind in kinds if kind in allowed], hasDefault="default" in field)
    return result


def inspect(catalog: dict[str, Any], source: str | None = None, tool: str | None = None,
            offset: int = 0, limit: int = 20) -> dict[str, Any]:
    """Return bounded metadata, never descriptions, schema defaults or raw responses."""
    if offset < 0 or not 1 <= limit <= 100 or any(not _name(k) for k in (source, tool) if k is not None):
        raise ValueError("Invalid selector")
    rows: list[dict[str, Any]] = []
    issues = []
    count = 0
    for key in ([source] if source else sorted(catalog)):
        if not _name(key):
            raise ValueError("Invalid source key")
        tools = _tools(catalog.get(key))
        if tools is None:
            issues.append(dict(source=key, reason="catalog_incomplete" if key in catalog else "source_missing"))
            continue
        names = Counter(t["name"] for t in tools)
        for item in tools:
            name = item["name"]
            if tool and name != tool:
                continue
            count += 1
            if count <= offset or len(rows) == limit:
                continue
            row: dict[str, Any] = dict(source=key, tool=name)
            problem = "ambiguous_tool" if names[name] > 1 else _problem(item)
            if problem:
                row["reason"] = problem
            if not problem or problem == "read_only_conflict":
                schema = item["inputSchema"]
                row.update(fields=sorted(schema.get("properties", {})), required=sorted(schema.get("required", [])),
                           sha256=fingerprint(item))
                if tool:
                    row.update(parameters=_parameters(schema), hasOutputSchema="outputSchema" in item)
                hints = item.get("annotations")
                for hint in ("readOnlyHint", "destructiveHint"):
                    value = hints.get(hint) if isinstance(hints, dict) else None
                    row[hint] = value if type(value) is bool else None
            rows.append(row)
    result = dict(complete=bool(rows) and not issues and not any("reason" in row for row in rows),
                  tools=rows, issues=issues, total=count)
    if offset + len(rows) < count:
        result.update(complete=False, nextOffset=offset + len(rows))
    return result


def _operation(spec: dict[str, Any], catalog: dict[str, Any]) -> dict[str, str]:
    if (not isinstance(spec, dict) or set(spec) != {"source", "tool", "params", "sha256"}
            or not _name(spec["source"]) or not _name(spec["tool"]) or not isinstance(spec["sha256"], str)
            or not isinstance(spec["params"], dict) or not all(_name(k) and _name(v) for k, v in spec["params"].items())):
        raise ValueError("Invalid operation")
    if spec["source"] not in catalog:
        return dict(status="нет", reason="source_missing")
    tools = _tools(catalog[spec["source"]])
    if tools is None:
        return dict(status="частично", reason="catalog_incomplete")
    matches = [t for t in tools if t["name"] == spec["tool"]]
    if not matches:
        return dict(status="нет", reason="tool_missing")
    if len(matches) != 1:
        return dict(status="частично", reason="ambiguous_tool")
    tool = matches[0]
    problem = _problem(tool)
    if problem:
        return dict(status="частично", reason=problem)
    schema, digest = tool["inputSchema"], fingerprint(tool)
    mapped = set(spec["params"].values())
    if (len(mapped) != len(spec["params"]) or not mapped <= schema.get("properties", {}).keys()
            or not set(schema.get("required", [])) <= mapped):
        return dict(status="частично", reason="parameter_mismatch", sha256=digest)
    if spec["sha256"] != digest:
        return dict(status="частично", reason="schema_changed", sha256=digest)
    return dict(status="доступна", sha256=digest)


def check(profile: dict[str, Any], catalog: dict[str, Any], environment: str | None = None) -> dict[str, Any]:
    """Check selected bindings only. A matching schema grants no permissions."""
    expected, operations = profile.get("environment"), profile.get("operations")
    if (not isinstance(expected, str) or not expected.strip() or not isinstance(operations, dict)
            or not operations or not all(_name(key) for key in operations)):
        raise ValueError("Invalid profile")
    if environment is not None and environment != expected:
        return dict(complete=False, reason="environment_mismatch", operations={})
    checked = {name: _operation(spec, catalog) for name, spec in operations.items()}
    return dict(complete=all(row["status"] == "доступна" for row in checked.values()), operations=checked)


_MODERN = "2026-07-28"
_LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
_CLIENT_INFO = dict(name="brain-environment", version="1")
_METADATA = {"io.modelcontextprotocol/protocolVersion": _MODERN,
             "io.modelcontextprotocol/clientCapabilities": {}, "io.modelcontextprotocol/clientInfo": _CLIENT_INFO}
_MAX_STDOUT = 4 * 1024 * 1024


class _DiscoveryError(ValueError):
    """Only fixed messages, never diagnostics supplied by the process."""


class _LegacyServer(Exception):
    """Pre-initialization error or a silent server, never a recognized modern error."""


def _session(proc: subprocess.Popen[bytes], probe_deadline: float) -> dict[str, Any]:
    reader, writer = proc.stdout, proc.stdin
    assert reader is not None and writer is not None
    remaining = _MAX_STDOUT
    sequence = 0
    pending: Future[bytes] | None = None

    def receive(probe: bool) -> bytes:
        # A silent server may wait for initialize. Keep the pending read for its
        # response, without restarting the process or creating competing readers.
        nonlocal pending
        if pending is None and not probe:
            return reader.readline(remaining + 1)
        if pending is None:
            outcome: Future[bytes] = Future()

            def read_probe() -> None:
                try:
                    outcome.set_result(reader.readline(remaining + 1))
                except OSError:
                    outcome.set_result(b"")

            pending = outcome
            threading.Thread(target=read_probe, daemon=True).start()
        try:
            line = pending.result(timeout=max(0.0, probe_deadline - time.monotonic()) if probe else None)
        except FutureTimeout:
            raise _LegacyServer from None
        pending = None
        return line

    def send(message: dict[str, Any]) -> None:
        writer.write(json.dumps(dict(jsonrpc="2.0", **message), allow_nan=False).encode() + b"\n")
        writer.flush()

    def request(method: str, **params: Any) -> dict[str, Any]:
        nonlocal remaining, sequence
        sequence += 1
        probe = method == "server/discover"
        send(dict(id=sequence, method=method, params=params))
        while True:
            line = receive(probe)
            remaining -= len(line)
            if remaining < 0:
                raise _DiscoveryError("MCP catalog exceeds the response limit")
            if not line.endswith(b"\n"):
                raise _DiscoveryError("Incomplete MCP reply")
            reply = json.loads(line.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_invalid_number)
            if not isinstance(reply, dict) or reply.get("jsonrpc") != "2.0":
                raise _DiscoveryError("Invalid MCP reply")
            if ("id" not in reply and isinstance(reply.get("method"), str)
                    and reply["method"].startswith("notifications/") and reply["method"] != "notifications/tools/list_changed"):
                continue
            result = reply.get("result")
            error = reply.get("error")
            if (isinstance(error, dict) and type(error.get("code")) is int and "result" not in reply
                    and "method" not in reply and reply.get("id") in (1, None)):
                # This client supports a single modern revision. A rejection of
                # that revision cannot be resolved by selecting another modern one.
                if error["code"] in (-32020, -32021, -32022):
                    raise _DiscoveryError("No compatible modern MCP version or capabilities")
                if probe:
                    raise _LegacyServer
                if method == "initialize" and reply.get("id") == 1:
                    continue  # Late error for the timed-out probe.
            if ("method" in reply or type(reply.get("id")) is not int or reply["id"] != sequence
                    or "error" in reply or not isinstance(result, dict) or result.get("isError")
                    or result.get("resultType", "complete") != "complete"):
                raise _DiscoveryError("MCP declined the request or returned an unexpected message")
            return result

    try:
        server = request("server/discover", _meta=_METADATA)
    except _LegacyServer:
        server = request("initialize", protocolVersion=_LEGACY[0], capabilities={}, clientInfo=_CLIENT_INFO)
        modern = False
        if server.get("protocolVersion") not in _LEGACY:
            raise _DiscoveryError("Unsupported MCP handshake")
    else:
        modern = True
        versions = server.get("supportedVersions")
        if not isinstance(versions, list) or _MODERN not in versions:
            raise _DiscoveryError("No compatible modern MCP version")
    capabilities = server.get("capabilities")
    if not isinstance(capabilities, dict) or not isinstance(capabilities.get("tools"), dict):
        raise _DiscoveryError("Unsupported MCP handshake or missing tools capability")
    if not modern:
        send(dict(method="notifications/initialized"))
    tools = []
    seen: set[str] = set()
    cursors: set[str] = set()
    params: dict[str, Any] = {"_meta": _METADATA} if modern else {}
    while True:
        page = request("tools/list", **params)
        cursor = page.pop("nextCursor", None)
        entries = _tools(page)
        if entries is None or "result" in page:
            raise _DiscoveryError("Incomplete MCP tools page")
        for item in entries:
            if item["name"] in seen or _problem(item).startswith("invalid_"):
                raise _DiscoveryError("Duplicate tool name or invalid MCP schema")
            seen.add(item["name"])
            tool = {key: item[key] for key in ("name", "inputSchema", "outputSchema") if key in item}
            hints = item.get("annotations", {})
            if not isinstance(hints, dict):
                raise _DiscoveryError("Invalid MCP annotations")
            flags = {key: hints[key] for key in ("readOnlyHint", "destructiveHint") if key in hints}
            if any(type(value) is not bool for value in flags.values()):
                raise _DiscoveryError("Invalid MCP annotations")
            if flags:
                tool["annotations"] = flags
            tools.append(tool)
        if cursor is None:
            return {"tools": tools}
        if not isinstance(cursor, str) or not cursor or cursor in cursors:
            raise _DiscoveryError("Invalid or repeated MCP cursor")
        cursors.add(cursor)
        params["cursor"] = cursor


def discover_stdio(command: str, args: list[str], variables: dict[str, str], timeout: float = 15,
                   *, cwd: str | None = None) -> dict[str, Any]:
    """List tools of one explicitly authorized local server. No tools are called.

    The caller must validate the exact executable, arguments and environment
    before passing them here. The offline CLI never invokes this function.
    """
    if (not isinstance(command, str) or not command or not isinstance(args, list)
            or not all(isinstance(arg, str) for arg in args) or not isinstance(variables, dict)
            or not all(isinstance(k, str) and isinstance(v, str) for k, v in variables.items())
            or type(timeout) not in (int, float) or not 0 < timeout <= threading.TIMEOUT_MAX
            or not math.isfinite(timeout)):
        raise ValueError("Invalid MCP launch parameters")
    allowed = ["PATH", "HOME", "TMPDIR", "TMP", "TEMP"]
    if os.name == "nt":
        allowed.extend(["SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "USERPROFILE"])
    env = {key: os.environ[key] for key in allowed if key in os.environ}
    env.update(variables)
    deadline = time.monotonic() + timeout
    try:
        proc = subprocess.Popen([command, *args], shell=False, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, start_new_session=os.name == "posix")
    except (OSError, ValueError, OverflowError):
        raise ValueError("Could not start the selected MCP server") from None
    result: dict[str, Any] = {}
    failure = "Invalid MCP data or transport failure"

    def exchange() -> None:
        # A single deadline covers writes, reads, notifications and every page.
        nonlocal failure
        assert proc.stdin is not None and proc.stdout is not None
        try:
            with proc.stdin, proc.stdout:
                reply = _session(proc, min(deadline, time.monotonic() + min(3.0, timeout / 3)))
            result.update(reply)
        except _DiscoveryError as exc:
            failure = str(exc)
        except Exception:
            # Never print a server-supplied payload or a traceback on stderr.
            pass

    worker = threading.Thread(target=exchange, daemon=True)
    try:
        worker.start()
        worker.join(max(0.0, deadline - time.monotonic()))
        if worker.is_alive() or time.monotonic() > deadline:
            raise ValueError("MCP discovery timed out")
        if not result:
            raise ValueError(failure)
        return result
    finally:
        try:
            proc.wait(timeout=min(0.2, max(0.0, deadline - time.monotonic())))
        except subprocess.TimeoutExpired:
            try:
                if os.name == "posix":
                    os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
            except ProcessLookupError:
                pass
            proc.wait()
        if worker.is_alive():
            worker.join(0.2)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    show = commands.add_parser("inspect", help="List tool names and input fields without free text")
    show.add_argument("catalog", type=Path)
    show.add_argument("--source")
    show.add_argument("--tool")
    show.add_argument("--offset", type=int, default=0)
    show.add_argument("--limit", type=int, default=20, help="Tools per page, 1 to 100")
    verify = commands.add_parser("check", help="Check operation bindings against selected schemas")
    verify.add_argument("profile", type=Path)
    verify.add_argument("catalog", type=Path)
    verify.add_argument("--environment", help="Require an exact profile environment ID")
    args = parser.parse_args()
    try:
        catalog = _load(args.catalog)
        if args.action == "inspect":
            result = inspect(catalog, args.source, args.tool, args.offset, args.limit)
        else:
            result = check(_load(args.profile), catalog, args.environment)
    except (ValueError, RecursionError, OSError, OverflowError):
        print("Invalid JSON file, identifier, selector or profile.", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
