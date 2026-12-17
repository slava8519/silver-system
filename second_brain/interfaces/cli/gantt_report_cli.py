"""Small default page of monthly Gantt reporting, with full evidence on request."""

from __future__ import annotations

from argparse import ArgumentParser, Namespace, _SubParsersAction
import json
from pathlib import Path
import sys
from typing import Any

from ...core import api as core
from ...planning.api import GanttReport

Row = dict[str, Any]


def add_command(commands: _SubParsersAction[ArgumentParser]) -> None:
    parser = commands.add_parser("gantt-report", help="помесячный отчёт по КР за календарный квартал")
    parser.add_argument("plan_id")
    parser.add_argument("--as-of", help="дата среза ГГГГ-ММ-ДД")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--cells", metavar="JSON", help="правки ИИ с источниками, список ячеек или - для stdin")
    action.add_argument("--save", action="store_true", help="сохранить неизменяемый снимок в Markdown")
    action.add_argument("--snapshot", metavar="ID", help="открыть сохранённый снимок")
    parser.add_argument("--revision", help="ревизия отчёта для записи")
    select = parser.add_mutually_exclusive_group()
    select.add_argument("--objective", metavar="ID", help="показать одну цель с её КР")
    select.add_argument("--result", metavar="ID", help="показать один КР")
    parser.add_argument("--full", action="store_true", help="весь текст, ссылки и список снимков без сокращений (с учётом страницы)")
    parser.add_argument("--limit", type=core.result_limit)
    parser.add_argument("--offset", type=core.offset, default=0)
    parser.set_defaults(planning=True)


def _small_metric(metric: Row) -> Row:
    reading = metric["measurement"]
    return {**{k: metric[k] for k in ("id", "resultId", "title", "kind", "operator", "unit", "target", "acceptedOn") if metric.get(k) is not None},
            "measurement": {k: reading[k] for k in ("value", "date")} if reading else None}


def _small_row(row: Row) -> Row:
    # Do not backfill readiness or acceptance into snapshots predating those fields.
    fields = ("id", "title", "readiness", "hasEstimates", "readinessBasis", "awaitingAcceptance", "outcome")
    return {**{key: row[key] for key in fields if key in row},
            "metrics": [_small_metric(metric) for metric in row["metrics"]]}


def _small_result(result: Row) -> Row:
    cells = []
    for cell in result["cells"]:
        copy = {key: cell[key] for key in ("month", "moves", "ongoing") if key in cell}
        for key in ("done", "plan"):
            part = cell[key]
            if part is None:
                continue
            text = part["text"]
            copy[key] = {"text": text[:240], "manual": part["manual"], "edited": part["edited"],
                         "truncated": len(text) > 240}
        cells.append(copy)
    return {**_small_row(result), "cells": cells}


def report_page(data: Row, args: Namespace) -> Row:
    goals = data["objectives"]
    transfers = data.get("transfers", [])
    objective = getattr(args, "objective", None)
    if objective is not None:
        goals = [g for g in goals if g["id"] == objective]
        transfers = [t for t in transfers if t["ownerKey"] == "objective/" + objective
                     or t.get("objectiveId") == objective]
        if not (goals or transfers):
            raise ValueError("Цель не найдена в отчёте.")
    if args.result is not None:
        transfers = [t for t in transfers if t["ownerKey"] == "result/" + args.result]
        goals = [{**g, "results": [r for r in g["results"] if r["id"] == args.result]} for g in goals]
        goals = [g for g in goals if g["results"]]
        if not (goals or transfers):
            raise ValueError("КР не найден в отчёте.")
    # Each goal without results occupies one slot. Page ancillary lists too, so
    # large snapshot histories cannot make even a one-row MCP request unreadable.
    slots = [(g["id"], r["id"] if r else None) for g in goals for r in (g["results"] or [None])]
    snapshots = data["snapshots"]
    total = max(len(slots), len(transfers), len(snapshots))
    stop = args.offset + (args.limit or (total if args.full else 3))
    selected = set(slots[args.offset:stop])
    objectives = []
    for goal in goals:
        members = [r for r in goal["results"] if (goal["id"], r["id"]) in selected]
        if not members and (goal["id"], None) not in selected:
            continue
        if args.full:
            objectives.append({**goal, "results": members})
        else:
            objectives.append({**_small_row(goal), "results": [_small_result(r) for r in members]})
    return {**data, "objectives": objectives, "resultsTotal": sum(len(g["results"]) for g in goals),
            "rowsTotal": len(slots), "nextOffset": stop if stop < total else None,
            "transfers": transfers[args.offset:stop], "transfersTotal": len(transfers),
            "snapshotsTotal": len(snapshots), "snapshots": snapshots[args.offset:stop]}


def run(root: Path, args: Namespace) -> Row:
    service = GanttReport(root)
    if args.save or args.cells is not None:
        if not args.revision or not args.as_of or args.result is not None or args.objective is not None:
            raise ValueError("Для записи укажите --as-of и --revision без фильтров --result и --objective.")
        if args.save:
            data = service.save(args.plan_id, args.as_of, args.revision)
        else:
            cells = json.loads(sys.stdin.read() if args.cells == "-" else args.cells)
            data = service.edit(args.plan_id, args.as_of, args.revision, cells, actor="ai")
    else:
        if args.revision is not None:
            raise ValueError("Для чтения не требуется --revision.")
        data = service.view(args.plan_id, args.as_of, snapshot_id=args.snapshot)
    return report_page(data, args)
