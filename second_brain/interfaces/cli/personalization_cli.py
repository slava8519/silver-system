"""Standalone access to scoped preferences. Owner decisions stay on the local dashboard."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from ...personalization import api
from ...vault import api as vault_api
from . import context_skills_cli

_CLI_COMMANDS = {
    "show": "record_get",
    "overview": "vault_overview",
    "search": "vault_search",
    "read": "read_lines",
}
_PROTOCOL_TO_CLI = {proto: cli for cli, proto in _CLI_COMMANDS.items()}
_AVAILABLE = frozenset(_CLI_COMMANDS.values())


def cli_checks(result: dict[str, Any]) -> dict[str, Any]:
    """Translate canonical protocol tool IDs in workflow checks to direct CLI subcommands."""
    selected = []
    changed = False
    for entry in result.get("selected", ()):
        if "checks" not in entry:
            selected.append(entry)
            continue
        changed = True
        checks = [
            {**step, "tool": _PROTOCOL_TO_CLI.get(step["tool"], step["tool"])}
            if step.get("tool") in _PROTOCOL_TO_CLI else step
            for step in entry["checks"]
        ]
        selected.append({**entry, "checks": checks})
    if not changed:
        return result
    return {**result, "selected": selected}


def add_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parent = commands.add_parser("personalization", help="подобрать настройки ответа или предложить изменение")
    actions = parent.add_subparsers(dest="action", required=True)
    resolve = actions.add_parser("resolve", help="получить настройки для одной области и задачи")
    resolve.add_argument("--operation", choices=tuple(api.KEYS), required=True)
    resolve.add_argument("--audience", choices=("owner", "third_party", "unknown"), required=True)
    resolve.add_argument("--direction-id", metavar="ID")
    resolve.add_argument("--project-id", metavar="ID")
    overrides = sorted({key for keys in api.KEYS.values() for key in keys})
    resolve.add_argument("--override-key", dest="override_keys", action="append", choices=overrides,
                         help="пропустить ключ, уже заданный для этого ответа")
    resolve.add_argument("--without-personalization", action="store_true", default=None)
    resolve.add_argument("--cli-tools", action="store_true", default=None,
                         help="показать в checks имена прямых команд CLI вместо MCP")
    lookup = resolve.add_mutually_exclusive_group()
    lookup.add_argument("--term", help="точный термин для glossary")
    lookup.add_argument("--name", help="название сценария для workflow")

    for action, description in (("preview", "сверить предложение и получить ревизию"),
                                ("propose", "передать предложение на рассмотрение владельцу")):
        command = actions.add_parser(action, help=description)
        command.add_argument("--scope", choices=("vault", "direction", "project"), required=True)
        command.add_argument("--scope-id", metavar="ID", help="ID направления или проекта")
        command.add_argument("--operation", choices=("ask", "arrivals", "retrospective"), required=True)
        command.add_argument("--audience", choices=("owner",), required=True)
        command.add_argument("--key", choices=tuple(api.VALUES), required=True)
        command.add_argument("--value", choices=[v for values in api.VALUES.values() for v in values], required=True)
        command.add_argument("--valid-until", metavar="UTC", help="окончание срока в формате ISO 8601 с Z")
        command.add_argument("--without-personalization", action="store_true", default=None)
        if action == "propose":
            command.add_argument("--revision", required=True, help="ревизия из preview")
            command.add_argument("--request-id", required=True, metavar="UUIDv4")
    receipt = actions.add_parser("receipt", help="сверить квитанцию без повторной записи")
    receipt.add_argument("--request-id", required=True, metavar="UUIDv4")
    actions.add_parser("check", help="проверить целостность настроек без выдачи содержимого")
    context_skills_cli.add_commands(actions)


def run(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    if args.action == "context":
        return context_skills_cli.run(root, args)
    if args.action == "check":
        p5_issues = set(api.check(root, include_context=False))
        ctx_report = vault_api.context_check(root)
        ctx_codes = {str(item["code"]) for item in ctx_report["issues"]}
        if not ctx_report.get("complete", True):
            ctx_codes.add("context.damaged")
        issues = sorted(p5_issues | ctx_codes)
        return {"status": "needs_review" if issues else "ok", "issues": issues}
    payload = {key: value for key, value in vars(args).items()
               if key not in {"command", "vault", "json_output"} and value is not None}
    use_cli_tools = bool(payload.pop("cli_tools", False))
    if args.action == "propose":
        return api.propose(root, payload, channel="cli")
    result = api.read(root, payload, available_tools=_AVAILABLE)
    if use_cli_tools and args.action == "resolve":
        return cli_checks(result)
    return result
