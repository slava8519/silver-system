"""CLI access to cards, lifecycle previews, source contexts and batch evidence."""

from __future__ import annotations

from argparse import ArgumentParser, Namespace, _SubParsersAction
import json
from pathlib import Path
import sys
from typing import Any

from ...core import api as core
from ...search import api as search
from ...vault import api as vault
from ..record_access import full_record, verify_citations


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


def run(root: Path, args: Namespace) -> dict[str, Any]:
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
                                  args.merge_revision, dry_run=not args.apply)
    if args.command == "record-rename":
        return vault.rename_record(root, args.id, args.revision, args.title, dry_run=not args.apply)
    if args.command in ("record-archive", "record-delete"):
        operation = vault.archive_record if args.command == "record-archive" else vault.delete_record
        return operation(root, args.id, args.revision, force=args.force, dry_run=not args.apply)
    if args.command == "promote-to-project":
        return vault.promote_to_project(
            root, args.id, args.revision, args.title, entry_ids=args.entry_id, desk_texts=args.desk_text,
            summary=args.summary, status=args.status, due=args.due, project_start=args.project_start,
            next_step=args.next_step, close_desk_items=not args.keep_desk, dry_run=not args.apply,
            request_id=args.request_id,
        )
    raise ValueError("Неизвестная команда хранилища.")
