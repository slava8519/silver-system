"""CLI for optional objectives and measured key results."""

from __future__ import annotations

from types import SimpleNamespace
import json
from pathlib import Path
from argparse import BooleanOptionalAction, ArgumentParser, Namespace, _SubParsersAction
from typing import Any
from ...okr.api import KeyResults

from ...core import api as core
from ...planning.api import plan_edit
from .plan_changes import decision_source, preview_options, resolution_options


def add_commands(commands: _SubParsersAction[ArgumentParser]) -> None:
    create = commands.add_parser("okr-create", help="создать ключевой результат цели и связать с задачами")
    create.add_argument("title")
    parent = create.add_mutually_exclusive_group(required=True)
    parent.add_argument("--objective", help="текст цели для отдельного КР без плана")
    parent.add_argument("--objective-id", metavar="ID", help="цель выбранного плана")
    create.add_argument("--direction", metavar="ID", help="направление для отдельного КР")
    create.add_argument("--unit", help="единица измерения")
    create.add_argument("--target", help="целевое значение")
    create.add_argument("--task", action="append", default=[], metavar="ID", help="связать задачу (можно повторять)")
    create.add_argument("--request-id", required=True, help="устойчивый ключ одного запроса на создание")

    objective = commands.add_parser("okr-objective-create", help="создать цель в выбранном плане")
    objective.add_argument("title")
    objective.add_argument("--plan", required=True, metavar="ID")
    objective.add_argument("--direction", required=True, metavar="ID")
    objective.add_argument("--request-id", required=True)

    rename = commands.add_parser("okr-rename", help="изменить формулировку цели, КР или инициативы")
    rename.add_argument("kind", choices=("objective", "key_result", "task"))
    rename.add_argument("id")
    rename.add_argument("title")
    rename.add_argument("--result", help="ID КР для инициативы")
    rename.add_argument("--revision", required=True)
    initiative = commands.add_parser("okr-initiative-create", help="создать инициативу и связать её с КР")
    initiative.add_argument("id", metavar="KR_ID")
    initiative.add_argument("title")
    initiative.add_argument("--project", help="проект для новой задачи")
    initiative.add_argument("--revision", required=True)
    initiative.add_argument("--request-id", required=True)

    board = commands.add_parser("okr-plan", help="показать цели, результаты, дедуплицированные работы или пробелы плана")
    board.add_argument("id", nargs="?", metavar="PLAN_ID")
    board.add_argument("--plan-id", "--plan", dest="plan_flag", metavar="ID", help="ID плана (если не указан — единственный активный)")
    board.add_argument("--view", choices=("objectives", "results", "tasks", "gaps"), default="objectives")
    board.add_argument("--objective", metavar="ID")
    board.add_argument("--result", metavar="ID")

    listing = commands.add_parser("okr-list", help="найти ключевые результаты по направлению, цели или названию")
    listing.add_argument("--direction", metavar="ID")
    listing.add_argument("--match", default="", help="фрагмент цели или названия результата")
    show = commands.add_parser("okr-show", help="прочитать результат или цель, связанные задачи или историю измерений")
    show.add_argument("id", nargs="?")
    show.add_argument("--id", dest="id_flag", metavar="ID", help="ID ключевого результата или цели")
    sections = show.add_mutually_exclusive_group()
    sections.add_argument("--projects", action="store_true", help="показать контекстные проекты КР")
    sections.add_argument("--criteria", action="store_true", help="показать условия и последние подтверждения")
    sections.add_argument("--history", action="store_true", help="показать историю измерений")
    criterion = commands.add_parser("okr-criterion-show", help="прочитать критерий и страницы его истории")
    criterion.add_argument("id", metavar="KR_ID")
    criterion.add_argument("criterion_id", metavar="CRITERION_ID")
    criterion.add_argument("--history", choices=("measurements", "baselines", "targets", "resolutions"))
    for parser in (listing, show, board, criterion):
        parser.add_argument("--limit", type=core.result_limit, default=core.DEFAULT_LIMIT)
        parser.add_argument("--offset", type=core.offset, default=0)

    assign = commands.add_parser("okr-assign", help="привязать отдельный ключевой результат к цели плана")
    assign.add_argument("id", metavar="KR_ID")
    assign.add_argument("objective_id", metavar="OBJECTIVE_ID")

    link = commands.add_parser("okr-link", help="связать существующую задачу с ключевым результатом")
    link.add_argument("id")
    link.add_argument("task_id")
    unlink = commands.add_parser("okr-unlink", help="снять связь работы с КР вместе с весом этой связи")
    unlink.add_argument("id", metavar="KR_ID")
    unlink.add_argument("task_id", metavar="TASK_ID")
    preview_options(link)
    preview_options(unlink)
    context = commands.add_parser("okr-context", help="связать КР с контекстным проектом или снять связь")
    context.add_argument("id", metavar="KR_ID")
    context.add_argument("project_id", metavar="PROJECT_ID")
    operation = context.add_mutually_exclusive_group(required=True)
    operation.add_argument("--add", dest="present", action="store_true")
    operation.add_argument("--remove", dest="present", action="store_false")
    measure = commands.add_parser("okr-measure", help="записать измеренное значение с датой и источником")
    measure.add_argument("id")
    condition = commands.add_parser("okr-criterion-add", help="добавить подтверждаемое условие достижения")
    condition.add_argument("id", metavar="KR_ID")
    condition.add_argument("title")
    condition.add_argument("--kind", required=True, choices=("numeric", "boolean"))
    condition.add_argument("--primary", action="store_true", help="оценивать основную метрику КР")
    condition.add_argument("--unit")
    condition.add_argument("--operator", choices=("<=", ">=", "="))
    condition.add_argument("--target")
    condition.add_argument("--baseline", metavar="VALUE")
    condition.add_argument("--baseline-date")
    condition.add_argument("--baseline-source")
    condition.add_argument("--baseline-line", type=int)
    condition.add_argument("--baseline-quote")
    condition.add_argument("--request-id", required=True)
    threshold = commands.add_parser("okr-criterion-target", help="изменить порог критерия с записью истории")
    threshold.add_argument("id", metavar="KR_ID")
    threshold.add_argument("criterion_id", metavar="CRITERION_ID")
    threshold.add_argument("--operator", required=True, choices=("<=", ">=", "="))
    threshold.add_argument("--target", required=True)
    threshold.add_argument("--unit", help="новая единица только для следующих измерений")
    for definition in (threshold, condition):
        definition.add_argument("--source", metavar="ПУТЬ", help="основание порога и единицы")
        definition.add_argument("--line", type=int, metavar="N")
        definition.add_argument("--quote", help="точная выдержка из строки")
        definition.add_argument("--reason", help="основание решения")
        definition.add_argument("--owner-confirmed", action="store_true", help="владелец явно подтвердил это решение")
        definition.add_argument("--period", choices=("point", "month", "quarter", "test", "check"))
        definition.add_argument("--mode", choices=("once", "every"), help="достичь раз или поддерживать каждый месяц")
        definition.add_argument("--ratio", action=BooleanOptionalAction, default=None,
                                help="считать долю по числителю и знаменателю")
    observe = commands.add_parser("okr-criterion-measure", help="подтвердить замер или качественный исход")
    observe.add_argument("id", metavar="KR_ID")
    observe.add_argument("criterion_id", metavar="CRITERION_ID")
    observe.add_argument("--baseline", action="store_true", help="сохранить исходное значение показателя")
    weight = commands.add_parser("okr-criterion-weight", help="изменить вес критерия КР")
    resolve = commands.add_parser("okr-criterion-resolve", help="записать решение по одному критерию КР")
    for parser in (weight, resolve):
        parser.add_argument("id", metavar="KR_ID")
        parser.add_argument("criterion_id", metavar="CRITERION_ID")
        parser.set_defaults(okr=True)
    amount = weight.add_mutually_exclusive_group(required=True)
    amount.add_argument("--value")
    amount.add_argument("--clear", action="store_true")
    weight.add_argument("--revision", required=True, help="прочитанная ревизия КР")
    resolution_options(resolve)
    for parser in (measure, observe):
        number = parser.add_mutually_exclusive_group(required=True)
        number.add_argument("--value", help="число или true/false для качественного критерия")
        number.add_argument("--numerator", help="числитель доли из строки источника")
        parser.add_argument("--denominator", help="знаменатель доли за тот же период")
        parser.add_argument("--date", required=True, metavar="YYYY-MM-DD", help="дата наблюдения")
        parser.add_argument("--source", required=True, metavar="ПУТЬ", help="заметка или проект с подтверждением")
        parser.add_argument("--line", required=True, type=int, metavar="N", help="строка подтверждения")
        parser.add_argument("--quote", help="точная выдержка из строки")
        parser.add_argument("--literal-span", help="JSON-пара индексов [start, end] внутри цитаты")
    for parser in (measure, link, unlink, context, assign, condition, threshold, observe):
        parser.add_argument("--revision", required=True, help="прочитанная ревизия ключевого результата")
    for parser in (objective, board, create, rename, initiative, listing, show, link, unlink, context, measure, assign,
                   condition, threshold, observe, criterion):
        parser.set_defaults(okr=True)


def result_summary(record: dict[str, Any]) -> dict[str, Any]:
    result = {key: record[key] for key in ("id", "title", "objective", "objectiveId", "planId", "direction", "path", "unit", "target", "targetLine")}
    if record.get("exclusion"):
        result["exclusion"] = record["exclusion"]
    core.clip_fields(result, ("title", "objective", "unit"))
    return result


def short_measurement(value: dict[str, Any] | None) -> dict[str, Any] | None:
    if value is None:
        return None
    source = value["source"]
    return {"value": value["value"], "date": value["date"],
            "source": {k: source[k] for k in ("path", "line", "unavailable") if k in source}}


def board_page(board: dict[str, Any], args: Namespace | SimpleNamespace) -> dict[str, Any]:
    goals, tasks = board["objectives"], board["items"]
    children = [r for g in goals for r in g["results"]]
    total = {"objectives": len(goals), "results": len(children), "tasks": len(tasks),
             "gaps": sum(len(ids) for ids in board["gaps"].values())}
    if args.objective:
        goals = [g for g in goals if g["id"] == args.objective]
        if not goals:
            raise ValueError("Цель не входит в указанный план.")
        children = [r for goal in goals for r in goal["results"]]
    if args.result:
        children = [r for r in children if r["id"] == args.result]
        if not children:
            raise ValueError("Результат не входит в выбранный план или цель.")
        goals = [g for g in goals if g["id"] == children[0]["objectiveId"]]
    if args.objective or args.result:
        ids = {identifier for r in children for identifier in r["taskIds"]}
        tasks = [r for r in tasks if r["id"] in ids]
    if args.view == "objectives":
        rows = [{k: v for k, v in g.items() if k != "results"} | {"resultsTotal": len(g["results"])} for g in goals]
    elif args.view == "results":
        rows = [{**result_summary(r), "revision": r["revision"], "tasksTotal": len(r["taskIds"]),
                 "measurement": short_measurement(r["measurement"]), **assessment_summary(r)} for r in children]
    elif args.view == "tasks":
        fields = ("id", "title", "path", "kind", "project", "projectTitle", "direction", "directionTitle", "missing",
                  "start", "baseline", "due", "forecast", "completed", "snapshotLine", "exclusion")
        rows = [{k: r[k] for k in fields if k in r} for r in tasks]
    else:
        sources = {"unlinkedTaskIds": tasks, "missingTaskIds": tasks,
                   "emptyObjectiveIds": goals, "emptyResultIds": children}
        if "unavailableReadinessTaskIds" in board["gaps"]:
            sources["unavailableReadinessTaskIds"] = tasks
        rows = []
        for kind, entities in sources.items():
            affected = set(board["gaps"][kind])
            for entity in entities:
                if entity["id"] in affected:
                    rows.append({"kind": kind, **{k: entity[k] for k in ("id", "title", "path")}})
    page = core.page(rows, args.limit, args.offset)
    for row in page["items"]:
        core.clip_fields(row, [k for k in ("title", "directionTitle", "projectTitle") if k in row])
    plan = dict(board["plan"])
    if "exclusions" in plan:
        plan["exclusionCount"] = len(plan.pop("exclusions"))
    core.clip_fields(plan, ("title",))
    return {"plan": plan, "view": args.view, "historical": board["historical"],
            "hierarchyRecorded": board["hierarchyRecorded"], "counts": total, **page}


def criterion_summary(item: dict[str, Any]) -> dict[str, Any]:
    summary = {k: v for k, v in item.items() if k not in ("history", "baselineHistory", "targetHistory", "resolutionHistory", "confirmation")}
    core.clip_fields(summary, ("title", "unit"))
    return summary


def assessment_summary(record: dict[str, Any]) -> dict[str, Any]:
    return {"criteriaMet": record.get("criteriaMet"), "criteriaTotal": len(record.get("criteria", []))}


def _parse_literal_span(raw: str | None) -> list[int] | None:
    if raw is None:
        return None
    try:
        parsed = json.loads(raw)
    except ValueError as error:
        raise ValueError("Для --literal-span передайте JSON-массив [start, end].") from error
    if not isinstance(parsed, list):
        raise ValueError("Для --literal-span передайте JSON-массив [start, end].")
    return parsed


def _target_options(args: Namespace) -> dict[str, Any]:
    if (args.source is None) != (args.line is None) or (args.quote is not None and args.source is None):
        raise ValueError("Для основания укажите --source и --line вместе.")
    data: dict[str, Any] = {"actor": "ai", "owner_confirmed": args.owner_confirmed, "reason": args.reason}
    if args.source is not None:
        data["source"] = {"path": args.source, "line": args.line}
        if args.quote is not None:
            data["source"]["quote"] = args.quote
    return data


def _criterion_write(service: KeyResults, args: Namespace) -> dict[str, Any]:
    if args.command == "okr-criterion-add":
        baseline = None
        if any(v is not None for v in (args.baseline, args.baseline_source, args.baseline_date,
                                       args.baseline_line, args.baseline_quote)):
            source = {"path": args.baseline_source, "line": args.baseline_line}
            if args.baseline_quote is not None:
                source["quote"] = args.baseline_quote
            baseline = {"value": args.baseline, "date": args.baseline_date, "source": source}
        card = service.add_criterion(args.id, title=args.title, kind=args.kind, primary=args.primary, unit=args.unit,
                                     operator=args.operator, target=args.target, baseline=baseline,
                                     revision=args.revision, request_id=args.request_id, period=args.period or "point",
                                     mode=args.mode or "once", ratio=bool(args.ratio), **_target_options(args))
        from ...okr.api import criterion_id
        selected = criterion_id(args.id, args.request_id)
    else:
        selected = args.criterion_id
        if args.command == "okr-criterion-weight":
            card = service.set_criterion_weight(args.id, selected, weight=args.value, revision=args.revision)
        elif args.command == "okr-criterion-resolve":
            card = service.resolve_criterion(
                args.id, selected, resolution=args.resolution, date=args.date, revision=args.revision,
                source=decision_source(args), reason=args.reason, actor="ai", owner_confirmed=args.owner_confirmed,
            )
        elif args.command == "okr-criterion-target":
            card = service.set_criterion_target(args.id, selected, operator=args.operator, target=args.target,
                                                revision=args.revision, unit=args.unit, period=args.period,
                                                mode=args.mode, ratio=args.ratio, **_target_options(args))
        else:
            value = {"true": True, "false": False}.get(args.value, args.value) if isinstance(args.value, str) else args.value
            source = {"path": args.source, "line": args.line}
            if args.quote is not None:
                source["quote"] = args.quote
            card = service.observe_criterion(args.id, selected, value=value, date=args.date, source=source,
                                             baseline=args.baseline, revision=args.revision, numerator=args.numerator,
                                             denominator=args.denominator,
                                             literal_span=_parse_literal_span(args.literal_span))
    item = next(c for c in card["criteria"] if c["id"] == selected)
    return {"id": card["id"], "revision": card["revision"], "path": card["path"],
            "criterion": criterion_summary(item), **assessment_summary(card)}


def run(root: Path, args: Namespace) -> dict[str, Any]:
    from ...okr.api import KeyResults

    service = KeyResults(root)
    if args.command == "okr-rename":
        from ...okr.api import rename
        return rename(service, args.id, kind=args.kind, title=args.title, revision=args.revision, result_id=args.result,
                      actor="ai")
    if args.command == "okr-initiative-create":
        from ...okr.api import create_initiative
        return create_initiative(service, args.id, title=args.title, project=args.project,
                                 revision=args.revision, request_id=args.request_id)
    if args.command == "okr-criterion-show":
        return service.criterion_page(args.id, args.criterion_id, history=args.history, limit=args.limit, offset=args.offset)
    if args.command.startswith("okr-criterion-"):
        return _criterion_write(service, args)
    if args.command == "okr-plan":
        from ...planning.api import resolve_active_plan_id
        plan_id = resolve_active_plan_id(root, args.id or getattr(args, "plan_flag", None))
        return board_page(service.board(plan_id), args)
    if args.command == "okr-objective-create":
        goal = dict(service.create_objective(args.title, direction=args.direction, plan_id=args.plan, request_id=args.request_id))
        core.clip_fields(goal, ("title",))
        return goal
    if args.command == "okr-list":
        query = core.normalize(args.match.strip())
        rows = (row for row in service.list(direction=args.direction)
                if any(query in core.normalize(row[key]) for key in ("title", "objective")))
        page = core.page(rows, args.limit, args.offset)
        items = []
        for row in page["items"]:
            items.append({**result_summary(row), "measurement": short_measurement(row["measurement"])})
        return {**page, "items": items}
    if args.command == "okr-show":
        target_id = args.id or getattr(args, "id_flag", None)
        if not target_id:
            raise ValueError("Укажите ID ключевого результата или цели (позиционно или через --id).")
        try:
            record = service.show(target_id)
        except FileNotFoundError:
            try:
                obj = service.show_objective(target_id)
            except FileNotFoundError:
                raise FileNotFoundError(f"Ключевой результат или цель не найдены: {target_id}") from None
            page = core.page(obj["keyResults"], args.limit, args.offset)
            items = [{**result_summary(r), "measurement": short_measurement(r["measurement"]), "tasksTotal": r["tasksTotal"], **assessment_summary(r)} for r in page["items"]]
            return {
                "kind": "objective",
                "id": obj["id"],
                "title": obj["title"],
                "direction": obj["direction"],
                "directionTitle": obj["directionTitle"],
                "planId": obj["planId"],
                "path": obj["path"],
                "revision": obj["revision"],
                "keyResults": items,
                "keyResultsTotal": page["total"],
                "truncated": page["truncated"],
            }
        if args.projects:
            page = core.page(record["contextProjects"], args.limit, args.offset)
            for project in page["items"]:
                core.clip_fields(project, ("title",))
            return {"id": record["id"], "path": record["path"], "revision": record["revision"], **page}
        if args.criteria:
            page = core.page((criterion_summary(c) for c in record["criteria"]), args.limit, args.offset)
            return {"id": record["id"], "path": record["path"], "revision": record["revision"],
                    **assessment_summary(record), **page}
        field = "history" if args.history else "tasks"
        page = core.page(reversed(record["history"]) if args.history else record["tasks"], args.limit, args.offset)
        if not args.history:
            task_rows = [{key: task[key] for key in ("id", "title", "path", "project", "missing") if key in task}
                    for task in page["items"]]
            for row in task_rows:
                core.clip_fields(row, ("title",))
            page["items"] = task_rows
        return {**result_summary(record), **assessment_summary(record), "revision": record["revision"], "measurement": record["measurement"],
                field: page["items"], field + "Total": page["total"], "projectsTotal": len(record["contextProjects"]),
                "truncated": page["truncated"]}
    if args.command == "okr-create":
        record = service.create(args.title, objective=args.objective, objective_id=args.objective_id,
                                direction=args.direction, unit=args.unit,
                                target=args.target, task_ids=args.task, request_id=args.request_id)
    elif args.command == "okr-assign":
        record = service.assign_objective(args.id, args.objective_id, args.revision)
    elif args.command == "okr-context":
        record = service.context_project(args.id, args.project_id, present=args.present, revision=args.revision)
    elif args.command in ("okr-link", "okr-unlink"):
        record = plan_edit(root, args.command.removeprefix("okr-"), args.id, args.revision,
                           task_id=args.task_id, preview=args.preview, token=args.token)
        if args.preview:
            return record
    else:
        source = {"path": args.source, "line": args.line}
        if args.quote is not None:
            source["quote"] = args.quote
        record = service.measure(args.id, value=args.value, date=args.date, source=source, revision=args.revision,
                                 numerator=args.numerator, denominator=args.denominator,
                                 literal_span=_parse_literal_span(args.literal_span))
    result = {"id": record["id"], "path": record["path"], "revision": record["revision"],
              "planId": record["planId"], "objectiveId": record["objectiveId"],
              "tasksTotal": len(record["tasks"]), "projectsTotal": len(record["contextProjects"]),
              "historyTotal": len(record["history"]),
              "unit": record["unit"], "measurement": record["measurement"]}
    core.clip_fields(result, ("unit",))
    return result
