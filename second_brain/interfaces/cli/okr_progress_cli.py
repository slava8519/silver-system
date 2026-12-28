"""Compact CLI for the readiness of work and the arithmetic of a period plan."""

from __future__ import annotations

from types import SimpleNamespace
import json
from pathlib import Path
from argparse import ArgumentParser, Namespace, _SubParsersAction
from typing import Any
from ...okr import api as okr

from ...core import api as brief
from ...planning.api import plan_edit
from ...vault import api as vault
from .plan_changes import preview_options


def _page_arguments(command: ArgumentParser) -> None:
    command.add_argument("--limit", type=brief.result_limit, default=brief.DEFAULT_LIMIT)
    command.add_argument("--offset", type=brief.offset, default=0)


def add_commands(commands: _SubParsersAction[ArgumentParser]) -> None:
    weight = commands.add_parser("okr-weight", help="указать вес КР в цели или работы в КР")
    weight.add_argument("result")
    weight.add_argument("--task")
    amount = weight.add_mutually_exclusive_group(required=True)
    amount.add_argument("--value")
    amount.add_argument("--clear", action="store_true")
    weight.add_argument("--revision", required=True)
    preview_options(weight)
    ready = commands.add_parser("task-readiness", help="прочитать историю или записать готовность работы")
    ready.add_argument("task")
    for field in ("value", "date", "revision", "reason", "source", "quote"):
        ready.add_argument("--" + field)
    ready.add_argument("--sources", help="JSON-список ссылок [{path, line, quote, ...}]")
    ready.add_argument("--work-event-id", help="явный ID события работы в карточке")
    ready.add_argument("--line", type=int)
    ready.add_argument("--kind", choices=("fact", "estimate"))
    ready.add_argument("--count", type=int, nargs=2, metavar=("DONE", "TOTAL"),
                       help="подтвердить фактический процент счётчиком из цитаты")
    ready.add_argument("--actor", choices=("ai", "manual"))
    ready.add_argument("--owner-confirmed", action="store_true")
    _page_arguments(ready)
    plan = commands.add_parser("plan-readiness", help="показать сохранённую готовность работ плана и строки для сверки")
    plan.add_argument("plan", nargs="?")
    plan.add_argument("--plan-id", "--plan", dest="plan_flag", metavar="ID", help="ID плана (если не указан — единственный активный)")
    plan.add_argument("--review-on", metavar="ГГГГ-ММ-ДД", help="проверить просроченный прогноз и ноль спустя неделю от начала")
    plan.add_argument("--candidates", action="store_true", help="показать только строки с признаками для сверки")
    _page_arguments(plan)
    progress = commands.add_parser("okr-progress", help="проверить готовность и вклады по плану, цели или КР")
    progress.add_argument("plan", nargs="?")
    progress.add_argument("--plan-id", "--plan", dest="plan_flag", metavar="ID", help="ID плана (если не указан — единственный активный)")
    scope = progress.add_mutually_exclusive_group()
    scope.add_argument("--objective")
    scope.add_argument("--result")
    progress.add_argument("--details", choices=("work", "criteria", "calculation"),
                          help="связи работ, критерии или весь расчёт по уровням")
    progress.add_argument("--match", help="полное название плана вместо ID для --details calculation")
    progress.add_argument("--as-of", metavar="YYYY-MM-DD", help="дата среза замеров ГГГГ-ММ-ДД")
    _page_arguments(progress)
    progress.set_defaults(limit=None)
    for command in (weight, ready, progress, plan):
        command.set_defaults(okr_progress=True)


def _readiness(row: dict[str, Any]) -> dict[str, Any] | None:
    if row is None:
        return None
    result = dict(row)
    brief.clip_fields(result, ("reason",))
    if row["source"]:
        result["source"] = {k: row["source"][k] for k in ("path", "line", "unavailable") if k in row["source"]}
    if isinstance(row.get("sources"), list):
        result["sources"] = [
            {k: src[k] for k in ("path", "line", "unavailable") if k in src}
            for src in row["sources"]
            if isinstance(src, dict)
        ]
    return result


def _short_card(row: dict[str, Any]) -> dict[str, Any]:
    result = dict(row)
    brief.clip_fields(result, ("title",))
    return result


def progress_page(service: okr.Progress, args: Namespace | SimpleNamespace) -> dict[str, Any]:
    details = getattr(args, "details", None)
    limit = args.limit if args.limit is not None else (20 if details else brief.DEFAULT_LIMIT)
    return okr.progress_page(service.results, args.plan, match=getattr(args, "match", None),
                             objective_id=args.objective, result_id=args.result, details=details,
                             limit=limit, offset=args.offset, as_of=getattr(args, "as_of", None))


def run(root: Path, args: Namespace) -> dict[str, Any]:
    if args.command == "plan-readiness":
        from ...planning.api import plan_readiness, resolve_active_plan_id
        plan_id = resolve_active_plan_id(root, args.plan or getattr(args, "plan_flag", None))
        return plan_readiness(root, plan_id, limit=args.limit, offset=args.offset,
                              review_on=args.review_on, candidates=args.candidates)
    service = okr.Progress(root)
    if args.command == "okr-progress":
        from ...planning.api import resolve_active_plan_id
        flag = getattr(args, "plan_flag", None)
        if any(value is not None and not value.strip() for value in (args.plan, flag)):
            raise ValueError("Укажите непустой ID плана.")
        if args.plan is not None and flag is not None and args.plan != flag:
            raise ValueError("Укажите один ID плана.")
        args.plan = args.plan or flag
        if getattr(args, "match", None) is None:
            args.plan = resolve_active_plan_id(root, args.plan)
        return progress_page(service, args)
    if args.command == "okr-weight":
        return plan_edit(root, "weight", args.result, args.revision, task_id=args.task, weight=args.value,
                         preview=args.preview, token=args.token)
    if args.value is None:
        if any(getattr(args, key) is not None for key in ("date", "revision", "kind", "actor", "reason", "source",
                                                         "sources", "work_event_id", "line", "quote", "count")) or args.owner_confirmed:
            raise ValueError("Для изменения готовности укажите --value.")
        page = service.readiness(args.task, limit=args.limit, offset=args.offset)
        return {**_short_card(page), "readiness": _readiness(page["readiness"]),
                "items": [_readiness(row) for row in page["items"]]}
    parsed_sources: list[Any] | None = None
    if args.sources is not None:
        if args.source is not None or args.line is not None or args.quote is not None:
            raise ValueError("Укажите либо --source и --line, либо --sources.")
        try:
            loaded = json.loads(args.sources)
        except ValueError as error:
            raise ValueError("Для --sources передайте JSON-список ссылок.") from error
        if not isinstance(loaded, list) or not all(isinstance(item, dict) for item in loaded):
            raise ValueError("Для --sources передайте JSON-список ссылок.")
        parsed_sources = loaded
    if (args.source is None) != (args.line is None) or (args.quote is not None and args.source is None):
        raise ValueError("Для основания укажите --source и --line вместе.")
    source = None
    if args.source is not None:
        source = {"path": args.source, "line": args.line}
        if args.quote is not None:
            source["quote"] = args.quote
    result = vault.task_readiness(root, args.task, value=args.value, date=args.date, kind=args.kind,
                                  revision=args.revision, actor=args.actor or "ai", reason=args.reason,
                                  source=source, sources=parsed_sources, work_event_id=args.work_event_id,
                                  owner_confirmed=args.owner_confirmed, count=args.count, interface="cli")
    out: dict[str, Any] = {**_short_card(result), "readiness": _readiness(result["readiness"])}
    if "operation" in result:
        out["operation"] = result["operation"]
    return out
