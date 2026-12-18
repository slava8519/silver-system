#!/usr/bin/env python3
"""Operator-only Gateway calibration on a fresh delivery lab, with an independent result check."""
from __future__ import annotations

import argparse
import json
import os
import secrets
import signal
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING or __package__:
    from . import delivery, runtime
else:
    import delivery
    import runtime

Json = dict[str, Any]


def probe(script: str, run_id: str | None = None, *, local: bool = False) -> Json:
    """The diagnostic receives the lab name only, never the requested case or the answer key."""
    args = [sys.executable]
    if run_id is None:
        args.append("-s")
    args.append(str(runtime.HERE / script))
    if run_id is not None:
        args.extend(("--run", run_id))
    if local:
        args.append("--local-context")
    env = {**os.environ, "PYTHONSAFEPATH": "1",
           "PYTHONPATH": os.pathsep.join([str(runtime.ROOT), str(runtime.ROOT / "gateway")])}
    result = subprocess.run(args, cwd=runtime.ROOT, env=env, check=True, capture_output=True, timeout=360)
    data = json.loads(result.stdout)
    if not isinstance(data, dict):
        raise ValueError("Unexpected calibration response")
    return data


def check_result(case: str, question: Json, result: Json) -> None:
    windows = [{"start": w["start"], "end": w["end"]} for w in result["windows"]]
    if len(windows) != 3 or windows != question["windows"] or result["cause"] != case:
        raise ValueError("Diagnosis does not match the operator's episode")


def measure(cluster: delivery.Cluster, case: str, quick: bool, report: Json) -> None:
    report["step"] = "run"
    task = delivery.run(cluster, case, quick)
    report["step"] = "cost"
    cost = probe("gateway_cost.py", cluster.lab.name)
    report["step"] = "field"
    field = probe("gateway_field.py", cluster.lab.name, local=report.get("localContext", False))
    report["step"] = "verify"
    check_result(case, task, field)
    # No controller packets, dashboard addresses, code, identifiers of orders, or raw observations.
    aggregates = {key: field[key] for key in ("cause", "totals", "usage", "preset", "denied", "points", "series")}
    aligned = [window["alignedPoints"] for window in field["windows"]]
    report["results"].append(dict(aggregates, alignedPoints=aligned, cost=cost))
    report["verified"] += 1


def run_cases(report: Json, cases: list[str], quick: bool, output: Path | None) -> None:
    name = report["id"]
    report["step"] = "pressure"
    report["pressure"] = probe("gateway_pressure.py")
    report["step"] = "allocate"
    with runtime.lock(name):
        if runtime.run_dir(name).exists():
            raise FileExistsError("Lab name collision")
        lab = runtime.Lab(name, create=True, delivery=True)
        cluster = delivery.Cluster(lab)
        report["cleaned"] = False
        print(f"Starting calibration {name}", file=sys.stderr, flush=True)
        try:
            report["step"] = "up"
            delivery.start(cluster)
            for index, case in enumerate(cases, 1):
                print(f"Measuring {index}/{len(cases)}", file=sys.stderr, flush=True)
                measure(cluster, case, quick, report)
                if output:
                    report["step"] = "save"
                    runtime.write(output / "report.json", report)
            report["step"] = "down"
        finally:
            # Never let a cleanup error replace the first failure or its exit code.
            try:
                delivery.stop(cluster, True)
                report["cleaned"] = not lab.path.exists()
            except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError):
                report["cleaned"] = False
            if not report["cleaned"]:
                print(f"Cleanup incomplete. Retry delivery.py down --run {name} --purge", file=sys.stderr)
        if not report["cleaned"]:
            raise RuntimeError("Cleanup incomplete")
        report["step"] = "complete"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--quick", action="store_true", help="28 seconds per phase (default)")
    mode.add_argument("--long", action="store_true", help="90 seconds per phase")
    parser.add_argument("--local-context", action="store_true", help="Use the built-in investigation route")
    parser.add_argument("--case", choices=delivery.CASES, help="Run just one case instead of all three")
    parser.add_argument("--output", type=Path, help="Create a new private directory with report.json")
    args = parser.parse_args(argv)
    cases = [args.case] if args.case else list(delivery.CASES)
    if args.output:
        try:
            output = args.output.resolve()
            if output == runtime.BASE or runtime.BASE in output.parents:
                raise ValueError("Results must be outside the lab")
            output.mkdir(mode=0o700)
        except (OSError, RuntimeError, ValueError):
            print("Choose a new results directory outside the lab with an existing parent.", file=sys.stderr)
            return 1
    report: Json = dict(id="cal-" + secrets.token_hex(8), cleaned=True, results=[], verified=0, localContext=args.local_context,
                        phaseSeconds=90 if args.long else 28)
    status = 0
    try:
        run_cases(report, cases, not args.long, args.output)
    except subprocess.CalledProcessError as error:
        status = error.returncode if error.returncode > 0 else 128 - error.returncode
    except KeyboardInterrupt:
        status = 130
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        status = 1
    if status:
        print(f"Calibration failed at {report['step']} (exit {status})", file=sys.stderr)
    report["exit"] = status
    if args.output:
        try:
            runtime.write(args.output / "report.json", report)
        except OSError:
            print("Could not save final calibration report.", file=sys.stderr)
            status = status or 1
            report["exit"] = status
    print(json.dumps(report, sort_keys=True, allow_nan=False))
    return status


if __name__ == "__main__":
    os.umask(0o077)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    raise SystemExit(main())
