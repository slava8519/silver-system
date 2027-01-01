"""CLI subcommands for situational context skills (`personalization context`)."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from ...personalization import api as personalization_api
from ...vault import api as vault_api
from .stdin_json import DEFAULT_FIELDS_HINT as _DEFAULT_FIELDS_HINT, read_stdin_json_object


_APPLY_MAX_STDIN_BYTES = 262144
_MIGRATION_MAX_STDIN_BYTES = 524288

_EPILOGS: dict[str, str] = {
    "candidates": (
        "Stdin JSON (1 line):\n"
        '{"target":{"kind":"project","id":"ID"},"operation":"analyze","audience":"owner","purpose":"owner"}'
    ),
    "resolve": (
        "Stdin JSON (1 line; votes must be a dict/object {}, never array):\n"
        '{"target":{"kind":"project","id":"ID"},"operation":"analyze","audience":"owner","purpose":"owner","revision":"<64-hex>","votes":{}}'
    ),
    "verify": (
        "Stdin JSON (1 line; votes must be a dict/object {}, never array):\n"
        '{"target":{"kind":"project","id":"ID"},"operation":"analyze","audience":"owner","purpose":"owner","revision":"<64-hex>","votes":{}}'
    ),
    "preview": (
        "Stdin JSON (1 line):\n"
        '{"audience":"owner","change":{"action":"save_pair","skill":{"title":"Title","body":"Body"},"binding":{"target":{"kind":"project","id":"ID"},"operations":["analyze"],"match":"always"}}}'
    ),
    "propose": (
        "Stdin JSON (1 line):\n"
        '{"audience":"owner","revision":"<64-hex>","requestId":"<uuidv4>","change":{"action":"save_binding","binding":{"skillId":"<uuidv4>","target":{"kind":"project","id":"ID"},"operations":["analyze"],"match":"always"}}}'
    ),
    "lint": (
        "Stdin JSON (1 line):\n"
        '{"audience":"owner","change":{"action":"save_pair","skill":{"specVersion":"skill-spec/v2","title":"Title","body":"### Правила\\n1. ОБЯЗАТЕЛЬНО проверять статус."},"binding":{"target":{"kind":"project","id":"ID"},"operations":["analyze"],"match":"when","condition":"Когда...","whenNot":"Не применять..."}}}'
    ),
    "apply": (
        "Stdin JSON (1 line):\n"
        '{"audience":"owner","revision":"<64-hex>","requestId":"<uuidv4>","sessionContext":{"tainted":false,"source":"interactive_chat"},"change":{},"gateReport":{}}'
    ),
    "migration-stage": (
        "Stdin JSON (1 line):\n"
        '{"audience":"owner","requestId":"<uuidv4>","operations":[{"action":"migrate_skill","skillId":"<uuidv4>","skillRevision":"<64-hex>","skill":{},"gateReport":{},"rationale":"v2"}]}'
    ),
    "receipt": (
        "Stdin JSON (1 line):\n"
        '{"audience":"owner","requestId":"<uuidv4>"}'
    ),
    "check": "Stdin JSON (1 line):\n{}",
}

_INVALID_DECISIONS_HINT = (
    "votes must be a JSON object {bindingId: 'yes'|'no'|'unclear'} "
    "covering every candidate with match='when' (dict, never array)"
)

_SCHEMA_HINTS: dict[str, str] = {
    "candidates": (
        "required keys {target, operation, audience, purpose}; "
        "optional {withoutPersonalization, skipSkillIds, offset, revision}; "
        "operation in (analyze, answer, change, create, intake, prepare, report); "
        "audience in (owner, third_party, unknown); purpose in (owner, deliverable)"
    ),
    "resolve": (
        "required keys {target, operation, audience, purpose, revision, votes}; "
        "optional {withoutPersonalization, skipSkillIds}; "
        "votes must be a JSON object {bindingId: 'yes'|'no'|'unclear'}; "
        "operation in (analyze, answer, change, create, intake, prepare, report); "
        "audience in (owner, third_party, unknown); purpose in (owner, deliverable)"
    ),
    "verify": (
        "required keys {target, operation, audience, purpose, revision, votes}; "
        "optional {withoutPersonalization, skipSkillIds}; "
        "votes must be a JSON object {bindingId: 'yes'|'no'|'unclear'}; "
        "operation in (analyze, answer, change, create, intake, prepare, report); "
        "audience in (owner, third_party, unknown); purpose in (owner, deliverable)"
    ),
    "preview": (
        "required keys {audience, change} or {audience, lookup}; "
        "optional {withoutPersonalization}; "
        "audience in (owner, third_party, unknown); "
        "change.action in (save_skill, save_binding, save_pair); "
        "lookup={kind, id|title}"
    ),
    "propose": (
        "required keys {audience, change, revision, requestId}; "
        "optional {withoutPersonalization}; "
        "audience in (owner, third_party, unknown); "
        "change.action in (save_skill, save_binding, save_pair)"
    ),
    "lint": (
        "required keys {audience, change}; optional {withoutPersonalization}; "
        "change.action in (save_skill, save_binding, save_pair) conforming to skill-spec/v2"
    ),
    "apply": (
        "required keys {audience, revision, requestId, sessionContext, change}; "
        "gateReport required for save_skill|save_binding|save_pair; "
        "lifecycle change.action in (pause, resume, revoke, forget_proposal)"
    ),
    "migration-stage": (
        "requires --draft-id ID --generation N --stdin JSON with {audience, requestId, operations[]} "
        "(1..100 ops, action in migrate_skill|split_skill|migrate_proposal|disable_redundant)"
    ),
    "receipt": (
        "required keys {audience, requestId}; "
        "optional {withoutPersonalization}; "
        "audience in (owner, third_party, unknown); requestId=uuidv4"
    ),
    "check": "expected empty JSON object {}",
    "packs": (
        "packs list | packs preview/propose with --target-kind, optional --target-id/--source-key/--template-version, "
        "--coverage subtree|self, and exclusive --pack <id> or --skills <id1,id2>"
    ),
}


def _add_packs_target_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--target-kind", required=True, help="тип целевого объекта (vault, direction, project, ...)")
    parser.add_argument("--target-id", default=None, help="ID целевого объекта (для всех кроме vault)")
    parser.add_argument("--source-key", default=None, help="ключ источника MCP (только для target-kind=source)")
    parser.add_argument("--template-version", type=int, default=None, help="версия шаблона (только для target-kind=report_template)")
    parser.add_argument(
        "--coverage",
        choices=personalization_api.COVERAGE_VALUES,
        default="subtree",
        help="область действия привязок (по умолчанию subtree)",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--pack",
        dest="pack_id",
        default=None,
        help=f"ID стартового пакета ({', '.join(personalization_api.STARTER_PACK_IDS)})",
    )
    group.add_argument("--skills", default=None, help="список ID навыков из стартовых пакетов через запятую")


def _register_packs_subcommands(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    packs_parser = sub.add_parser(
        "packs",
        help="каталог, предпросмотр и предложение стартовых пакетов ситуативных навыков",
        allow_abbrev=False,
    )
    packs_sub = packs_parser.add_subparsers(dest="packs_action", required=True)
    list_cmd = packs_sub.add_parser("list", help="показать доступные стартовые пакеты и навыки", allow_abbrev=False)
    list_cmd.add_argument(
        "--lang",
        choices=personalization_api.STARTER_PACK_LANGUAGES,
        default=None,
        help="язык витрины пакетов (ru или en)",
    )
    prev_cmd = packs_sub.add_parser("preview", help="предпросмотр привязок и ёмкости очереди без записи", allow_abbrev=False)
    _add_packs_target_args(prev_cmd)
    prop_cmd = packs_sub.add_parser("propose", help="передать предложения стартового пакета в Proposals/ для веб-одобрения", allow_abbrev=False)
    _add_packs_target_args(prop_cmd)


def add_commands(actions: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register `personalization context` subcommands onto the personalization action parser."""
    context_parser = actions.add_parser(
        "context",
        help="подбор и проверка ситуативных навыков по цели",
        allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = context_parser.add_subparsers(dest="context_action", required=True)
    for action, help_text in (
        ("candidates", "получить кандидатов ситуативных навыков по цели"),
        ("resolve", "отобрать и выдать тексты ситуативных навыков"),
        ("verify", "повторно проверить выбранные ситуативные навыки без тел"),
        ("preview", "проверить предложение или ссылку на запись перед передачей"),
        ("propose", "передать предложение ситуативного навыка или привязки владельцу"),
        ("lint", "выполнить детерминированный линтер skill-spec/v2 (Layer 0) без записи"),
        ("apply", "применить проверенный гейтом навык (Variant B opt-in) или эскалировать в Inbox"),
        ("receipt", "сверить квитанцию предложения по requestId"),
        ("check", "проверить целостность ситуативных навыков без выдачи содержимого"),
    ):
        cmd = sub.add_parser(
            action,
            help=help_text,
            allow_abbrev=False,
            formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog=_EPILOGS[action],
        )
        cmd.add_argument("--stdin", action="store_true", required=True, help="прочитать один JSON-объект из stdin")
    mig_cmd = sub.add_parser(
        "migration-stage",
        help="добавить пакет операций миграции навыков (skill-spec/v2) в черновик skill-migration",
        allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=_EPILOGS["migration-stage"],
    )
    mig_cmd.add_argument("--draft-id", required=True, metavar="DRAFT_ID", help="идентификатор черновика skill-migration")
    mig_cmd.add_argument("--generation", required=True, type=int, help="ожидаемое текущее поколение черновика")
    mig_cmd.add_argument("--stdin", action="store_true", required=True, help="прочитать JSON-пакет операций из stdin (до 512 КиБ)")
    _register_packs_subcommands(sub)


def _run_packs(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    packs_action = getattr(args, "packs_action", None)
    if packs_action == "list":
        return vault_api.context_starter_packs(root, language=getattr(args, "lang", None))
    if packs_action not in ("preview", "propose"):
        raise ValueError("invalid_fields")
    raw_skills = getattr(args, "skills", None)
    skill_ids = [s.strip() for s in raw_skills.split(",")] if isinstance(raw_skills, str) else None
    kwargs: dict[str, Any] = {
        "target_kind": getattr(args, "target_kind", None),
        "target_id": getattr(args, "target_id", None),
        "source_key": getattr(args, "source_key", None),
        "template_version": getattr(args, "template_version", None),
        "coverage": getattr(args, "coverage", "subtree"),
        "pack_id": getattr(args, "pack_id", None),
        "skill_ids": skill_ids,
    }
    if packs_action == "preview":
        return vault_api.context_packs_preview(root, **kwargs)
    return vault_api.context_packs_propose(root, channel="cli", **kwargs)


def run(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    """Execute a `personalization context` CLI subcommand."""
    action = getattr(args, "context_action", None)
    try:
        if action == "packs":
            return _run_packs(root, args)
        if action == "migration-stage":
            if not getattr(args, "stdin", False):
                raise ValueError("invalid_fields")
            return vault_api.stage_skill_migration_draft(
                root,
                draft_id=args.draft_id,
                generation=args.generation,
                payload=read_stdin_json_object(max_bytes=_MIGRATION_MAX_STDIN_BYTES),
            )
        if (
            action not in ("candidates", "resolve", "verify", "preview", "propose", "lint", "apply", "receipt", "check")
            or not getattr(args, "stdin", False)
        ):
            raise ValueError("invalid_fields")
        max_bytes = _APPLY_MAX_STDIN_BYTES if action in ("lint", "apply") else 65536
        data = read_stdin_json_object(max_bytes=max_bytes)
        if action == "check":
            if data:
                raise ValueError("invalid_fields")
            return vault_api.context_check(root)
        if action == "candidates":
            return vault_api.context_candidates(root, data)
        if action == "resolve":
            return vault_api.context_resolve(root, data)
        if action == "verify":
            return vault_api.context_verify(root, data)
        if action == "preview":
            return vault_api.context_preview(root, data)
        if action == "propose":
            return vault_api.context_propose(root, data, channel="cli")
        if action == "lint":
            return vault_api.context_lint(root, data)
        if action == "apply":
            return vault_api.context_apply(root, data)
        return vault_api.context_receipt(root, data)
    except ValueError as exc:
        code = str(exc)
        if code == "queue_full":
            raise ValueError(
                f"queue_full: open proposals limit ({personalization_api.MAX_OPEN_PROPOSALS}) reached; "
                f"process Inbox or install directly in Web UI ({personalization_api.CONTEXT_WEB_SECTION_HASH})"
            ) from None
        if code == "invalid_decisions":
            raise ValueError(f"invalid_decisions: {_INVALID_DECISIONS_HINT}") from None
        if code == "invalid_fields":
            hint = _SCHEMA_HINTS.get(str(action), _DEFAULT_FIELDS_HINT)
            raise ValueError(f"invalid_fields: {hint}") from None
        raise
