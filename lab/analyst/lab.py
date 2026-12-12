#!/usr/bin/env python3
"""Bring up, check, exercise or tear down one private synthetic analyst lab."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import secrets
import shutil
import subprocess
import sys
from typing import Any

from runtime import HERE, Lab, PORTS, execute, lock, read, run_dir, versions, write


def doctor() -> dict[str, Any]:
    missing = [exe for exe in ("git", "docker") if shutil.which(exe) is None]
    if missing:
        raise RuntimeError(f"Install {', '.join(missing)}. See lab/analyst/README.md")
    compose = execute(["docker", "compose", "version", "--short"])
    engine = execute(["docker", "info", "--format", "{{.OSType}}/{{.Architecture}} {{.ServerVersion}}"])
    if not engine.startswith("linux/"):
        raise ValueError(f"Use Linux containers, got {engine}")
    if not all("@sha256:" in img for img in versions().values()):
        raise ValueError("Check versions.lock.")
    return {"docker": engine, "compose": compose, "python": platform.python_version(),
            "git": execute(["git", "--version"]), "freeGiB": shutil.disk_usage(HERE).free // 2**30,
            "images": len(versions())}


def status(lab: Lab) -> dict[str, Any]:
    return {"id": lab.name, "project": lab.project, "services": lab.dc("ps", "--services", "--status", "running").split(),
            "urls": {s: lab.url(s) for s in PORTS}, "dashboard": lab.url("grafana") + "/d/orders-latency/order-latency",
            "mcp": str(lab.path / "mcp.json"), "vault": str(lab.path / "vault")}


def dispatch(args: argparse.Namespace) -> dict[str, Any]:
    command = args.command
    if command == "suite":
        from suite import run_suite
        doctor()
        return run_suite(args.output, args.group, args.quick, args.jobs)
    if command == "score" and args.truth:
        from scenarios import grade
        return grade(read(args.truth), read(args.answer))
    if command == "down" and not run_dir(args.run).exists():
        return {"id": args.run, "stopped": True, "absent": True}
    if command == "up":
        doctor()
    lab = Lab(args.run, create=command == "up")
    if lab.delivery:
        raise ValueError("This ID belongs to delivery.py. Use delivery.py or another --run.")
    if command == "down":
        lab.down(args.purge)
        return {"id": lab.name, "stopped": True, "purged": args.purge}
    if command == "status":
        return status(lab)
    if command == "evidence":
        from acceptance import capture
        return capture(lab)
    if command == "score":
        from scenarios import score
        return score(lab, read(args.answer))
    if command == "run":
        from scenarios import EXTENDED, run_case
        pools = {"blind": ("regression", "dependency", "healthy", "unknown"), "challenge": EXTENDED}
        case = secrets.choice(pools[args.case]) if args.case in pools else args.case
        result = run_case(lab, case, args.quick)
        from acceptance import publish
        publish(lab, result)
        return result
    if command == "up":
        print("Starting the private Compose project…", file=sys.stderr)
        lab.provision()
    if command in ("up", "seed"):
        print("Preparing the synthetic repository and services…", file=sys.stderr)
        lab.seed()
    from connections import export_profile, verify
    export_profile(lab)
    if command == "profile":
        return {"path": str(lab.path / "mcp.json")}
    result = verify(lab)
    write(lab.path / "verified.json", dict(checkedAt=datetime.now(timezone.utc).isoformat(), **result))
    return dict(status(lab), checks=result)


def main() -> int:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["doctor", "up", "status", "seed", "verify", "profile", "run",
                                           "evidence", "score", "suite", "down"])
    parser.add_argument("--run", default="demo", help="Short local lab ID. Default: demo")
    parser.add_argument("--purge", action="store_true", help="down only: discard this lab, volumes, images and data")
    parser.add_argument("--quick", action="store_true", help="Short integration smoke test instead of the full scenario")
    from scenarios import CASES
    parser.add_argument("--case", default="blind", choices=["blind", "challenge", *CASES])
    parser.add_argument("--answer", type=Path)
    parser.add_argument("--truth", type=Path, help="score: archived truth.json instead of a current lab")
    parser.add_argument("--output", type=Path, help="suite: new directory for results")
    parser.add_argument("--group", choices=["extended", "basic", "all"], default="extended")
    parser.add_argument("--jobs", type=int, choices=range(1, 5), default=2)
    args = parser.parse_args()
    if args.command == "suite" and not args.output:
        parser.error("suite requires --output NEW_DIRECTORY")
    if args.command == "score" and args.answer is None:
        parser.error("score requires --answer FILE")
    if args.purge and args.command != "down":
        parser.error("--purge is only valid for down")
    try:
        if args.command in ("status", "suite") or (args.command == "score" and args.truth):
            result = dispatch(args)
        elif args.command == "doctor":
            result = doctor()
        else:
            with lock(args.run):
                result = dispatch(args)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if result.get("passed", True) else 1
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        print(f"lab: {exc}", file=sys.stderr)
        if args.command in ("up", "seed", "run", "verify"):
            print(f"Inspect with status --run {args.run} or stop with down --run {args.run}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
