"""Shared in-process CLI invocation helpers for unit and integration tests."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import io
import json
from pathlib import Path
import sys
from typing import Any
from unittest.mock import patch

try:
    from second_brain.interfaces.cli import runner
except ModuleNotFoundError:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from second_brain.interfaces.cli import runner


@dataclass(frozen=True)
class CLIResult:
    returncode: int
    stdout: str
    stderr: str


def invoke_cli(argv: Sequence[str], *, stdin: str | bytes | None = None) -> CLIResult:
    """Execute ``second_brain.interfaces.cli.runner.main()`` in-process."""
    if stdin is None:
        raw_stdin = b""
    elif isinstance(stdin, bytes):
        raw_stdin = stdin
    else:
        raw_stdin = stdin.encode("utf-8")
    stdin_stream = io.TextIOWrapper(io.BytesIO(raw_stdin), encoding="utf-8", newline="")
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    with (
        patch.object(sys, "argv", ["second_brain", *argv]),
        patch.object(sys, "stdin", stdin_stream),
        patch.object(sys, "stdout", stdout_buf),
        patch.object(sys, "stderr", stderr_buf),
    ):
        try:
            code = runner.main()
        except SystemExit as exc:
            if exc.code is None:
                code = 0
            elif isinstance(exc.code, int):
                code = exc.code
            else:
                print(exc.code, file=stderr_buf)
                code = 1
    return CLIResult(returncode=code, stdout=stdout_buf.getvalue(), stderr=stderr_buf.getvalue())


def run_cli(
    vault: Path | str,
    *args: str,
    stdin: str | bytes | None = None,
    json_flag: bool = False,
) -> CLIResult:
    """Run ``second_brain --vault <vault> [--json] <args>`` in-process."""
    argv = ["--vault", str(vault)]
    if json_flag:
        argv.append("--json")
    argv.extend(args)
    return invoke_cli(argv, stdin=stdin)


def run_cli_json(
    vault: Path | str,
    *args: str,
    stdin: str | bytes | None = None,
    data: Any = None,
    expected_status: int = 0,
    json_flag: bool = False,
) -> Any:
    """Run CLI in-process, assert exit status, and parse JSON stdout."""
    payload = json.dumps(data, ensure_ascii=False) if data is not None else stdin
    result = run_cli(vault, *args, stdin=payload, json_flag=json_flag)
    if result.returncode != expected_status:
        raise AssertionError(
            f"CLI {args} exited with {result.returncode} (expected {expected_status}): "
            f"{result.stderr or result.stdout}"
        )
    return json.loads(result.stdout)
