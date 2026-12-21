"""CLI subcommands for transactional drafts (Stage 1A.3)."""

from __future__ import annotations

from argparse import ArgumentParser, ArgumentTypeError, Namespace
from pathlib import Path
import sqlite3
import sys
from typing import Any, Callable

from ...core import api as core
from ...vault import api as vault


def _diff_limit(value: Any) -> int:
    size = int(value)
    if not 1 <= size <= 65536:
        raise ArgumentTypeError("Размер фрагмента diff должен быть от 1 до 65536 байт.")
    return size


def _non_negative_int(value: Any) -> int:
    parsed = int(value)
    if parsed < 0:
        raise ArgumentTypeError("Числовой параметр не может быть отрицательным.")
    return parsed


def _call_vault_draft(fn: Callable[..., dict[str, Any]], *f_args: Any, **f_kwargs: Any) -> dict[str, Any]:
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


def add_commands(command: Callable[[str, str], ArgumentParser]) -> None:
    """Register `draft` CLI subcommands onto the vault parser builder."""
    draft = command("draft", "управление транзакционными черновиками")
    sub = draft.add_subparsers(dest="draft_action", required=True)

    d_create = sub.add_parser("create", help="создать пустой черновик (поколение 0)", allow_abbrev=False)
    d_create.add_argument("--scenario", required=True, help="сценарий черновика (например, weekly-review)")
    d_create.add_argument("--intent", default="", help="короткое безопасное описание намерения")
    d_create.add_argument("--approval-mode", choices=("owner_review", "interactive"), default=None,
                          help="режим подтверждения (по умолчанию owner_review)")

    d_list = sub.add_parser("list", help="показать список черновиков", allow_abbrev=False)
    d_list.add_argument("--status", choices=("open", "validated", "conflicted", "committing", "committed", "discarded"),
                        default=None, help="фильтр по состоянию")
    d_list.add_argument("--kind", default=None, help="фильтр по виду сценария")
    d_list.add_argument("--limit", type=core.result_limit, default=20, help="число черновиков (1–100)")
    d_list.add_argument("--offset", type=core.offset, default=0, help="сколько черновиков пропустить")

    d_show = sub.add_parser("show", help="показать состояние и сводку черновика", allow_abbrev=False)
    d_show.add_argument("draft_id")
    d_show.add_argument("--generation", type=_non_negative_int, default=None, help="номер поколения")

    d_diff = sub.add_parser("diff", help="показать сравнение и конфликты черновика без записи", allow_abbrev=False)
    d_diff.add_argument("draft_id")
    d_diff.add_argument("--generation", type=_non_negative_int, default=None, help="номер поколения")
    d_diff.add_argument("--limit", type=core.result_limit, default=20, help="число записей манифеста (1–100)")
    d_diff.add_argument("--offset", type=core.offset, default=0, help="смещение записей манифеста")
    d_diff.add_argument("--diff-limit", type=_diff_limit, default=16384, help="размер страницы diff в байтах UTF-8 (1–65536)")
    d_diff.add_argument("--diff-offset", type=core.offset, default=0, help="смещение в байтах diff")

    d_validate = sub.add_parser("validate", help="проверить поколение черновика", allow_abbrev=False)
    d_validate.add_argument("draft_id")
    d_validate.add_argument("--generation", type=_non_negative_int, default=None, help="номер поколения")
    d_validate.add_argument("--read-only", action="store_true", help="проверить без сохранения статуса в базе")

    d_commit = sub.add_parser("commit", help="применить подтверждённый черновик (только для режима interactive)", allow_abbrev=False)
    d_commit.add_argument("draft_id")
    d_commit.add_argument("--review-revision", required=True, help="актуальная ревизия просмотра reviewRevision")
    d_commit.add_argument("--request-id", required=True, help="устойчивый ключ запроса")
    d_commit.add_argument("--confirm", action="store_true", help="явное подтверждение после просмотра diff")

    d_discard = sub.add_parser("discard", help="отклонить и закрыть черновик", allow_abbrev=False)
    d_discard.add_argument("draft_id")
    d_discard.add_argument("--review-revision", required=True, help="актуальная ревизия просмотра reviewRevision")
    d_discard.add_argument("--reason", default="", help="причина отклонения")

    d_prune = sub.add_parser("prune", help="предпросмотр или очистка старых завершённых черновиков", allow_abbrev=False)
    d_prune.add_argument("--older-than", type=_non_negative_int, default=14, help="порог возраста в днях (по умолчанию 14)")
    d_prune.add_argument("--apply", metavar="PREVIEW_REV", default=None, help="применить очистку по previewRevision")

    d_resolve = sub.add_parser("resolve-item", help="отметить вопрос или предупреждение черновика как обработанное", allow_abbrev=False)
    d_resolve.add_argument("draft_id")
    d_resolve.add_argument("item_id")
    d_resolve.add_argument("--status", choices=("resolved", "dismissed"), default="resolved", help="новый статус пункта")


def run(root: Path, args: Namespace) -> dict[str, Any]:
    """Execute a `draft` CLI subcommand."""
    action = args.draft_action
    if action == "create":
        return _call_vault_draft(
            vault.create_draft,
            root,
            scenario=args.scenario,
            intent=args.intent,
            approval_mode=args.approval_mode,
            actor="manual",
            interface="cli",
        )
    if action == "list":
        return _call_vault_draft(
            vault.list_drafts,
            root,
            status=args.status,
            kind=args.kind,
            limit=args.limit,
            offset=args.offset,
            personal=False,
        )
    if action == "show":
        return _call_vault_draft(
            vault.show_draft,
            root,
            args.draft_id,
            generation=args.generation,
            personal=False,
        )
    if action == "diff":
        return _call_vault_draft(
            vault.diff_draft,
            root,
            args.draft_id,
            generation=args.generation,
            limit=args.limit,
            offset=args.offset,
            diff_limit=args.diff_limit,
            diff_offset=args.diff_offset,
            personal=False,
        )
    if action == "validate":
        return _call_vault_draft(
            vault.validate_draft,
            root,
            args.draft_id,
            args.generation,
            persist=not args.read_only,
            personal=False,
        )
    if action == "commit":
        result = _call_vault_draft(
            vault.commit_draft,
            root,
            args.draft_id,
            review_revision=args.review_revision,
            request_id=args.request_id,
            owner_session=None,
            interactive_confirmed=True,
            actor="manual",
            interface="cli",
        )
        _warn_pending_history(result)
        return result
    if action == "discard":
        return _call_vault_draft(
            vault.discard_draft,
            root,
            args.draft_id,
            review_revision=args.review_revision,
            reason=args.reason,
            actor="manual",
            interface="cli",
        )
    if action == "prune":
        return _call_vault_draft(
            vault.prune_drafts,
            root,
            older_than_days=args.older_than,
            apply_revision=args.apply,
        )
    if action == "resolve-item":
        return _call_vault_draft(
            vault.resolve_draft_item,
            root,
            args.draft_id,
            args.item_id,
            status=args.status,
        )
    raise ValueError(f"Неизвестная подкоманда draft: {action}.")
