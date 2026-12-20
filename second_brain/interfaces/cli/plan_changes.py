"""CLI arguments for reviewing plan changes and recording sourced decisions."""

from __future__ import annotations

from argparse import ArgumentParser, Namespace, _SubParsersAction
from pathlib import Path
import sqlite3
import sys
from typing import Any

from ...planning.api import change_membership
from ...projects.api import resolve_item
from ...vault import api as vault


def preview_options(parser: ArgumentParser) -> None:
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preview", action="store_true", help="показать последствия без записи и получить token")
    mode.add_argument("--token", help="применить именно эту правку с токеном из предпросмотра")


def resolution_options(parser: ArgumentParser) -> None:
    parser.add_argument("--resolution", required=True, choices=("measured", "accepted_by_stakeholder", "cancelled"))
    parser.add_argument("--date", required=True, metavar="YYYY-MM-DD", help="дата решения")
    parser.add_argument("--reason", help="основание решения")
    parser.add_argument("--revision", required=True, help="прочитанная ревизия выбранной карточки")
    parser.add_argument("--source", metavar="ПУТЬ")
    parser.add_argument("--line", type=int, metavar="N")
    parser.add_argument("--quote", help="цитата из указанной строки")
    parser.add_argument("--owner-confirmed", action="store_true", help="владелец явно подтвердил это решение")


def decision_source(args: Namespace) -> dict[str, Any] | None:
    if not args.date.strip():
        raise ValueError("Укажите фактическую дату решения.")
    if (args.source is None) != (args.line is None) or (args.quote is not None and args.source is None):
        raise ValueError("Для основания укажите --source и --line вместе.")
    if args.source is None:
        return None
    source = {"path": args.source, "line": args.line}
    if args.quote is not None:
        source["quote"] = args.quote
    return source


def add_commands(commands: _SubParsersAction[ArgumentParser]) -> None:
    remove = commands.add_parser("plan-remove", help="проверить снятие задачи или перенос в другой план, записать по токену")
    remove.add_argument("plan_id")
    remove.add_argument("task_id")
    remove.add_argument("--revision", required=True, help="ревизия исходного плана")
    remove.add_argument("--target-plan", metavar="ID", help="план назначения при переносе")
    remove.add_argument("--target-revision", help="ревизия плана назначения")
    preview_options(remove)
    remove.set_defaults(planning=True)

    single = commands.add_parser("resolve-item", help="записать решение по одной задаче или проекту без каскада")
    single.add_argument("kind", choices=("task", "project"))
    cascade = commands.add_parser("close-cascade", help="проверить каскадное закрытие, применить по cascadeRevision")
    cascade.add_argument("kind", choices=("task", "project", "key_result"))
    for parser in (single, cascade):
        parser.add_argument("id")
        resolution_options(parser)
        parser.set_defaults(planning=True)
    cascade.add_argument("--no-tasks", action="store_true", help="не включать связанные работы и подзадачи")
    projects = cascade.add_mutually_exclusive_group()
    projects.add_argument("--no-project", action="store_true", help="не закрывать связанный проект")
    projects.add_argument("--force-project", action="store_true", help="закрыть связанный проект с другими открытыми работами")
    cascade.add_argument("--no-criteria", action="store_true", help="не менять критерии КР")
    cascade.add_argument("--task", action="append", metavar="ID", help="дополнительно включить задачу (можно повторять)")
    cascade.add_argument("--apply", metavar="CASCADE_REV", help="записать весь проверенный состав по cascadeRevision")
    cascade.add_argument("--request-id", help="устойчивый ключ запроса для идемпотентного применения")


def membership(root: Path, args: Namespace) -> dict[str, Any]:
    if not args.revision:
        raise ValueError("Укажите --revision из plan-summary.")
    return change_membership(
        root, args.plan_id, args.task_id, present=args.command == "plan-add", revision=args.revision,
        target_plan_id=getattr(args, "target_plan", None), target_revision=getattr(args, "target_revision", None),
        token=args.token, actor="ai",
    )


def resolve(root: Path, args: Namespace) -> dict[str, Any]:
    source = decision_source(args)
    if args.command == "resolve-item":
        return resolve_item(
            root, kind=args.kind, item_id=args.id, resolution=args.resolution, date=args.date,
            revision=args.revision, reason=args.reason, source=source, actor="ai", owner_confirmed=args.owner_confirmed,
        )
    if args.no_tasks and args.task:
        raise ValueError("Выберите либо --no-tasks, либо дополнительные задачи --task.")
    if args.kind == "project" and (args.no_project or args.force_project):
        raise ValueError("Для закрытия самого проекта не указывайте --no-project или --force-project.")
    if args.no_criteria and args.kind != "key_result":
        raise ValueError("Параметр --no-criteria применяется только для КР.")
    try:
        result = vault.close_with_cascade(
            root, target_kind=args.kind, target_id=args.id, resolution=args.resolution, date=args.date,
            reason=args.reason, source=source, actor="ai", owner_confirmed=args.owner_confirmed,
            revision=args.revision, include_project=not args.no_project, include_tasks=not args.no_tasks,
            include_criteria=not args.no_criteria, force_project=args.force_project, task_ids=args.task,
            dry_run=args.apply is None, preview_revision=args.apply,
            request_id=args.request_id, interface="cli",
        )
    except (OSError, ValueError, sqlite3.Error):
        raise
    except Exception as exc:
        raise OSError(str(exc)) from exc
    if result.get("status") == "applied_pending_history" or result.get("appliedPendingHistory"):
        op_id = result.get("opId") or (result.get("operation") or {}).get("opId") or ""
        warning = result.get("warning") or "Изменения применены, но локальный журнал операций не подтвердил запись."
        print(f"ПРЕДУПРЕЖДЕНИЕ [applied_pending_history] opId={op_id}: {warning}", file=sys.stderr)
    return result
