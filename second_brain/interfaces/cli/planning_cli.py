"""Bounded CLI views of the optional task and plan records."""

from __future__ import annotations

from pathlib import Path
from argparse import ArgumentParser, Namespace, _SubParsersAction
from typing import Any, Iterable
from ...planning.api import Planning

import argparse
import json
import sys

from ...core import api as core
from . import gantt_report_cli, plan_changes


def _paging(parser: ArgumentParser) -> None:
    parser.add_argument("--limit", type=core.result_limit, default=10)
    parser.add_argument("--offset", type=core.offset, default=0)


def _plans_page(result: dict[str, Any], args: Namespace) -> dict[str, Any]:
    plans = core.page(result["plans"], args.limit, args.offset)
    return {**result, "plans": plans["items"], "plansTotal": plans["total"], "truncated": plans["truncated"]}


def _date_history(root: Path, args: Namespace, field: str | None) -> dict[str, Any]:
    from ...planning.api import date_entries, date_event, resolved_history, task_date_history

    if field is not None:
        offsets = {name: vars(args)[name + "_offset"] for name in ("due", "forecast", "completed")
                   if vars(args).get(name + "_offset") is not None}
        if field == "all":
            return task_date_history(root, args.task_id, limit=args.limit, offset=args.offset, history_offsets=offsets or None,
                                     as_of=args.as_of, max_bytes=args.max_chars if args.max_chars is not None else 8800)
        if offsets or args.as_of is not None or args.max_chars is not None:
            raise ValueError("Для отдельных смещений, --as-of и --max-chars укажите --field all.")
    planning = Planning(root)
    with core.vault_lock(planning.root, write=False):
        path, _, record, _ = planning.find("task", args.task_id)
        relative = path.relative_to(planning.root).as_posix()
        rows = date_entries(planning.root, record, relative, field)
        state = core.state_path(planning.root, "task", args.task_id).relative_to(planning.root).as_posix()
        page = core.page(reversed(rows), args.limit, args.offset)
        selected = page["items"] if field == "due" else resolved_history(planning.root, page["items"])
        page["items"] = [date_event(row, state) for row in selected]
        return page


def _evidence_options(parser: ArgumentParser) -> None:
    parser.add_argument("--source", metavar="ПУТЬ", help="путь к заметке, проекту или общему оригиналу Входящих")
    parser.add_argument("--line", type=int, metavar="N", help="номер строки основания")
    parser.add_argument("--quote", help="точная цитата из строки основания")
    parser.add_argument("--sources", help="JSON-список ссылок [{path, line, quote, ...}]")


def _parse_json_value(raw: str | None, *, expect_type: type, message: str) -> Any:
    if raw is None:
        return None
    try:
        parsed = json.loads(raw)
    except ValueError as error:
        raise ValueError(message) from error
    if not isinstance(parsed, expect_type):
        raise ValueError(message)
    return parsed


def _evidence_sources(args: Namespace) -> list[dict[str, Any]]:
    raw_sources = getattr(args, "sources", None)
    if raw_sources is not None:
        if args.source is not None or args.line is not None or args.quote is not None:
            raise ValueError("Укажите либо --source и --line, либо --sources.")
        parsed = _parse_json_value(raw_sources, expect_type=list, message="Для --sources передайте JSON-список ссылок.")
        if not all(isinstance(item, dict) for item in parsed):
            raise ValueError("Для --sources передайте JSON-список ссылок.")
        return parsed
    if (args.source is None) != (args.line is None) or (args.quote is not None and args.source is None):
        raise ValueError("Для ссылки передайте --source ПУТЬ и --line N вместе.")
    sources = []
    if args.source is not None:
        source = {"path": args.source, "line": args.line}
        if args.quote is not None:
            source["quote"] = args.quote
        sources.append(source)
    return sources


def _schedule_command(commands: _SubParsersAction[ArgumentParser]) -> None:
    schedule = commands.add_parser("task-schedule", help="показать даты задачи, изменить плановые даты, прогноз или факт завершения")
    schedule.add_argument("task_id")
    action = schedule.add_mutually_exclusive_group()
    action.add_argument("--show", action="store_true", help="показать даты задачи (по умолчанию)")
    action.add_argument("--history", action="store_true", help="показать историю прогноза и завершения")
    for field, label in (("start", "начало"), ("baseline", "базовую дату плана"),
                         ("forecast", "прогноз"), ("completed", "факт завершения")):
        action.add_argument("--" + field, metavar="YYYY-MM-DD", default=argparse.SUPPRESS, help="записать " + label)
        action.add_argument("--clear-" + field, dest=field, action="store_const", const=None,
                            default=argparse.SUPPRESS, help="снять " + label)
    schedule.add_argument("--apply", metavar="REV", help="применить версию из предпросмотра")
    schedule.add_argument("--reason", help="сохранить пояснение в истории правки")
    schedule.add_argument("--owner-confirmed", action="store_true", help="владелец явно подтвердил дату или её исправление")
    schedule.add_argument("--date-basis", help="JSON-объект основания даты {expression, anchor, source, relation?, span?}")
    _evidence_options(schedule)
    _paging(schedule)
    schedule.set_defaults(planning=True)


def _schedule(root: Path, planning: Planning, args: Namespace) -> dict[str, Any]:
    from ...planning.api import Schedule

    service = Schedule(root)
    field = next((name for name in ("start", "baseline", "forecast", "completed") if hasattr(args, name)), None)
    if field is None:
        if any(v is not None for v in (args.apply, args.reason, args.source, args.sources, args.line, args.quote, args.date_basis)) or args.owner_confirmed:
            raise ValueError("Для записи выберите --start, --baseline, --forecast, --completed или соответствующее снятие даты.")
        if args.history:
            return _date_history(planning.root, args, None)
        row = planning.task(args.task_id)
        return {key: row[key] for key in ("id", "title", "path", "start", "startLine", "baseline", "baselineLine", "due", "dueLine",
                                          "forecast", "forecastLine", "completed", "completedLine") if key in row}
    sources = _evidence_sources(args)
    date_basis = _parse_json_value(args.date_basis, expect_type=dict, message="Для --date-basis передайте JSON-объект.")
    evidence: dict[str, Any] = {"actor": "ai", "sources": sources, "reason": args.reason, "owner_confirmed": args.owner_confirmed}
    if date_basis is not None:
        evidence["date_basis"] = date_basis
    value = getattr(args, field)
    if args.apply is None:
        result = service.preview(args.task_id, field, value, **evidence)
    else:
        result = service.apply(args.task_id, field, value, args.apply, **evidence)
    return _plans_page(result, args)


def add_commands(commands: _SubParsersAction[ArgumentParser]) -> None:
    plan_changes.add_commands(commands)
    gantt_report_cli.add_command(commands)
    _schedule_command(commands)
    task = commands.add_parser("task-create", help="записать задачу с необязательными проектом и сроком")
    plan = commands.add_parser("plan-create", help="создать именованный план работ")
    for parser in (task, plan):
        parser.add_argument("title")
        parser.add_argument("--request-id", help="устойчивый ключ одного запроса на создание")
    plan.add_argument("--period", help="период плана в формате YYYY-Q[1-4]")
    plan.add_argument("--start", metavar="YYYY-MM-DD", help="дата начала периода плана")
    plan.add_argument("--end", metavar="YYYY-MM-DD", help="дата окончания периода плана")
    plan.add_argument("--status", choices=("draft", "active"), default=None, help="статус нового плана")

    activate = commands.add_parser("plan-activate", help="утвердить черновик плана и зафиксировать исходный состав")
    activate.add_argument("plan_id")
    activate.add_argument("--revision", required=True, help="прочитанная ревизия черновика плана")
    activate.add_argument("--request-id", required=True, help="устойчивый ключ запроса на активацию")
    activate.add_argument("--as-of", metavar="YYYY-MM-DD", help="дата активации в формате YYYY-MM-DD")

    rename_plan_p = commands.add_parser("plan-rename", help="переименовать черновой или активный план")
    rename_plan_p.add_argument("plan_id")
    rename_plan_p.add_argument("--title", required=True, help="новое название плана")
    rename_plan_p.add_argument("--period", help="новый период плана YYYY-Q[1-4]")
    rename_plan_p.add_argument("--revision", help="прочитанная ревизия плана")
    rename_plan_p.add_argument("--sync-filename", action="store_true", help="переименовать файл карточки плана и обновить ссылки")
    plan_changes.preview_options(rename_plan_p)

    delete_plan_p = commands.add_parser("plan-delete", help="удалить или архивировать черновик или пустой открытый план")
    delete_plan_p.add_argument("plan_id")
    delete_plan_p.add_argument("--revision", required=True, help="прочитанная ревизия плана")
    delete_plan_p.add_argument("--archive", action="store_true", help="переместить план в Archive/ вместо удаления")
    plan_changes.preview_options(delete_plan_p)

    carryover_p = commands.add_parser("plan-carryover", help="перенести выбранные цели, КР и незавершённые задачи в следующий квартал")
    carryover_p.add_argument("source_plan_id")
    carryover_p.add_argument("--period", required=True, metavar="YYYY-Q[1-4]", help="целевой период нового или чернового плана")
    carry_target = carryover_p.add_mutually_exclusive_group(required=True)
    carry_target.add_argument("--title", help="название нового чернового плана")
    carry_target.add_argument("--target-plan", metavar="ID", help="существующий черновой план для переноса")
    carryover_p.add_argument("--selection-json", metavar="PATH|-", help="JSON со списком выбранных целей, КР и задач (путь, '-' или строка JSON)")
    carryover_p.add_argument("--exclude-status", action="append", dest="exclude_statuses", metavar="STATUS",
                             help="дополнительный или переопределяющий статус исключаемых задач (можно повторять)")
    carryover_p.add_argument("--request-id", help="идентификатор идемпотентности")
    plan_changes.preview_options(carryover_p)
    task.add_argument("--project", metavar="ID")
    task.add_argument("--direction", metavar="ID")
    task.add_argument("--due", metavar="YYYY-MM-DD")
    task.add_argument("--kind", choices=("task", "milestone"), default="task", help="обычная работа или веха")

    dependency = commands.add_parser("task-dependency", help="показать, добавить или снять зависимость от предшественника")
    dependency.add_argument("task_id", help="ID зависимой работы")
    dependency.add_argument("--revision", help="прочитанная ревизия зависимой работы для изменения связи")
    edge = dependency.add_mutually_exclusive_group()
    edge.add_argument("--add", metavar="ID", help="добавить предшественника")
    edge.add_argument("--remove", metavar="ID", help="убрать предшественника")
    edge.add_argument("--history", action="store_true", help="история добавления и снятия предшественников этой работы")
    _paging(dependency)
    scenario = commands.add_parser("task-scenario", help="рассчитать влияние прогноза на связанные работы")
    scenario.add_argument("task_id")
    scenario.add_argument("--forecast", required=True, metavar="YYYY-MM-DD")
    scenario.add_argument("--apply", metavar="REV", help="сохранить прогнозы из подтверждённого расчёта")
    scenario.add_argument("--plans-offset", type=core.offset, default=0, help="смещение в списках планов строк")
    _paging(scenario)

    tasks = commands.add_parser("task-list", help="найти задачи по названию, направлению или проекту")
    plans = commands.add_parser("plan-list", help="найти планы по названию")
    plans.add_argument("--status", choices=("draft", "active", "closed"), help="отобрать черновики, активные или закрытые планы")
    plans.add_argument("--include-counts", action="store_true", help="посчитать ID задач и показать крупные планы первыми")
    for parser in (tasks, plans):
        parser.add_argument("--match", default="", help="часть названия")
        _paging(parser)
    tasks.add_argument("--project", metavar="ID")
    tasks.add_argument("--direction", metavar="ID")

    show_task = commands.add_parser("task-show", help="прочитать задачу и строку её срока")
    show_plan = commands.add_parser("plan-show", help="показать работы и даты активного плана или снимок закрытого")
    close = commands.add_parser("plan-close", help="проверить итог цикла и закрыть план по ревизии предпросмотра")
    close.add_argument("--apply", metavar="REV", help="закрыть весь план по проверенной ревизии")
    add = commands.add_parser("plan-add", help="включить существующую задачу в план")
    add.add_argument("plan_id")
    add.add_argument("task_id")
    add.add_argument("--revision", help="прочитанная ревизия плана")
    plan_changes.preview_options(add)
    move = commands.add_parser("task-due", help="предпросмотр или применение изменения срока задачи")
    date = move.add_mutually_exclusive_group(required=True)
    date.add_argument("--date", metavar="YYYY-MM-DD")
    date.add_argument("--clear", action="store_true", help="снять срок")
    move.add_argument("--apply", metavar="REV", help="применить изменение по ревизии из предпросмотра")
    move.add_argument("--reason", help="пояснение к изменению согласованного срока")
    move.add_argument("--correction", action="store_true", help="исправить ошибку в записи срока")
    move.add_argument("--customer-decision", action="store_true", help="сдвиг реализации по решению заказчика")
    _evidence_options(move)
    history = commands.add_parser("task-history", help="показать изменения выбранной даты задачи")
    history.add_argument("--field", choices=("start", "baseline", "due", "forecast", "completed", "all"), default="due",
                         help="начало, базовая дата, срок (по умолчанию), прогноз, факт завершения или последние три истории")
    history.add_argument("--as-of", help="для all — отметить внесения и поступления к моменту с часовым поясом")
    history.add_argument("--max-chars", type=int, help="для all — размер ответа в байтах UTF-8 от 1000 до 40000")
    for name in ("due", "forecast", "completed"):
        history.add_argument("--" + name + "-offset", type=core.offset, help="для all — смещение истории " + name)
    for parser in (show_task, move, history):
        parser.add_argument("task_id")
    summary = commands.add_parser("plan-summary", help="посчитать задачи, завершения и исключения по всему плану")
    for parser in (show_plan, summary):
        parser.add_argument("plan_id", nargs="?")
        parser.add_argument("--plan-id", "--plan", dest="plan_flag", metavar="ID", help="ID плана (по умолчанию единственный активный)")
        parser.add_argument("--direction", metavar="ID", help="направление задачи")
        parser.add_argument("--project", metavar="ID", help="проект задачи")
        parser.add_argument("--objective", metavar="ID", help="цель плана")
        parser.add_argument("--result", "--kr", metavar="ID", help="ключевой результат")
    summary.add_argument("--include-exclusions", action="store_true", help="показать исключённые работы с основаниями")
    _paging(summary)
    summary.set_defaults(planning=True)
    show_plan.add_argument("--task", metavar="ID", help="показать только строку выбранной работы")
    close.add_argument("plan_id")
    close.add_argument("--task", metavar="ID", help="показать только строку выбранной работы")
    for parser in (show_plan, close, move, history):
        _paging(parser)
    row = commands.add_parser("gantt-row", help="прочитать сводку и историю выбранной строки Ганта")
    row.add_argument("row_id")
    row.add_argument("--plan", metavar="ID", help="план выбранной строки, для самостоятельного КР пропустите")
    row.add_argument("--kind", choices=("task", "plan", "objective", "key_result", "group"), default="task")
    journals = row.add_mutually_exclusive_group()
    journals.add_argument("--changes", action="store_true", help="показать правки текста сводной строки")
    journals.add_argument("--work-events", action="store_true", help="показать события вложенных работ с именами и источниками")
    _paging(row)
    journals.add_argument("--manual", action="store_true", help="прочитать только ручные события")
    edit = commands.add_parser("gantt-edit", help="обновить Коротко или Последнее по источникам из JSON на stdin")
    edit.add_argument("--accept-manual", metavar="REV",
                      help="применить согласованный владельцем текст к прочитанной ручной версии")
    edit.add_argument("--entry-kind", choices=("update", "outcome", "maintenance"),
                      help="тип записи для поля latest")
    pending = commands.add_parser("gantt-feedback", help="найти ещё не сверенные ручные правки и даты")
    pending.add_argument("--plan", metavar="ID")
    _paging(pending)
    reviewed = commands.add_parser("gantt-reviewed", help="отметить прочитанную версию ручных правок работы или плана")
    reviewed.add_argument("record_id", help="ID задачи или плана из gantt-feedback")
    reviewed.add_argument("token", help="отпечаток ручных правок из gantt-feedback")
    for parser in (task, plan, activate, rename_plan_p, delete_plan_p, carryover_p, tasks, plans, show_task, show_plan, add, move,
                   history, row, edit, pending, reviewed, dependency, scenario, close):
        parser.set_defaults(planning=True)


def _dependency_command(root: Path, args: Namespace) -> dict[str, Any]:
    from ...planning.api import Dependencies

    service = Dependencies(root)
    if args.command == "task-dependency":
        if args.history:
            return core.page(reversed(service.history(args.task_id)), args.limit, args.offset)
        if args.add is None and args.remove is None:
            result = service.links(args.task_id)
        else:
            result = service.link(args.task_id, args.add or args.remove, remove=args.remove is not None,
                                  revision=args.revision)
        for group in ("predecessors", "successors"):
            page = core.page(result[group], args.limit, args.offset)
            result[group] = page["items"]
            result[group + "Total"] = page["total"]
            result[group + "Truncated"] = page["truncated"]
        return result
    if args.apply is None:
        result = service.preview(args.task_id, args.forecast)
    else:
        result = service.apply(args.task_id, args.forecast, args.apply)
    page = core.page(result["rows"], args.limit, args.offset)
    rows = []
    for row in page["items"]:
        plans = core.page(row["plans"], core.DEFAULT_LIMIT, args.plans_offset)
        rows.append({**row, "plans": plans["items"], "plansTotal": plans["total"], "plansTruncated": plans["truncated"]})
    return {**result, "rows": rows, "rowsTotal": page["total"], "truncated": page["truncated"]}


def _show_plan(root: Path, planning: Planning, args: Namespace) -> dict[str, Any]:
    from ...okr.api import KeyResults
    from ...planning.api import filter_plan_scope, resolve_active_plan_id

    if args.plan_id and args.plan_flag and args.plan_id != args.plan_flag:
        raise ValueError("Укажите один ID плана.")
    plan_id = resolve_active_plan_id(root, args.plan_id or args.plan_flag)
    if all(value is None for value in (args.direction, args.project, args.objective, args.result)):
        return planning.view(plan_id)
    board = KeyResults(root).board(plan_id)
    _, rows = filter_plan_scope(
        board["objectives"], board["items"], direction=args.direction, project_id=args.project,
        objective_id=args.objective, result_id=args.result, hierarchy_recorded=board["hierarchyRecorded"],
    )
    return {**board["plan"], "items": rows, "hierarchyRecorded": board["hierarchyRecorded"],
            "planItemsTotal": len(board["items"])}


def _load_selection_json(raw: str | None) -> list[dict[str, Any]] | None:
    if raw is None:
        return None
    text = sys.stdin.read() if raw == "-" else (
        raw if raw.lstrip().startswith("[") else Path(raw).expanduser().read_text(encoding="utf-8")
    )
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("Укажите корректный JSON выбора переноса в --selection-json.") from exc
    if not isinstance(parsed, list) or not all(isinstance(x, dict) for x in parsed):
        raise ValueError("JSON выбора переноса должен быть списком целей.")
    return [dict(x) for x in parsed]


def _plan_lifecycle_command(root: Path, args: Namespace) -> dict[str, Any]:
    from ...vault import api as vault

    if args.command == "plan-activate":
        return vault.plan_activate(
            root, args.plan_id, revision=args.revision, request_id=args.request_id, as_of=args.as_of,
            actor="ai", interface="cli",
        )
    if args.command == "plan-delete":
        op = vault.archive_okr_card if args.archive else vault.delete_okr_card
        return op(
            root, args.plan_id, args.revision, preview=args.preview, token=args.token,
            actor="ai", interface="cli",
        )
    if args.command == "plan-carryover":
        return vault.plan_carryover(
            root, args.source_plan_id, period=args.period, title=args.title, target_plan_id=args.target_plan,
            selection=_load_selection_json(args.selection_json), exclude_task_statuses=args.exclude_statuses,
            preview=args.preview, token=args.token, request_id=args.request_id, actor="ai", interface="cli",
        )
    period_kw: dict[str, Any] = {"period": args.period} if args.period is not None else {}
    return vault.plan_rename(
        root, args.plan_id, title=args.title, preview=args.preview, token=args.token,
        revision=args.revision, sync_filename=args.sync_filename, actor="ai", interface="cli", **period_kw,
    )


def run(root: Path, args: Namespace) -> dict[str, Any]:
    from ...planning.api import Planning

    planning = Planning(root)
    command = args.command
    if command in {"plan-activate", "plan-rename", "plan-delete", "plan-carryover"}:
        return _plan_lifecycle_command(root, args)
    if command == "plan-remove" or (command == "plan-add" and (args.preview or args.token is not None)):
        return plan_changes.membership(root, args)
    if command in {"resolve-item", "close-cascade"}:
        return plan_changes.resolve(root, args)
    if command == "gantt-report":
        return gantt_report_cli.run(root, args)
    if command == "task-schedule":
        return _schedule(root, planning, args)
    if command in {"task-dependency", "task-scenario"}:
        return _dependency_command(root, args)
    if command in {"gantt-feedback", "gantt-reviewed"}:
        from ...planning.api import GanttFeedback
        feedback = GanttFeedback(root)
        if command == "gantt-reviewed":
            return feedback.acknowledge(args.record_id, args.token)
        return core.page(feedback.pending(args.plan), args.limit, args.offset)
    if command in {"gantt-row", "gantt-edit"}:
        from ...planning.api import Gantt
        gantt = Gantt(root)
        if command == "gantt-edit":
            data = json.load(sys.stdin)
            if not isinstance(data, dict) or "actor" in data or data.get("field") not in ("brief", "latest"):
                raise ValueError("Передайте JSON с полем brief или latest. Правки через эту команду отмечаются как ИИ.")
            kind = data.pop("kind", "task")
            if args.entry_kind is not None:
                if "entryKind" in data and data["entryKind"] != args.entry_kind:
                    raise ValueError("Укажите один тип записи entryKind.")
                data["entryKind"] = args.entry_kind
            if kind == "task":
                saved = gantt.edit({**data, "actor": "ai"}, accepted_manual_revision=args.accept_manual)
            else:
                from ...planning.api import GanttGroups
                saved = GanttGroups(root).edit(data.pop("planId", None), kind, data.get("id", ""),
                                               {**data, "actor": "ai"}, accepted_manual_revision=args.accept_manual)
            return {
                **{key: saved[key] for key in ("id", "path", "revision", "latestTotal")},
                **({"cardId": saved["cardId"]} if "cardId" in saved else {}),
            }
        if args.kind != "task":
            from ...planning.api import GanttGroups
            if not args.plan and args.kind != "key_result":
                raise ValueError("Укажите --plan для выбранной сводной строки.")
            if args.work_events:
                from ...planning.api import work_events
                return work_events(root, args.plan, args.kind, args.row_id, limit=args.limit, offset=args.offset)
            service = GanttGroups(root)
            if args.changes:
                return service.history(args.plan, args.kind, args.row_id, limit=args.limit, offset=args.offset)
            return service.detail(args.plan, args.kind, args.row_id, limit=args.limit, offset=args.offset, manual=args.manual)
        if args.work_events and args.plan and not (args.manual or args.changes):
            from ...planning.api import work_events
            return work_events(root, args.plan, "initiative", args.row_id, limit=args.limit, offset=args.offset)
        if args.changes or args.work_events or args.plan:
            raise ValueError("Для строки плана, цели, КР или группы укажите --kind и --plan.")
        row = gantt.detail(args.row_id, all_entries=True)
        entries = (e for e in row["latest"] if not args.manual or e["manual"])
        page = core.page(entries, args.limit, args.offset)
        return {**{key: row[key] for key in ("id", "title", "kind", "revision", "path", "start", "due",
                                             "forecast", "completed", "brief", "baseline", "baselineLine", "readiness",
                                             "resolution") if key in row},
                "latest": page["items"], "latestTotal": page["total"], "truncated": page["truncated"]}
    if command == "task-create":
        return planning.create_task(args.title, project=args.project, direction=args.direction,
                                    due=args.due, request_id=args.request_id, kind=args.kind)
    if command == "plan-create":
        plan = planning.create_plan(
            args.title,
            period=args.period,
            start=args.start,
            end=args.end,
            status=args.status,
            request_id=args.request_id,
        )
        return {key: plan[key] for key in ("id", "title", "path", "revision", "status", "period", "start", "end") if key in plan}
    if command in ("task-list", "plan-list"):
        rows: Iterable[dict[str, Any]]
        if command == "task-list":
            rows = (item for item in planning.tasks()
                    if (not args.project or item["project"] == args.project)
                    and (not args.direction or item["direction"] == args.direction))
        else:
            from ...planning.api import plan_list
            rows = plan_list(root, status=args.status, include_counts=args.include_counts)
        query = core.normalize(args.match.strip())
        result = core.page((item for item in rows if query in core.normalize(item["title"])), args.limit, args.offset)
        for item in result["items"]:
            core.clip_fields(item, ("title",))
            if command == "task-list":
                item.pop("revision", None)
        return result
    if command == "task-show":
        return planning.task(args.task_id)
    if command == "plan-add":
        plan = planning.add_task(args.plan_id, args.task_id, expected_revision=args.revision)
        return {key: plan[key] for key in ("id", "title", "path", "revision")} | {"taskId": args.task_id}
    if command == "plan-summary":
        from ...planning.api import plan_summary
        if args.plan_id and args.plan_flag and args.plan_id != args.plan_flag:
            raise ValueError("Укажите один ID плана.")
        return plan_summary(root, args.plan_id or args.plan_flag, direction=args.direction,
                            project_id=args.project, objective_id=args.objective, result_id=args.result,
                            include_exclusions=args.include_exclusions, limit=args.limit, offset=args.offset)
    if command in {"plan-show", "plan-close"}:
        if command == "plan-close":
            from ...planning.api import Cycles
            from ...vault import api as vault
            cycles = Cycles(root)
            plan = cycles.preview(args.plan_id) if args.apply is None else vault.plan_close(
                root, args.plan_id, args.apply, actor="ai", interface="cli",
            )
        else:
            plan = _show_plan(root, planning, args)
        members = (row for row in plan["items"] if args.task is None or row["id"] == args.task)
        page = core.page(members, args.limit, args.offset)
        for item in page["items"]:
            item.pop("revision", None)
            core.clip_fields(item, (field for field in ("title", "projectTitle", "directionTitle") if field in item))
        return {**plan, **page, "planItemsTotal": plan.get("planItemsTotal", len(plan["items"]))}

    if command == "task-history":
        return _date_history(planning.root, args, args.field)
    from ...planning.api import Deadlines
    deadlines = Deadlines(root)
    due = None if args.clear else args.date
    options: dict[str, Any] = {"reason": args.reason, "correction": args.correction, "actor": "ai",
                               "customer_decision": args.customer_decision, "sources": _evidence_sources(args)}
    if args.apply is None:
        result = deadlines.preview(args.task_id, due, **options)
    else:
        result = deadlines.apply(args.task_id, due, args.apply, **options)
    return _plans_page(result, args)
