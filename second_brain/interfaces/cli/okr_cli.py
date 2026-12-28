"""CLI for optional objectives and measured key results."""

from __future__ import annotations

from types import SimpleNamespace
import json
from pathlib import Path
import sys
from argparse import SUPPRESS, BooleanOptionalAction, ArgumentParser, Namespace, _SubParsersAction
from typing import Any
from ...okr.api import KeyResults
from ...core import api as core
from ...planning.api import plan_edit
from ...vault import api as vault
from .plan_changes import decision_source, preview_options, resolution_options


def _add_lifecycle_commands(commands: _SubParsersAction[ArgumentParser]) -> None:
    move_kr = commands.add_parser("okr-move", help="перенести КР к другой цели в том же открытом плане")
    move_kr.add_argument("id", metavar="KR_ID")
    move_kr.add_argument("--to-objective", required=True, metavar="OBJ_ID")
    move_kr.add_argument("--allow-direction-change", action="store_true", help="разрешить смену направления КР")
    move_kr.add_argument("--plan", metavar="PLAN_ID", help="проверяемый ID плана")
    move_kr.add_argument("--index", type=int, metavar="N", help="позиция КР в целевой цели")
    move_kr.add_argument("--revision", required=True, help="прочитанная ревизия КР")
    preview_options(move_kr)

    delete_okr = commands.add_parser("okr-delete", help="удалить или архивировать карточку КР или цели")
    delete_okr.add_argument("id", metavar="ID")
    delete_okr.add_argument("--revision", required=True, help="прочитанная ревизия карточки")
    delete_okr.add_argument("--cascade-results", action="store_true", help="каскадно удалить дочерние КР черновика без истории")
    delete_okr.add_argument("--reassign-to", metavar="OBJ_ID", help="перепривязать дочерние КР черновика к другой цели")
    delete_okr.add_argument("--archive", action="store_true", help="переместить в Archive/ вместо удаления")
    preview_options(delete_okr)

    crit_rename = commands.add_parser("okr-criterion-rename", help="переименовать критерий КР с сохранением истории")
    crit_rename.add_argument("--title", required=True, help="новое название критерия")
    crit_rename.add_argument("--short-label", default=SUPPRESS, help="короткая подпись на Ганте (пусто для очистки)")
    crit_rename.add_argument("--revision", required=True, help="прочитанная ревизия КР")
    crit_delete = commands.add_parser("okr-criterion-delete", help="удалить критерий КР без замеров и решений")
    crit_delete.add_argument("--revision", required=True, help="прочитанная ревизия КР")
    preview_options(crit_delete)
    for parser in (crit_rename, crit_delete):
        parser.add_argument("id", metavar="KR_ID")
        parser.add_argument("criterion_id", metavar="CRITERION_ID")
    order_cmd = commands.add_parser("okr-order", help="задать порядок целей и КР в открытом плане")
    order_cmd.add_argument("id", metavar="PLAN_ID")
    order_cmd.add_argument("--objectives", nargs="+", metavar="ID", help="порядок ID целей (через запятую или пробел)")
    order_cmd.add_argument("--objective", metavar="OBJ_ID", help="ID цели для упорядочивания её КР")
    order_cmd.add_argument("--results", nargs="+", metavar="KR_ID", help="порядок ID КР (через запятую или пробел)")
    order_cmd.add_argument("--revision", help="прочитанная ревизия плана")
    weights_cmd = commands.add_parser("okr-weights", help="пакетно задать веса КР в цели или инициатив в КР")
    weights_cmd.add_argument("--scope", required=True, choices=("objective", "key_result"))
    weights_cmd.add_argument("--owner", required=True, metavar="ID")
    weights_cmd.add_argument("--weights-json", required=True, metavar="JSON", help="JSON [{id, weight}] или {id: weight}, либо - для stdin")
    weights_cmd.add_argument("--allow-partial", action="store_true")
    weights_cmd.add_argument("--revision")
    preview_options(weights_cmd)
    for parser in (move_kr, delete_okr, crit_rename, crit_delete, order_cmd, weights_cmd):
        parser.set_defaults(okr=True)


def _add_create_and_objective_commands(commands: _SubParsersAction[ArgumentParser]) -> tuple[ArgumentParser, ArgumentParser]:
    create = commands.add_parser("okr-create", help="создать ключевой результат цели и связать с задачами")
    create.add_argument("title")
    parent = create.add_mutually_exclusive_group(required=True)
    parent.add_argument("--objective", help="текст цели для отдельного КР без плана")
    parent.add_argument("--objective-id", metavar="ID", help="цель выбранного плана")
    create.add_argument("--direction", metavar="ID", help="направление для отдельного КР")
    create.add_argument("--kr-kind", choices=("deadline", "monthly_metric", "quarterly_metric"), help="тип ключевого результата")
    create.add_argument("--unit", help="единица измерения")
    create.add_argument("--target", help="целевое значение")
    create.add_argument("--weight", help="вес КР в цели от 0 до 1")
    create.add_argument("--context-project", metavar="ID", help="контекстный проект КР")
    create.add_argument("--task", action="append", default=[], metavar="ID", help="связать задачу (можно повторять)")
    create.add_argument("--task-ids", metavar="IDS", help="список ID задач через запятую или JSON-массив")
    create.add_argument("--outcome-json", metavar="JSON", help="JSON объекта outcome или - для stdin")
    create.add_argument("--criteria-json", metavar="JSON", help="JSON-список критериев или - для stdin")
    create.add_argument("--owner-confirmed", action="store_true", help="владелец подтвердил параметры КР")
    create.add_argument("--reason", help="основание создания/сроков КР")
    create.add_argument("--request-id", required=True, help="устойчивый ключ одного запроса на создание")

    objective = commands.add_parser("okr-objective-create", help="создать цель в выбранном плане")
    objective.add_argument("title")
    objective.add_argument("--plan", required=True, metavar="ID")
    objective.add_argument("--direction", required=True, metavar="ID")
    objective.add_argument("--request-id", required=True)
    return create, objective


def add_commands(commands: _SubParsersAction[ArgumentParser]) -> None:
    _add_lifecycle_commands(commands)
    create, objective = _add_create_and_objective_commands(commands)

    rename = commands.add_parser("okr-rename", help="изменить формулировку цели, КР или инициативы")
    rename.add_argument("kind", choices=("objective", "key_result", "task"))
    rename.add_argument("id")
    rename.add_argument("title")
    rename.add_argument("--result", help="ID КР для инициативы")
    rename.add_argument("--revision", required=True)
    rename.add_argument("--sync-filename", action="store_true", help="синхронизировать имя файла в Plans/OKR в черновом плане")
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
    condition.add_argument("--weight", help="вес критерия от 0 до 1")
    condition.add_argument("--month-target", action="append", default=None, metavar="YYYY-MM=VALUE", help="помесячный порог")
    condition.add_argument("--short-label", help="короткая подпись в Ганте")
    condition.add_argument("--request-id", required=True)
    threshold = commands.add_parser("okr-criterion-target", help="изменить порог критерия с записью истории")
    threshold.add_argument("id", metavar="KR_ID")
    threshold.add_argument("criterion_id", metavar="CRITERION_ID")
    threshold.add_argument("--operator", required=True, choices=("<=", ">=", "="))
    threshold.add_argument("--target", required=True)
    threshold.add_argument("--unit", help="новая единица только для следующих измерений")
    threshold.add_argument("--short-label", default=SUPPRESS, help="короткая подпись в Ганте (пусто для очистки)")
    mt_group = threshold.add_mutually_exclusive_group()
    mt_group.add_argument("--month-target", action="append", default=None, metavar="YYYY-MM=VALUE", help="помесячный порог")
    mt_group.add_argument("--clear-month-targets", action="store_true", help="очистить помесячные пороги")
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
        definition.add_argument("--proportional", action=BooleanOptionalAction, default=None,
                                help="включить или отключить пропорциональный зачёт")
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
        parser.add_argument("--display-note", help="краткая подпись контекста замера до 60 символов")
    for parser in (measure, link, unlink, context, assign, condition, threshold, observe):
        parser.add_argument("--revision", required=True, help="прочитанная ревизия ключевого результата")
    for parser in (objective, board, create, rename, initiative, listing, show, link, unlink,
                   context, measure, assign, condition, threshold, observe, criterion):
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
    out: dict[str, Any] = {
        "value": value["value"], "date": value["date"],
        "source": {k: source[k] for k in ("path", "line", "unavailable") if k in source},
    }
    if value.get("displayNote") is not None:
        out["displayNote"] = value["displayNote"]
    return out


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


def _read_json_arg(raw: str | None, flag: str) -> Any:
    if raw is None:
        return None
    text = sys.stdin.read() if raw == "-" else raw
    try:
        return json.loads(text)
    except ValueError as error:
        raise ValueError(f"Для {flag} передайте корректный JSON.") from error


def _parse_month_targets(raw: list[str] | None) -> dict[str, str] | None:
    if raw is None:
        return None
    parsed: dict[str, str] = {}
    for entry in raw:
        month, sep, value = entry.partition("=")
        if not sep or not month.strip() or not value.strip():
            raise ValueError("Укажите помесячный порог как ГГГГ-ММ=ЗНАЧЕНИЕ.")
        parsed[month.strip()] = value.strip()
    return parsed


def _parse_id_args(raw: list[str] | None) -> list[str] | None:
    if raw is None:
        return None
    ids = [part.strip() for chunk in raw for part in chunk.split(",")]
    if not ids or any(not item for item in ids):
        raise ValueError("Укажите непустой список ID через запятую или пробел.")
    return ids


def _parse_task_ids(tasks: list[str], raw_ids: str | None) -> list[str]:
    merged = list(tasks or ())
    if raw_ids is not None:
        if raw_ids.lstrip().startswith("["):
            parsed = _read_json_arg(raw_ids, "--task-ids")
            if not isinstance(parsed, list):
                raise ValueError("Для --task-ids передайте JSON-массив или список через запятую.")
            merged.extend(parsed)
        else:
            merged.extend(part.strip() for part in raw_ids.split(",") if part.strip())
    return merged


def _criterion_write(service: KeyResults, args: Namespace) -> dict[str, Any]:
    if args.command == "okr-criterion-add":
        baseline = None
        if any(v is not None for v in (args.baseline, args.baseline_source, args.baseline_date,
                                       args.baseline_line, args.baseline_quote)):
            source = {"path": args.baseline_source, "line": args.baseline_line}
            if args.baseline_quote is not None:
                source["quote"] = args.baseline_quote
            baseline = {"value": args.baseline, "date": args.baseline_date, "source": source}
        card = service.add_criterion(
            args.id, title=args.title, kind=args.kind, primary=args.primary, unit=args.unit,
            operator=args.operator, target=args.target, baseline=baseline, weight=args.weight,
            revision=args.revision, request_id=args.request_id, period=args.period or "point",
            mode=args.mode or "once", ratio=bool(args.ratio),
            monthly_targets=_parse_month_targets(args.month_target), proportional=bool(args.proportional),
            short_label=args.short_label, **_target_options(args),
        )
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
            extra_kw: dict[str, Any] = {"short_label": args.short_label} if hasattr(args, "short_label") else {}
            card = service.set_criterion_target(
                args.id, selected, operator=args.operator, target=args.target,
                revision=args.revision, unit=args.unit, period=args.period,
                mode=args.mode, ratio=args.ratio,
                monthly_targets=_parse_month_targets(args.month_target),
                clear_month_targets=args.clear_month_targets, proportional=args.proportional,
                **extra_kw, **_target_options(args),
            )
        else:
            value = {"true": True, "false": False}.get(args.value, args.value) if isinstance(args.value, str) else args.value
            source = {"path": args.source, "line": args.line}
            if args.quote is not None:
                source["quote"] = args.quote
            card = service.observe_criterion(
                args.id, selected, value=value, date=args.date, source=source,
                baseline=args.baseline, revision=args.revision, numerator=args.numerator,
                denominator=args.denominator, literal_span=_parse_literal_span(args.literal_span),
                display_note=args.display_note,
            )
    item = next(c for c in card["criteria"] if c["id"] == selected)
    return {"id": card["id"], "revision": card["revision"], "path": card["path"],
            "criterion": criterion_summary(item), **assessment_summary(card)}


def _okr_lifecycle_command(root: Path, service: KeyResults, args: Namespace) -> dict[str, Any]:
    del service
    if args.command == "okr-rename":
        return vault.okr_rename(
            root, args.id, kind=args.kind, title=args.title, revision=args.revision,
            result_id=args.result, actor="ai", sync_filename=args.sync_filename, interface="cli",
        )
    if args.command == "okr-move":
        return vault.okr_move(
            root, args.id, args.to_objective, plan_id=args.plan, revision=args.revision,
            allow_direction_change=args.allow_direction_change, index=args.index,
            preview=args.preview, token=args.token, actor="ai", interface="cli",
        )
    if args.command == "okr-delete":
        op = vault.archive_okr_card if args.archive else vault.delete_okr_card
        return op(
            root, args.id, args.revision, cascade_results=args.cascade_results,
            reassign_to=args.reassign_to, preview=args.preview, token=args.token, actor="ai", interface="cli",
        )
    if args.command == "okr-criterion-rename":
        kw: dict[str, Any] = {"short_label": args.short_label} if hasattr(args, "short_label") else {}
        card = vault.okr_criterion_rename(
            root, args.id, args.criterion_id, title=args.title, revision=args.revision,
            actor="ai", interface="cli", **kw,
        )
        item = next(c for c in card["criteria"] if c["id"] == args.criterion_id)
        out: dict[str, Any] = {"id": card["id"], "revision": card["revision"], "path": card["path"],
                              "criterion": criterion_summary(item), **assessment_summary(card)}
        if "operation" in card:
            out["operation"] = card["operation"]
        return out
    if args.command == "okr-order":
        if args.objectives is not None and (args.objective is not None or args.results is not None):
            raise ValueError("Укажите либо --objectives, либо --objective вместе с --results.")
        return vault.okr_order(
            root, args.id,
            objective_order=_parse_id_args(args.objectives),
            objective_id=args.objective,
            result_order=_parse_id_args(args.results),
            revision=args.revision,
            actor="ai",
            interface="cli",
        )
    if args.command == "okr-weights":
        raw_weights = _read_json_arg(args.weights_json, "--weights-json")
        if isinstance(raw_weights, dict):
            items = [{"id": k, "weight": v} for k, v in raw_weights.items()]
        elif isinstance(raw_weights, list):
            items = raw_weights
        else:
            raise ValueError("Для --weights-json передайте JSON-список [{id, weight}] или словарь {id: weight}.")
        return vault.okr_weights(
            root, args.scope, args.owner, items,
            allow_partial=args.allow_partial, revision=args.revision,
            preview=args.preview, token=args.token, actor="ai", interface="cli",
        )
    return vault.okr_criterion_delete(
        root, args.id, args.criterion_id, revision=args.revision,
        preview=args.preview, token=args.token, actor="ai", interface="cli",
    )


def run(root: Path, args: Namespace) -> dict[str, Any]:
    from ...okr.api import KeyResults

    service = KeyResults(root)
    if args.command in ("okr-rename", "okr-move", "okr-delete", "okr-criterion-rename", "okr-criterion-delete", "okr-order", "okr-weights"):
        return _okr_lifecycle_command(root, service, args)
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
        task_ids = _parse_task_ids(args.task, args.task_ids)
        criteria_val = _read_json_arg(args.criteria_json, "--criteria-json")
        outcome_val = _read_json_arg(args.outcome_json, "--outcome-json")
        record = vault.okr_create(
            root, title=args.title, request_id=args.request_id,
            objective_id=args.objective_id, objective=args.objective, direction=args.direction,
            kr_kind=args.kr_kind, unit=args.unit, target=args.target, weight=args.weight,
            context_project_id=args.context_project, task_ids=task_ids,
            outcome=outcome_val, criteria=() if criteria_val is None else criteria_val,
            owner_confirmed=args.owner_confirmed, reason=args.reason or "", actor="ai", interface="cli",
        )
        out: dict[str, Any] = {
            "id": record["id"], "path": record["path"], "revision": record["revision"],
            "planId": record["planId"], "objectiveId": record["objectiveId"],
            "tasksTotal": len(record["tasks"]), "projectsTotal": len(record["contextProjects"]),
            "historyTotal": len(record["history"]), "unit": record["unit"],
            "measurement": record["measurement"], "krKind": record.get("krKind"),
            "weight": record.get("weight"),
            "criteria": [criterion_summary(c) for c in record.get("criteria", ())],
            "replayed": record.get("replayed", False),
        }
        if "outcome" in record:
            out["outcome"] = record["outcome"]
        if "operation" in record:
            out["operation"] = record["operation"]
        core.clip_fields(out, ("unit",))
        return out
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
                                 literal_span=_parse_literal_span(args.literal_span),
                                 display_note=args.display_note)
    result = {"id": record["id"], "path": record["path"], "revision": record["revision"],
              "planId": record["planId"], "objectiveId": record["objectiveId"],
              "tasksTotal": len(record["tasks"]), "projectsTotal": len(record["contextProjects"]),
              "historyTotal": len(record["history"]),
              "unit": record["unit"], "measurement": record["measurement"]}
    core.clip_fields(result, ("unit",))
    return result
