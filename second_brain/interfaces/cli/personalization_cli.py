"""Standalone access to scoped preferences. Owner decisions stay on the local dashboard."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from ...personalization import api

# These are the direct equivalents of show, overview --arrivals, search and read.
_AVAILABLE = frozenset({"record_get", "vault_overview", "vault_search", "read_lines"})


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


def run(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    if args.action == "check":
        issues = api.check(root)
        return {"status": "needs_review" if issues else "ok", "issues": issues}
    payload = {key: value for key, value in vars(args).items()
               if key not in {"command", "vault", "json_output"} and value is not None}
    if args.action == "propose":
        return api.propose(root, payload, channel="cli")
    return api.read(root, payload, available_tools=_AVAILABLE)
