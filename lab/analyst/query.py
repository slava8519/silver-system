"""Read one tool from a running synthetic lab without configuring an editor."""
from __future__ import annotations

import argparse
import json
import os
import sys

if __package__:
    from .bridge import Stdio, TOOLS
    from .runtime import Lab, read
else:
    from bridge import Stdio, TOOLS
    from runtime import Lab, read


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", default="demo")
    parser.add_argument("source", choices=sorted(TOOLS))
    parser.add_argument("tool", nargs="?")
    parser.add_argument("arguments", nargs="?", default="{}")
    args = parser.parse_args()
    try:
        lab = Lab(args.run)
        config = read(lab.path / "mcp.json")["mcpServers"][args.source]
        with Stdio([config["command"], *config["args"]], dict(os.environ, **config.get("env", {}))) as client:
            tools = client.discover()
            if args.tool:
                print(client.call(args.tool, **json.loads(args.arguments)))
            else:
                print(json.dumps({row["name"]: row["inputSchema"] for row in tools}, ensure_ascii=False))
        return 0
    except (RuntimeError, ValueError, OSError, TypeError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
