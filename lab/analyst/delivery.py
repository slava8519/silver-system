#!/usr/bin/env python3
"""Run the optional Kubernetes delivery lab in a dedicated local project."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import time
from typing import Any

if __package__:
    from .connections import export_profile
    from .delivery_build import build, seed_vault
    from .delivery_checks import check
    from .delivery_evidence import collect
    from .delivery_load import CASES, measure, question
    from .delivery_platform import Cluster, configure, inventory, monitoring
    from .delivery_report import generate
    from .runtime import Lab, lock, read, run_dir, write
else:
    from connections import export_profile
    from delivery_build import build, seed_vault
    from delivery_checks import check
    from delivery_evidence import collect
    from delivery_load import CASES, measure, question
    from delivery_platform import Cluster, configure, inventory, monitoring
    from delivery_report import generate
    from runtime import Lab, lock, read, run_dir, write


def status(cluster: Cluster) -> dict[str, Any]:
    lab = cluster.lab
    return dict(id=lab.name, cluster=cluster.name, pods=inventory(cluster), mcp=str(lab.path / "mcp.json"),
                dashboard=lab.url("grafana") + "/d/delivery-flow/delivery?orgId=1", git=lab.url("gitea") + "/shop/orders")


def start(cluster: Cluster) -> None:
    for tool in ("git", "kind", "kubectl", "docker"):
        if not shutil.which(tool):
            raise RuntimeError(f"Missing {tool}. See lab/analyst/DELIVERY.md")
    lab = cluster.lab
    monitoring(lab)
    print("Starting the private observability stack and local Git server", file=sys.stderr, flush=True)
    lab.provision()
    build(lab)
    seed_vault(lab)
    print("Starting Kubernetes and deploying the delivery services", file=sys.stderr, flush=True)
    cluster.create()
    configure(cluster)
    export_profile(lab)


def stop(cluster: Cluster, purge: bool) -> None:
    cluster.delete()
    cluster.lab.down(purge)


def publish(lab: Lab, truth: dict[str, Any], task: dict[str, Any]) -> dict[str, Any]:
    # Prove visibility through all five readers before returning the task.
    active = lab.path / "question.json"
    write(active, task)
    try:
        # A trace may not yet be queryable immediately after the final order.
        for attempt in range(3):
            time.sleep(2)
            try:
                packet = collect(lab.path)
                check(packet, truth)
                break
            except (OSError, RuntimeError, ValueError, KeyError):
                if attempt == 2:
                    raise
        write(lab.path / "evidence.json", packet)
        write(lab.path / "truth.json", dict(truth, state="ready"))
    except BaseException:
        active.unlink(missing_ok=True)
        raise
    return task


def run(cluster: Cluster, case: str, quick: bool) -> dict[str, Any]:
    lab = cluster.lab
    archive = lab.path / ("previous-" + secrets.token_hex(8))
    for name in ("question.json", "evidence.json", "truth.json", "reads.jsonl"):
        path = lab.path / name
        if path.is_file():
            archive.mkdir(exist_ok=True)
            path.rename(archive / name)
    measured = measure(cluster, case, quick)
    write(lab.path / "truth.json", measured)
    return publish(lab, measured, question(cluster, measured))


def suite(directory: Path, quick: bool) -> dict[str, Any]:
    """Always use a fresh, random ID. Never reuse or tear down an interactive run."""
    name = "delivery-" + secrets.token_hex(8)
    directory.mkdir(mode=0o700)
    packets = directory / "packets"
    packets.mkdir(mode=0o700)
    plan = list(CASES)
    secrets.SystemRandom().shuffle(plan)
    report = dict(id=name, verified=0, cleaned=False)
    manifest = directory / "report.json"
    write(manifest, report)
    with lock(name):
        if run_dir(name).exists():
            raise FileExistsError(name)
        lab = Lab(name, create=True, delivery=True)
        cluster = Cluster(lab)
        try:
            start(cluster)
            for case in plan:
                identifier = secrets.token_hex(8)
                print(f"Measuring {identifier}", file=sys.stderr, flush=True)
                run(cluster, case, quick)
                folder = directory / identifier
                folder.mkdir(mode=0o700)
                for file in ("truth.json", "evidence.json"):
                    shutil.copyfile(lab.path / file, folder / file)
                shutil.copyfile(folder / "evidence.json", packets / (identifier + ".json"))
                report["verified"] += 1
                write(manifest, report)
                generate(directory)
        finally:
            stop(cluster, True)
            report["cleaned"] = not lab.path.exists()
            write(manifest, report)
    return dict(report, review=str(directory / "review.html"))


def execute(args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "suite":
        return suite(args.output, args.quick)
    with lock(args.run):
        if args.command == "down" and not run_dir(args.run).exists():
            return dict(id=args.run, stopped=True, absent=True)
        lab = Lab(args.run, create=args.command == "up", delivery=True)
        if not lab.delivery:
            raise ValueError("This ID belongs to lab.py. Use a separate --run.")
        cluster = Cluster(lab)
        if args.command == "down":
            stop(cluster, args.purge)
            return dict(id=args.run, stopped=True, purged=args.purge)
        if args.command == "up":
            start(cluster)
        elif args.command == "run":
            case = args.case or secrets.choice(CASES)
            return run(cluster, case, args.quick)
        elif args.command == "verify":
            packet = collect(lab.path)
            check(packet, read(lab.path / "truth.json"))
            return dict(verified=True, traces=len(packet["samples"]), sources=5)
        return status(cluster)


def main() -> int:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["up", "status", "run", "verify", "suite", "down"])
    parser.add_argument("--run", default="delivery")
    parser.add_argument("--case", choices=CASES, help="run only, random by default")
    parser.add_argument("--quick", action="store_true", help="28 seconds instead of 90 per phase")
    parser.add_argument("--output", type=Path, help="suite: new results directory")
    parser.add_argument("--purge", action="store_true", help="down: also discard local state, images and Compose volumes")
    args = parser.parse_args()
    if args.command == "suite" and (not args.output or args.run != "delivery" or args.case):
        parser.error("suite requires --output NEW_DIRECTORY and allocates its own ID and cases")
    if args.command != "down" and args.purge:
        parser.error("--purge is for down only")
    try:
        print(json.dumps(execute(args), indent=2, ensure_ascii=False))
        return 0
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError, KeyError) as error:
        print(f"delivery: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
