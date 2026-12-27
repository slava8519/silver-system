"""Command-line actions for the Inbox, direction rules and people."""

from __future__ import annotations

from argparse import ArgumentParser, BooleanOptionalAction, Namespace, _SubParsersAction
from typing import Any

import json
from pathlib import Path
import sys

from ...core import api as brief


def add_commands(commands: _SubParsersAction[ArgumentParser]) -> None:
    from ...inbox.api import DEFAULT_WINDOW_SIZE

    prepare = commands.add_parser("inbox-prepare-chunk", help="подготовить окно разбора и локальные коды объектов")
    prepare.add_argument("--path", help="файл очереди, по умолчанию первый доступный текст")
    prepare.add_argument("--start-line", type=int)
    prepare.add_argument("--window-size", type=int, default=DEFAULT_WINDOW_SIZE)
    prepare.add_argument("--overlap", type=int, default=5)
    prepare.add_argument("--direction")
    prepare.add_argument("--include-catalog", choices=("auto", "full", "none"), default="auto")
    prepare.add_argument("--no-krs", action="store_true")
    prepare.add_argument("--max-chars", type=int, default=8800, help="бюджет UTF-8 в байтах")
    prepare.add_argument("--draft-id", default=None, help="идентификатор черновика для изолированной подготовки")
    prepare.add_argument("--generation", type=int, default=None, help="ожидаемое поколение черновика")
    prepare.set_defaults(intake=True)
    chunk = commands.add_parser("inbox-apply-chunk", help="применить разбор окна из JSON с chunk_id и actions на stdin")
    chunk.add_argument("--draft-id", default=None, help="идентификатор черновика для изолированного применения")
    chunk.add_argument("--generation", type=int, default=None, help="ожидаемое поколение черновика")
    chunk.set_defaults(intake=True)
    capture_text = commands.add_parser("inbox-text", help="сохранить текст из stdin во входящие")
    capture_text.add_argument("--title", help="название заметки")
    capture_text.add_argument("--request-id", help="постоянный ключ одного поступления текста")
    capture_file = commands.add_parser("inbox-file", help="скопировать локальный файл во входящие")
    capture_file.add_argument("file", type=Path, help="путь к файлу")
    inbox = commands.add_parser("inbox", help="перечислить тексты и вложения во входящих")
    _page_options(inbox)
    archive = commands.add_parser("inbox-archive", help="показать или перенести полностью разобранные файлы в Archive/Inbox")
    archive.add_argument("--apply", action="store_true", help="перенести все проверенные файлы")
    archive.add_argument("--limit", type=brief.result_limit, default=10, help="сколько путей показать в ответе")
    preview = commands.add_parser("inbox-read", help="прочитать строки одного входящего и его ревизию")
    preview.add_argument("path")
    preview.add_argument("--start", type=int, default=1)
    preview.add_argument("--limit", type=int, default=20)
    preview.add_argument("--column", type=int, default=1, help="начальный символ длинной строки")
    original = commands.add_parser("original", help="открыть сохранённый оригинал в контексте разбора")
    original.add_argument("source_id")
    original.add_argument("--start", type=int, default=1)
    original.add_argument("--limit", type=int, default=20)
    original.add_argument("--column", type=int, default=1)
    original.add_argument("--remaining", action="store_true", help="только строки, оставленные для Codex")
    process = commands.add_parser("inbox-process", help="сохранить оригинал и подтверждённые строки встречи")
    process.add_argument("path")
    process.add_argument("--revision", required=True)
    process.add_argument("--remaining", choices=("queue", "finish"),
                         help="queue — оставить остальные строки для Codex, finish — завершить разбор (по умолчанию)")
    participant = process.add_mutually_exclusive_group(required=True)
    participant.add_argument("--person", metavar="ID")
    participant.add_argument("--new-person", metavar="ИМЯ")
    process.add_argument("--person-key", help="различить тёзок, создаваемых из одного источника")
    process.add_argument("--person-alias", action="append", help="дополнительное имя нового человека")
    process.add_argument("--fact", action="append", required=True, nargs=5,
                         metavar=("ВИД", "НАПРАВЛЕНИЕ", "ДОСТУП", "СТРОКА", "ЦИТАТА"),
                         help="role/fact/observation, ID направления, shared/personal, номер и выдержка")
    people = commands.add_parser("people", help="найти людей по имени, алиасу, роли, подразделению или направлению")
    people.add_argument("--match", default="")
    people.add_argument("--direction")
    people.add_argument("--team-id", dest="team_id", help="ID подразделения/группы")
    people.add_argument("--subtree", action="store_true", help="включая вложенные подразделения")
    people.add_argument("--placement", choices=("root", "directory", "all"), default=None, help="размещение карточки: root, directory или all")
    people.add_argument("--status", choices=("active", "inactive", "all"), default="active", help="фильтр по статусу (по умолчанию active)")
    people.add_argument("--leads-only", dest="leads_only", action="store_true", help="только руководители подразделений")
    _page_options(people)
    person = commands.add_parser("person", help="получить роли и факты выбранного человека")
    person.add_argument("id", nargs="?")
    person.add_argument("--id", dest="id_flag", metavar="ID", help="ID человека (алиас к позиционному id)")
    person.add_argument("--direction")
    person.add_argument("--personal", action="store_true", help="включить личные сведения этого человека")
    person.add_argument("--history", action="store_true", help="включить сохранённые формулировки")
    _page_options(person)
    correct = commands.add_parser("person-correct", help="уточнить один факт с сохранением источника")
    correct.add_argument("id")
    correct.add_argument("fact_id")
    correct.add_argument("--revision", required=True)
    correct.add_argument("--text", required=True)
    correct.add_argument("--personal", action="store_true")
    evidence = commands.add_parser("evidence", help="сверить цитату одного факта с оригиналом")
    evidence.add_argument("id", help="ID человека")
    evidence.add_argument("fact_id")
    evidence.add_argument("--personal", action="store_true")
    pending = commands.add_parser("inbox-new", help="найти новые источники и уточнения владельца")
    rules = commands.add_parser("inbox-rules", help="прочитать правила разбора по направлениям")
    rules.add_argument("--direction", help="ID одного направления")
    triage = commands.add_parser("inbox-triage", help="показать вопросы владельцу со строками источников")
    mode = triage.add_mutually_exclusive_group()
    mode.add_argument("--ask", action="store_true", help="задать вопрос о двух карточках из JSON на stdin")
    mode.add_argument("--resolved", action="store_true", help="итоги сверки карточек")
    for parser in (pending, rules, triage):
        _page_options(parser)
    history = commands.add_parser("inbox-history", help="сверка, применение и отмена поправок из JSON на stdin")
    retry = commands.add_parser("inbox-retry", help="техническое продолжение разбора по id и actions из JSON на stdin")
    apply = commands.add_parser("inbox-apply", help="применить разбор материала или ответ по карточкам из JSON на stdin")
    resolve = commands.add_parser("inbox-resolve", help="вернуть один вопрос в работу с ответом владельца")
    resolve.add_argument("id")
    resolve.add_argument("clarification")
    resolve.add_argument("--owner-confirmed", action="store_true", help="передать дословный ответ владельца по карточкам")
    resolve.add_argument("--revision", help="revision вопроса по карточкам или clarification_revision ответа по материалу")
    rule = commands.add_parser("inbox-rule", help="сохранить правило направления из JSON на stdin")
    rule.add_argument(
        "--allow-zero-without-data",
        action=BooleanOptionalAction,
        default=None,
        help="разрешить нулевую готовность без данных о работе",
    )
    for parser in (capture_text, capture_file, inbox, archive, preview, original, process, people, person, correct, evidence,
                   pending, rules, triage, apply, resolve, rule, history, retry):
        parser.set_defaults(intake=True)


def _page_options(parser: ArgumentParser) -> None:
    parser.add_argument("--limit", type=brief.result_limit, default=10)
    parser.add_argument("--offset", type=brief.offset, default=0)


def excerpt_page(
    root: Path, page: dict[str, Any], column: int, *, excerpt_length: int | None = brief.EXCERPT_LENGTH,
) -> dict[str, Any]:
    """Redact before slicing. Only CLI excerpts have a fixed character limit."""
    from ...search.api import PRIVATE_MARKER, private_source_lines

    if column < 1:
        raise ValueError("Нумерация символов начинается с 1.")
    protected = private_source_lines(root, page["revision"])
    for index, line in enumerate(page["lines"]):
        if line["n"] in protected:
            line.update(text=PRIVATE_MARKER, redacted=True)
            continue
        text = line["text"]
        # A continuation concerns this row only. Never strip the next row's prefix.
        offset = 0 if index else column - 1
        end = len(text) if excerpt_length is None else offset + excerpt_length
        line["text"] = text[offset:end]
        if offset:
            line["column"] = column
        if len(text) > end:
            line["nextColumn"] = end + 1
    return page


def _chunk(root: Path, args: Namespace) -> dict[str, Any]:
    from ...inbox.api import apply_chunk, prepare_chunk
    from ...vault.api import apply_inbox_draft_chunk, prepare_inbox_draft_chunk

    draft_id = getattr(args, "draft_id", None)
    generation = getattr(args, "generation", None)
    if (draft_id is None) != (generation is None):
        raise ValueError("Для черновика необходимо передать одновременно --draft-id и --generation.")

    if args.command == "inbox-prepare-chunk":
        if draft_id is not None and generation is not None:
            try:
                return prepare_inbox_draft_chunk(
                    root, draft_id=draft_id, generation=int(generation), path=args.path,
                    start_line=args.start_line, window_size=args.window_size, overlap=args.overlap,
                    direction=args.direction, include_krs=not args.no_krs,
                    include_catalog=args.include_catalog, max_chars=args.max_chars,
                )
            except (OSError, ValueError):
                raise
            except Exception as exc:
                raise OSError(str(exc)) from exc
        return prepare_chunk(
            root, path=args.path, start_line=args.start_line, window_size=args.window_size,
            overlap=args.overlap, direction=args.direction, include_krs=not args.no_krs,
            include_catalog=args.include_catalog, max_chars=args.max_chars,
        )
    request = json.load(sys.stdin)
    if not isinstance(request, dict) or request.keys() - {"chunk_id", "actions", "default_context", "suggestions"}:
        raise ValueError("Нужен JSON с chunk_id, actions и при необходимости default_context и suggestions.")
    key = request.get("chunk_id")
    if not isinstance(key, str) or not key.strip():
        raise ValueError("Укажите chunk_id полученного окна.")
    for field in ("actions", "suggestions"):
        if field == "suggestions" and field not in request:
            continue
        values = request.get(field)
        if not isinstance(values, list) or not all(isinstance(row, dict) for row in values):
            raise ValueError(f"{field} должен быть массивом объектов.")
    if draft_id is not None and generation is not None:
        try:
            return apply_inbox_draft_chunk(
                root, draft_id=draft_id, generation=int(generation), chunk_id=key, actions=request["actions"],
                default_context=request.get("default_context", False), suggestions=request.get("suggestions"),
            )
        except (OSError, ValueError):
            raise
        except Exception as exc:
            raise OSError(str(exc)) from exc
    return apply_chunk(root, chunk_id=key, actions=request["actions"],
                       default_context=request.get("default_context", False), suggestions=request.get("suggestions"))


def run(root: Path, args: Namespace) -> dict[str, Any]:
    from ...inbox.api import (
        Batch, CardQuestions,
        Capture,
        Inbox,
        import_file,
        MAX_TEXT_BYTES,
        Routing,
        archive_inbox,
    )
    from ...people.api import People, list_people
    from ...vault.api import history_operation

    if args.command in ("inbox-prepare-chunk", "inbox-apply-chunk"):
        return _chunk(root, args)
    if args.command in {"inbox-history", "inbox-retry"}:
        data = json.load(sys.stdin)
        if not isinstance(data, dict):
            raise ValueError("Ожидался объект JSON на stdin.")
        if args.command == "inbox-history":
            return history_operation(root, data)
        if not isinstance(data.get("actions"), list) or not all(isinstance(a, dict) for a in data["actions"]):
            raise ValueError("Нужен список действий.")
        return Batch(root).retry(data.get("id", ""), data["actions"])
    if args.command == "inbox-archive":
        return archive_inbox(root, apply=args.apply, limit=args.limit)
    if args.command == "inbox-text":
        raw = sys.stdin.buffer.read(MAX_TEXT_BYTES + 1)
        if len(raw) > MAX_TEXT_BYTES:
            raise ValueError("Максимальный размер текста — 1 МиБ.")
        return Capture(root).save_text(raw.decode("utf-8"), args.title, request_id=args.request_id)
    if args.command == "inbox-file":
        return import_file(root, args.file, allow_inbox=True)
    if args.command in {"inbox-new", "inbox-rules", "inbox-rule", "inbox-triage", "inbox-apply", "inbox-resolve"}:

        if args.command == "inbox-rules":
            rules = Routing(root).rules()
            return brief.page((r for r in rules if not args.direction or r["direction"] == args.direction),
                              args.limit, args.offset)
        if args.command in {"inbox-rule", "inbox-apply"} or (args.command == "inbox-triage" and args.ask):
            data = json.load(sys.stdin)
            if not isinstance(data, dict):
                raise ValueError("Ожидался объект JSON на stdin.")
            if args.command == "inbox-rule":
                if args.allow_zero_without_data is not None:
                    data["allow_zero_without_data"] = args.allow_zero_without_data
                return Routing(root).save_rule(data)
            if args.command == "inbox-triage":
                return CardQuestions(root).ask(data)
            if "card_question" in data:
                return CardQuestions(root).apply(data)
            return Batch(root).apply(data)
        batch = Batch(root)
        if args.command == "inbox-resolve":
            if args.id.startswith("card-"):
                if not args.owner_confirmed:
                    raise ValueError("Передайте только явный ответ владельца с --owner-confirmed.")
                return CardQuestions(root).owner(dict(id=args.id, action="answer", revision=args.revision,
                                                      clarification=args.clarification))
            return batch.resolve(args.id, args.clarification, revision=args.revision)
        if args.command == "inbox-triage" and args.resolved:
            return brief.page(CardQuestions(root).items(resolved=True), args.limit, args.offset)
        rows = batch.pending() if args.command == "inbox-new" else batch.triage()
        return brief.page(rows, args.limit, args.offset)
    if args.command == "inbox":
        return brief.page(Inbox(root).list_items(), args.limit, args.offset)
    if args.command == "inbox-read":
        return excerpt_page(root, Inbox(root).preview(args.path, args.start, args.limit), args.column)
    if args.command == "original":
        inbox = Inbox(root)
        read = inbox.remaining if args.remaining else inbox.original
        return excerpt_page(root, read(args.source_id, args.start, args.limit), args.column)
    if args.command == "inbox-process":
        person = {"id": args.person} if args.person else {"name": args.new_person, "new": True}
        if args.person_key or args.person_alias:
            if not args.new_person:
                raise ValueError("Ключ и дополнительные имена применяются при создании человека.")
            if args.person_key:
                person["key"] = args.person_key
            if args.person_alias:
                person["aliases"] = args.person_alias
        facts = [{"kind": kind, "direction": direction, "visibility": visibility, "line": int(line), "text": quote}
                 for kind, direction, visibility, line, quote in args.fact]
        request = {"path": args.path, "revision": args.revision, "person": person, "facts": facts}
        if args.remaining is not None:
            request["remaining"] = args.remaining
        return Inbox(root).process(request)
    if args.command == "people":
        return list_people(
            root,
            match=args.match,
            direction_id=args.direction,
            team_id=getattr(args, "team_id", None),
            subtree=bool(getattr(args, "subtree", False)),
            placement=getattr(args, "placement", None),
            status=getattr(args, "status", "active"),
            leads_only=bool(getattr(args, "leads_only", False)),
            limit=args.limit,
            offset=args.offset,
        )
    if args.command == "evidence":
        return Inbox(root).fact_evidence(args.id, args.fact_id, args.personal)
    if args.command == "person-correct":
        updated = People(root).correct({"id": args.id, "factId": args.fact_id, "revision": args.revision,
                                        "text": args.text, "personal": args.personal})
        return {key: updated[key] for key in ("id", "name", "path", "revision")}
    person_id = args.id or getattr(args, "id_flag", None)
    if not person_id:
        raise ValueError("Укажите ID человека (позиционно или через --id).")
    card = People(root).detail(person_id, personal=args.personal)
    selected_facts = (f for f in card["facts"] if not args.direction or f["direction"] == args.direction)
    page = brief.page(selected_facts, args.limit, args.offset)
    card["sharedSummary"] = People.shared_summary(page["items"])
    displayed = []
    for fact in page["items"]:
        item = dict(fact)
        if not args.history:
            item.pop("history", None)
        brief.clip_fields(item, ("text", "quote"))
        displayed.append(item)
    return {**card, "facts": displayed, "total": page["total"], "truncated": page["truncated"]}
