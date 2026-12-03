"""Run the file-based second brain from the project directory."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys

from . import brief, intake_cli, okr_cli, okr_progress_cli, plan_tree, planning_cli, project_activity_cli
from . import project_updates_cli, relation_map_cli, report_cli, search, storage, teams_cli, weekly_report
from .examples import create_examples


def command_line():
    parser = argparse.ArgumentParser(description="Локальное хранилище Markdown")
    parser.add_argument("--vault", required=True, type=Path, help="путь к хранилищу")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="подготовить пустое хранилище или дополнить существующее")
    examples = commands.add_parser("examples", help="создать отдельное хранилище с тремя примерами")
    for command in (init, examples):
        command.add_argument("--lang", choices=("ru", "en"), help="language for new starter pages / язык новых стартовых страниц")
    demo = commands.add_parser("demo", help="открыть локальный деморежим в браузере")
    demo.add_argument("--port", type=int, default=8765, help="локальный порт (по умолчанию 8765)")
    cleanup = commands.add_parser("demo-cleanup", help="показать, какие учебные файлы можно убрать")
    cleanup.add_argument("--apply", metavar="РЕВИЗИЯ", help="архивировать учебные файлы по подтверждённому предпросмотру")
    work = commands.add_parser("work", help="открыть рабочее хранилище в локальной оболочке")
    work.add_argument("--port", type=int, default=8766)
    for command in (demo, work):
        command.add_argument("--lang", choices=("ru", "en"), help="initial interface language / язык интерфейса")
    ask = commands.add_parser("ask", help="найти ответ в нескольких записях и показать строки источников")
    ask.add_argument("query")
    ask.add_argument("--direction", action="append", metavar="ID", help="ограничить поиск направлением (повторяемый параметр)")
    ask.add_argument("--brief", action="store_true", help="вернуть только выдержки и координаты источников")
    ask.add_argument("--with-owner-context", action="store_true",
                     help="добавить выбранные владельцем карточку, команду и страницу её участников")
    ask.add_argument("--limit", type=brief.result_limit, help="число записей в кратком ответе (1–20, обычно 5)")
    overview = commands.add_parser("overview", help="показать состав и записанное состояние хранилища")
    overview.add_argument("--brief", action="store_true", help="показать только количество карточек по типам")
    overview.add_argument("--states", action="store_true", help="показать сводки направлений и последние события с источниками")
    overview.add_argument("--arrivals", action="store_true", help="показать последние поступления в Inbox по дням")
    overview.add_argument("--kind", choices=("meeting", "report", "thread", "recipe", "image", "attachment", "other"),
                          help="вид материала для --arrivals")
    overview.add_argument("--day", help="материалы за день поступления ГГГГ-ММ-ДД или undated")
    overview.add_argument("--direction", metavar="ID", help="выбрать направление для --brief или --states")
    overview.add_argument("--folders", action="store_true", help="показать пути папок и число карточек и файлов в каждой")
    overview.add_argument("--limit", type=brief.result_limit, help="число результатов на странице (1–20)")
    overview.add_argument("--offset", type=brief.offset, help="сколько результатов пропустить")
    create = commands.add_parser("create", help="создать направление, проект или заметку")
    create.add_argument("kind", choices=("direction", "project", "note"))
    create.add_argument("title")
    create.add_argument("--alias", action="append", default=[])
    create.add_argument("--direction", metavar="ID")
    create.add_argument("--body", default="")
    create.add_argument("--request-id", help="повторить то же создание с тем же ключом без дубликата")
    items = commands.add_parser("list", help="перечислить записи хранилища или направления")
    items.add_argument("--direction", metavar="ID")
    items.add_argument("--type", choices=storage.KINDS, help="отобрать карточки одного типа")
    items.add_argument("--match", metavar="ТЕКСТ", help="найти подстроку в названии или алиасе")
    items.add_argument("--limit", type=brief.result_limit, help="число кандидатов (1–20, при фильтрации обычно 5)")
    items.add_argument("--offset", type=brief.offset, help="сколько найденных карточек пропустить")
    show = commands.add_parser("show", help="прочитать запись и её версию")
    show.add_argument("id")
    show.add_argument("--brief", action="store_true", help="прочитать ревизию и поля карточки без основного текста")
    update = commands.add_parser("update", help="обновить поля прочитанной версии записи")
    update.add_argument("id")
    update.add_argument("--revision", required=True)
    update.add_argument("--body")
    update.add_argument("--title")
    aliases = update.add_mutually_exclusive_group()
    aliases.add_argument("--alias", action="append", dest="alias", help="новый список алиасов")
    aliases.add_argument("--clear-aliases", action="store_const", const=[], dest="alias")
    membership = update.add_mutually_exclusive_group()
    membership.add_argument("--direction", metavar="ID")
    membership.add_argument("--detach", action="store_true", help="снять связь с направлением")
    for option, field in (("status", "status"), ("project-start", "projectStart"), ("due", "due"), ("next-step", "nextStep")):
        create.add_argument("--" + option, dest=field, default=argparse.SUPPRESS)
        group = update.add_mutually_exclusive_group()
        group.add_argument("--" + option, dest=field, default=argparse.SUPPRESS)
        group.add_argument("--clear-" + option, action="store_const", const=None, dest=field,
                           default=argparse.SUPPRESS, help="очистить поле " + option)
    lookup = commands.add_parser("search", help="найти фрагменты с путями и номерами строк")
    lookup.add_argument("query")
    lookup.add_argument("--limit", type=int, default=5)
    for command in (ask, lookup):
        command.add_argument("--history", action="store_true", help="искать в журналах и прежних состояниях карточек")
    read = commands.add_parser("read", help="открыть строки источника из выдачи поиска")
    read.add_argument("path")
    read.add_argument("start", type=int)
    read.add_argument("end", type=int)
    commands.add_parser("rebuild", help="пересобрать поисковый индекс из файлов")
    check = commands.add_parser("check", help="проверить целостность хранилища и связи с источниками")
    check.add_argument("--limit", type=brief.result_limit, default=brief.DEFAULT_LIMIT,
                       help="сколько замечаний показать после полного обхода (1–20)")
    check.add_argument("--offset", type=brief.offset, default=0, help="сколько замечаний пропустить в выдаче")
    check.add_argument("--snapshot", metavar="new|ID", help="сохранить результат или прочитать его страницу по ID")
    refresh = commands.add_parser("refresh-all", help="обновить все сводки и истории по подтверждённым записям")
    refresh.add_argument("--limit", type=brief.result_limit, default=brief.DEFAULT_LIMIT,
                         help="сколько замечаний показать после полного обхода (1–20)")
    refresh.add_argument("--offset", type=brief.offset, default=0, help="сколько замечаний пропустить в выдаче")
    intake_cli.add_commands(commands)
    planning_cli.add_commands(commands)
    okr_cli.add_commands(commands)
    okr_progress_cli.add_commands(commands)
    project_activity_cli.add_commands(commands)
    project_updates_cli.add_commands(commands)
    relation_map_cli.add_commands(commands)
    report_cli.add_commands(commands)
    plan_tree.add_commands(commands)
    teams_cli.add_commands(commands)
    weekly_report.add_command(commands)
    return parser


def summary(root, path, record):
    return {"id": record["id"], "type": record["type"], "title": record["title"],
            "direction": record["direction"], "path": path.relative_to(root).as_posix()}


def list_records(root, args):
    from . import search_index
    match = None
    if args.match is not None:
        match = search._normalize(args.match.strip())
        if not match:
            raise ValueError("Укажите фрагмент названия или алиаса.")

    def candidates(records):
        for path, record in records:
            if args.direction and record["direction"] != args.direction:
                continue
            if args.type and record["type"] != args.type:
                continue
            if match and not any(match in search._normalize(name)
                                 for name in (record["title"], *record["aliases"])):
                continue
            yield summary(root, path, record)

    with search_index.optional(root, allow_sync=False) as db:
        if args.direction:
            if db is None:
                direction = storage.read_record(storage.find_record(root, args.direction))
            else:
                direction = search_index.find(db, args.direction)
            if direction["type"] != "direction":
                raise ValueError("Для --direction требуется ID направления.")
        records = (search_index.records(root, db, kind=args.type, direction=args.direction)
                   if db is not None else storage.iter_records(root))
        if args.type or match or args.limit or args.offset is not None:
            result = brief.page(candidates(records), args.limit or brief.DEFAULT_LIMIT, args.offset or 0)
            for item in result["items"]:
                brief.clip_fields(item, ("title",))
            return result
        return list(candidates(records))


def run(args):
    # Keep the final path component intact so examples detects even a dangling symlink.
    root = args.vault.expanduser().absolute()
    if args.command in ("demo", "work"):
        from .webserver import serve
        return serve(root, args.port, mode=args.command, language=args.lang)
    if args.command == "examples":
        create_examples(root, language=args.lang or "ru")
        return {"vault": str(root)}
    if args.command == "demo-cleanup":
        from . import demo_cleanup
        if root.is_symlink() or not root.is_dir():
            raise ValueError("Для очистки выберите существующую папку хранилища.")
        if args.apply is None:
            return demo_cleanup.preview(root)
        return demo_cleanup.apply(root, args.apply)
    root = root.resolve()
    if args.command == "init":
        storage.initialize(root, language=args.lang)
        return {"vault": str(root)}
    if not root.is_dir():
        raise FileNotFoundError(f"Хранилище не найдено: {root}")
    if args.command == "check":
        from .vault_check import check_vault
        return check_vault(root, limit=args.limit, offset=args.offset, snapshot=args.snapshot)
    if getattr(args, "intake", False):
        return intake_cli.run(root, args)
    if getattr(args, "planning", False):
        return planning_cli.run(root, args)
    if getattr(args, "plan_tree", False):
        return plan_tree.run(root, args)
    if getattr(args, "okr", False):
        return okr_cli.run(root, args)
    if getattr(args, "okr_progress", False):
        return okr_progress_cli.run(root, args)
    if getattr(args, "project_activity", False):
        return project_activity_cli.run(root, args)
    if args.command in ("project-updates", "project-update", "project-history-archive"):
        return project_updates_cli.run(root, args)
    if args.command == "refresh-all":
        from .refresh import refresh_all
        return refresh_all(root, limit=args.limit, offset=args.offset)
    if args.command == "map":
        return relation_map_cli.run(root, args)
    if getattr(args, "teams", False):
        return teams_cli.run(root, args)
    if getattr(args, "reports", False):
        return report_cli.run(root, args)
    if args.command == "weekly-review":
        return weekly_report.run(root, args)
    if args.command == "ask":
        from .query import WorkspaceQuery
        if args.limit and not args.brief:
            raise ValueError("Для ограничения числа выдержек укажите --brief.")
        data = {"query": args.query, "history": args.history}
        if args.direction:
            data["directionIds"] = args.direction
        if args.brief:
            data["limit"] = args.limit or brief.DEFAULT_LIMIT
        result = WorkspaceQuery(root).ask(data)
        limit = args.limit or brief.DEFAULT_LIMIT
        if args.brief:
            result = brief.answer(result, limit)
        if args.with_owner_context:
            from .teams import Teams
            context = Teams(root).context(limit=limit)
            result["ownerContext"] = brief.owner_context(context) if args.brief else context
        return result
    if args.command in ("create", "update", "overview"):
        from .workspace import Workspace
        workspace = Workspace(root)
        if args.command == "overview":
            if args.arrivals:
                if args.brief or args.folders or args.states or args.direction:
                    raise ValueError("Для истории поступлений выберите только --arrivals.")
                from .inbox_activity import inbox_activity
                return inbox_activity(root, kind=args.kind, day=args.day, limit=args.limit or 3, offset=args.offset or 0)
            if args.kind or args.day:
                raise ValueError("Для вида и дня поступления укажите --arrivals.")
            if args.states:
                if args.brief or args.folders:
                    raise ValueError("Для сводок направлений выберите только --states.")
                from .direction_overview import direction_overview
                return direction_overview(root, direction=args.direction, limit=args.limit or brief.DEFAULT_LIMIT,
                                          offset=args.offset or 0)
            if args.folders:
                if args.direction:
                    raise ValueError("Папки относятся ко всему хранилищу. Уберите --direction.")
                return brief.page(workspace.overview()["folders"], args.limit or brief.DEFAULT_LIMIT, args.offset or 0)
            if args.limit or args.offset is not None:
                raise ValueError("Для постраничного просмотра укажите --states или --folders.")
            if args.direction and not args.brief:
                raise ValueError("Для сводки по одному направлению укажите --brief.")
            result = workspace.overview()
            return brief.overview(result, args.direction) if args.brief else result
        fields = {key: getattr(args, key) for key in ("title", "body", "direction")
                  if getattr(args, key) is not None}
        fields.update({key: vars(args)[key] for key in ("status", "projectStart", "due", "nextStep") if key in vars(args)})
        if args.alias is not None:
            fields["aliases"] = args.alias
        if args.command == "create":
            record = workspace.create_record({**fields, "type": args.kind, "requestId": args.request_id})
        else:
            if args.detach:
                fields["direction"] = None
            if not fields:
                raise ValueError("Укажите, какое поле карточки обновить.")
            record = workspace.edit_record({**fields, "id": args.id, "revision": args.revision})
        receipt = {key: record[key] for key in ("id", "type", "title", "direction", "path")}
        if args.command == "update":
            receipt["revision"] = record["revision"]
        warnings = record.get("projectUpdates", {}).get("warnings")
        if warnings:
            receipt["warnings"] = warnings
        return receipt
    if args.command == "list":
        return list_records(root, args)
    if args.command == "show":
        if args.brief:
            from .workspace import Workspace
            return brief.record(Workspace(root).get_record(args.id, current=True))
        path = storage.find_record(root, args.id)
        record = storage.read_record(path)
        if record["type"] == "project":
            record["projectStart"] = record.get("project_start")
        return {**record, "path": path.relative_to(root).as_posix()}
    if args.command == "search":
        warnings = []
        hits = search.search(root, args.query, args.limit, history=args.history, warnings=warnings)
        for warning in warnings:
            print(warning, file=sys.stderr)
        return hits
    if args.command == "read":
        return search.fragment(root, args.path, args.start, args.end)
    if args.command == "rebuild":
        search.rebuild(root)
        return {"vault": str(root), "index": "rebuilt"}


def main():
    args = command_line().parse_args()
    try:
        result = run(args)
    except (OSError, ValueError, sqlite3.Error) as error:
        print(error, file=sys.stderr)
        return 1
    if result is None:
        return 0
    if isinstance(result, str):
        print(result)
    elif (getattr(args, "brief", False) or getattr(args, "folders", False) or getattr(args, "states", False) or getattr(args, "intake", False)
          or getattr(args, "planning", False) or getattr(args, "okr", False) or getattr(args, "teams", False)
          or getattr(args, "plan_tree", False) or getattr(args, "okr_progress", False)
          or getattr(args, "reports", False) or getattr(args, "project_activity", False)
          or args.command in ("map", "weekly-review", "project-updates", "project-update", "project-history-archive", "refresh-all", "check")
          or (args.command == "list" and isinstance(result, dict))):
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if args.command == "check" and result["status"] != "ok" else 0


if __name__ == "__main__":
    sys.exit(main())
