"""CLI access to cards, lifecycle previews, source contexts and batch evidence."""

from __future__ import annotations

from argparse import ArgumentParser, ArgumentTypeError, Namespace, _SubParsersAction
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any, Callable

from ...core import api as core
from ...search import api as search
from ...vault import api as vault
from . import draft_cli
from .stdin_json import read_stdin_json_object
from ..record_access import full_record, verify_citations


def _diff_limit(value: Any) -> int:
    size = int(value)
    if not 1 <= size <= 65536:
        raise ArgumentTypeError("Размер фрагмента diff должен быть от 1 до 65536 байт.")
    return size


def _add_ops_commands(command: Callable[[str, str], ArgumentParser]) -> None:
    ops = command("ops", "просмотр, восстановление, отмена, отсоединение и очистка журнала операций")
    sub = ops.add_subparsers(dest="ops_action", required=True)

    ops_list = sub.add_parser("list", help="показать последние операции журнала", allow_abbrev=False)
    ops_list.add_argument("--limit", type=core.result_limit, default=20, help="число операций (1–100)")
    ops_list.add_argument("--offset", type=core.offset, default=0, help="сколько операций пропустить")

    ops_show = sub.add_parser("show", help="показать детали операции и её обратимость", allow_abbrev=False)
    ops_show.add_argument("op_id")
    ops_show.add_argument("--diff", action="store_true", help="показать текстовый diff постранично")
    ops_show.add_argument("--limit", type=_diff_limit, default=16384, help="размер страницы diff в байтах UTF-8 (1–65536)")
    ops_show.add_argument("--offset", type=core.offset, default=0, help="смещение в байтах diff")

    ops_undo = sub.add_parser("undo", help="предпросмотр или применение безопасной отмены операции", allow_abbrev=False)
    ops_undo.add_argument("op_id")
    ops_undo.add_argument("--apply", metavar="PREVIEW_REV", default=None, help="применить отмену по токену previewRevision")
    ops_undo.add_argument("--request-id", metavar="ID", default=None, help="устойчивый ключ запроса при --apply")

    ops_recover = sub.add_parser("recover", help="проверить или применить восстановление журнала операций", allow_abbrev=False)
    ops_recover.add_argument("--apply", nargs="?", const=True, default=None, metavar="PREVIEW_REV",
                             help="применить безопасное восстановление (или подтвердить --resolution keep_current)")
    ops_recover.add_argument("--resolution", choices=("keep_current",), default=None,
                             help="ручное завершение инцидента INCOMPLETE")
    ops_recover.add_argument("--incident-id", metavar="ID", default=None, help="идентификатор инцидента для keep_current")
    ops_recover.add_argument("--op-id", metavar="OP_ID", default=None, help="ID операции INCOMPLETE при нескольких инцидентах")

    ops_detach = sub.add_parser("detach", help="отсоединить старую локальную базу журнала после восстановления из копии", allow_abbrev=False)
    ops_detach.add_argument("--apply", action="store_true", help="переместить старую базу в архив и начать новую")

    ops_gc = sub.add_parser("gc", help="спланировать или выполнить очистку старых версий журнала", allow_abbrev=False)
    ops_gc.add_argument("--apply", metavar="PREVIEW_REV", default=None, help="применить очистку по previewRevision")
    ops_gc.add_argument("--keep-days", type=int, default=30, help="сколько дней сохранять полные версии")
    ops_gc.add_argument("--keep-count", type=int, default=200, help="минимум последних завершённых операций")


def add_commands(commands: _SubParsersAction[ArgumentParser]) -> None:
    def command(name: str, description: str) -> ArgumentParser:
        parser = commands.add_parser(name, help=description, allow_abbrev=False)
        parser.set_defaults(vault_action=True)
        return parser

    show = command("show", "прочитать запись и её версию")
    show.add_argument("id")
    show.add_argument("--brief", action="store_true", help="прочитать ревизию и поля карточки без основного текста")
    context = command("source-context", "выбрать локальные подсказки для одного источника окружения")
    context.add_argument("id", help="ID заметки окружения")
    context.add_argument("source_key", help="ключ источника в этом окружении")
    context.add_argument("--limit", type=core.result_limit, default=core.DEFAULT_LIMIT)
    context.add_argument("--offset", type=core.offset, default=0)
    command("verify-citations", "проверить до 20 цитат, массив JSON на stdin").add_argument("--lang", choices=("ru", "en"), default="ru")
    batch = command("read-batch", "прочитать до 15 отрывков, массив JSON с path, start и end на stdin")
    batch.add_argument("--numbered", action="store_true")
    command("find-references", "найти ссылки на карточку по ID").add_argument("id")

    rename = command("record-rename", "проверить переименование карточки и обновление ссылок")
    archive = command("record-archive", "проверить архивирование карточки")
    delete = command("record-delete", "проверить удаление карточки")
    promote = command("promote-to-project", "проверить выделение проекта из событий и пунктов направления")
    merge = command("person-merge", "проверить объединение двух карточек людей")
    for parser in (rename, archive, delete, promote):
        parser.add_argument("id")
        parser.add_argument("--revision", required=True, help="ревизия прочитанной карточки")
    for parser in (rename, archive, delete, promote, merge):
        parser.add_argument("--apply", action="store_true", help="записать после сверки предпросмотра, по умолчанию только проверка")
    for parser in (archive, delete):
        parser.add_argument("--force", action="store_true", help="разрешить оставшиеся ссылки после решения владельца")
    merge.add_argument("keep_id")
    merge.add_argument("merge_id")
    merge.add_argument("--keep-revision", required=True)
    merge.add_argument("--merge-revision", required=True)
    rename.add_argument("title")
    promote.add_argument("title")
    promote.add_argument("--entry-id", action="append", help="ID события или пункта, можно повторять")
    promote.add_argument("--desk-text", action="append", help="текст ручного пункта, можно повторять")
    promote.add_argument("--keep-desk", action="store_true", help="оставить выбранные пункты открытыми")
    promote.add_argument("--request-id", required=True, help="устойчивый ключ этого запроса на создание")
    for name in ("summary", "status", "due", "project-start", "next-step"):
        promote.add_argument("--" + name)
    _add_ops_commands(command)
    draft_cli.add_commands(command)
    sched = command("schedule-run", "выполнить одно задание внешнего расписания")
    sched.add_argument(
        "--job", required=True, choices=("health-check", "weekly-review", "nightly-inbox"),
        help="имя задания расписания",
    )
    sched.add_argument("--dry-run", action="store_true", help="проверить план запуска без записи и резервации")
    sched.add_argument(
        "--plan", "--plan-id", dest="plan_id", metavar="PLAN_ID", default=None,
        help="идентификатор закрытого плана для weekly-review",
    )
    sched.add_argument("--links", action="store_true", help="проверить локальные ссылки в health-check")
    bundle = commands.add_parser(
        "context-bundle",
        aliases=["handoff"],
        help="собрать read-only контекстный пакет (handoff) для цели по JSON из stdin",
        allow_abbrev=False,
    )
    bundle.set_defaults(vault_action=True)
    bundle.add_argument("--stdin", action="store_true", required=True, help="прочитать один JSON-объект из stdin")


def _batch(root: Path, items: Any, numbered: bool) -> dict[str, Any]:
    if not isinstance(items, list) or not 1 <= len(items) <= 15:
        raise ValueError("Нужен массив от 1 до 15 фрагментов.")
    count = 0
    for item in items:
        if not isinstance(item, dict) or set(item) != {"path", "start", "end"}:
            raise ValueError("Для каждого фрагмента укажите path, start и end.")
        start, end = item["start"], item["end"]
        if (not isinstance(item["path"], str) or not item["path"].strip()
                or type(start) is not int or type(end) is not int or not 1 <= start <= end):
            raise ValueError("Проверьте путь и границы фрагмента.")
        count += end - start + 1
    if count > 600:
        raise ValueError("За один вызов можно запросить до 600 строк.")
    results = []
    errors = 0
    for item in items:
        try:
            results.append(search.read_lines(root, item["path"], item["start"], item["end"], numbered=numbered))
        except (ValueError, OSError) as exc:
            results.append({**item, "error": str(exc)})
            errors += 1
    return {"items": results, "total": len(results), "errors": errors}


def _call_vault_ops(fn: Callable[..., dict[str, Any]], *f_args: Any, **f_kwargs: Any) -> dict[str, Any]:
    try:
        return fn(*f_args, **f_kwargs)
    except (OSError, ValueError, sqlite3.Error):
        raise
    except Exception as exc:
        raise OSError(str(exc)) from exc


def _warn_pending_history(result: dict[str, Any]) -> None:
    if result.get("status") == "applied_pending_history" or result.get("appliedPendingHistory"):
        op_id = result.get("opId") or (result.get("operation") or {}).get("opId") or ""
        warning = result.get("warning") or "Изменения применены, но локальный журнал операций не подтвердил запись."
        print(f"ПРЕДУПРЕЖДЕНИЕ [applied_pending_history] opId={op_id}: {warning}", file=sys.stderr)


def _run_ops(root: Path, args: Namespace) -> dict[str, Any]:
    action = args.ops_action
    if action == "list":
        return _call_vault_ops(vault.ops_list, root, personal=False, limit=args.limit, offset=args.offset)
    if action == "show":
        return _call_vault_ops(
            vault.ops_show, root, args.op_id, personal=False, diff=args.diff, limit=args.limit, offset=args.offset,
        )
    if action == "undo":
        if args.apply is None and args.request_id is not None:
            raise ValueError("Параметр --request-id используется только вместе с --apply <previewRevision>.")
        if args.apply is not None and (not isinstance(args.request_id, str) or not args.request_id.strip()):
            raise ValueError("Для применения отмены укажите --apply <previewRevision> и --request-id <ID>.")
        result = _call_vault_ops(
            vault.ops_undo, root, args.op_id, apply_revision=args.apply, request_id=args.request_id,
            personal=False, interface="cli", actor="ai", owner_confirmed=False,
        )
        _warn_pending_history(result)
        return result
    if action == "recover":
        if args.resolution == "keep_current":
            if not isinstance(args.incident_id, str) or not args.incident_id.strip():
                raise ValueError("Для --resolution keep_current укажите --incident-id <ID>.")
            if not isinstance(args.apply, str) or not args.apply.strip():
                raise ValueError("Для --resolution keep_current укажите --apply <previewRevision>.")
            return _call_vault_ops(
                vault.ops_recover, root, apply=True, resolution="keep_current",
                incident_id=args.incident_id, preview_revision=args.apply, op_id=args.op_id, personal=False,
            )
        if isinstance(args.apply, str):
            raise ValueError("Ревизия в --apply используется только с --resolution keep_current.")
        if args.incident_id is not None or args.op_id is not None:
            raise ValueError("Параметры --incident-id и --op-id используются только с --resolution keep_current.")
        result = _call_vault_ops(vault.ops_recover, root, apply=bool(args.apply), personal=False)
        if args.apply and result.get("conflictError"):
            raise core.ConflictError(str(result["conflictError"]))
        return result
    if action == "detach":
        return _call_vault_ops(vault.ops_detach, root, apply=args.apply)
    if action == "gc":
        return _call_vault_ops(
            vault.ops_gc, root, apply_revision=args.apply, keep_count=args.keep_count, keep_days=args.keep_days,
        )
    raise ValueError(f"Неизвестная подкоманда ops: {action}.")


def run(root: Path, args: Namespace) -> dict[str, Any]:
    if args.command == "ops":
        return _run_ops(root, args)
    if args.command == "draft":
        return draft_cli.run(root, args)
    if args.command == "schedule-run":
        return _call_vault_ops(
            vault.schedule_run,
            root,
            job=args.job,
            plan_id=args.plan_id,
            dry_run=args.dry_run,
            include_links=args.links,
        )
    if args.command == "show":
        if args.brief:
            return core.record(vault.Workspace(root).get_record(args.id, current=True))
        return full_record(root, args.id)
    if args.command == "source-context":
        result = vault.source_contexts(root, args.id, args.source_key, limit=args.limit, offset=args.offset)
        if result["truncated"]:
            result["nextOffset"] = result["offset"] + result["total"]
        return result
    if args.command == "verify-citations":
        return verify_citations(root, json.load(sys.stdin), lang=args.lang)
    if args.command == "read-batch":
        return _batch(root, json.load(sys.stdin), args.numbered)
    if args.command == "find-references":
        refs = vault.find_references(root, args.id)
        return {"id": args.id, "total": len(refs), "references": refs}
    if args.command == "person-merge":
        return vault.merge_people(root, args.keep_id, args.merge_id, args.keep_revision,
                                  args.merge_revision, dry_run=not args.apply, channel="cli")
    if args.command == "record-rename":
        return vault.rename_record(root, args.id, args.revision, args.title, dry_run=not args.apply)
    if args.command in ("record-archive", "record-delete"):
        operation = vault.archive_record if args.command == "record-archive" else vault.delete_record
        return operation(root, args.id, args.revision, force=args.force, dry_run=not args.apply, channel="cli")
    if args.command == "promote-to-project":
        return vault.promote_to_project(
            root, args.id, args.revision, args.title, entry_ids=args.entry_id, desk_texts=args.desk_text,
            summary=args.summary, status=args.status, due=args.due, project_start=args.project_start,
            next_step=args.next_step, close_desk_items=not args.keep_desk, dry_run=not args.apply,
            request_id=args.request_id,
        )
    if args.command in ("context-bundle", "handoff"):
        if not getattr(args, "stdin", False):
            raise ValueError("invalid_fields")
        return vault.build_context_bundle(root, read_stdin_json_object())
    raise ValueError("Неизвестная команда хранилища.")
