"""CLI registration and dispatch for personalization (`glossary`, `context`, `check`)."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any, cast

from ...vault import api as vault_api
from . import context_skills_cli, glossary_cli


def _issue_codes(raw_issues: Any) -> list[str]:
    codes: list[str] = []
    if not isinstance(raw_issues, (list, tuple)):
        return codes
    for item in raw_issues:
        if isinstance(item, str):
            codes.append(item)
        elif isinstance(item, dict) and isinstance(item.get("code"), str):
            codes.append(item["code"])
    return codes


def _combined_check(root: Path) -> dict[str, Any]:
    glossary_fn = getattr(vault_api, "glossary_check")
    glossary_report = cast("dict[str, Any]", glossary_fn(root))
    ctx_report = vault_api.context_check(root)

    glossary_codes = set(_issue_codes(glossary_report.get("issues")))
    ctx_codes = set(_issue_codes(ctx_report.get("issues")))
    if not ctx_report.get("complete", True):
        ctx_codes.add("context.damaged")
    issues = sorted(glossary_codes | ctx_codes)

    if (
        glossary_report.get("status") == "damaged"
        or "glossary.damaged" in glossary_codes
        or "context.damaged" in ctx_codes
        or not ctx_report.get("complete", True)
    ):
        status = "damaged"
    elif glossary_report.get("status") == "needs_review" or issues:
        status = "needs_review"
    else:
        status = "ok"

    return {
        "status": status,
        "glossary": glossary_report,
        "context": ctx_report,
        "issues": issues,
        "legacyP5Count": int(glossary_report.get("legacyP5Count", 0)),
    }


def add_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register top-level `glossary` and `personalization` CLI commands."""
    glossary_cli.add_commands(commands)
    parent = commands.add_parser(
        "personalization",
        help="ситуативные навыки, словарь и проверка их целостности",
        allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    actions = parent.add_subparsers(dest="action", required=True)
    context_skills_cli.add_commands(actions)
    glossary_cli.add_commands(actions)
    actions.add_parser(
        "check",
        help="проверить целостность словаря и ситуативных навыков без выдачи содержимого",
        allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )


def run(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    """Execute `glossary` or `personalization` CLI subcommands."""
    if getattr(args, "command", None) == "glossary" or getattr(args, "action", None) == "glossary":
        return glossary_cli.run(root, args)
    action = getattr(args, "action", None)
    if action == "context":
        return context_skills_cli.run(root, args)
    if action == "check":
        return _combined_check(root)
    raise ValueError("invalid_fields")
