"""A period's work breakdown. Task ownership, dates and dependencies stay on the task."""

from __future__ import annotations

from pathlib import Path
from argparse import ArgumentParser, Namespace, _SubParsersAction
from typing import Any

from ...core import api as brief
from ...okr.api import KeyResults
from ...planning.api import (
    PARENT_MARKER,
    Planning,
    check_parents,
    group_title,
    legacy_parent_links,
    outline,
    parent_links,
    set_parent,
    set_scope,
    validate_state_parents,
)


def add_commands(commands: _SubParsersAction[ArgumentParser]) -> None:
    tree = commands.add_parser("plan-tree", help="показать дерево целей, результатов и работ плана")
    tree.add_argument("id")
    tree.add_argument("--result", help="показать ветвь одного КР")
    tree.add_argument("--limit", type=brief.result_limit, default=brief.DEFAULT_LIMIT)
    tree.add_argument("--offset", type=brief.offset, default=0)
    parent = commands.add_parser("plan-parent", help="указать родителя одной работы в выбранном плане")
    parent.add_argument("id")
    parent.add_argument("task")
    group = parent.add_mutually_exclusive_group(required=True)
    group.add_argument("--parent")
    group.add_argument("--clear", action="store_true")
    parent.add_argument("--revision", required=True)
    scope = commands.add_parser("plan-scope", help="исключить строку из расчёта одного плана или вернуть её")
    scope.add_argument("id")
    scope.add_argument("kind", choices=("task", "key_result", "objective", "group"))
    scope.add_argument("row")
    action = scope.add_mutually_exclusive_group(required=True)
    action.add_argument("--exclude", metavar="ПРИЧИНА")
    action.add_argument("--restore", action="store_true")
    scope.add_argument("--revision", required=True)
    for parser in (tree, parent, scope):
        parser.set_defaults(plan_tree=True)


def run(root: Path, args: Namespace) -> dict[str, Any]:
    if args.command == "plan-scope":
        return set_scope(root, args.id, args.kind, args.row, args.exclude, args.revision)
    if args.command == "plan-parent":
        return set_parent(Planning(root), args.id, args.task, args.parent, args.revision)
    board = KeyResults(root).board(args.id)
    entries = outline(board)
    if args.result:
        entries = [e for e in entries if e["resultId"] == args.result]
        if not entries:
            raise ValueError("Результат не найден в этом плане.")
    page = brief.page(entries, args.limit, args.offset)
    for row in page["items"]:
        brief.clip_fields(row, ("title",))
    return {"plan": args.id, "revision": board["plan"]["revision"], "historical": board["historical"], **page}
