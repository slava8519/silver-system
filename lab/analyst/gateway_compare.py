"""Offline comparison of two delivery-lab argument policies on the same calls.

The fixture supplies the trusted run ID via control.question. No response,
ground-truth label, or archived request is used to construct the rules. Splitting
by episode keeps adjacent pages together. The evaluation set measures transfer,
not blind diagnosis. A narrow follow-up is a distinct, unexecuted question and
does not count as a compatible request. This checks argument policies only.
It cannot establish source availability, cost, or successful diagnosis.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from itertools import permutations
from pathlib import Path
from typing import Any

from second_brain_gateway.defaults import VERSION, tool_limits
from second_brain_gateway.policy import Rule

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from lab.analyst import gateway_replay as baseline

Json = dict[str, Any]
Route = tuple[str, str]
Rules = dict[Route, tuple[Rule, ...]]
METRIC = ("metrics-lab", "query_prometheus")
LOG = ("logs-lab", "query_loki_logs")
CARD = ("second-brain", "record_get")
TRACE = ("traces-lab", "get_tempo_trace")
ENVIRONMENT = 'environment="shop-lab"'
OPERATIONS = {"master-api": "POST /orders", "courier": "POST /deliver", "assembly": "orders consume"}


def _log_templates(run_id: str) -> tuple[list[str], list[str]]:
    """One named service per read. An extended page additionally requires an exact run."""
    short: list[str] = []
    ordinary: list[str] = []
    run = f'run_id="{run_id}"'
    for service in baseline.OBSERVABILITY:
        label = f'service="{service}"'
        for fields in permutations((ENVIRONMENT, label)):
            ordinary.append("{" + ",".join(fields) + "}")
        for fields in permutations((ENVIRONMENT, run, label)):
            short.append("{" + ",".join(fields) + "}")
        selector = "{" + ",".join((ENVIRONMENT, run, label)) + "}"
        ordinary.append(selector + ' |= "<<trace>>"')
    ordinary.extend(_trace_sample(run_id, service) for service in OPERATIONS)
    return ordinary, short


def _trace_sample(run_id: str, service: str) -> str:
    """Return a single column instead of forwarding arbitrary formatting stages."""
    selector = "{" + f'{ENVIRONMENT},run_id="{run_id}",service="{service}"' + "}"
    return (selector + f' | json | operation="{OPERATIONS[service]}"'
            + ' | line_format "{{.trace_id}}" | keep service')


def calibrated(run_id: str) -> Rules:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", run_id):
        raise ValueError("invalid run")
    old = baseline.policies()
    candidate: Rules = {}
    for route, rule in old.items():
        kind = {METRIC: "metrics", LOG: "logs", TRACE: "trace"}.get(route)
        if kind is None:
            kind = "code" if route[0] == "code-lab" else "metadata"
        settings = tool_limits(kind)
        body = rule.model_dump(exclude_none=True)
        for key in ("cost", "timeout", "maxBytes"):
            body[key] = settings[key]
        if rule.window:
            body["window"]["seconds"] = settings["windowSeconds"]
        if rule.lines:
            body["lines"]["count"] = tool_limits("code")["lines"]
        if route == METRIC:
            body["integers"][0]["minimum"] = settings["stepSeconds"]
            panels = [text for text in body["query"]["templates"] if ENVIRONMENT in text
                      and any(f'service="{service}"' in text for service in baseline.OBSERVABILITY)]
            scoped = [text.replace(ENVIRONMENT, f'{ENVIRONMENT},run_id="{run_id}"') for text in panels]
            body["query"]["templates"] = panels + scoped
        if route == LOG:
            ordinary, short = _log_templates(run_id)
            body["rows"]["maximum"] = settings["rows"]
            body["query"]["templates"] = ordinary + short
            narrow = {**body, "target": route[1], "description": "A short sample from one run and service",
                      "rows": {**body["rows"], "maximum": 50},
                      "window": {**body["window"], "seconds": 120},
                      "query": {**body["query"], "templates": short}}
            candidate[route] = (Rule.model_validate(body), Rule.model_validate(narrow))
        elif route == CARD:
            lookup: Json = {"description": "Locate the delivery note", "target": route[1],
                            "values": {"match": ["delivery-lab"], "type": ["note"]},
                            "rows": {"field": "limit", "maximum": 5}}
            for key in ("cost", "timeout", "maxBytes"):
                lookup[key] = body[key]
            candidate[route] = (Rule.model_validate(body), Rule.model_validate(lookup))
        else:
            candidate[route] = (Rule.model_validate(body),)
    return candidate


def evaluate(rules: Rules, route: Route, args: Json) -> str:
    variants = rules.get(route)
    if not variants:
        return "unknown"
    if route == CARD:
        selected = 0 if "id" in args else 1
        return baseline.decision(variants[selected], args)
    if route == LOG:
        # A long page may use the short-window alias only for a matching
        # selector. Otherwise report the ordinary rule's first refusal.
        standard, short = variants
        if (standard.rows and type(args.get("limit")) is int and args["limit"] > standard.rows.maximum
                and short.query and short.query.accepts(args.get("logql"))):
            return baseline.decision(short, args)
    return baseline.decision(variants[0], args)


def followup(rules: Rules, route: Route, args: Json, run_id: str) -> str | None:
    """Count only independently valid next probes. No original expression is copied or executed."""
    if route == CARD and set(args) == {"type", "match"}:
        if evaluate(rules, route, {**args, "limit": 5}) == "allowed":
            return "limited_lookup"
    if route != LOG or not isinstance(args.get("logql"), str):
        return None
    if type(args.get("limit")) is not int or not 1 <= args["limit"] <= 50:
        return None
    question = args["logql"]
    probe = {**args, "limit": min(5, args["limit"])}
    if evaluate(rules, LOG, probe) == "allowed":
        return "smaller_page"
    if "| json" not in question or "| line_format" not in question:
        return None
    # A previous custom projection can sometimes be investigated by sampling
    # only one operation on one service. Never forward the original pipeline.
    for service, operation in OPERATIONS.items():
        selector = "{" + f'{ENVIRONMENT},service=~"{service}"' + "}"
        if question.startswith(selector + f' |= "{run_id}" |= "{operation}" '):
            probe["logql"] = _trace_sample(run_id, service)
            break
    else:
        for services in ("master-api|courier", "master-api|courier|assembly"):
            selector = "{" + f'{ENVIRONMENT},run_id="{run_id}",service=~"{services}"' + "}"
            if question.startswith(selector + " ") and "POST /(orders|deliver)" in question:
                probe["logql"] = _trace_sample(run_id, "master-api")
                break
        else:
            return None
    return "one_service_trace_sample" if evaluate(rules, LOG, probe) == "allowed" else None


def controls() -> Json:
    """One change per mutation. Check rejection for the intended reason."""
    run_id = "demo-one"
    rules = calibrated(run_id)
    start, end = "2026-01-01T10:00:00Z", "2026-01-01T10:02:00Z"
    logs: Json = dict(datasourceUid="shop-loki", limit=50, startRfc3339=start, endRfc3339=end,
                      logql='{environment="shop-lab",run_id="demo-one",service="assembly"}')
    sample = {**logs, "limit": 25}
    expr = 'max(delivery_queue_depth{environment="shop-lab",run_id="demo-one",service="master-api"})'
    metric = dict(datasourceUid="shop-prom", expr=expr, queryType="range",
                  startTime=start, endTime=end, stepSeconds=5)
    note = dict(type="note", match="delivery-lab", limit=5)
    code = dict(owner="shop", repo="orders", method="compare", base="a" * 40, head="b" * 40)
    trace = dict(datasourceUid="shop-tempo", trace_id="a" * 32, start=start, end=end)
    mutations: list[tuple[Route, Json, Json, str]] = [
        (LOG, logs, {"limit": 51}, "rows"),
        (LOG, logs, {"endRfc3339": "2026-01-01T10:02:00.000000001Z"}, "window"),
        (LOG, logs, {"logql": '{environment="shop-lab",service="assembly"}'}, "rows"),
        (LOG, sample, {"logql": logs["logql"].replace(run_id, "demo-two")}, "query"),
        (LOG, sample, {"logql": logs["logql"].replace("assembly", "other")}, "query"),
        (LOG, sample, {"logql": logs["logql"].replace("shop-lab", "other")}, "query"),
        (LOG, sample, {"logql": '{service=~".+"}'}, "query"),
        (LOG, sample, {"logql": logs["logql"] + " | json"}, "query"),
        (LOG, logs, {"datasourceUid": "other"}, "scope"),
        (METRIC, metric, {"expr": expr + " or vector(1)"}, "query"),
        (METRIC, metric, {"expr": expr.replace("master-api", "other")}, "query"),
        (METRIC, metric, {"stepSeconds": 1}, "arguments"),
        (METRIC, metric, {"endTime": "2026-01-02T10:00:00Z"}, "window"),
        (TRACE, trace, {"trace_id": "*"}, "scope"),
        (CARD, note, {"match": "*"}, "scope"),
        (CARD, note, {"limit": 100}, "rows"),
        (("code-lab", "commit_read"), code, {"base": "main"}, "scope"),
        (("code-lab", "commit_read"), code, {"repo": "other"}, "scope"),
    ]
    for key, original, changes, reason in mutations:
        if evaluate(rules, key, original) != "allowed" or evaluate(rules, key, {**original, **changes}) != reason:
            raise ValueError("unexpected control result")
    return {"accepted_baselines": len(mutations), "rejected_mutations": len(mutations)}


def _counts() -> Counter[str]:
    return Counter(calls=0, baseline_allowed=0, baseline_denied=0, candidate_allowed=0,
                   candidate_denied=0, newly_allowed=0, newly_denied=0)


class Summary:
    def __init__(self) -> None:
        self.counts = _counts()
        self.sources: dict[str, Counter[str]] = {}
        self.baseline_reasons: Counter[str] = Counter()
        self.reasons: Counter[str] = Counter()
        self.followups: Counter[str] = Counter()
        self.page_check: Counter[str] = Counter()

    def add(self, source: str, before: str, after: str, option: str | None, smaller_decision: str | None) -> None:
        target = self.sources.setdefault(source, _counts())
        for counts in (self.counts, target):
            counts["calls"] += 1
            counts["baseline_allowed" if before == "allowed" else "baseline_denied"] += 1
            counts["candidate_allowed" if after == "allowed" else "candidate_denied"] += 1
            if before != "allowed" and after == "allowed":
                counts["newly_allowed"] += 1
            if before == "allowed" and after != "allowed":
                counts["newly_denied"] += 1
        if before != "allowed":
            self.baseline_reasons[before] += 1
        if after != "allowed":
            self.reasons[after] += 1
            if option:
                self.followups[option] += 1
            if smaller_decision:
                self.page_check[smaller_decision] += 1

    def report(self) -> Json:
        return {**self.counts, "by_source": self.sources,
                "baseline_refusals": self.baseline_reasons, "candidate_refusals": self.reasons,
                "recheck_oversized_log_pages_at_default_limit": self.page_check,
                "unexecuted_narrower_probes": self.followups}


def _read(path: Path) -> Any:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("invalid packet")
    return json.loads(path.read_bytes())


def compare(directory: Path, *, training_only: bool = False) -> Json:
    paths = sorted(directory.glob("*/calls.json"))
    if directory.is_symlink() or len(paths) != 6:
        raise ValueError("expected six delivery episodes")
    reference = baseline.policies()
    max_rows = tool_limits("logs")["rows"]
    result: Json = {"preset": VERSION, "controls": controls()}
    total = Summary()
    for name, group in (("calibration", paths[:3]), ("evaluation", paths[3:])):
        if training_only and name == "evaluation":
            break
        summary = Summary()
        for path in group:
            if path.parent.is_symlink() or not re.fullmatch("[a-f0-9]{16}", path.parent.name):
                raise ValueError("invalid episode")
            question = _read(path.with_name("control.json"))["question"]
            if question["profile"] != "delivery":
                raise ValueError("invalid profile")
            run_id = question["run_id"]
            candidate = calibrated(run_id)
            rows = _read(path)
            if not isinstance(rows, list) or not rows:
                raise ValueError("empty episode")
            for row in rows:
                route, args = (row["source"], row["tool"]), row["arguments"]
                if not isinstance(args, dict):
                    raise ValueError("invalid arguments")
                source = route[0] if route in reference else "unknown"
                before = baseline.decision(reference.get(route), args)
                after = evaluate(candidate, route, args)
                option = followup(candidate, route, args, run_id) if after != "allowed" else None
                # The first refusal can mask a second violation. Isolate the
                # effect of page size while keeping the expression unchanged.
                smaller_decision = None
                if route == LOG and after != "allowed" and type(args.get("limit")) is int and args["limit"] > max_rows:
                    smaller_decision = evaluate(candidate, LOG, {**args, "limit": max_rows})
                summary.add(source, before, after, option, smaller_decision)
                total.add(source, before, after, option, smaller_decision)
        result[name] = summary.report()
    result["total"] = total.report()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, nargs="?", help="Directory containing six synthetic episode folders")
    parser.add_argument("--training-only", action="store_true", help="Open only the first three episodes by ID")
    args = parser.parse_args()
    try:
        report = compare(args.archive, training_only=args.training_only) if args.archive else {"controls": controls()}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
        raise SystemExit("Unable to validate the synthetic archive or control cases.") from None
    print(json.dumps(report, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
