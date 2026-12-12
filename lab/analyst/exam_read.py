"""Read one fixed delivery exercise through MCP and retain its private call receipts."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import sys
import time
from typing import Any

if __package__:
    from .bridge import DELIVERY_TOOLS, Stdio, exam_question
    from .runtime import HERE, Lab, read, utc, write
else:
    from bridge import DELIVERY_TOOLS, Stdio, exam_question
    from runtime import HERE, Lab, read, utc, write

MAX_CALLS = 45
MAX_BYTES = 600 * 1024


def published(lab: Lab, episode: str) -> dict[str, Any]:
    task = exam_question(lab, episode)
    marker = lab.path / "exam" / episode / "ready.json"
    if marker.is_symlink() or not marker.is_file() or read(marker) != task:
        raise ValueError("Episode not verified or changed")
    return task


def profile(lab: Lab, episode: str) -> dict[str, Any]:
    """Bind the existing five read-only connections to a single published interval."""
    exam_question(lab, episode)
    config = lab.path / "mcp.json"
    if config.is_symlink():
        raise ValueError("Unexpected linked profile")
    servers = read(config)["mcpServers"]
    if set(servers) != set(DELIVERY_TOOLS):
        raise ValueError("Expected five delivery sources")
    for source, entry in servers.items():
        if entry["args"] != [str(HERE / "bridge.py"), lab.name, source]:
            raise ValueError("Unexpected connection for this lab")
        entry["args"].append(episode)
    return servers


def invoke(entry: dict[str, Any], tool: str | None, arguments: dict[str, Any]) -> str:
    with Stdio([entry["command"], *entry["args"]], dict(os.environ, **entry.get("env", {}))) as client:
        tools = client.discover()
        if tool is None:
            return json.dumps({row["name"]: row["inputSchema"] for row in tools}, ensure_ascii=False)
        return client.call(tool, **arguments)


def query(lab: Lab, episode: str, source: str, tool: str | None, arguments: dict[str, Any]) -> str:
    """Hold the journal lock through delivery. Failed tool calls consume one attempt."""
    published(lab, episode)
    entry = profile(lab, episode)[source]
    directory = lab.path / "exam" / episode
    audit = directory / "audit"
    audit.mkdir(mode=0o700, exist_ok=True)
    if audit.resolve() != audit or not audit.is_dir():
        raise ValueError("Expected local audit directory")
    flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
    with os.fdopen(os.open(directory / "reads.jsonl", flags, 0o600), "a+", encoding="utf-8") as log:
        fcntl.flock(log, fcntl.LOCK_EX)
        log.seek(0)
        rows = [json.loads(line) for line in log]
        calls = [r for r in rows if r["tool"] != "tools/list"]
        used = sum(r["textBytes"] for r in calls)
        if tool is not None and (len(calls) >= MAX_CALLS or used >= MAX_BYTES):
            raise ValueError("Episode budget exhausted")
        name = "tools/list" if tool is None else tool if tool in DELIVERY_TOOLS[source] else "other"
        sample = dict(timestamp=utc(), source=source, tool=name, success=False, textBytes=0)
        began = time.perf_counter()
        reply, error = None, None
        try:
            if name == "other" or not isinstance(arguments, dict):
                raise ValueError("Expected an allowed tool and a JSON object")
            reply = invoke(entry, tool, arguments)
            size = len(reply.encode("utf-8"))
            if tool is not None and used + size > MAX_BYTES:
                raise ValueError("Response exceeds remaining episode budget")
            sample.update(success=True, textBytes=size)
            return reply
        except (RuntimeError, ValueError, OSError, TypeError, KeyError) as exc:
            error = str(exc)
            raise
        finally:
            sample["elapsedMs"] = round((time.perf_counter() - began) * 1000, 2)
            if tool is not None:
                write(audit / f"{len(calls) + 1:04d}.json",
                      dict(sample, arguments=arguments, response=reply, error=error))
            log.write(json.dumps(sample) + "\n")
            log.flush()


def main() -> int:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True)
    parser.add_argument("--id", required=True, dest="episode")
    parser.add_argument("source", nargs="?", choices=sorted(DELIVERY_TOOLS))
    parser.add_argument("tool", nargs="?")
    parser.add_argument("arguments", nargs="?", default="{}")
    args = parser.parse_args()
    try:
        lab = Lab(args.run)
        if args.source is None:
            print(json.dumps(published(lab, args.episode), ensure_ascii=False))
        else:
            print(query(lab, args.episode, args.source, args.tool, json.loads(args.arguments)))
        return 0
    except (RuntimeError, ValueError, OSError, TypeError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
