"""Read one tool from a running synthetic lab without configuring an editor."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

if __package__:
    from .bridge import Stdio, DELIVERY_TOOLS as TOOLS
    from .runtime import Lab, read
else:
    from bridge import Stdio, DELIVERY_TOOLS as TOOLS
    from runtime import Lab, read


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", default="demo")
    parser.add_argument("--measure", action="store_true", help="Record tool name, time and size only for this lab")
    parser.add_argument("source", choices=sorted(TOOLS))
    parser.add_argument("tool", nargs="?")
    parser.add_argument("arguments", nargs="?", default="{}")
    args = parser.parse_args()
    lab = None
    began = time.perf_counter()
    returned = 0
    success = False
    try:
        lab = Lab(args.run)
        config = read(lab.path / "mcp.json")["mcpServers"][args.source]
        with Stdio([config["command"], *config["args"]], dict(os.environ, **config.get("env", {}))) as client:
            tools = client.discover()
            if args.tool:
                reply = client.call(args.tool, **json.loads(args.arguments))
            else:
                reply = json.dumps({row["name"]: row["inputSchema"] for row in tools}, ensure_ascii=False)
            returned = len(reply.encode("utf-8"))
            print(reply)
            success = True
        return 0
    except (RuntimeError, ValueError, OSError, TypeError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        if args.measure and lab is not None:
            name = args.tool if args.tool in TOOLS[args.source] else ("other" if args.tool else "tools/list")
            sample = dict(source=args.source, tool=name, success=success, textBytes=returned,
                          elapsedMs=round((time.perf_counter() - began) * 1000, 2))
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
            with os.fdopen(os.open(lab.path / "reads.jsonl", flags, 0o600), "a") as log:
                log.write(json.dumps(sample) + "\n")


if __name__ == "__main__":
    sys.exit(main())
