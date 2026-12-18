"""Read and write the source-backed summary and event log of a project."""

from __future__ import annotations

from argparse import ArgumentParser, Namespace, _SubParsersAction
from typing import Any

import json
from pathlib import Path

from ...core import api as brief
from ...projects import api as project_updates


def add_commands(commands: _SubParsersAction[ArgumentParser]) -> None:
    show = commands.add_parser("project-updates", help="показать сводку проекта или направления и страницу событий")
    show.add_argument("id", nargs="?")
    show.add_argument("--id", dest="id_flag", metavar="ID", help="ID проекта или направления")
    show.add_argument("--start", metavar="YYYY-MM-DD", help="начальная дата событий включительно")
    show.add_argument("--end", metavar="YYYY-MM-DD", help="конечная дата событий включительно")
    show.add_argument("--no-archive", action="store_true", help="показать только события текущей карточки")
    show.add_argument("--limit", type=brief.result_limit, default=brief.DEFAULT_LIMIT)
    show.add_argument("--offset", type=brief.offset, default=0)
    archive = commands.add_parser("project-history-archive", help="проверить и архивировать историю проекта или направления")
    archive.add_argument("id")
    archive.add_argument("--as-of", metavar="YYYY-MM-DD", help="дата отсчёта возраста записей")
    archive.add_argument("--reviewed-links", type=Path, metavar="JSON",
                         help="проверенные адреса и граница источника для указанной ревизии карточки")
    archive.add_argument("--apply", metavar="РЕВИЗИЯ", help="применить проверенный предпросмотр")
    edit = commands.add_parser("project-update", help="сохранить сводку, пункт «На столе» или событие с основанием")
    edit.add_argument("id")
    edit.add_argument("--revision", required=True)
    edit.add_argument("--field", choices=("brief", "desk", "event"), required=True)
    edit.add_argument("--text", required=True)
    edit.add_argument("--date")
    edit.add_argument("--accept-manual", metavar="РЕВИЗИЯ", help="сохранить формулировку, принятую владельцем для этой версии")
    close = commands.add_parser("close-desk", help="закрыть пункт «На столе» и сохранить событие")
    close.add_argument("id", help="ID направления или проекта")
    close.add_argument("--revision", required=True)
    item = close.add_mutually_exclusive_group(required=True)
    item.add_argument("--entry-id", help="ID пункта")
    item.add_argument("--text", help="точная формулировка пункта без ID")
    close.add_argument("--resolution", help="текст события")
    close.add_argument("--date", metavar="YYYY-MM-DD")
    close.add_argument("--no-event", action="store_true", help="только снять пункт со стола")
    for parser in (edit, close):
        parser.add_argument("--source", action="append", required=parser is edit, default=[], help="путь к источнику")
        parser.add_argument("--line", type=int, action="append", required=parser is edit, default=[], help="номер строки")
        parser.add_argument("--quote", action="append", required=parser is edit, default=[], help="цитата из строки")


def run(root: Path, args: Namespace) -> dict[str, Any]:
    if args.command == "project-history-archive":
        from ...vault.api import rotate
        review = json.loads(brief.read_import_text(root, args.reviewed_links)) if args.reviewed_links else None
        return rotate(root, args.id, as_of=args.as_of, apply=args.apply, reviewed_links=review)
    if args.command == "project-updates":
        target_id = args.id or getattr(args, "id_flag", None)
        if not target_id:
            raise ValueError("Укажите ID проекта или направления (позиционно или через --id).")
        result = project_updates.read_updates(
            root, target_id, args.limit, args.offset, start=args.start, end=args.end, include_archived=not args.no_archive
        )
    else:
        if not len(args.source) == len(args.line) == len(args.quote):
            raise ValueError("Для каждого основания укажите полный набор --source, --line и --quote в одном порядке.")
        sources = [{"path": path, "line": line, "quote": quote}
                   for path, line, quote in zip(args.source, args.line, args.quote)]
        if args.command == "close-desk":
            if args.no_event and (sources or args.date is not None or args.resolution is not None):
                raise ValueError("Для --no-event не указывайте данные события.")
            result = project_updates.close_desk(
                root, args.id, revision=args.revision, entry_id=args.entry_id, text=args.text,
                resolution=args.resolution, date=args.date, sources=sources or None, record_event=not args.no_event,
            )
        else:
            result = project_updates.write_update(root, args.id, field=args.field, revision=args.revision,
                                                  text=args.text, date=args.date, sources=sources,
                                                  accepted_manual_revision=args.accept_manual)
    for row in [result["brief"], *result.get("desk", ()), *result["events"]]:
        if row:
            brief.clip_fields(row, ("text",))
    return result
