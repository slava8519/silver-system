"""Run a set of isolated shop episodes and keep blind packets separate from keys."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
import secrets
import subprocess
import sys
import time
from typing import Any

if __package__:
    from .runtime import HERE, ROOT, read, run_dir, utc, write
    from .scenarios import CASES, EXTENDED
else:
    from runtime import HERE, ROOT, read, run_dir, utc, write
    from scenarios import CASES, EXTENDED


def invoke(name: str, action: str, *args: str) -> None:
    proc = subprocess.run([sys.executable, str(HERE / "lab.py"), action, "--run", name, *args],
                          cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if proc.returncode:
        # Keep server details and credentials out of shareable results.
        raise RuntimeError(f"{action} failed for {name} (exit {proc.returncode})")


def episode(directory: Path, case: str, quick: bool) -> dict[str, Any]:
    """Own only the freshly allocated ID. All cleanup is scoped to its project."""
    identifier = secrets.token_hex(8)
    name = "test-" + identifier
    path = run_dir(name)
    if path.exists():
        raise FileExistsError(name)
    private = directory / "private" / identifier
    private.mkdir(mode=0o700)
    started = time.monotonic()
    report: dict[str, Any] = dict(id=identifier, name=name, case=case, quick=quick,
                                  passed=False, cleaned=False, started=utc())
    write(private / "result.json", report)
    try:
        invoke(name, "up")
        for source in ("verified", "instance"):
            write(private / f"{source}.json", read(path / f"{source}.json"))
        invoke(name, "run", "--case", case, *(["--quick"] if quick else []))
        truth = read(path / "truth.json")
        packet = read(path / "evidence.json")
        if (truth.get("state") != "ready" or truth["case"] != case or
                any(packet["question"][k] != truth[k] for k in ("start", "end"))):
            raise ValueError("Inconsistent episode")
        key = private / "truth.json"
        write(key, truth)
        public = directory / "packets" / f"{identifier}.json"
        write(public, packet)
        report.update(passed=True, truthSha256=sha256(key.read_bytes()).hexdigest(),
                      evidenceSha256=sha256(public.read_bytes()).hexdigest(), bytes=public.stat().st_size)
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        report["failure"] = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        if (path / "truth.json").is_file():
            write(private / "failed.json", read(path / "truth.json"))
    finally:
        try:
            if path.exists():
                invoke(name, "down", "--purge")
            report["cleaned"] = not path.exists()
        except (OSError, RuntimeError):
            report["cleanupCommand"] = f"python3 lab/analyst/lab.py down --run {name} --purge"
        report["elapsedSeconds"] = round(time.monotonic() - started, 3)
        write(private / "result.json", report)
    print(f"{identifier}  verified={report['passed']}  cleaned={report['cleaned']}", file=sys.stderr, flush=True)
    return report


def run_suite(directory: Path, group: str, quick: bool, jobs: int) -> dict[str, Any]:
    basic = [key for key in CASES if key not in EXTENDED]
    cases = list({"extended": EXTENDED, "basic": basic, "all": CASES}[group])
    secrets.SystemRandom().shuffle(cases)
    directory.mkdir(mode=0o700)
    for folder in ("packets", "private"):
        (directory / folder).mkdir(mode=0o700)
    manifest = directory / "private" / "report.json"
    write(manifest, dict(group=group, state="running", count=len(cases)))
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        reports = list(pool.map(lambda name: episode(directory, name, quick), cases))
    checks = sum(row["passed"] for row in reports)
    cleaned = sum(row["cleaned"] for row in reports)
    summary = dict(passed=checks == cleaned == len(cases), group=group, count=len(cases), verified=checks,
                   cleaned=cleaned, report=str(manifest), requires_analyst_review=True)
    write(manifest, dict(summary, state="finished", episodes=reports))
    return summary
