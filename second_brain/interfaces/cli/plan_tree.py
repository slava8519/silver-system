"""A period's work breakdown. Task ownership, dates and dependencies stay on the task."""

from __future__ import annotations

from pathlib import Path
from argparse import SUPPRESS, ArgumentParser, Namespace, _SubParsersAction
from typing import Any
from ...core import api as brief
from .plan_changes import preview_options
from ...okr.api import KeyResults
from ...planning.api import (
    PARENT_MARKER,
    Gantt,
    check_parents,
    group_title,
    legacy_parent_links,
    outline,
    parent_links,
    set_metric,
    transfer_result,
    plan_edit,
    validate_state_parents,
)
from ...vault import api as vault


def _outcome_commands(commands: _SubParsersAction[ArgumentParser]) -> None:
    read = commands.add_parser("gantt-outcomes", help="показать режимы оценки, сроки и факт по целям и КР")
    read.add_argument("id")
    read.add_argument("--owner-key", metavar="objective/ID|result/ID", help="только выбранная цель или КР")
    read.add_argument("--full", action="store_true", help="добавить историю изменений")
    read.add_argument("--limit", type=brief.result_limit, default=brief.DEFAULT_LIMIT)
    read.add_argument("--offset", type=brief.offset, default=0)
    write = commands.add_parser("gantt-outcome", help="изменить режим оценки и даты одной цели или КР")
    write.add_argument("id")
    write.add_argument("owner_key", metavar="objective/ID|result/ID")
    write.add_argument("--mode", choices=("deadline", "monthly_metric", "quarterly_metric", "metric"), required=True)
    write.add_argument("--revision", required=True, help="ревизия плана из gantt-outcomes")
    start = write.add_mutually_exclusive_group()
    start.add_argument("--start", default=SUPPRESS, metavar="YYYY-MM-DD", help="плановое начало КР, по умолчанию сохраняется")
    start.add_argument("--clear-start", dest="start", action="store_const", const=None, default=SUPPRESS,
                       help="снять плановое начало КР")
    due = write.add_mutually_exclusive_group()
    due.add_argument("--due", metavar="YYYY-MM-DD", help="согласованный срок")
    due.add_argument("--due-quarter", metavar="YYYY-QN", help="квартал без точной даты")
    due.add_argument("--due-month", metavar="YYYY-MM", help="согласованный месяц без точного дня")
    due.add_argument("--proposed-month", metavar="YYYY-MM", help="предложение на подтверждении")
    due.add_argument("--clear-proposal", action="store_true", help="отозвать предложение")
    due.add_argument("--clear-deadline", action="store_true", help="явно снять срок")
    write.add_argument("--customer-decision", action="store_true", help="принятое решение заказчика с источником")
    done = write.add_mutually_exclusive_group()
    done.add_argument("--completed", default=SUPPRESS, metavar="YYYY-MM-DD", help="подтверждённая дата завершения")
    done.add_argument("--clear-completed", dest="completed", default=SUPPRESS, action="store_const", const=None,
                      help="снять подтверждение выполнения")
    done.add_argument("--confirmed-on-time", action="store_true", help="владелец подтвердил выполнение в срок без даты")
    write.add_argument("--actor", choices=("ai", "manual"), default="ai")
    write.add_argument("--owner-confirmed", action="store_true", help="владелец явно подтвердил это решение")
    write.add_argument("--reason", default="", help="основание изменения")
    write.add_argument("--source", action="append", default=[], metavar="ПУТЬ")
    write.add_argument("--line", action="append", default=[], type=int, metavar="N")
    write.add_argument("--quote", action="append", default=[], help="точная цитата из строки основания")
    transfer = commands.add_parser("gantt-transfer", help="проверить или подтвердить перенос КР в другой план")
    transfer.add_argument("id", metavar="PLAN")
    transfer.add_argument("result", metavar="KR")
    for option in ("target-plan", "target-objective", "revision", "target-revision", "reason"):
        transfer.add_argument("--" + option, required=True)
    transfer.add_argument("--source", action="append", required=True, metavar="ПУТЬ")
    transfer.add_argument("--line", action="append", type=int, required=True, metavar="N")
    transfer.add_argument("--quote", action="append")
    transfer.add_argument("--customer-decision", action="store_true")
    transfer.add_argument("--actor", choices=("ai", "manual"), default="ai")
    delivery = transfer.add_mutually_exclusive_group()
    delivery.add_argument("--due", metavar="YYYY-MM-DD")
    delivery.add_argument("--due-month", metavar="YYYY-MM")
    delivery.add_argument("--due-quarter", metavar="YYYY-QN")
    confirm = transfer.add_mutually_exclusive_group(required=True)
    confirm.add_argument("--preview", action="store_true")
    confirm.add_argument("--token")
    for parser in (read, write, transfer):
        parser.set_defaults(plan_tree=True)


def outcome_page(root: Path, plan_id: str, owner_key: str | None, *, limit: int, offset: int,
                 compact: bool) -> dict[str, Any]:
    """Keep unset outcomes visible so an agent can discover keys before the first write."""
    plan = Gantt(root).view(plan_id, include_metrics=False)
    rows = []
    for goal in plan["objectives"]:
        for item in (goal, *goal["results"]):
            key = ("objective/" if item is goal else "result/") + item["id"]
            if owner_key is not None and owner_key != key:
                continue
            outcome = item.get("outcome")
            if compact and outcome:
                outcome = {k: v for k, v in outcome.items() if k != "history"}
            rows.append({"ownerKey": key, "title": item["title"], "outcome": outcome})
    if owner_key is not None and not rows:
        raise ValueError("Цель или КР не найдены в этом плане.")
    page = brief.page(rows, limit, offset)
    if compact:
        for row in page["items"]:
            brief.clip_fields(row, ("title",))
    return {"id": plan_id, "revision": plan["revision"], "historical": plan["status"] == "closed", **page}


def _outcome(root: Path, args: Namespace) -> dict[str, Any]:
    if len(args.source) != len(args.line) or (args.quote and len(args.quote) != len(args.source)):
        raise ValueError("Повторите --source ПУТЬ и --line N для каждого основания. Укажите все цитаты или ни одной.")
    sources = []
    for index, (path, number) in enumerate(zip(args.source, args.line)):
        source = {"path": path, "line": number}
        if args.quote:
            source["quote"] = args.quote[index]
        sources.append(source)
    if args.command == "gantt-transfer":
        return transfer_result(
            root, args.id, args.result, target_plan_id=args.target_plan, target_objective_id=args.target_objective,
            revision=args.revision, target_revision=args.target_revision, reason=args.reason, sources=sources,
            customer_decision=args.customer_decision, actor=args.actor, due=args.due, due_month=args.due_month,
            due_quarter=args.due_quarter, token=args.token,
        )
    extra_kw: dict[str, Any] = {k: vars(args)[k] for k in ("start", "completed") if k in vars(args)}
    return vault.gantt_outcome(
        root, args.id, args.owner_key, mode=args.mode, revision=args.revision, due=args.due,
        due_month=args.due_month, proposed_month=args.proposed_month, clear_proposal=args.clear_proposal,
        clear_deadline=args.clear_deadline, customer_decision=args.customer_decision,
        due_quarter=args.due_quarter, confirmed_on_time=args.confirmed_on_time,
        reason=args.reason, actor=args.actor, owner_confirmed=args.owner_confirmed,
        sources=sources, interface="cli", **extra_kw,
    )


def add_commands(commands: _SubParsersAction[ArgumentParser]) -> None:
    _outcome_commands(commands)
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
    preview_options(parent)
    metrics = commands.add_parser("gantt-metrics", help="показать метрики и контрольные точки плана")
    metrics.add_argument("id")
    metrics.add_argument("--month", metavar="YYYY-MM", help="календарный месяц замера")
    metrics.add_argument("--as-of", metavar="YYYY-MM-DD", help="дата среза замеров")
    selector = metrics.add_mutually_exclusive_group()
    selector.add_argument("--result")
    selector.add_argument("--objective")
    metrics.add_argument("--limit", type=brief.result_limit, default=brief.DEFAULT_LIMIT)
    metrics.add_argument("--offset", type=brief.offset, default=0)
    metric = commands.add_parser("gantt-metric", help="задать место и все контрольные точки одной метрики")
    metric.add_argument("id")
    metric.add_argument("result")
    metric.add_argument("criterion")
    metric.add_argument("--owner", choices=("result", "objective"), required=True)
    metric.add_argument("--short-label", help="короткая подпись в Ганте, пустая строка снимает подпись")
    points = metric.add_mutually_exclusive_group(required=True)
    points.add_argument("--point", action="append", metavar="ID=VALUE", help="ID вехи и порог или target для порога КР")
    points.add_argument("--clear", action="store_true", help="отвязать все точки, сохранив календарные записи")
    metric.add_argument("--revision", required=True)
    scope = commands.add_parser("plan-scope", help="исключить строку из расчёта одного плана или вернуть её")
    scope.add_argument("id")
    scope.add_argument("kind", choices=("task", "key_result", "objective", "group"))
    scope.add_argument("row")
    action = scope.add_mutually_exclusive_group(required=True)
    action.add_argument("--exclude", metavar="ПРИЧИНА")
    action.add_argument("--restore", action="store_true")
    scope.add_argument("--revision", required=True)
    preview_options(scope)
    for parser in (tree, parent, scope, metrics, metric):
        parser.set_defaults(plan_tree=True)


def run(root: Path, args: Namespace) -> dict[str, Any]:
    if args.command == "gantt-outcomes":
        return outcome_page(root, args.id, args.owner_key, limit=args.limit, offset=args.offset, compact=not args.full)
    if args.command in ("gantt-outcome", "gantt-transfer"):
        return _outcome(root, args)
    if args.command == "gantt-metrics":
        view = Gantt(root).view(args.id, as_of=getattr(args, "as_of", None), metric_month=getattr(args, "month", None))
        metrics = [m for m in view["metrics"] if (args.result is None or m["resultId"] == args.result)
                   and (args.objective is None or m["objectiveId"] == args.objective)]
        page = brief.page(metrics, args.limit, args.offset)
        for item in page["items"]:
            for field in ("history", "baselineHistory", "targetHistory", "resolutionHistory"):
                item.pop(field, None)
            brief.clip_fields(item, ("title",))
        return {"plan": args.id, "revision": view["revision"], "historical": view["status"] == "closed", **page}
    if args.command == "gantt-metric":
        points = []
        for raw in args.point or ():
            task_id, _, value = raw.partition("=")
            if not task_id or not value:
                raise ValueError("Укажите контрольную точку как ID=порог или ID=target.")
            points.append({"taskId": task_id, "target": None if value == "target" else value})
        return set_metric(root, args.id, args.result, args.criterion, owner=args.owner,
                          points=points, revision=args.revision, short_label=args.short_label)
    if args.command == "plan-scope":
        return vault.plan_scope(root, args.id, args.revision, kind=args.kind, row_id=args.row,
                                reason=args.exclude, preview=args.preview, token=args.token,
                                actor="ai", interface="cli")
    if args.command == "plan-parent":
        return plan_edit(root, "set_parent", args.id, args.revision, task_id=args.task, parent_id=args.parent,
                         preview=args.preview, token=args.token)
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
