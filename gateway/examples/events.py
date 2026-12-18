"""Generate a private example profile or serve a synthetic upstream without network or vault access."""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from second_brain_gateway.bundle import write_new


async def serve() -> None:
    server: Server = Server("sample-events")

    @server.list_tools()
    async def tools() -> list[types.Tool]:
        schema = {"type": "object", "required": ["service", "limit"], "additionalProperties": False,
                  "properties": {"service": {"type": "string"}, "limit": {"type": "integer", "minimum": 1}}}
        return [types.Tool(name="read_events", inputSchema=schema,
                           annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False))]

    @server.call_tool()
    async def read_events(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name != "read_events" or arguments.get("service") != "assembly":
            raise ValueError("Unknown source")
        return {"items": [{"event": item, "internal": "fixture"} for item in range(min(arguments["limit"], 10))]}

    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


def example(folder: Path) -> None:
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    server = {"command": sys.executable, "args": ["-I", str(Path(__file__).resolve()), "--serve"]}
    rule = {"description": "List up to five assembly events.", "cost": 1,
            "target": "read_events", "values": {"service": ["assembly"]}, "redact": ["internal"],
            "rows": {"field": "limit", "maximum": 5}}
    profile = {"profile": "sample", "groups": {"demo": {"concurrency": 1, "perMinute": 20, "unitsPerMinute": 25}},
               "sources": {"logs": {"server": server, "group": "demo", "tools": {"events": rule}}},
               "environments": {"sample": ["logs__events"]}}
    write_new(folder / "server.json", server)
    write_new(folder / "policy.json", profile)
    write_new(folder / "cases.json", {"cases": [
        {"tool": "logs__events", "arguments": {"service": "assembly", "limit": size},
         "expect": verdict} for size, verdict in ((3, "allow"), (500, "deny"))
    ]})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--out", type=Path)
    mode.add_argument("--serve", action="store_true")
    args = parser.parse_args()
    if args.serve:
        asyncio.run(serve())
    else:
        example(args.out)
