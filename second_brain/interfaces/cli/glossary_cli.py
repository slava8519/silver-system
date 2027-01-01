"""CLI subcommands for glossary (`glossary` and `personalization glossary`)."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from ...vault import api as vault_api
from .stdin_json import DEFAULT_FIELDS_HINT as _DEFAULT_FIELDS_HINT, read_stdin_json_object

_ACTIONS = ("lookup", "search", "preview", "propose", "receipt", "check", "migrate-v1", "triage-stage", "reject-proposed")
_SCOPE_CHOICES = ("vault", "direction", "project")
_STATUS_CHOICES = ("active", "proposed", "archived", "all")
_VISIBILITY_CHOICES = ("inbox", "backlog", "all")
_ORIGIN_CHOICES = ("owner_entry", "owner_direct", "agent_proposal", "agent_intake", "legacy_migration", "all")
_TRIAGE_MAX_STDIN_BYTES = 262144

_EPILOGS: dict[str, str] = {
    "lookup": (
        "Stdin JSON (1 line):\n"
        '{"terms":["Release Gate"],"directionId":"ID","projectId":"ID","includeProposed":true}'
    ),
    "search": (
        "Filter options (all optional):\n"
        '{"query":"gate","scope":"vault","status":"active","limit":25,"offset":0}'
    ),
    "preview": (
        "Stdin JSON (1 line):\n"
        '{"audience":"owner","change":{"action":"save_term","term":"Release Gate","aliases":["РГ"],"definition":"...","scope":"vault"}}'
    ),
    "propose": (
        "Stdin JSON (1 line):\n"
        '{"audience":"owner","revision":"<64-hex>","requestId":"<uuidv4>","change":{"action":"save_term","term":"Release Gate","definition":"...","scope":"vault"}}'
    ),
    "receipt": (
        "Stdin JSON (1 line):\n"
        '{"audience":"owner","requestId":"<uuidv4>"}'
    ),
    "check": "No stdin required:\n{}",
    "migrate-v1": "Flags (preview by default; confirm mutation with --apply):\n{}",
    "triage-stage": (
        "Stdin JSON (up to 256 KiB):\n"
        '{"audience":"owner","requestId":"<uuidv4>","operations":[{"action":"reject","proposedId":"<uuidv4>","proposedRevision":"<64-hex>","reasonCode":"single_source_noise","rationale":"..."}]}'
    ),
    "reject-proposed": (
        "Stdin JSON (up to 256 KiB; preview by default, apply:true requires opt-in):\n"
        '{"audience":"owner","apply":true,"requestId":"<uuidv4>","items":[{"proposedId":"<uuidv4>","proposedRevision":"<64-hex>","reasonCode":"duplicate_active","rationale":"..."}]}'
    ),
}

_SCHEMA_HINTS: dict[str, str] = {
    "lookup": (
        "provide --stdin JSON with required key {terms} (1..50 strings) and optional "
        "{directionId, projectId, includeProposed}, or use --term [--direction-id ID] "
        "[--project-id ID] [--include-proposed]"
    ),
    "search": (
        "optional flags: --query TEXT, --scope (vault|direction|project), --scope-id ID, "
        "--status (active|proposed|archived|all), --visibility (inbox|backlog|all), "
        "--min-sources INT, --max-sources INT, --older-than-days INT, --has-active-collision, "
        "--origin ..., --limit (1..100), --offset (>=0)"
    ),
    "preview": (
        "required keys {audience, change}; audience in (owner, third_party, unknown); "
        "change.action in (save_term, add_alias)"
    ),
    "propose": (
        "required keys {audience, revision, requestId, change}; audience in "
        "(owner, third_party, unknown); revision=<64-hex>; requestId=uuidv4; "
        "change.action in (save_term, add_alias)"
    ),
    "receipt": (
        "provide --stdin JSON with required keys {audience, requestId} "
        "(requestId=uuidv4) or --request-id <uuidv4>"
    ),
    "check": "glossary check accepts no input payload",
    "migrate-v1": (
        "default runs read-only preview; --apply requires --backup-dir DIR; "
        "--rollback DIR cannot be combined with --apply or --backup-dir"
    ),
    "triage-stage": (
        "requires --draft-id ID --generation N --stdin JSON with {audience, requestId, operations[]} "
        "(1..200 ops, action in reject|defer|merge_alias|approve)"
    ),
    "reject-proposed": (
        "requires --stdin JSON with {audience, items[]} and optional {apply, dryRun, requestId}; "
        "requires owner opt-in allowAgentRejectProposed=true"
    ),
}

_SCOPE_HINT = (
    "scope must be vault (without scopeId), direction (with verified direction scopeId), "
    "or project (with verified project scopeId)"
)


def _lookup_payload(args: argparse.Namespace) -> dict[str, Any]:
    use_stdin = bool(getattr(args, "stdin", False))
    terms = getattr(args, "terms", None)
    direction_id = getattr(args, "direction_id", None)
    project_id = getattr(args, "project_id", None)
    include_proposed = bool(getattr(args, "include_proposed", False))
    if use_stdin:
        if terms or direction_id is not None or project_id is not None or include_proposed:
            raise ValueError("invalid_fields")
        return read_stdin_json_object()
    if not terms:
        raise ValueError("invalid_fields")
    payload: dict[str, Any] = {"terms": list(terms)}
    if direction_id is not None:
        payload["directionId"] = direction_id
    if project_id is not None:
        payload["projectId"] = project_id
    if include_proposed:
        payload["includeProposed"] = True
    return payload


def _search_payload(args: argparse.Namespace) -> dict[str, Any]:
    limit = getattr(args, "limit", 25)
    offset = getattr(args, "offset", 0)
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("invalid_fields")
    if type(offset) is not int or offset < 0:
        raise ValueError("invalid_fields")
    scope = getattr(args, "scope", None)
    scope_id = getattr(args, "scope_id", None)
    if scope == "vault" and scope_id is not None:
        raise ValueError("invalid_scope")
    if scope in ("direction", "project") and not scope_id:
        raise ValueError("invalid_scope")
    if scope is None and scope_id is not None:
        raise ValueError("invalid_fields")
    payload: dict[str, Any] = {"limit": limit, "offset": offset}
    if getattr(args, "query", None) is not None:
        payload["query"] = args.query
    if scope is not None:
        payload["scope"] = scope
    if scope_id is not None:
        payload["scopeId"] = scope_id
    if getattr(args, "status", None) is not None:
        payload["status"] = args.status
    if getattr(args, "visibility", None) is not None:
        payload["visibility"] = args.visibility
    if getattr(args, "min_sources", None) is not None:
        payload["minSources"] = args.min_sources
    if getattr(args, "max_sources", None) is not None:
        payload["maxSources"] = args.max_sources
    if getattr(args, "older_than_days", None) is not None:
        payload["olderThanDays"] = args.older_than_days
    if getattr(args, "has_active_collision", False):
        payload["hasActiveCollision"] = True
    if getattr(args, "origin", None) is not None:
        payload["origin"] = args.origin
    return payload


def add_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register `glossary` subcommands onto a parent subparser action."""
    glossary_parser = commands.add_parser(
        "glossary",
        help="поиск, предложения и проверка словаря терминов",
        allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = glossary_parser.add_subparsers(dest="glossary_action", required=True)

    lookup = sub.add_parser(
        "lookup",
        help="пакетный поиск терминов и алиасов по области",
        allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=_EPILOGS["lookup"],
    )
    lookup.add_argument("--stdin", action="store_true", help="прочитать JSON-запрос из stdin")
    lookup.add_argument("--term", dest="terms", action="append", metavar="TERM", help="термин для поиска (повторяемый)")
    lookup.add_argument("--direction-id", metavar="ID", help="ID направления")
    lookup.add_argument("--project-id", metavar="ID", help="ID проекта")
    lookup.add_argument("--include-proposed", action="store_true", help="включать кандидатов со статусом proposed")

    search = sub.add_parser(
        "search",
        help="поиск и просмотр записей словаря",
        allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=_EPILOGS["search"],
    )
    search.add_argument("--query", metavar="TEXT", help="подстрока для поиска")
    search.add_argument("--scope", choices=_SCOPE_CHOICES, help="фильтр по области")
    search.add_argument("--scope-id", metavar="ID", help="ID направления или проекта")
    search.add_argument("--status", choices=_STATUS_CHOICES, default="active", help="фильтр по статусу")
    search.add_argument("--visibility", choices=_VISIBILITY_CHOICES, default=None, help="фильтр по видимости (inbox|backlog|all)")
    search.add_argument("--min-sources", type=int, default=None, help="минимальное число уникальных источников")
    search.add_argument("--max-sources", type=int, default=None, help="максимальное число уникальных источников")
    search.add_argument("--older-than-days", type=int, default=None, help="старше указанного числа дней по lastSeenAt")
    search.add_argument("--has-active-collision", action="store_true", help="только записи с коллизией с активным словарём")
    search.add_argument("--origin", choices=_ORIGIN_CHOICES, default=None, help="фильтр по происхождению")
    search.add_argument("--limit", type=int, default=25, help="размер страницы (1–100)")
    search.add_argument("--offset", type=int, default=0, help="смещение (>=0)")

    for action, help_text in (
        ("preview", "проверить предложение термина или алиаса перед отправкой"),
        ("propose", "передать предложение термина или алиаса владельцу"),
    ):
        cmd = sub.add_parser(
            action,
            help=help_text,
            allow_abbrev=False,
            formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog=_EPILOGS[action],
        )
        cmd.add_argument("--stdin", action="store_true", required=True, help="прочитать один JSON-объект из stdin")

    receipt = sub.add_parser(
        "receipt",
        help="сверить квитанцию предложения по requestId",
        allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=_EPILOGS["receipt"],
    )
    receipt_src = receipt.add_mutually_exclusive_group(required=True)
    receipt_src.add_argument("--stdin", action="store_true", help="прочитать JSON с audience и requestId из stdin")
    receipt_src.add_argument("--request-id", metavar="UUIDv4", help="идентификатор запроса UUIDv4")

    sub.add_parser(
        "check",
        help="проверить целостность словаря без выдачи содержимого",
        allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=_EPILOGS["check"],
    )

    migrate = sub.add_parser(
        "migrate-v1",
        help="проверить или выполнить миграцию словаря P5 v1 в v2",
        allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=_EPILOGS["migrate-v1"],
    )
    migrate.add_argument("--apply", action="store_true", help="применить миграцию после создания резервной копии")
    migrate.add_argument("--backup-dir", metavar="DIR", help="каталог вне хранилища для резервной копии")
    migrate.add_argument("--rollback", metavar="DIR", help="откатить миграцию по резервной копии")

    triage_stage = sub.add_parser(
        "triage-stage",
        help="добавить пакет операций в транзакционный черновик glossary-triage",
        allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=_EPILOGS["triage-stage"],
    )
    triage_stage.add_argument("--draft-id", required=True, metavar="DRAFT_ID", help="идентификатор черновика glossary-triage")
    triage_stage.add_argument("--generation", required=True, type=int, help="ожидаемое текущее поколение черновика")
    triage_stage.add_argument("--stdin", action="store_true", required=True, help="прочитать JSON-пакет операций из stdin (до 256 КиБ)")

    reject_cmd = sub.add_parser(
        "reject-proposed",
        help="отклонить proposed-шум словаря в архив при включённом opt-in владельца",
        allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=_EPILOGS["reject-proposed"],
    )
    reject_cmd.add_argument("--stdin", action="store_true", required=True, help="прочитать JSON-пакет из stdin (до 256 КиБ)")


def _migrate_v1(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    apply_flag = bool(getattr(args, "apply", False))
    backup_dir = getattr(args, "backup_dir", None)
    rollback_dir = getattr(args, "rollback", None)
    if rollback_dir is not None:
        if not rollback_dir or apply_flag or backup_dir is not None:
            raise ValueError("invalid_fields")
        return vault_api.glossary_migrate_v1_rollback(root, backup_dir=Path(rollback_dir))
    if apply_flag:
        if not backup_dir:
            raise ValueError("invalid_fields")
        return vault_api.glossary_migrate_v1_apply(root, backup_dir=Path(backup_dir))
    if backup_dir is not None:
        raise ValueError("invalid_fields")
    return vault_api.glossary_migrate_v1_preview(root)


def run(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    """Execute a `glossary` CLI subcommand."""
    action = getattr(args, "glossary_action", None)
    try:
        if action not in _ACTIONS:
            raise ValueError("invalid_fields")
        if action == "lookup":
            return vault_api.glossary_lookup(root, _lookup_payload(args))
        if action == "search":
            return vault_api.glossary_search(root, _search_payload(args))
        if action == "preview":
            if not getattr(args, "stdin", False):
                raise ValueError("invalid_fields")
            return vault_api.glossary_preview(root, read_stdin_json_object())
        if action == "propose":
            if not getattr(args, "stdin", False):
                raise ValueError("invalid_fields")
            return vault_api.glossary_propose(root, read_stdin_json_object(), channel="cli")
        if action == "receipt":
            if getattr(args, "stdin", False):
                data = read_stdin_json_object()
            elif getattr(args, "request_id", None) is not None:
                data = {"audience": "owner", "requestId": args.request_id}
            else:
                raise ValueError("invalid_fields")
            return vault_api.glossary_receipt(root, data)
        if action == "check":
            return vault_api.glossary_check(root)
        if action == "triage-stage":
            if not getattr(args, "stdin", False):
                raise ValueError("invalid_fields")
            return vault_api.stage_glossary_triage_draft(
                root,
                draft_id=args.draft_id,
                generation=args.generation,
                payload=read_stdin_json_object(max_bytes=_TRIAGE_MAX_STDIN_BYTES),
            )
        if action == "reject-proposed":
            if not getattr(args, "stdin", False):
                raise ValueError("invalid_fields")
            return vault_api.glossary_reject_proposed(
                root,
                read_stdin_json_object(max_bytes=_TRIAGE_MAX_STDIN_BYTES),
            )
        return _migrate_v1(root, args)
    except ValueError as exc:
        code = str(exc).split(":", 1)[0].strip()
        if code == "invalid_fields":
            hint = _SCHEMA_HINTS.get(str(action), _DEFAULT_FIELDS_HINT)
            raise ValueError(f"invalid_fields: {hint}") from None
        if code == "invalid_scope":
            raise ValueError(f"invalid_scope: {_SCOPE_HINT}") from None
        raise
