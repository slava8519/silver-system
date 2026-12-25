"""Run the file-based second brain from the command line."""

from __future__ import annotations

import argparse
from collections.abc import Iterable, Iterator, Mapping
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any, cast

from . import subcommands
from ...core import api as core
from ...search import api as search


def _attach_json_alias(parser: argparse.ArgumentParser) -> None:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for subparser in action.choices.values():
                if "--json" not in subparser._option_string_actions:
                    subparser.add_argument(
                        "--json",
                        dest="json_output",
                        action="store_true",
                        default=argparse.SUPPRESS,
                        help=argparse.SUPPRESS,
                    )
                _attach_json_alias(subparser)


def _add_core_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    init = commands.add_parser("init", help="подготовить пустое хранилище или дополнить существующее")
    init.add_argument("--lang", choices=("ru", "en"), help="language for new starter pages / язык новых стартовых страниц")
    init.add_argument(
        "--with-skills",
        action="store_true",
        help="также установить навыки .agents/skills/, AGENTS.md и CLAUDE.md из пакета",
    )
    skills_cmd = commands.add_parser("install-skills", help="установить или обновить навыки агентов из пакета")
    skills_cmd.add_argument("--lang", choices=("ru", "en"), help="язык стартовых инструкций AGENTS.md")
    skills_cmd.add_argument("--force", action="store_true", help="перезаписать локально изменённые файлы навыков")
    work = commands.add_parser("work", help="открыть рабочее хранилище в локальной оболочке")
    work.add_argument("--port", type=int, default=8766)
    work.add_argument("--lang", choices=("ru", "en"), help="initial interface language / язык интерфейса")
    work.add_argument("--open-browser", action="store_true", help="открыть панель без вывода одноразовой ссылки")
    mcp = commands.add_parser("mcp", help="совместимость с прежними установками отдельного MCP-сервера")
    mcp.add_argument("--lang", choices=("ru", "en"), help="initial interface language / язык интерфейса")
    mcp.add_argument("--web-port", type=int, default=0, help="локальный порт веб-оболочки (0 — выбрать автоматически)")
    overview = commands.add_parser("overview", help="показать состав и записанное состояние хранилища")
    overview.add_argument("--brief", action="store_true", help="показать только количество карточек по типам")
    overview.add_argument("--attention", action="store_true", help="показать утреннюю сводку внимания (входящие, задачи, архивация, проверка)")
    overview.add_argument("--states", action="store_true", help="показать сводки направлений и последние события с источниками")
    overview.add_argument("--arrivals", action="store_true", help="показать последние поступления в Inbox по дням")
    overview.add_argument("--materials", action="store_true", help="показать материалы --arrivals за все дни постранично")
    overview.add_argument("--arrival-view", choices=("table", "boundary"),
                          help="для --materials показать выборку с пропусками или границу выгрузки встреч")
    overview.add_argument("--as-of", help="для --materials отметить поступившее к моменту с часовым поясом ISO 8601")
    overview.add_argument("--received-from", metavar="YYYY-MM-DD", help="первый день поступления включительно для --materials")
    overview.add_argument("--received-to", metavar="YYYY-MM-DD", help="последний день поступления включительно для --materials")
    overview.add_argument("--meeting-from", metavar="YYYY-MM-DD", help="первая дата встречи включительно для --materials --kind meeting")
    overview.add_argument("--meeting-to", metavar="YYYY-MM-DD", help="последняя дата встречи включительно для --materials --kind meeting")
    overview.add_argument("--resume", action="store_true", help="показать условные даты продолжения загрузки встреч для --materials")
    overview.add_argument(
        "--kind",
        choices=("meeting", "report", "thread", "recipe", "image", "attachment", "other"),
        help="вид материала для --arrivals",
    )
    overview.add_argument("--day", help="материалы за день поступления ГГГГ-ММ-ДД или undated")
    overview.add_argument("--direction", metavar="ID", help="выбрать направление для --brief, --states или --arrivals")
    overview.add_argument("--project", "--project-id", dest="project_id", metavar="ID", help="выбрать проект для --arrivals")
    overview.add_argument("--direction-title", action="append", metavar="TITLE",
                          help="для --arrival-view выбрать только по точному названию направления без ID")
    overview.add_argument("--project-title", action="append", metavar="TITLE",
                          help="для --arrival-view выбрать только по точному названию проекта без ID")
    overview.add_argument("--folders", action="store_true", help="показать пути папок и число карточек и файлов в каждой")
    overview.add_argument("--limit", type=core.result_limit, help="число результатов на странице (1–100)")
    overview.add_argument("--offset", type=core.offset, help="сколько результатов пропустить")
    commands.add_parser("rebuild", help="пересобрать поисковый индекс из файлов")
    check = commands.add_parser("check", help="проверить целостность хранилища и связи с источниками")
    check.add_argument("--limit", type=core.result_limit, default=core.DEFAULT_LIMIT, help="сколько замечаний показать после полного обхода (1–100)")
    check.add_argument("--offset", type=core.offset, default=0, help="сколько замечаний пропустить в выдаче")
    check.add_argument("--links", action="store_true", help="проверить только локальные переходы в Markdown и YAML")
    check.add_argument("--snapshot", metavar="new|ID", help="сохранить результат или прочитать его страницу по ID")
    refresh = commands.add_parser("refresh-all", help="обновить все сводки и истории по подтверждённым записям")
    refresh.add_argument("--limit", type=core.result_limit, default=core.DEFAULT_LIMIT, help="сколько замечаний показать после полного обхода (1–100)")
    refresh.add_argument("--offset", type=core.offset, default=0, help="сколько замечаний пропустить в выдаче")


def _add_record_search_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    create = commands.add_parser("create", help="создать направление, проект или заметку")
    create.add_argument("kind", choices=("direction", "project", "note"))
    create.add_argument("title")
    create.add_argument("--alias", action="append", default=[])
    create.add_argument("--direction", metavar="ID")
    create.add_argument("--body", default="")
    create.add_argument("--request-id", help="повторить то же создание с тем же ключом без дубликата")
    items = commands.add_parser("list", help="перечислить записи хранилища или направления")
    items.add_argument("--direction", metavar="ID")
    items.add_argument("--type", choices=core.KINDS, help="отобрать карточки одного типа")
    items.add_argument("--match", metavar="ТЕКСТ", help="найти подстроку в названии или алиасе")
    items.add_argument("--limit", type=core.result_limit, help="число кандидатов (1–100, при фильтрации обычно 5)")
    items.add_argument("--offset", type=core.offset, help="сколько найденных карточек пропустить")
    update = commands.add_parser("update", help="обновить поля прочитанной версии записи")
    update.add_argument("id")
    update.add_argument("--revision", required=True)
    text = update.add_mutually_exclusive_group()
    text.add_argument("--body")
    text.add_argument("--append", action="append", metavar="ТЕКСТ",
                      help="добавить один абзац одной строкой в обычную заметку, пропустить точный повтор")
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
        group.add_argument("--clear-" + option, action="store_const", const=None, dest=field, default=argparse.SUPPRESS, help="очистить поле " + option)
    lookup = commands.add_parser("search", help="найти фрагменты с путями и номерами строк")
    lookup.add_argument("query")
    lookup.add_argument("--limit", type=int, default=5)
    lookup.add_argument("--offset", type=int, default=0, help="смещение выдачи для постраничного обхода")
    lookup.add_argument("--history", action="store_true", help="искать только в журналах и прежних состояниях карточек")
    lookup.add_argument("--include-history", action="store_true", help="искать одновременно по актуальным записям и по истории/архивам")
    lookup.add_argument("--history-mode", choices=search.HISTORY_MODES, help="явный режим истории: exclude, include или only")
    lookup.add_argument("--match-mode", choices=search.MATCH_MODES, default="any", help="режим совпадения: any (сначала все слова, затем частичные) или all (только все слова)")
    lookup.add_argument("--direction", "--directions", dest="direction", action="append", metavar="ID", help="ограничить поиск направлением (повторяемый параметр)")
    lookup.add_argument("--scope", "--scopes", dest="scope", action="append", choices=search.UNIFIED_SCOPES, help="ограничить поиск областью (повторяемый параметр)")
    lookup.add_argument("--path", metavar="PATH", help="ограничить поиск одним относительным файлом")
    lookup.add_argument("--path-prefix", metavar="PREFIX", help="ограничить поиск префиксом папки")
    lookup.add_argument("--hits-per-file", type=int, default=None, help="максимум совпадений на файл (1..10)")
    lookup.add_argument("--include-snapshots", action="store_true", help="включать миграционные снимки карточек в Sources/Originals/")
    lookup.add_argument("--brief", action="store_true", help="вернуть структурированный компактный ответ со ссылками")
    lookup.add_argument("--with-owner-context", action="store_true", help="добавить выбранные владельцем карточку, команду и страницу её участников")
    read = commands.add_parser("read", help="открыть строки источника из выдачи поиска (до 200 строк)")
    read.add_argument("path")
    read.add_argument("start", nargs="?", type=int)
    read.add_argument("end", nargs="?", type=int)
    read.add_argument("--start", dest="start_flag", type=int, metavar="N", help="начальная строка с 1")
    read.add_argument("--end", dest="end_flag", type=int, metavar="N", help="конечная строка включительно")
    read.add_argument("--numbered", action="store_true", help="добавить префиксы номеров строк 'N: '")


def _add_analytics_capture_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    offplan = commands.add_parser("offplan-gantt", help="показать внеплановые проекты (и опционально самостоятельные задачи)")
    offplan.add_argument("--direction", metavar="ID", help="ограничить направлением")
    offplan.add_argument("--include-standalone", action="store_true", help="добавить самостоятельные задачи вне планов")
    offplan.add_argument("--include-completed", action="store_true", help="добавить завершённые проекты")
    suggest = commands.add_parser("work-suggestions", help="показать предложения проектов из направлений и кандидатов в КР")
    suggest.add_argument("--direction", metavar="ID")
    suggest.add_argument("--plan", "--plan-id", dest="plan_id", metavar="ID")
    suggest.add_argument("--start", metavar="YYYY-MM-DD")
    suggest.add_argument("--end", metavar="YYYY-MM-DD")
    suggest.add_argument("--limit", type=core.result_limit, default=20)
    unpackaged = commands.add_parser("unpackaged-activity", help="показать подтверждённую работу вне текущих КР")
    unpackaged.add_argument("--start", metavar="YYYY-MM-DD")
    unpackaged.add_argument("--end", metavar="YYYY-MM-DD")
    unpackaged.add_argument("--direction", metavar="ID")
    unpackaged.add_argument("--plan", "--plan-id", dest="plan_id", metavar="ID")
    unpackaged.add_argument("--limit", type=core.result_limit, default=20)
    unpackaged.add_argument("--offset", type=core.offset, default=0)
    pevents = commands.add_parser("period-events", help="собрать подтверждённые события направлений и проектов за период")
    pevents.add_argument("--start", required=True, metavar="YYYY-MM-DD")
    pevents.add_argument("--end", required=True, metavar="YYYY-MM-DD")
    pevents.add_argument("--direction", metavar="ID")
    pevents.add_argument("--date-field", choices=("event", "reported"), default="event")
    pevents.add_argument("--no-directions", action="store_true", help="исключить события карточек направлений")
    pevents.add_argument("--no-projects", action="store_true", help="исключить события проектов")
    pevents.add_argument("--include-desk", action="store_true", help="добавить открытые пункты «На столе»")
    pevents.add_argument("--limit", type=core.result_limit, default=20)
    pevents.add_argument("--offset", type=core.offset, default=0)
    preview = commands.add_parser("person-review", help="собрать сводный пакет фактов, проектов и событий по человеку")
    preview.add_argument("id", nargs="?")
    preview.add_argument("--id", dest="id_flag", metavar="ID", help="ID человека")
    preview.add_argument("--start", metavar="YYYY-MM-DD")
    preview.add_argument("--end", metavar="YYYY-MM-DD")
    preview.add_argument("--personal", action="store_true", help="включить личные наблюдения (только по явному запросу)")
    preview.add_argument("--limit", type=core.result_limit, default=20)
    preview.add_argument("--offset", type=core.offset, default=0)
    ocr_cmd = commands.add_parser("extract-text", help="извлечь текст из изображений, PDF, XLSX, DOCX, PPTX или Keynote (.key) в индексируемый Markdown")
    ocr_cmd.add_argument("path", help="относительный путь к файлу в Inbox/, Sources/Originals/ или Sources/Attachments/")
    ocr_cmd.add_argument("--force", action="store_true", help="перезаписать существующий .ocr.md")
    ocr_cmd.add_argument("--max-pages", type=int, default=50, help="максимум страниц PDF (1–200)")
    ocr_cmd.add_argument("--lang", choices=("ru", "en"), help="язык заголовков результата")
    quick_cmd = commands.add_parser("quick-capture", help="быстро положить текст, stdin или файл во входящие (для Shortcuts/Raycast)")
    quick_group = quick_cmd.add_mutually_exclusive_group(required=True)
    quick_group.add_argument("--text", help="текст заметки или выдержки")
    quick_group.add_argument("--stdin", action="store_true", help="прочитать UTF-8 текст из stdin")
    quick_group.add_argument("--file", type=Path, help="путь к файлу, скриншоту или PDF")
    quick_cmd.add_argument("--title", help="необязательное название для текстовой записи")
    quick_cmd.add_argument("--ocr", action="store_true", help="сразу распознать текст, если передано изображение или PDF")
    quick_cmd.add_argument("--lang", choices=("ru", "en"), help="язык заголовков OCR-результата")


def command_line() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Локальное хранилище Markdown")
    parser.add_argument("--vault", required=True, type=Path, help="путь к хранилищу")
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        default=False,
        help="вернуть вывод в JSON (для большинства команд включено по умолчанию)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    _add_core_commands(commands)
    _add_record_search_commands(commands)
    _add_analytics_capture_commands(commands)
    subcommands.add_subcommands(commands)
    _attach_json_alias(parser)
    return parser


def summary(root: Path, path: Path, record: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": record["id"],
        "type": record["type"],
        "title": record["title"],
        "direction": record["direction"],
        "path": path.relative_to(root).as_posix(),
    }


def list_records(root: Path, args: argparse.Namespace) -> dict[str, Any] | list[dict[str, Any]]:
    from ...search import api as search_index

    match = None
    if args.match is not None:
        match = core.normalize(args.match.strip())
        if not match:
            raise ValueError("Укажите фрагмент названия или алиаса.")

    def candidates(records: Iterable[tuple[Path, Mapping[str, Any]]]) -> Iterator[dict[str, Any]]:
        for path, record in records:
            if args.direction and record["direction"] != args.direction:
                continue
            if args.type and record["type"] != args.type:
                continue
            if match and not any(match in core.normalize(name) for name in (record["title"], *record["aliases"])):
                continue
            yield summary(root, path, record)

    with search_index.optional(root, allow_sync=False) as db:
        if args.direction:
            if db is None:
                direction_kind = core.read_record(core.find_record(root, args.direction))["type"]
            else:
                direction_kind = search_index.find(db, args.direction)["type"]
            if direction_kind != "direction":
                raise ValueError("Для --direction требуется ID направления.")
        records = search_index.records(root, db, kind=args.type, direction=args.direction) if db is not None else core.iter_records(root)
        if args.type or match or args.limit or args.offset is not None:
            result = core.page(candidates(records), args.limit or core.DEFAULT_LIMIT, args.offset or 0)
            for item in result["items"]:
                core.clip_fields(item, ("title",))
            return result
        return list(candidates(records))


def _run_analytics_cli(root: Path, args: argparse.Namespace) -> tuple[bool, Any]:
    if args.command == "offplan-gantt":
        from ...planning.api import OffplanGantt

        return True, OffplanGantt(root).view(
            direction=args.direction,
            include_standalone=args.include_standalone,
            include_completed=args.include_completed,
        )
    if args.command == "work-suggestions":
        from ...projects.api import work_suggestions

        return True, work_suggestions(
            root, start=args.start, end=args.end, direction=args.direction, plan_id=args.plan_id, limit=args.limit
        )
    if args.command == "unpackaged-activity":
        from ...projects.api import unpackaged_activity

        return True, unpackaged_activity(
            root, start=args.start, end=args.end, direction=args.direction, plan_id=args.plan_id, limit=args.limit, offset=args.offset
        )
    if args.command == "period-events":
        from ...projects.api import period_events

        return True, period_events(
            root,
            start=args.start,
            end=args.end,
            direction=args.direction,
            include_directions=not args.no_directions,
            include_projects=not args.no_projects,
            include_desk=args.include_desk,
            date_field=args.date_field,
            limit=args.limit,
            offset=args.offset,
        )
    if args.command == "person-review":
        from ...projects.api import person_review_packet

        person_id = args.id or getattr(args, "id_flag", None)
        if not person_id:
            raise ValueError("Укажите ID человека (позиционно или через --id).")
        return True, person_review_packet(root, person_id, start=args.start, end=args.end, personal=args.personal,
                                          limit=args.limit, offset=args.offset)
    return False, None


def _run_overview(workspace: Any, root: Path, args: argparse.Namespace) -> dict[str, Any]:
    filters = (args.as_of, args.received_from, args.received_to, args.meeting_from, args.meeting_to,
               args.direction_title, args.project_title)
    if (args.materials or args.arrival_view or args.resume or any(v is not None for v in filters)) and not args.arrivals:
        raise ValueError("Для списка материалов укажите --arrivals.")
    if args.project_id is not None and not args.arrivals:
        raise ValueError("Для отбора по проекту укажите --arrivals.")
    if args.attention:
        if args.brief or args.folders or args.states or args.arrivals or args.direction or args.kind or args.day or args.offset is not None:
            raise ValueError("Для сводки внимания укажите только --attention и необязательный --limit.")
        from ...vault.api import overview_attention

        return overview_attention(root, upcoming_limit=args.limit or 5)
    if args.arrivals:
        if args.brief or args.folders or args.states:
            raise ValueError("Для истории поступлений выберите только --arrivals.")
        if len(args.direction_title or []) + len(args.project_title or []) > 1:
            raise ValueError("Укажите одно название направления или проекта без других параметров области.")
        from ...inbox.api import inbox_activity

        return inbox_activity(
            root, kind=args.kind, day=args.day, limit=args.limit, offset=args.offset or 0,
            direction=args.direction, project_id=args.project_id, materials=args.materials, as_of=args.as_of,
            direction_title=args.direction_title[0] if args.direction_title else None,
            project_title=args.project_title[0] if args.project_title else None,
            received_from=args.received_from, received_to=args.received_to, meeting_from=args.meeting_from,
            meeting_to=args.meeting_to, resume=args.resume, arrival_view=args.arrival_view,
        )
    if args.kind or args.day:
        raise ValueError("Для вида и дня поступления укажите --arrivals.")
    if args.states:
        if args.brief or args.folders:
            raise ValueError("Для сводок направлений выберите только --states.")
        from ...projects.api import direction_overview

        return direction_overview(root, direction=args.direction, limit=args.limit or core.DEFAULT_LIMIT, offset=args.offset or 0)
    if args.folders:
        if args.direction:
            raise ValueError("Папки относятся ко всему хранилищу. Уберите --direction.")
        return core.page(workspace.overview()["folders"], args.limit or core.DEFAULT_LIMIT, args.offset or 0)
    if args.limit or args.offset is not None:
        raise ValueError("Для постраничного просмотра укажите --states или --folders.")
    if args.direction and not args.brief:
        raise ValueError("Для сводки по одному направлению укажите --brief.")
    result = workspace.overview()
    return core.overview(result, args.direction) if args.brief else cast("dict[str, Any]", result)


def _run_workspace_crud(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    from ...vault.api import Workspace

    workspace = Workspace(root)
    if args.command == "overview":
        return _run_overview(workspace, root, args)
    fields: dict[str, Any] = {key: getattr(args, key) for key in ("title", "body", "direction") if getattr(args, key) is not None}
    fields.update({key: vars(args)[key] for key in ("status", "projectStart", "due", "nextStep") if key in vars(args)})
    if args.alias is not None:
        fields["aliases"] = args.alias
    if args.command == "create":
        record = workspace.create_record({**fields, "type": args.kind, "requestId": args.request_id})
    else:
        if args.detach:
            fields["direction"] = None
        if args.append and len(args.append) != 1:
            raise ValueError("Укажите один абзац для добавления.")
        if not fields and not args.append:
            raise ValueError("Укажите, какое поле карточки обновить.")
        record = workspace.edit_record({**fields, "id": args.id, "revision": args.revision},
                                       append=args.append[0] if args.append else None)
    receipt: dict[str, Any] = {key: record[key] for key in ("id", "type", "title", "direction", "path")}
    if args.command == "update" or record["type"] == "note":
        receipt["revision"] = record["revision"]
    if args.command == "update" and args.append:
        receipt.update(changed=record["changed"], line=record["line"])
    if record["type"] == "note" and args.body is not None:
        # A create replay can return an edited note. Compare the saved projection,
        # preserving significant whitespace while allowing the vault's line endings.
        saved = record["body"]
        receipt["bodyMatches"] = isinstance(saved, str) and (
            saved.replace("\r\n", "\n").replace("\r", "\n")
            == args.body.replace("\r\n", "\n").replace("\r", "\n")
        )
    updates = record.get("projectUpdates")
    warnings = updates.get("warnings") if isinstance(updates, dict) else None
    if warnings:
        receipt["warnings"] = warnings
    return receipt


def _run_search_read(root: Path, args: argparse.Namespace) -> tuple[bool, Any]:
    if args.command == "search":
        warnings: list[str] = []
        if (
            args.direction
            or args.scope
            or args.brief
            or args.with_owner_context
            or args.include_history
            or args.history_mode is not None
            or args.match_mode != "any"
            or args.offset > 0
            or args.path is not None
            or args.path_prefix is not None
            or args.hits_per_file is not None
            or args.include_snapshots
        ):
            if args.brief and not 1 <= args.limit <= 100:
                raise ValueError("Число результатов для --brief должно быть от 1 до 100.")
            history_mode = args.history_mode or ("include" if args.include_history else ("only" if args.history else "exclude"))
            hpf = args.hits_per_file if args.hits_per_file is not None else (5 if args.path else 1)
            page = search.unified_search_page(
                root,
                args.query,
                limit=args.limit,
                offset=args.offset,
                scopes=args.scope,
                directions=args.direction,
                history=history_mode,
                match_mode=args.match_mode,
                path=args.path,
                path_prefix=args.path_prefix,
                hits_per_file=hpf,
                include_snapshots=args.include_snapshots,
                warnings=warnings,
            )
            hits = page["items"]
            if args.brief:
                clipped = []
                for hit in hits:
                    item = dict(hit)
                    core.clip_fields(item, ("title", "text"))
                    clipped.append(item)
                hits = clipped
            result: dict[str, Any] = {
                "items": hits,
                "total": len(hits),
                "totalMatching": page["totalMatching"],
                "offset": page["offset"],
                "truncated": page["truncated"],
            }
            if page["truncated"]:
                result["nextOffset"] = page["offset"] + len(hits)
            if warnings:
                result["warnings"] = warnings
            if args.with_owner_context:
                from ...people import api as people_api

                context = people_api.owner_context(root, limit=min(args.limit, 20))
                result["ownerContext"] = core.owner_context(context) if args.brief else context
            return True, result
        hits = search.search(root, args.query, args.limit, history=args.history, warnings=warnings)
        for warning in warnings:
            print(warning, file=sys.stderr)
        return True, hits
    if args.command == "read":
        start = args.start if args.start is not None else args.start_flag
        end = args.end if args.end is not None else args.end_flag
        if start is None or end is None:
            raise ValueError("Укажите диапазон строк start и end (позиционно или через --start и --end).")
        data = search.read_lines(root, args.path, start, end, numbered=args.numbered)
        return True, data if getattr(args, "json_output", False) else data["text"]
    if args.command == "rebuild":
        search.rebuild(root)
        return True, {"vault": str(root), "index": "rebuilt"}
    return False, None


def _run_vault_commands(root: Path, args: argparse.Namespace) -> tuple[bool, Any]:
    if args.command == "check":
        from ...vault.api import check_vault

        return True, check_vault(root, limit=args.limit, offset=args.offset, snapshot=args.snapshot, links=args.links)
    if args.command == "refresh-all":
        from ...vault.api import refresh_all

        return True, refresh_all(root, limit=args.limit, offset=args.offset)
    if args.command == "extract-text":
        from ...inbox import api as extract_text

        return True, extract_text.extract_inbox_text(
            root, args.path, force=args.force, max_pages=args.max_pages, language=args.lang
        )
    if args.command == "quick-capture":
        from ...inbox import api as inbox_api

        svc = inbox_api.Capture(root)
        if args.file is not None:
            saved = inbox_api.import_file(root, args.file, allow_inbox=True)
            if args.ocr and inbox_api.is_extractable(saved["path"]):
                saved["extracted"] = inbox_api.extract_inbox_text(root, saved["path"], language=args.lang)
            return True, saved
        raw_text = sys.stdin.read() if args.stdin else args.text
        return True, svc.save_text(raw_text, args.title)
    if args.command == "list":
        return True, list_records(root, args)
    return False, None


def run(args: argparse.Namespace) -> Any:
    root = args.vault.expanduser().absolute().resolve()
    if args.command == "work":
        from ..web.webserver import serve

        return serve(root, args.port, language=args.lang, open_browser=args.open_browser)
    if args.command == "init":
        core.initialize(root, language=args.lang)
        result: dict[str, Any] = {"vault": str(root)}
        if getattr(args, "with_skills", False):
            from ...vault.api import install_skills

            result["skills"] = install_skills(root, language=args.lang)
        return result
    if args.command == "install-skills":
        from ...vault.api import install_skills

        return install_skills(root, language=args.lang, force=args.force)
    if args.command == "mcp":
        if root.exists() and not root.is_dir():
            raise ValueError(f"Ожидался каталог хранилища: {root}")
        if not root.exists() and not root.parent.is_dir():
            raise FileNotFoundError(f"Хранилище не найдено: {root}")
        from ..mcp.mcp_server import serve_stdio

        serve_stdio(root, lang=args.lang, web_port=args.web_port)
        return None
    if not root.is_dir():
        raise FileNotFoundError(f"Хранилище не найдено: {root}")
    for handler in (subcommands.run_subcommand, _run_analytics_cli, _run_vault_commands, _run_search_read):
        handled, outcome = handler(root, args)
        if handled:
            return outcome
    if args.command in ("create", "update", "overview"):
        return _run_workspace_crud(root, args)
    return None


def main() -> int:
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
    elif (
        getattr(args, "brief", False)
        or getattr(args, "vault_action", False)
        or getattr(args, "attention", False)
        or getattr(args, "folders", False)
        or getattr(args, "states", False)
        or getattr(args, "intake", False)
        or getattr(args, "planning", False)
        or getattr(args, "okr", False)
        or getattr(args, "teams", False)
        or getattr(args, "plan_tree", False)
        or getattr(args, "okr_progress", False)
        or getattr(args, "reports", False)
        or getattr(args, "project_activity", False)
        or args.command
        in (
            "map",
            "weekly-review",
            "project-updates",
            "project-update",
            "close-desk",
            "project-history-archive",
            "refresh-all",
            "check",
            "offplan-gantt",
            "work-suggestions",
            "unpackaged-activity",
            "period-events",
            "person-review",
            "personalization",
            "glossary",
            "read",
        )
        or (args.command == "list" and isinstance(result, dict))
    ):
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.command == "schedule-run" and isinstance(result, Mapping):
        if (
            result.get("exitCode") == 1
            or result.get("status") in ("refused_egress", "failed", "owner_review_required", "conflict")
            or result.get("error") in ("owner_review_required", "conflict")
            or (args.job == "health-check" and result.get("status") in ("issues", "incomplete"))
        ):
            return 1
        return 0
    checking = (
        args.command == "check"
        or (
            args.command == "glossary"
            and getattr(args, "glossary_action", None) == "check"
        )
        or (
            args.command == "personalization"
            and (
                args.action == "check"
                or (args.action == "context" and getattr(args, "context_action", None) == "check")
                or (args.action == "glossary" and getattr(args, "glossary_action", None) == "check")
            )
        )
    )
    return 1 if checking and result["status"] != "ok" else 0
