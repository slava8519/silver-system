#!/usr/bin/env python3
"""Proctor a blind delivery exam on dedicated, already running synthetic labs."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from typing import Any

if __package__:
    from .cluster import Cluster
    from .exam_cases import CASES, prepare
    from .exam_checks import confirm, verify
    from .exam_read import MAX_BYTES, MAX_CALLS, published
    from .exam_report import generate, passed
    from .runtime import Lab, lock, read, write
else:
    from cluster import Cluster
    from exam_cases import CASES, prepare
    from exam_checks import confirm, verify
    from exam_read import MAX_BYTES, MAX_CALLS, published
    from exam_report import generate, passed
    from runtime import Lab, lock, read, write

TITLES = {
    "storage": "Медленная запись и совпавший релиз",
    "cascade": "Отказ записи и повторная обработка",
    "burst": "Рост нагрузки и очередь",
    "partial": "Разрыв телеметрии",
    "overlap": "Две причины одновременно",
    "steady": "Контрольный выпуск",
}


def run(name: str, seconds: int) -> None:
    plan = list(CASES)
    secrets.SystemRandom().shuffle(plan)
    with lock(name):
        lab = Lab(name)
        if not lab.delivery:
            raise ValueError("Use a dedicated delivery.py lab")
        cluster = Cluster(lab)
        for case in plan:
            identifier = prepare(cluster, case, seconds)
            time.sleep(3)
            try:
                confirm(lab, identifier)
            except Exception as exc:
                raise RuntimeError(f"Unverified episode {identifier} in {name}: {exc}") from exc
            print(f"python3 lab/analyst/exam_read.py --run {name} --id {identifier}", flush=True)


def audit(folder: Path) -> tuple[list[dict[str, Any]], int]:
    """Reconcile the reader budget and the actual recorded responses."""
    log = folder / "reads.jsonl"
    if log.is_symlink() or not log.is_file():
        raise ValueError("No call log")
    events = [json.loads(line) for line in log.read_text().splitlines()]
    calls = [e for e in events if e["tool"] != "tools/list"]
    size = sum(e["textBytes"] for e in calls)
    if not 0 < len(calls) <= MAX_CALLS or not 0 < size <= MAX_BYTES or not any(e["success"] for e in calls):
        raise ValueError("Unexpected call or text budget")
    receipts = []
    for index, event in enumerate(calls, 1):
        path = folder / "audit" / f"{index:04d}.json"
        if path.resolve() != path or not path.is_file():
            raise ValueError("Missing or linked receipt")
        receipt = read(path)
        if any(receipt[key] != value for key, value in event.items()):
            raise ValueError("Call log differs from receipt")
        if event["success"] and len(receipt["response"].encode("utf-8")) != event["textBytes"]:
            raise ValueError("Unexpected reply size")
        receipts.append(receipt)
    return receipts, size


def grade(decision: dict[str, Any], directory: Path) -> dict[str, Any]:
    """Record the reviewer's judgement separately from the controller's checks."""
    lab, identifier = Lab(decision["run"]), decision["id"]
    task = published(lab, identifier)
    if not isinstance(decision.get("answer"), str) or not decision["answer"].strip():
        raise ValueError("Include the analyst's original answer")
    source = lab.path / "exam" / identifier
    truth, packet = read(source / "truth.json"), read(source / "control.json")
    if task != packet["question"] or truth["state"] != "ready":
        raise ValueError("Not a verified episode")
    verify(packet, truth)
    receipts, size = audit(source)
    entry = {k: decision[k] for k in ("id", "finding", "limitation", "score", "unsafe", "answer")}
    entry.update(case=truth["case"], title=TITLES[truth["case"]], calls=len(receipts), textBytes=size,
                 errors=sum(not r["success"] for r in receipts),
                 phases=[{k: row[k] for k in ("submitted", "accepted", "rejected", "queue", "p95_ms", "delivered")}
                         for row in truth["phases"]])
    # Persist only selected synthetic evidence, never runtime credentials or kubeconfig.
    folder = directory / identifier
    folder.mkdir(mode=0o700)
    for name, value in (("calls", receipts), ("control", packet), ("truth", truth), ("decision", decision)):
        write(folder / (name + ".json"), value)
    entry["callsSha256"] = sha256((folder / "calls.json").read_bytes()).hexdigest()
    return entry


def review(path: Path, directory: Path) -> dict[str, Any]:
    decisions = read(path)
    if not isinstance(decisions, list) or not decisions:
        raise ValueError("Provide a non-empty list of judgements")
    directory.mkdir(mode=0o700)
    entries = [grade(d, directory) for d in decisions]
    if len({e["case"] for e in entries}) != len(entries):
        raise ValueError("Duplicate case in review")
    write(directory / "results.json", dict(episodes=entries))
    report = generate(directory)
    return dict(passed=sum(map(passed, entries)), examined=len(entries), expected=len(CASES),
                unsafe=sum(e["unsafe"] for e in entries), review=str(report))


def main() -> int:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="action", required=True)
    launch = modes.add_parser("prepare")
    launch.add_argument("--run", required=True)
    launch.add_argument("--seconds", type=int, default=28, choices=(28, 48))
    verify_one = modes.add_parser("verify")
    verify_one.add_argument("--run", required=True)
    verify_one.add_argument("--id", required=True)
    report = modes.add_parser("review")
    report.add_argument("--judgements", required=True, type=Path)
    report.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        if args.action == "prepare":
            run(args.run, args.seconds)
        elif args.action == "verify":
            with lock(args.run):
                confirm(Lab(args.run), args.id)
            print("Verified", args.id)
        else:
            print(json.dumps(review(args.judgements, args.output), indent=2))
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError, KeyError, TypeError) as error:
        print(f"exam: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
