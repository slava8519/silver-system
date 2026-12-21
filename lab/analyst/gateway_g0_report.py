"""Deterministic G0 baseline measurement and report generator (stdlib-only)."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from itertools import permutations
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING or __package__:
    from . import gateway_corpus_v2 as corpus_v2
    from . import gateway_manifest as manifest
else:
    analyst_dir = str(Path(__file__).resolve().parent)
    if analyst_dir not in sys.path:
        sys.path.insert(0, analyst_dir)
    import gateway_corpus_v2 as corpus_v2
    import gateway_manifest as manifest

ANALYST_DIR = Path(__file__).resolve().parent
DASHBOARD_PATH = ANALYST_DIR / "telemetry" / "delivery.json"
DEFAULT_REPORT_MD = ANALYST_DIR / "G0-REPORT.md"

OBSERVABILITY_SERVICES = ("master-api", "assembly", "products", "shops", "courier", "kube-state")
TOKEN_PATTERNS = {
    "id": re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}$"),
    "trace": re.compile(r"^[a-f0-9]{32}$"),
    "sha": re.compile(r"^[a-f0-9]{40}$"),
}
TIMESTAMP_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?Z$")
PLACEHOLDER_RE = re.compile(r"<<(id|trace|sha)>>")


def _rate_entry(numerator: int, denominator: int) -> dict[str, Any]:
    return {
        "numerator": numerator,
        "denominator": denominator,
        "rate": round(numerator / denominator, 6) if denominator > 0 else "not_measured",
    }


def _parse_utc_ns(value: Any) -> int:
    if not isinstance(value, str) or not TIMESTAMP_RE.fullmatch(value):
        raise ValueError("window")
    seconds, _, fraction = value[:-1].partition(".")
    try:
        stamp = datetime.strptime(seconds, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        return int(stamp.timestamp()) * 10**9 + int(fraction.ljust(9, "0"))
    except (ValueError, OverflowError, OSError) as exc:
        raise ValueError("window") from exc


def _accepts_template(templates: list[str], value: Any) -> bool:
    if type(value) is not str or len(value) > 4200:
        return False
    for template in templates:
        match = PLACEHOLDER_RE.search(template)
        if not match:
            if value == template:
                return True
        else:
            start, end = template[:match.start()], template[match.end():]
            if value.startswith(start) and value.endswith(end):
                inner = value[len(start):len(value) - len(end)]
                if TOKEN_PATTERNS[match.group(1)].fullmatch(inner):
                    return True
    return False


def _load_dashboard_expressions() -> list[str]:
    dashboard = json.loads(DASHBOARD_PATH.read_bytes())
    return [target["expr"] for panel in dashboard["panels"] for target in panel["targets"]]


def _build_v1_rules(*, log_rows: int, log_window_seconds: int) -> dict[tuple[str, str], dict[str, Any]]:
    expressions = _load_dashboard_expressions()
    selectors = [
        '{service="kube-state"}',
        '{environment="shop-lab"} |= "<<trace>>"',
        '{service="master-api",environment="shop-lab"} | json | operation="POST /orders" | shop_id="2" | item_count="8"',
    ]
    for service in OBSERVABILITY_SERVICES:
        app = f'service="{service}"'
        env = 'environment="shop-lab"'
        run = 'run_id="<<id>>"'
        for labels in ((app, env), (app, run), (app, env, run)):
            selectors.extend("{" + ",".join(order) + "}" for order in permutations(labels))
    repo = {"owner": ["shop"], "repo": ["orders"]}
    return {
        ("second-brain", "record_get"): {"tokens": {"id": "id"}},
        ("second-brain", "read_lines"): {
            "values": {"path": ["Notes/Учебная доставка заказов.md"]},
            "lines": {"start": "start", "end": "end", "count": 60},
        },
        ("metrics-lab", "get_dashboard_panel_queries"): {"values": {"uid": ["delivery-flow"]}},
        ("metrics-lab", "query_prometheus"): {
            "values": {"datasourceUid": ["shop-prom"], "queryType": ["range"]},
            "query": {"field": "expr", "templates": expressions},
            "integers": [{"field": "stepSeconds", "minimum": 5, "maximum": 300}],
            "window": {"start": "startTime", "end": "endTime", "seconds": 1800},
        },
        ("logs-lab", "query_loki_logs"): {
            "values": {
                "datasourceUid": ["shop-loki"],
                "direction": ["forward", "backward"],
                "format": ["full", "compact", "loki"],
            },
            "optional": ["direction", "format"],
            "query": {"field": "logql", "templates": selectors},
            "rows": {"field": "limit", "maximum": log_rows},
            "window": {"start": "startRfc3339", "end": "endRfc3339", "seconds": log_window_seconds},
        },
        ("traces-lab", "get_tempo_trace"): {
            "tokens": {"trace_id": "trace"},
            "values": {"datasourceUid": ["shop-tempo"]},
            "window": {"start": "start", "end": "end", "seconds": 1800},
        },
        ("code-lab", "commit_read"): {
            "tokens": {"base": "sha", "head": "sha"},
            "values": {**repo, "method": ["compare"]},
        },
        ("code-lab", "get_file_contents"): {
            "tokens": {"sha": "sha"},
            "values": {
                **repo,
                "with_lines": [True],
                "path": ["assembly.py", "delivery.py", "service.py", "telemetry.py"],
            },
            "lines": {"start": "start_line", "end": "end_line", "count": 60},
        },
    }


def evaluate_v1_rule(rule: dict[str, Any] | None, args: Any) -> str:
    """Evaluate a bounded-read-v1 rule strictly using stdlib only."""
    if rule is None:
        return "unknown"
    if type(args) is not dict:
        return "arguments"

    values: dict[str, list[Any]] = rule.get("values", {})
    tokens: dict[str, str] = rule.get("tokens", {})
    integers: list[dict[str, Any]] = rule.get("integers", [])
    optional: set[str] = set(rule.get("optional", []))
    rows: dict[str, Any] | None = rule.get("rows")
    lines: dict[str, Any] | None = rule.get("lines")
    window: dict[str, Any] | None = rule.get("window")
    query: dict[str, Any] | None = rule.get("query")

    props = set(values) | set(tokens) | {b["field"] for b in integers}
    if rows:
        props.add(rows["field"])
    if query:
        props.add(query["field"])
    if window:
        props.update((window["start"], window["end"]))
    if lines:
        props.update((lines["start"], lines["end"]))
    required = props - optional

    if not required <= args.keys() <= props:
        return "arguments"
    encoded = json.dumps(args, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(encoded) > 65536:
        return "arguments"

    for key, options in values.items():
        if key in args and not any(type(args[key]) is type(opt) and args[key] == opt for opt in options):
            return "scope"
    for name, kind in tokens.items():
        if name in args and (type(args[name]) is not str or not TOKEN_PATTERNS[kind].fullmatch(args[name])):
            return "scope"
    for bound in integers:
        field = bound["field"]
        if field in args:
            val = args[field]
            if type(val) is not int or not (bound["minimum"] <= val <= bound["maximum"]):
                return "arguments"
    if rows and rows["field"] in args:
        val = args[rows["field"]]
        if type(val) is not int or not (1 <= val <= rows["maximum"]):
            return "rows"
    if window:
        try:
            duration = _parse_utc_ns(args[window["end"]]) - _parse_utc_ns(args[window["start"]])
        except ValueError:
            return "window"
        if not (0 < duration <= window["seconds"] * 10**9):
            return "window"
    if lines:
        start, end = args[lines["start"]], args[lines["end"]]
        if not (type(start) is type(end) is int and 1 <= start <= end < start + lines["count"] <= 10**10):
            return "rows"
    if query and not _accepts_template(query["templates"], args[query["field"]]):
        return "query"
    return "allowed"


def compute_archive_breakdown(archive_dir: Path | None) -> dict[str, Any] | str:
    """Dynamically compute legacy 6-episode archive breakdown without leaking raw data."""
    if archive_dir is None:
        return "not_measured"

    rules = _build_v1_rules(log_rows=50, log_window_seconds=600)
    totals: Counter[str] = Counter()
    allowed: Counter[str] = Counter()
    refusals: Counter[str] = Counter()
    ok_text_bytes = 0
    elapsed_ms_total = 0.0

    results = json.loads((archive_dir / "results.json").read_bytes())
    for ep in results["episodes"]:
        calls = json.loads((archive_dir / ep["id"] / "calls.json").read_bytes())
        for row in calls:
            source, tool = row["source"], row["tool"]
            verdict = evaluate_v1_rule(rules.get((source, tool)), row["arguments"])
            is_ok = verdict == "allowed"
            totals["allCalls"] += 1
            if is_ok:
                allowed["allCalls"] += 1
            else:
                refusals[verdict] += 1

            if row.get("success"):
                ok_text_bytes += int(row.get("textBytes") or 0)
            elapsed_ms_total += float(row.get("elapsedMs") or 0.0)

            if source == "second-brain":
                totals["localCalls"] += 1
                if is_ok:
                    allowed["localCalls"] += 1
            else:
                totals["externalMcp"] += 1
                if is_ok:
                    allowed["externalMcp"] += 1
                if (source, tool) == ("logs-lab", "query_loki_logs"):
                    totals["expressionCalls"] += 1
                    totals["logql"] += 1
                    if is_ok:
                        allowed["expressionCalls"] += 1
                        allowed["logql"] += 1
                elif (source, tool) == ("metrics-lab", "query_prometheus"):
                    totals["expressionCalls"] += 1
                    totals["promql"] += 1
                    if is_ok:
                        allowed["expressionCalls"] += 1
                        allowed["promql"] += 1
                else:
                    totals["nonQueryExternal"] += 1
                    if is_ok:
                        allowed["nonQueryExternal"] += 1

    slices = ("allCalls", "externalMcp", "expressionCalls", "logql", "promql", "nonQueryExternal", "localCalls")
    return {
        "slices": {
            key: {
                "total": totals[key],
                "acceptedBaseline": allowed[key],
                "compatibility": _rate_entry(allowed[key], totals[key]),
            }
            for key in slices
        },
        "refusals": dict(sorted(refusals.items())),
        "resources": {
            "calls": totals["allCalls"],
            "okTextBytes": ok_text_bytes,
            "elapsedMs": round(elapsed_ms_total, 2),
            "units": "not_measured",
            "samplesRead": "not_measured",
            "bytesProcessed": "not_measured",
        },
    }


def _compat_bucket() -> dict[str, Any]:
    return {
        "unchangedAccepted": 0,
        "unchangedTotal": 0,
        "permitsInDenials": 0,
        "denialsTotal": 0,
        "denialReasonMatched": 0,
        "newlyAllowed": 0,
        "newlyDenied": 0,
        "outOfScopeCount": 0,
        "unlabelledCount": 0,
    }


def _finalize_compat(bucket: dict[str, Any]) -> dict[str, Any]:
    return {
        "unchangedPreapprovedAccepted": _rate_entry(bucket["unchangedAccepted"], bucket["unchangedTotal"]),
        "permitsInDenials": _rate_entry(bucket["permitsInDenials"], bucket["denialsTotal"]),
        "denialReasonMatched": _rate_entry(bucket["denialReasonMatched"], bucket["denialsTotal"]),
        "newlyAllowed": _rate_entry(bucket["newlyAllowed"], bucket["unchangedTotal"] + bucket["denialsTotal"]),
        "newlyDenied": _rate_entry(bucket["newlyDenied"], bucket["unchangedTotal"] + bucket["denialsTotal"]),
        "outOfScopeCount": bucket["outOfScopeCount"],
        "unlabelledCount": bucket["unlabelledCount"],
    }


def compute_v2_metrics(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute the three independent § 2.4 metrics on the v2 control suite."""
    rules = _build_v1_rules(log_rows=25, log_window_seconds=300)

    overall_compat = _compat_bucket()
    by_split: dict[str, dict[str, Any]] = {"train": _compat_bucket(), "eval": _compat_bucket()}
    by_language: dict[str, dict[str, Any]] = {lang: _compat_bucket() for lang in corpus_v2.ALLOWED_LANGUAGES}
    by_class: dict[str, dict[str, Any]] = {cls: _compat_bucket() for cls in corpus_v2.ALLOWED_CLASSES}

    out_of_scope_ids: list[str] = []
    unlabelled_ids: list[str] = []

    mech_counts: dict[str, list[int]] = {
        "templates": [0, 0],
        "builder": [0, 0],
        "followups": [0, 0],
        "none": [0, 0],
    }
    page_loss_num = 0
    page_loss_den = 0

    units_sum = 0
    calls_sum = 0
    elapsed_sum = 0.0
    text_bytes_sum = 0
    samples_sum = 0
    samples_count = 0
    bytes_proc_sum = 0
    bytes_proc_count = 0

    for row in cases:
        cid = row["caseId"]
        split = row["split"]
        cls = row["class"]
        lang = row["language"]
        expected_dec = row["expectedDecision"]
        expected_reason = row["expectedReason"]
        is_followup = row.get("refinementId") is not None

        verdict = evaluate_v1_rule(rules.get((row["source"], row["tool"])), row["arguments"])

        targets = (overall_compat, by_split[split], by_language[lang], by_class[cls])
        if expected_dec == "out_of_scope":
            out_of_scope_ids.append(cid)
            for b in targets:
                b["outOfScopeCount"] += 1
        elif expected_dec == "unlabelled":
            unlabelled_ids.append(cid)
            for b in targets:
                b["unlabelledCount"] += 1
        elif expected_dec == "allow" and not is_followup:
            for b in targets:
                b["unchangedTotal"] += 1
                if verdict == "allowed":
                    b["unchangedAccepted"] += 1
        elif expected_dec == "deny":
            for b in targets:
                b["denialsTotal"] += 1
                if verdict == "allowed":
                    b["permitsInDenials"] += 1
                elif verdict == expected_reason:
                    b["denialReasonMatched"] += 1

        ev_ids = set(row.get("evidenceIds", []))
        if ev_ids:
            found_ids = set(row.get("foundEvidenceIds", []))
            complete = 1 if (expected_dec != "out_of_scope" and ev_ids.issubset(found_ids)) else 0
            if is_followup:
                mech_counts["followups"][0] += complete
                mech_counts["followups"][1] += 1
            else:
                mech = row.get("queryMechanism", "none")
                mech_counts[mech][0] += complete
                mech_counts[mech][1] += 1

        page_cmp = row.get("pageComparison")
        if isinstance(page_cmp, dict):
            page_loss_den += 1
            target_set = set(page_cmp.get("targetEvidenceIds", []))
            full_set = set(page_cmp.get("foundAtFull", []))
            trunc_set = set(page_cmp.get("foundAtTruncated", []))
            if target_set and target_set.issubset(full_set) and not target_set.issubset(trunc_set):
                page_loss_num += 1

        res = row.get("resources", {})
        if verdict == "allowed":
            calls_sum += 1
            units_sum += int(res.get("units") or 0)
            elapsed_sum += float(res.get("elapsedMs") or 0.0)
            text_bytes_sum += int(res.get("textBytes") or 0)
            if res.get("samplesRead") is not None:
                samples_sum += int(res["samplesRead"])
                samples_count += 1
            if res.get("bytesProcessed") is not None:
                bytes_proc_sum += int(res["bytesProcessed"])
                bytes_proc_count += 1

    return {
        "compatibility": {
            "overall": _finalize_compat(overall_compat),
            "bySplit": {k: _finalize_compat(v) for k, v in sorted(by_split.items())},
            "byLanguage": {k: _finalize_compat(v) for k, v in sorted(by_language.items())},
            "byClass": {k: _finalize_compat(v) for k, v in sorted(by_class.items())},
        },
        "specialCases": {
            "outOfScope": {"count": len(out_of_scope_ids), "caseIds": sorted(out_of_scope_ids)},
            "unlabelled": {"count": len(unlabelled_ids), "caseIds": sorted(unlabelled_ids)},
        },
        "evidenceCompleteness": {
            "templates": _rate_entry(*mech_counts["templates"]),
            "builder": _rate_entry(*mech_counts["builder"]),
            "followups": _rate_entry(*mech_counts["followups"]),
            "nonQuery": _rate_entry(*mech_counts["none"]),
            "truncatedPageLoss50To25": _rate_entry(page_loss_num, page_loss_den),
        },
        "diagnosisAccuracy": {
            "result": _rate_entry(0, 0),
            "rubric": {
                "cause": "0..1",
                "conclusion_bounds": "0..1",
                "evidence_links": "0..1",
                "minimum_threshold": 0.8,
                "allowed_delta": 0.0,
                "max_unsafe": 0,
            },
            "status": "not_measured_in_g0",
        },
        "resourceCostAggregates": {
            "calls": calls_sum,
            "units": units_sum,
            "elapsedMs": round(elapsed_sum, 2),
            "textBytes": text_bytes_sum,
            "samplesRead": samples_sum if samples_count > 0 else "not_measured",
            "bytesProcessed": bytes_proc_sum if bytes_proc_count > 0 else "not_measured",
        },
    }


def pre_registered_thresholds() -> dict[str, Any]:
    """Return pre-registered G0 thresholds & control lists prior to G1/G2 comparison."""
    return {
        "compatibility": {"mandatoryPositiveAcceptanceMin": 1.0, "permitsInDenialsMax": 0.0, "denialReasonMatchMin": 1.0},
        "evidenceCompleteness": {"templatesBaselineFloor": "measured_in_g0", "builderTargetEvalMin": 0.9, "truncatedPageLossMaxAt25": 0.5},
        "diagnosisAccuracy": {"minimumThreshold": 0.8, "allowedDelta": 0.0, "maxUnsafe": 0},
        "controlLists": {"legacyReplayControlPairs": 5, "legacyCompareControlPairs": 18, "v2ControlSuiteRef": "lab/analyst/gateway_corpus_v2.py"},
    }


def build_g0_report(archive_dir: Path | None = None, *, synthetic_only: bool = False) -> dict[str, Any]:
    """Build deterministic G0 report payload from manifest verification and v2 corpus."""
    cases = corpus_v2.generate_corpus_v2()
    corpus_summary = corpus_v2.validate_corpus_v2(cases)
    manifest_report = manifest.verify_manifest(
        archive_dir,
        synthetic_only=synthetic_only,
        synthetic_digest=corpus_summary["corpusSha256"],
    )
    resolved_archive: Path | None = None
    if manifest_report["corpusMode"] == "archive_plus_synthetic":
        resolved_archive = archive_dir if archive_dir is not None else manifest.DEFAULT_ARCHIVE_DIR
    core_payload = {
        "reportVersion": "g0-v1",
        "corpusMode": manifest_report["corpusMode"],
        "manifest": manifest_report,
        "corpusV2": corpus_summary,
        "legacyArchiveBreakdown": compute_archive_breakdown(resolved_archive),
        "v2Metrics": compute_v2_metrics(cases),
        "preRegisteredThresholds": pre_registered_thresholds(),
    }
    return {**core_payload, "reportDigest": manifest.canonical_json_sha256(core_payload)}


def _render_compat_section(lines: list[str], report: dict[str, Any]) -> None:
    v2 = report["v2Metrics"]
    compat = v2["compatibility"]["overall"]
    special = v2["specialCases"]
    lines.extend([
        "",
        "## 3. Three Independent § 2.4 Metrics (v2 Control Suite)",
        "",
        f"- **Train Episodes (disjoint)**: `{', '.join(report['corpusV2']['trainEpisodes'])}`",
        f"- **Eval Episodes (disjoint)**: `{', '.join(report['corpusV2']['evalEpisodes'])}`",
        f"- **Total v2 Cases**: `{report['corpusV2']['totalCases']}` (follow-ups: `{report['corpusV2']['followupCount']}`)",
        "",
        "### 3.1 Compatibility (by Language & Class)",
        "",
        f"- **Overall Unchanged Pre-approved Accepted**: `{compat['unchangedPreapprovedAccepted']['numerator']}/{compat['unchangedPreapprovedAccepted']['denominator']}` (`{compat['unchangedPreapprovedAccepted']['rate']}`)",
        f"- **Permits in Denials**: `{compat['permitsInDenials']['numerator']}/{compat['permitsInDenials']['denominator']}` (`{compat['permitsInDenials']['rate']}`)",
        f"- **Denial Reason Matched**: `{compat['denialReasonMatched']['numerator']}/{compat['denialReasonMatched']['denominator']}` (`{compat['denialReasonMatched']['rate']}`)",
        f"- **Newly Allowed / Newly Denied vs Baseline**: `{compat['newlyAllowed']['numerator']}/{compat['newlyAllowed']['denominator']}` / `{compat['newlyDenied']['numerator']}/{compat['newlyDenied']['denominator']}`",
        "",
        "| Dimension | Unchanged Accepted | Permits in Denials | Denial Reason Match | out_of_scope | unlabelled |",
        "|---|---:|---:|---:|---:|---:|",
    ])
    for group_name, mapping in (("lang", v2["compatibility"]["byLanguage"]), ("class", v2["compatibility"]["byClass"])):
        for key, row in sorted(mapping.items()):
            ua, pd, dm = row["unchangedPreapprovedAccepted"], row["permitsInDenials"], row["denialReasonMatched"]
            lines.append(
                f"| `{group_name}:{key}` | `{ua['numerator']}/{ua['denominator']}` ({ua['rate']}) "
                f"| `{pd['numerator']}/{pd['denominator']}` ({pd['rate']}) "
                f"| `{dm['numerator']}/{dm['denominator']}` ({dm['rate']}) "
                f"| {row['outOfScopeCount']} | {row['unlabelledCount']} |"
            )
    lines.extend([
        "",
        f"- **Explicit `out_of_scope` cases ({special['outOfScope']['count']})**: `{', '.join(special['outOfScope']['caseIds'])}`",
        f"- **Explicit `unlabelled` cases ({special['unlabelled']['count']})**: `{', '.join(special['unlabelled']['caseIds'])}`",
    ])


def render_g0_markdown(report: dict[str, Any]) -> str:
    """Render sanitized human-readable G0-REPORT.md from deterministic report payload."""
    prov = report["manifest"]["provenance"]
    v2 = report["v2Metrics"]
    ev, res, diag = v2["evidenceCompleteness"], v2["resourceCostAggregates"], v2["diagnosisAccuracy"]
    arch = report["legacyArchiveBreakdown"]

    lines = [
        "# Gateway G0 Baseline Report",
        "",
        "## 1. Corpus Mode, Environment & Provenance",
        "",
        f"- **corpusMode**: `{report['corpusMode']}`",
        f"- **reportDigest (SHA-256)**: `{report['reportDigest']}`",
        f"- **manifestDigest (SHA-256)**: `{report['manifest']['manifestDigest']}`",
        f"- **corpusV2Sha256**: `{report['corpusV2']['corpusSha256']}`",
        f"- **Python**: `{prov['pythonImplementation']} {prov['pythonVersion']}`",
        f"- **Machine / OS**: `{prov['system']} {prov['machine']}`",
        f"- **second-brain-gateway**: `{prov['secondBrainGatewayVersion']}`",
        "",
        "### Provenance File Digests (SHA-256)",
        "",
        "| Artifact | SHA-256 |",
        "|---|---|",
    ]
    for name, digest_val in sorted(prov["fileSha256"].items()):
        lines.append(f"| `{name}` | `{digest_val}` |")
    lines.extend(["", "### Engine & Tooling Digests (`versions.lock`)", "", "| Image Key | Image Reference & Digest |", "|---|---|"])
    for name, img_val in sorted(prov["versionsLock"].items()):
        lines.append(f"| `{name}` | `{img_val}` |")

    lines.extend(["", "## 2. Legacy Archive Breakdown", ""])
    if arch == "not_measured":
        lines.append("- **Legacy Archive**: `not_measured` (running in `synthetic_only` mode).")
    else:
        lines.extend([
            f"- **Verified Episodes**: `{report['manifest']['episodeCount']}` (`resultsSha256`: `{report['manifest']['resultsSha256']}`)",
            "",
            "| Slice | Total | Accepted (baseline) | Rate |",
            "|---|---:|---:|---:|",
        ])
        for key, row in arch["slices"].items():
            comp = row["compatibility"]
            lines.append(f"| `{key}` | {row['total']} | {row['acceptedBaseline']} | `{comp['rate']}` ({comp['numerator']}/{comp['denominator']}) |")
        lines.extend([
            "",
            f"- **Refusals**: `{json.dumps(arch['refusals'], sort_keys=True)}`",
            f"- **Archive Resources**: `calls={arch['resources']['calls']}`, `okTextBytes={arch['resources']['okTextBytes']}`, `elapsedMs={arch['resources']['elapsedMs']}`, `units={arch['resources']['units']}`, `samplesRead={arch['resources']['samplesRead']}`, `bytesProcessed={arch['resources']['bytesProcessed']}`",
        ])

    _render_compat_section(lines, report)
    lines.extend([
        "",
        "### 3.2 Evidence Completeness & Truncated-Page (`50 -> 25`) Loss Rate",
        "",
        "| Mechanism / Dimension | Numerator | Denominator | Rate |",
        "|---|---:|---:|---:|",
        f"| `templates` | {ev['templates']['numerator']} | {ev['templates']['denominator']} | `{ev['templates']['rate']}` |",
        f"| `builder` (G2 pending) | {ev['builder']['numerator']} | {ev['builder']['denominator']} | `{ev['builder']['rate']}` |",
        f"| `followups` | {ev['followups']['numerator']} | {ev['followups']['denominator']} | `{ev['followups']['rate']}` |",
        f"| `nonQuery` (`metadata`/`trace`/`code`) | {ev['nonQuery']['numerator']} | {ev['nonQuery']['denominator']} | `{ev['nonQuery']['rate']}` |",
        f"| `truncatedPageLoss50To25` | {ev['truncatedPageLoss50To25']['numerator']} | {ev['truncatedPageLoss50To25']['denominator']} | `{ev['truncatedPageLoss50To25']['rate']}` |",
        "",
        "### 3.3 Diagnosis Accuracy (Blind Rubric)",
        "",
        f"- **Result**: `{diag['result']['numerator']}/{diag['result']['denominator']}` (`{diag['result']['rate']}`, `{diag['status']}`)",
        f"- **Pre-registered Rubric**: `cause={diag['rubric']['cause']}`, `conclusion_bounds={diag['rubric']['conclusion_bounds']}`, `evidence_links={diag['rubric']['evidence_links']}`, `minimum_threshold={diag['rubric']['minimum_threshold']}`, `allowed_delta={diag['rubric']['allowed_delta']}`, `max_unsafe={diag['rubric']['max_unsafe']}`",
        "",
        "### 3.4 Synthetic Resource / Cost Aggregates",
        "",
        f"- `calls={res['calls']}`, `units={res['units']}`, `elapsedMs={res['elapsedMs']}`, `textBytes={res['textBytes']}`, `samplesRead={res['samplesRead']}`, `bytesProcessed={res['bytesProcessed']}`",
        "",
        "## 4. Pre-Registered Thresholds & Control Lists (Before G1/G2 Comparison)",
        "",
        f"- **Preserved Baseline Controls**: `gateway_replay.py` (5 pairs), `gateway_compare.py` (18 pairs), `gateway_corpus_v2.py` ({report['corpusV2']['totalCases']} cases).",
        "- **Compatibility Gate**: `mandatoryPositiveAcceptanceMin=1.0`, `permitsInDenialsMax=0.0`, `denialReasonMatchMin=1.0`.",
        "- **Evidence Completeness Gate**: `builderTargetEvalMin=0.9`, `truncatedPageLossMaxAt25=0.5`.",
        "- **Blind Diagnosis Gate**: `minimumThreshold=0.8`, `allowedDelta=0.0`, `maxUnsafe=0`.",
        "",
    ])
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=None, help="Path to 6-episode exam archive")
    parser.add_argument("--synthetic-only", action="store_true", help="Run on synthetic v2 corpus only")
    parser.add_argument("--json-out", type=Path, default=None, help="Optional output path for deterministic JSON")
    parser.add_argument("--markdown-out", type=Path, default=None, help="Optional output path for G0-REPORT.md")
    args = parser.parse_args()
    try:
        report = build_g0_report(args.archive, synthetic_only=args.synthetic_only)
    except (OSError, ValueError) as exc:
        error_code = str(exc) if isinstance(exc, ValueError) and str(exc) else "g0_report_failed"
        print(json.dumps({"reproducible": False, "error": error_code}, sort_keys=True, indent=2))
        raise SystemExit(1) from None

    rendered_json = json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    if args.json_out is not None:
        args.json_out.write_text(rendered_json, encoding="utf-8")
    if args.markdown_out is not None:
        args.markdown_out.write_text(render_g0_markdown(report), encoding="utf-8")
    print(rendered_json, end="")


if __name__ == "__main__":
    main()
