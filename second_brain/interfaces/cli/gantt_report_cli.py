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
    parser.add_argument("--metric-month", help="месяц измерения ГГГГ-ММ независимо от срока КР")
    parser.add_argument("--legacy", action="store_true", help="совместимость с прежними ячейками сделано/план")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--fragments", metavar="JSON", help="саммари и проблемы целей, список с основаниями или - для stdin")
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


def _small_reading(reading: Row | None) -> Row | None:
    if not reading:
        return None
    fields = ("value", "date", "displayNote", "numerator", "denominator")
    return {k: reading[k] for k in fields if k in reading and reading[k] is not None}


def _small_trend_point(point: Row) -> Row:
    fields = ("month", "value", "date", "met", "displayNote", "unavailable")
    return {k: point[k] for k in fields if k in point and point[k] is not None}


def _small_metric(metric: Row) -> Row:
    keys = ("id", "resultId", "title", "shortLabel", "kind", "operator", "unit", "target", "acceptedOn",
            "period", "mode", "status", "window", "ratio", "proportional", "met", "confirmedMet", "confirmedWindow")
    out: Row = {k: metric[k] for k in keys if metric.get(k) is not None}
    out["measurement"] = _small_reading(metric.get("measurement"))
    if "trend" in metric and metric["trend"] is not None:
        out["trend"] = [_small_trend_point(p) for p in metric["trend"]]
    return out


def _small_month_series(series: list[Row]) -> list[Row]:
    crit_keys = ("id", "title", "shortLabel", "kind", "unit", "operator", "target", "baseTarget",
                 "hasMonthOverride", "weight", "ratio", "proportional", "state", "met", "score", "acceptedOn")
    out: list[Row] = []
    for entry in series:
        criteria: list[Row] = []
        for crit in entry.get("criteria") or ():
            item: Row = {k: crit[k] for k in crit_keys if k in crit}
            if "measurement" in crit:
                item["measurement"] = _small_reading(crit["measurement"])
            if "resolution" in crit:
                res = crit["resolution"]
                item["resolution"] = {k: res[k] for k in ("status", "date") if k in res} if res else None
            criteria.append(item)
        row: Row = {k: entry[k] for k in ("month", "state", "monthScore", "closed", "needsReview") if k in entry}
        row["criteria"] = criteria
        out.append(row)
    return out


def _small_row(row: Row) -> Row:
    # Do not backfill readiness or acceptance into snapshots predating those fields.
    fields: tuple[str, ...] = ("id", "title", "status", "krKind", "layoutBand", "weight",
                               "readiness", "hasEstimates", "readinessBasis", "awaitingAcceptance", "outcome")
    fields += ("workReadiness", "workEstimated", "composition", "deliveryMonth", "deliveryStatus", "planned", "closedMonths")
    brief = {key: row[key] for key in fields if key in row}
    for key in ("summary", "escalation"):
        if key in row:
            brief[key] = {k: v for k, v in row[key].items() if k != "sources"}
    if row.get("outcome") and "workReadiness" in row:
        brief["outcome"] = {k: v for k, v in row["outcome"].items()
                            if k not in ("sources", "proposalSources", "customerDecision", "history")}
    if "monthSeries" in row and row["monthSeries"] is not None:
        brief["monthSeries"] = _small_month_series(row["monthSeries"])
    if "quarterMetrics" in row and row["quarterMetrics"] is not None:
        brief["quarterMetrics"] = [_small_metric(m) for m in row["quarterMetrics"]]
    return {**brief, "metrics": [_small_metric(metric) for metric in row.get("metrics", ())]}


def _small_result(result: Row) -> Row:
    if "cells" not in result:
        return _small_row(result)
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
    decisions = data.get("decisions", [])
    objective = getattr(args, "objective", None)
    if objective is not None:
        goals = [g for g in goals if g["id"] == objective]
        transfers = [t for t in transfers if t["ownerKey"] == "objective/" + objective
                     or t.get("objectiveId") == objective]
        decisions = [d for d in decisions if d["objectiveId"] == objective]
        if not (goals or transfers or decisions):
            raise ValueError("Цель не найдена в отчёте.")
    if args.result is not None:
        transfers = [t for t in transfers if t["ownerKey"] == "result/" + args.result]
        goals = [{**g, "results": [r for r in g["results"] if r["id"] == args.result]} for g in goals]
        goals = [g for g in goals if g["results"]]
        decisions = [d for d in decisions if d.get("resultId") == args.result or args.result in d.get("resultIds", [])]
        if not (goals or transfers or decisions):
            raise ValueError("КР не найден в отчёте.")
    # Each goal without results occupies one slot. Page ancillary lists too, so
    # large snapshot histories cannot make even a one-row MCP request unreadable.
    slots = [(g["id"], r["id"] if r else None) for g in goals for r in (g["results"] or [None])]
    snapshots = data["snapshots"]
    total = max(len(slots), len(transfers), len(snapshots), len(decisions))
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
    if "decisions" in data:
        page = decisions[args.offset:stop]
        if not args.full:
            page = [{k: v for k, v in d.items() if k != "sources"} for d in page]
        data = {**data, "decisions": page, "decisionsTotal": len(decisions)}
    return {**data, "objectives": objectives, "resultsTotal": sum(len(g["results"]) for g in goals),
            "rowsTotal": len(slots), "nextOffset": stop if stop < total else None,
            "transfers": transfers[args.offset:stop], "transfersTotal": len(transfers),
            "snapshotsTotal": len(snapshots), "snapshots": snapshots[args.offset:stop]}


def run(root: Path, args: Namespace) -> Row:
    service = GanttReport(root, legacy=args.legacy, metric_month=args.metric_month)
    if args.snapshot and args.metric_month is not None:
        raise ValueError("Снимок сохраняет исходный период измерения.")
    if args.save or args.cells is not None or args.fragments is not None:
        if not args.revision or not args.as_of or args.result is not None or args.objective is not None:
            raise ValueError("Для записи укажите --as-of и --revision без фильтров --result и --objective.")
        if args.save:
            data = service.save(args.plan_id, args.as_of, args.revision)
        else:
            raw = args.cells if args.fragments is None else args.fragments
            changes = json.loads(sys.stdin.read() if raw == "-" else raw)
            write = service.edit if args.fragments is None else service.brief
            data = write(args.plan_id, args.as_of, args.revision, changes, actor="ai")
    else:
        if args.revision is not None:
            raise ValueError("Для чтения не требуется --revision.")
        data = service.view(args.plan_id, args.as_of, snapshot_id=args.snapshot)
    return report_page(data, args)
