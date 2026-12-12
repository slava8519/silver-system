"""Offline delivery-lab policy coverage. Run with the optional Gateway environment.

Supply the directory containing <episode>/calls.json. Rules are defined from the
published fixture, independent of the archived requests, responses and verdicts.
This only checks arguments. It does not simulate time, resource budgets, source
authorization, or whether the underlying queries would have succeeded.
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from itertools import permutations
from pathlib import Path
from typing import Any

from second_brain_gateway.policy import Rule

DASHBOARD = Path(__file__).resolve().parent / "telemetry" / "delivery.json"
OBSERVABILITY = ("master-api", "assembly", "products", "shops", "courier", "kube-state")
Queries = dict[tuple[str, str], Rule]


def policies() -> Queries:
    """Only delivery-flow panels, named streams, individual IDs and bounded source excerpts."""
    dashboard = json.loads(DASHBOARD.read_bytes())
    expressions = [target["expr"] for panel in dashboard["panels"] for target in panel["targets"]]
    selectors = [
        '{service="kube-state"}',
        '{environment="shop-lab"} |= "<<trace>>"',
        '{service="master-api",environment="shop-lab"} | json | operation="POST /orders" | shop_id="2" | item_count="8"',
    ]
    for service in OBSERVABILITY:
        # A fixed service with the lab, one run, or both. Order is immaterial.
        application = f'service="{service}"'
        environment = 'environment="shop-lab"'
        run = 'run_id="<<id>>"'
        for labels in ((application, environment), (application, run), (application, environment, run)):
            selectors.extend("{" + ",".join(order) + "}" for order in permutations(labels))
    repo = {"owner": ["shop"], "repo": ["orders"]}
    return {
        ("second-brain", "record_get"): Rule.model_validate({
            "description": "Open a known record by ID", "cost": 1, "tokens": {"id": "id"},
        }),
        ("second-brain", "read_lines"): Rule.model_validate({
            "description": "Check the delivery environment", "cost": 1,
            "values": {"path": ["Notes/Учебная доставка заказов.md"]},
            "lines": {"start": "start", "end": "end", "count": 60},
        }),
        ("metrics-lab", "get_dashboard_panel_queries"): Rule.model_validate({
            "description": "Inspect the delivery panel definitions", "cost": 1,
            "values": {"uid": ["delivery-flow"]},
        }),
        ("metrics-lab", "query_prometheus"): Rule.model_validate({
            "description": "Read one delivery panel", "cost": 5,
            "values": {"datasourceUid": ["shop-prom"], "queryType": ["range"]},
            "query": {"field": "expr", "templates": expressions},
            "integers": [{"field": "stepSeconds", "minimum": 5, "maximum": 300}],
            "window": {"start": "startTime", "end": "endTime", "seconds": 1800},
        }),
        ("logs-lab", "query_loki_logs"): Rule.model_validate({
            "description": "Sample one service or find a trace", "cost": 10,
            "values": {"datasourceUid": ["shop-loki"], "direction": ["forward", "backward"],
                       "format": ["full", "compact", "loki"]},
            "optional": ["direction", "format"], "query": {"field": "logql", "templates": selectors},
            "rows": {"field": "limit", "maximum": 50},
            "window": {"start": "startRfc3339", "end": "endRfc3339", "seconds": 600},
        }),
        ("traces-lab", "get_tempo_trace"): Rule.model_validate({
            "description": "Fetch one trace", "cost": 2, "tokens": {"trace_id": "trace"},
            "values": {"datasourceUid": ["shop-tempo"]},
            "window": {"start": "start", "end": "end", "seconds": 1800},
        }),
        ("code-lab", "commit_read"): Rule.model_validate({
            "description": "Compare two known SHAs", "cost": 2, "tokens": {"base": "sha", "head": "sha"},
            "values": {**repo, "method": ["compare"]},
        }),
        ("code-lab", "get_file_contents"): Rule.model_validate({
            "description": "Read a numbered excerpt from a deployed file", "cost": 1,
            "tokens": {"sha": "sha"}, "values": {**repo, "with_lines": [True],
                "path": ["assembly.py", "delivery.py", "service.py", "telemetry.py"]},
            "lines": {"start": "start_line", "end": "end_line", "count": 60},
        }),
    }


def decision(rule: Rule | None, arguments: dict[str, Any]) -> str:
    if rule is None:
        return "unknown"
    try:
        rule.check(arguments)
    except ValueError as exc:
        known = ("query", "scope", "arguments", "rows", "window")
        return str(exc) if str(exc) in known else "arguments"
    return "allowed"


def controls(rules: Queries) -> dict[str, int]:
    """Change one field in each accepted synthetic request. The expected reason must match."""
    logs = {"datasourceUid": "shop-loki", "logql": '{service="kube-state"}', "limit": 10,
                "startRfc3339": "2026-01-01T10:00:00Z", "endRfc3339": "2026-01-01T10:05:00Z"}
    trace = {"datasourceUid": "shop-tempo", "trace_id": "a" * 32,
                 "start": logs["startRfc3339"], "end": logs["endRfc3339"]}
    code = {"owner": "shop", "repo": "orders", "method": "compare", "base": "a" * 40, "head": "b" * 40}
    queries = rules["logs-lab", "query_loki_logs"]
    checks: list[tuple[Rule, dict[str, Any], dict[str, Any], str]] = [
        (queries, logs, {"endRfc3339": "2026-01-02T10:00:00Z"}, "window"),
        (queries, logs, {"logql": '{service=~".+"}'}, "query"),
        (queries, logs, {"limit": 10000}, "rows"),
        (rules["traces-lab", "get_tempo_trace"], trace, {"trace_id": "*"}, "scope"),
        (rules["code-lab", "commit_read"], code, {"repo": "other"}, "scope"),
    ]
    for rule, baseline, change, reason in checks:
        if decision(rule, baseline) != "allowed" or decision(rule, {**baseline, **change}) != reason:
            raise ValueError("unexpected control result")
    return {"accepted_baselines": len(checks), "rejected_mutations": len(checks)}


def replay(directory: Path) -> dict[str, Any]:
    rules = policies()
    episodes = 0
    sources: dict[str, Counter[str]] = {}
    refusals: Counter[str] = Counter()
    for path in sorted(directory.glob("*/calls.json")):
        if path.is_symlink() or path.parent.is_symlink() or not re.fullmatch("[a-f0-9]{16}", path.parent.name):
            raise ValueError("invalid episode")
        calls = json.loads(path.read_bytes())
        if not isinstance(calls, list) or not calls:
            raise ValueError("empty episode")
        episodes += 1
        for row in calls:
            key = row["source"], row["tool"]
            reason = decision(rules.get(key), row["arguments"])
            label = key[0] if key in rules else "unknown"
            bucket = sources.setdefault(label, Counter(allowed=0, denied=0))
            if reason == "allowed":
                bucket["allowed"] += 1
            else:
                bucket["denied"] += 1
                refusals[reason] += 1
    if not episodes:
        raise ValueError("missing episodes")
    accepted = sum(row["allowed"] for row in sources.values())
    denied = sum(refusals.values())
    return {"episodes": episodes, "calls": accepted + denied, "allowed": accepted, "denied": denied,
            "sources": sources, "reasons": refusals, "controls": controls(rules)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, nargs="?", help="Omit to run only the deterministic control cases")
    args = parser.parse_args()
    try:
        result = replay(args.archive) if args.archive else {"controls": controls(policies())}
    except (OSError, ValueError, TypeError, KeyError):
        raise SystemExit("Unable to validate the synthetic archive or control cases.") from None
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
