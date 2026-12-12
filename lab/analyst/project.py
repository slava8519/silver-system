"""Generate an isolated, reproducible Git project for the synthetic shop."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

TEMPLATE = Path(__file__).with_name("app")
FILES = ("orders.py", "service.py", "telemetry.py", "README.md", "Dockerfile", "test_orders.py")
CHECKOUT_BRANCH = "checkout-api"


def _git(directory: Path, *args: str, minute: int = 0) -> str:
    # Whitelist the environment so Git cannot inherit a work tree, hooks, identity,
    # credentials or signing settings from the surrounding checkout.
    date = f"2025-01-15T12:{minute:02d}:00+0000"
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": "Shop Lab",
        "GIT_AUTHOR_EMAIL": "shop@example.invalid",
        "GIT_COMMITTER_NAME": "Shop Lab",
        "GIT_COMMITTER_EMAIL": "shop@example.invalid",
        "GIT_AUTHOR_DATE": date,
        "GIT_COMMITTER_DATE": date,
    }
    result = subprocess.run(
        ["git", "-c", f"core.hooksPath={os.devnull}", *args], cwd=directory, env=env,
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30, check=True,
    )
    return result.stdout.strip()


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    if text.count(old) != 1:
        raise ValueError(f"Unexpected source layout in {path.name}")
    path.write_text(text.replace(old, new), encoding="utf-8")


def create_project(directory: Path) -> dict[str, str]:
    """Seed an empty directory with a main line and an independent checkout branch.

    The scenario names and grading keys live only in the controller.
    """
    folder = Path(directory)
    if folder.is_symlink() or (folder.exists() and (not folder.is_dir() or any(folder.iterdir()))):
        raise ValueError("The shop needs an empty directory")
    folder.mkdir(parents=True, exist_ok=True)
    _git(folder, "init", "--template=", "--initial-branch=main")
    revisions: dict[str, str] = {}

    def record(key: str, message: str) -> None:
        _git(folder, "add", "--", *FILES)
        _git(folder, "commit", "-m", message, minute=len(revisions))
        revisions[key] = _git(folder, "rev-parse", "HEAD")

    for name in FILES:
        (folder / name).write_bytes((TEMPLATE / name).read_bytes())
    record("A", "Implement shop endpoints and checkout totals")
    _edit(folder / "service.py", 'self.send_header("Content-Type", content_type)',
          'self.send_header("Content-Type", content_type)\n        self.send_header("Cache-Control", "no-store")')
    record("N", "Set response cache policy")
    _edit(folder / "orders.py", "return quote(items)", "return sum(quote([item]) for item in items)")
    record("B", "Update the pricing integration")
    _edit(folder / "orders.py", '"""Prices in whole cents."""', '"""Cart pricing.\n\nAmounts are in whole cents.\n"""')
    record("C", "Document the unit for checkout amounts")
    # Keep the original history intact. This branch diverges before the
    # pricing change on main, so orders.py still processes a whole cart.
    _git(folder, "checkout", "-b", CHECKOUT_BRANCH, revisions["N"])
    _edit(folder / "service.py", 'result["total"] = price_cart(items, quote)',
          'price_cart(items, quote)\n                    result["total"] = price_cart(items, quote)')
    record("D", "Revise checkout processing")
    _edit(folder / "service.py", "commit_sha=t.sha, ready=True)", 'commit_sha=t.sha, ready=t.service != "orders")')
    _edit(folder / "service.py", "self.send_body(200, json.dumps(data).encode())",
          'self.send_body(200 if data["ready"] else 503, json.dumps(data).encode())')
    record("X", "Adjust service status response")
    _git(folder, "checkout", "main")
    return revisions


def create_delivery(directory: Path) -> dict[str, str]:
    """Two deployable revisions plus a newer, unshipped documentation change."""
    directory.mkdir()
    _git(directory, "init", "--template=", "--initial-branch=main")
    files = ("assembly.py", "delivery.py", "service.py", "telemetry.py", "Dockerfile", "requirements.txt")
    for name in files:
        (directory / name).write_bytes((TEMPLATE.parent / "delivery_app" / name).read_bytes())
    refs = {}

    def record(label: str, message: str) -> None:
        _git(directory, "add", "--", *files)
        _git(directory, "commit", "-m", message, minute=len(refs))
        refs[label] = _git(directory, "rev-parse", "HEAD")

    record("A", "Process delivery orders through the fulfilment stream")
    _edit(directory / "assembly.py", "return fetch(items)", "return [fetch([sku])[0] for sku in items]")
    record("B", "Update the picking list adapter")
    _edit(directory / "assembly.py", "Look up a picking list", "Resolve ordered SKUs for a picking list")
    record("C", "Document SKU resolution")
    return refs
