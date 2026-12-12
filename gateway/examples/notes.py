"""Write a private sample for a synthetic vault. Does not connect or change client settings."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from second_brain_gateway.bundle import write_new


def example(vault: Path, folder: Path) -> None:
    vault = vault.resolve(strict=True)
    if folder.resolve().is_relative_to(vault):
        raise ValueError("Use a new private folder outside the vault")
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    server = {"command": sys.executable, "args": ["-I", "-m", "second_brain.mcp_server", "--vault", str(vault)]}
    rule = {"description": "Locate the synthetic environment card by its exact alias.", "cost": 1,
            "target": "record_get", "values": {"match": ["environment/v1"], "type": ["note"]},
            "rows": {"field": "limit", "maximum": 5}}
    profile = {"profile": "sample", "groups": {"local": {"concurrency": 1, "perMinute": 20, "unitsPerMinute": 25}},
               "sources": {"notes": {"server": server, "group": "local", "tools": {"find": rule}}},
               "environments": {"sample": ["notes__find"]}}
    write_new(folder / "server.json", server)
    write_new(folder / "policy.json", profile)
    write_new(folder / "cases.json", {"cases": [
        {"tool": "notes__find", "arguments": {"match": "environment/v1", "type": "note", "limit": size},
         "expect": verdict} for size, verdict in ((3, "allow"), (500, "deny"))
    ]})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vault", type=Path)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    example(args.vault, args.folder)
