"""Generate the counts and tool rows in the acceptance guide from the actual MCP catalog."""
from __future__ import annotations

import argparse
from pathlib import Path
import re
from typing import Any

from second_brain.interfaces.mcp.mcp_schemas import tool_definitions

GUIDE = Path(__file__).resolve().parents[2] / "docs" / "gateway-daily-acceptance.md"
START = "<!-- daily-tools:start -->"
END = "<!-- daily-tools:end -->"


def render(text: str, tools: list[dict[str, Any]]) -> str:
    """Keep authored per-tool checks and require explicit coverage for new tools."""
    before, table = text.split(START)
    table, after = table.split(END)
    checks = dict(re.findall(r"^\| `(\w+)` \| [^|]+ \| (.+) \|$", table, re.MULTILINE))
    counts = {
        tool["name"]: len(tool["inputSchema"]["properties"].get("action", {}).get("enum", []))
        for tool in tools
    }
    if counts.keys() != checks.keys() or len(counts) != len(tools):
        raise ValueError(f"Update the per-tool checks in the guide: {sorted(counts.keys() ^ checks.keys())}")
    rows = [
        f"В каталоге {len(counts)} инструмента. Вариантов `action` — {sum(counts.values())}. "
        f"Без `action` — {sum(n == 0 for n in counts.values())} (прочерк в таблице).",
        "",
        "| Инструмент | Вариантов | Что проверить сверх совпадения схем |",
        "| --- | ---: | --- |",
        *(f"| `{name}` | {counts[name] or '—'} | {check} |" for name, check in checks.items()),
    ]
    return before + START + "\n\n" + "\n".join(rows) + "\n\n" + END + after


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="Update the table in the acceptance guide.")
    args = parser.parse_args()
    prior = GUIDE.read_text(encoding="utf-8")
    updated = render(prior, tool_definitions())
    if args.write:
        GUIDE.write_text(updated, encoding="utf-8")
    elif updated != prior:
        raise SystemExit("Stale daily tool counts. Run catalog_table.py --write.")
