"""CLI subcommands for situational context skills (`personalization context`)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from ...vault import api as vault_api

_MAX_STDIN_BYTES = 65536


def _no_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("invalid_fields")
        out[key] = value
    return out


def _reject_non_finite(_token: str) -> Any:
    raise ValueError("invalid_fields")


def _read_stdin_json_object() -> dict[str, Any]:
    buffer = getattr(sys.stdin, "buffer", None)
    if buffer is not None:
        raw = buffer.read(_MAX_STDIN_BYTES + 1)
        if not isinstance(raw, (bytes, bytearray)):
            raise ValueError("invalid_fields")
        raw_bytes = bytes(raw)
    else:
        raw_text = sys.stdin.read(_MAX_STDIN_BYTES + 1)
        if not isinstance(raw_text, str):
            raise ValueError("invalid_fields")
        raw_bytes = raw_text.encode("utf-8")
    if len(raw_bytes) > _MAX_STDIN_BYTES:
        raise ValueError("payload_too_large")
    try:
        text = raw_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise ValueError("invalid_fields") from None
    try:
        parsed = json.loads(
            text,
            object_pairs_hook=_no_duplicate_pairs,
            parse_constant=_reject_non_finite,
        )
    except ValueError:
        raise ValueError("invalid_fields") from None
    if not isinstance(parsed, dict):
        raise ValueError("invalid_fields")
    return parsed


def add_commands(actions: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register `personalization context` subcommands onto the personalization action parser."""
    context_parser = actions.add_parser(
        "context",
        help="подбор и проверка ситуативных навыков по цели",
        allow_abbrev=False,
    )
    sub = context_parser.add_subparsers(dest="context_action", required=True)
    for action, help_text in (
        ("candidates", "получить кандидатов ситуативных навыков по цели"),
        ("resolve", "отобрать и выдать тексты ситуативных навыков"),
        ("verify", "повторно проверить выбранные ситуативные навыки без тел"),
        ("preview", "проверить предложение или ссылку на запись перед передачей"),
        ("propose", "передать предложение ситуативного навыка или привязки владельцу"),
        ("receipt", "сверить квитанцию предложения по requestId"),
        ("check", "проверить целостность ситуативных навыков без выдачи содержимого"),
    ):
        cmd = sub.add_parser(action, help=help_text, allow_abbrev=False)
        cmd.add_argument("--stdin", action="store_true", required=True, help="прочитать один JSON-объект из stdin")


def run(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    """Execute a `personalization context` CLI subcommand."""
    action = getattr(args, "context_action", None)
    if (
        action not in ("candidates", "resolve", "verify", "preview", "propose", "receipt", "check")
        or not getattr(args, "stdin", False)
    ):
        raise ValueError("invalid_fields")
    data = _read_stdin_json_object()
    if action == "check":
        if data:
            raise ValueError("invalid_fields")
        return vault_api.context_check(root)
    if action == "candidates":
        return vault_api.context_candidates(root, data)
    if action == "resolve":
        return vault_api.context_resolve(root, data)
    if action == "verify":
        return vault_api.context_verify(root, data)
    if action == "preview":
        return vault_api.context_preview(root, data)
    if action == "propose":
        return vault_api.context_propose(root, data, channel="cli")
    return vault_api.context_receipt(root, data)
