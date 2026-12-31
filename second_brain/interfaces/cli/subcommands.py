"""Registration and dispatch for domain CLI subcommand modules."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from . import (
    intake_cli,
    okr_cli,
    okr_progress_cli,
    personalization_cli,
    plan_tree,
    planning_cli,
    project_activity_cli,
    project_updates_cli,
    relation_map_cli,
    report_cli,
    teams_cli,
    vault_cli,
)


def add_subcommands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register domain CLI subparsers onto the root command parser."""
    existing = set(commands.choices)
    intake_cli.add_commands(commands)
    planning_cli.add_commands(commands)
    okr_cli.add_commands(commands)
    okr_progress_cli.add_commands(commands)
    personalization_cli.add_commands(commands)
    project_activity_cli.add_commands(commands)
    project_updates_cli.add_commands(commands)
    relation_map_cli.add_commands(commands)
    report_cli.add_commands(commands)
    plan_tree.add_commands(commands)
    teams_cli.add_commands(commands)
    vault_cli.add_commands(commands)
    for name, subparser in commands.choices.items():
        if name not in existing:
            subparser.set_defaults(_compact_json=True)


def run_subcommand(root: Path, args: argparse.Namespace) -> tuple[bool, Any]:
    """Execute a domain CLI subcommand if matched, returning (handled, outcome)."""
    if getattr(args, "intake", False):
        return True, intake_cli.run(root, args)
    if getattr(args, "planning", False):
        return True, planning_cli.run(root, args)
    if getattr(args, "plan_tree", False):
        return True, plan_tree.run(root, args)
    if getattr(args, "okr", False):
        return True, okr_cli.run(root, args)
    if getattr(args, "okr_progress", False):
        return True, okr_progress_cli.run(root, args)
    if args.command in ("personalization", "glossary"):
        return True, personalization_cli.run(root, args)
    if getattr(args, "project_activity", False):
        return True, project_activity_cli.run(root, args)
    if args.command in ("project-updates", "project-update", "project-history-archive", "close-desk"):
        return True, project_updates_cli.run(root, args)
    if args.command == "map":
        return True, relation_map_cli.run(root, args)
    if getattr(args, "teams", False):
        return True, teams_cli.run(root, args)
    if getattr(args, "reports", False) or args.command == "weekly-review":
        return True, report_cli.run(root, args)
    if getattr(args, "vault_action", False):
        return True, vault_cli.run(root, args)
    return False, None
