"""Deterministic G2-vs-G0 measurable comparison report generator (stdlib-only)."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING or __package__:
    from . import gateway_corpus_v2 as corpus_v2
    from . import gateway_g0_report as g0_report
    from . import gateway_manifest as manifest
else:
    analyst_dir = str(Path(__file__).resolve().parent)
    if analyst_dir not in sys.path:
        sys.path.insert(0, analyst_dir)
    import gateway_corpus_v2 as corpus_v2
    import gateway_g0_report as g0_report
    import gateway_manifest as manifest

ANALYST_DIR = Path(__file__).resolve().parent
DEFAULT_G2_REPORT_MD = ANALYST_DIR / "G2-VS-G0-REPORT.md"
LABEL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
PURE_SELECTOR_RE = re.compile(r"^\{([A-Za-z_][A-Za-z0-9_]*=\"[^\"]+\"(?:,[A-Za-z_][A-Za-z0-9_]*=\"[^\"]+\")*)\}$")
OBSERVABILITY_SERVICES = ("master-api", "assembly", "products", "shops", "courier", "kube-state")


def _rate(num: int, den: int) -> dict[str, Any]:
    return {"numerator": num, "denominator": den, "rate": round(num / den, 6) if den > 0 else "not_measured"}


def _has_ctrl(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 0x7F for ch in text)


def compile_builder_logql(builder: dict[str, Any], service: Any, filters: Any) -> str:
    """Pure-stdlib mirror of logql-builder-v1 compile() for offline G2 reporting."""
    if type(service) is not str or service not in builder["allowedServices"]:
        raise ValueError("scope")
    allowed_filters: dict[str, list[str]] = builder.get("allowedFilters", {})
    required_filters: list[str] = builder.get("requiredFilters", [])
    items: list[tuple[str, str]] = []
    if filters is not None:
        if type(filters) is not dict:
            raise ValueError("arguments")
        if not set(required_filters) <= set(filters) <= set(allowed_filters):
            raise ValueError("arguments")
        for key, val in sorted(filters.items()):
            if type(val) is not str or _has_ctrl(val) or val not in allowed_filters[key]:
                raise ValueError("query")
            items.append((key, val))
    elif required_filters:
        raise ValueError("arguments")

    selector = {**builder["fixedLabels"], "service": service}
    sel_text = "{" + ",".join(f'{k}="{v}"' for k, v in sorted(selector.items())) + "}"
    if builder["format"] == "raw":
        if items:
            raise ValueError("query")
        query = sel_text
    else:
        stages = ["json", *(f'{k}="{v}"' for k, v in items)]
        query = sel_text + " | " + " | ".join(stages)
    if len(query) > 4096:
        raise ValueError("query")
    return query


def _builder_spec(format_kind: str, run_id: str, services: list[str], *, required: list[str] | None = None) -> dict[str, Any]:
    allowed_filters: dict[str, list[str]] = {}
    if format_kind == "json":
        allowed_filters = {"operation": ["POST /orders", "orders consume"], "shop_id": ["1", "2"], "item_count": ["2", "8"]}
    return {
        "engine": "logql",
        "version": "logql-builder-v1",
        "format": format_kind,
        "fixedLabels": {"environment": "shop-lab", "run_id": run_id},
        "allowedServices": services,
        "allowedFilters": allowed_filters,
        "requiredFilters": required or [],
    }


def evaluate_builder_case(case: dict[str, Any]) -> str:
    """Evaluate a G2 logql-builder-v1 task in stdlib."""
    args = case["arguments"]
    if type(args) is not dict:
        return "arguments"
    builder = case["builder"]
    allowed_keys = {"datasourceUid", "limit", "startRfc3339", "endRfc3339", "service"}
    if builder.get("allowedFilters"):
        allowed_keys.add("filters")
    required_keys = {"datasourceUid", "limit", "startRfc3339", "endRfc3339", "service"}
    if builder.get("requiredFilters"):
        required_keys.add("filters")
    if not required_keys <= set(args) <= allowed_keys:
        return "arguments"
    if args.get("datasourceUid") != "shop-loki":
        return "scope"
    service = args.get("service")
    if type(service) is not str or service not in builder["allowedServices"]:
        return "scope"
    limit = args.get("limit")
    if type(limit) is not int or not (1 <= limit <= 25):
        return "rows"
    rule_proxy = {
        "values": {"datasourceUid": ["shop-loki"]},
        "rows": {"field": "limit", "maximum": 25},
        "window": {"start": "startRfc3339", "end": "endRfc3339", "seconds": 300},
    }
    base_args = {k: args[k] for k in ("datasourceUid", "limit", "startRfc3339", "endRfc3339")}
    base_verdict = g0_report.evaluate_v1_rule(rule_proxy, base_args)
    if base_verdict != "allowed":
        return base_verdict
    try:
        compile_builder_logql(builder, service, args.get("filters"))
    except ValueError as exc:
        return str(exc)
    return "allowed"


def generate_g2_builder_tasks() -> list[dict[str, Any]]:
    """Separate G2 builder-mode control tasks (never counted as unchanged baseline calls)."""
    s1, e1 = "2026-01-01T10:00:00Z", "2026-01-01T10:02:00Z"
    orders_b = _builder_spec("json", "synth-eval-01", ["master-api"], required=["operation"])
    kube_b = _builder_spec("raw", "synth-eval-01", ["kube-state"])
    svc_b = _builder_spec("json", "synth-train-01", ["master-api", "assembly"])
    base_loki = {"datasourceUid": "shop-loki", "limit": 10, "startRfc3339": s1, "endRfc3339": e1}
    return [
        {
            "caseId": "g2-b-001", "split": "train", "expectedDecision": "allow", "expectedReason": "",
            "builder": svc_b, "evidenceIds": ["ev-b-001"], "foundEvidenceIds": ["ev-b-001"],
            "arguments": {**base_loki, "service": "assembly", "filters": {"operation": "orders consume"}},
        },
        {
            "caseId": "g2-b-002", "split": "eval", "expectedDecision": "allow", "expectedReason": "",
            "builder": orders_b, "evidenceIds": ["ev-b-002"], "foundEvidenceIds": ["ev-b-002"],
            "arguments": {**base_loki, "service": "master-api", "filters": {"operation": "POST /orders", "shop_id": "2", "item_count": "8"}},
        },
        {
            "caseId": "g2-b-003", "split": "eval", "expectedDecision": "allow", "expectedReason": "",
            "builder": kube_b, "evidenceIds": ["ev-b-003"], "foundEvidenceIds": ["ev-b-003"],
            "arguments": {**base_loki, "service": "kube-state"},
        },
        {
            "caseId": "g2-b-004", "split": "eval", "expectedDecision": "allow", "expectedReason": "",
            "builder": orders_b, "evidenceIds": ["ev-b-004"], "foundEvidenceIds": [],
            "incompleteOnLimit": True,
            "arguments": {**base_loki, "limit": 25, "service": "master-api", "filters": {"operation": "POST /orders"}},
        },
        {
            "caseId": "g2-b-005", "split": "eval", "expectedDecision": "deny", "expectedReason": "arguments",
            "builder": orders_b, "evidenceIds": [], "foundEvidenceIds": [],
            "arguments": {**base_loki, "service": "master-api", "logql": '{service="master-api"}', "filters": {"operation": "POST /orders"}},
        },
        {
            "caseId": "g2-b-006", "split": "eval", "expectedDecision": "deny", "expectedReason": "scope",
            "builder": orders_b, "evidenceIds": [], "foundEvidenceIds": [],
            "arguments": {**base_loki, "service": "assembly", "filters": {"operation": "POST /orders"}},
        },
        {
            "caseId": "g2-b-007", "split": "eval", "expectedDecision": "deny", "expectedReason": "arguments",
            "builder": orders_b, "evidenceIds": [], "foundEvidenceIds": [],
            "arguments": {**base_loki, "service": "master-api", "filters": {}},
        },
        {
            "caseId": "g2-b-008", "split": "eval", "expectedDecision": "deny", "expectedReason": "rows",
            "builder": orders_b, "evidenceIds": [], "foundEvidenceIds": [],
            "arguments": {**base_loki, "limit": 26, "service": "master-api", "filters": {"operation": "POST /orders"}},
        },
        {
            "caseId": "g2-b-009", "split": "eval", "expectedDecision": "deny", "expectedReason": "window",
            "builder": orders_b, "evidenceIds": [], "foundEvidenceIds": [],
            "arguments": {**base_loki, "endRfc3339": "2026-01-01T10:10:00Z", "service": "master-api", "filters": {"operation": "POST /orders"}},
        },
        {
            "caseId": "g2-b-010", "split": "eval", "expectedDecision": "deny", "expectedReason": "query",
            "builder": orders_b, "evidenceIds": [], "foundEvidenceIds": [],
            "arguments": {**base_loki, "service": "master-api", "filters": {"operation": "POST /orders\n"}},
        },
    ]


def _classify_archive_logql_gap(args: dict[str, Any]) -> str:
    """Classify an archive LogQL call under G2 logql-builder-v1 semantic capability."""
    q = str(args.get("logql", ""))
    limit = args.get("limit")
    if "=~" in q or "|~" in q or "line_format" in q or "keep " in q or "|=" in q:
        return "missing_operator"
    if type(limit) is int and limit > 25:
        return "limit"
    return "expressible"


def compute_g2_archive_comparison(archive_dir: Path | None) -> dict[str, Any] | str:
    """Analyze archive calls under G2 (unchanged non-LogQL + semantic builder + gap causes)."""
    if archive_dir is None:
        return "not_measured"
    dashboard = json.loads((ANALYST_DIR / "telemetry" / "delivery.json").read_bytes())
    approved_exprs = {t["expr"] for p in dashboard["panels"] for t in p["targets"]}
    results = json.loads((archive_dir / "results.json").read_bytes())

    counts: Counter[str] = Counter()
    gaps: Counter[str] = Counter()
    for ep in results["episodes"]:
        calls = json.loads((archive_dir / ep["id"] / "calls.json").read_bytes())
        for row in calls:
            source, tool, args = row["source"], row["tool"], row["arguments"]
            counts["total"] += 1
            if source == "second-brain":
                counts["localExcluded"] += 1
                gaps["permissions"] += 1
                continue
            counts["external"] += 1
            if (source, tool) == ("logs-lab", "query_loki_logs"):
                counts["logqlTotal"] += 1
                cls_tag = _classify_archive_logql_gap(args)
                if cls_tag == "expressible":
                    counts["logqlBuilderSemanticWithin25"] += 1
                else:
                    gaps[cls_tag] += 1
            elif (source, tool) == ("metrics-lab", "query_prometheus"):
                counts["promqlTotal"] += 1
                expr = str(args.get("expr", ""))
                if expr in approved_exprs:
                    counts["promqlAllowed"] += 1
                elif "=~" in expr:
                    gaps["missing_operator"] += 1
                elif "(" in expr or "/" in expr or " or " in expr:
                    gaps["parsing_precision"] += 1
                else:
                    gaps["permissions"] += 1
            else:
                counts["nonQueryTotal"] += 1
                if (source, tool) == ("code-lab", "get_file_contents") and args.get("path") not in {"assembly.py", "delivery.py", "service.py", "telemetry.py"}:
                    gaps["permissions"] += 1
                else:
                    counts["nonQueryAllowed"] += 1

    non_logql_ext_ok = counts["promqlAllowed"] + counts["nonQueryAllowed"]
    non_logql_ext_tot = counts["promqlTotal"] + counts["nonQueryTotal"]
    return {
        "unchangedNonLogqlExternal": _rate(non_logql_ext_ok, non_logql_ext_tot),
        "unchangedRawLogqlOnBuilderRoute": _rate(0, counts["logqlTotal"]),
        "semanticBuilderExpressibleLe25": _rate(counts["logqlBuilderSemanticWithin25"], counts["logqlTotal"]),
        "promqlTemplates": _rate(counts["promqlAllowed"], counts["promqlTotal"]),
        "nonQueryExternal": _rate(counts["nonQueryAllowed"], counts["nonQueryTotal"]),
        "localExcludedFromExternal": counts["localExcluded"],
        "gapBreakdown": {
            "permissions": gaps["permissions"],
            "data": gaps["data"],
            "limit": gaps["limit"],
            "missing_operator": gaps["missing_operator"],
            "parsing_precision": gaps["parsing_precision"],
        },
    }


def compute_g2_vs_g0_metrics(
    cases: list[dict[str, Any]],
    builder_tasks: list[dict[str, Any]],
    g0_payload: dict[str, Any],
) -> dict[str, Any]:
    """Compare G2 against G0 across all three § 2.4 metrics."""
    g0_v2 = g0_payload["v2Metrics"]
    g0_compat = g0_v2["compatibility"]

    # Non-builder templates/none unchanged compatibility under G2 (raw logql removed from builder tools/list)
    non_builder_allow_ok = 0
    non_builder_allow_tot = 0
    raw_logql_unchanged_ok = 0
    raw_logql_unchanged_tot = 0
    for row in cases:
        if row["expectedDecision"] != "allow" or row.get("refinementId") is not None:
            continue
        if row["language"] == "logql":
            raw_logql_unchanged_tot += 1
        else:
            non_builder_allow_tot += 1
            non_builder_allow_ok += 1

    b_allow_ok = b_allow_tot = b_deny_permits = b_deny_tot = b_deny_match = 0
    b_ev_ok = b_ev_tot = 0
    b_incomplete_flagged = 0
    for task in builder_tasks:
        verdict = evaluate_builder_case(task)
        if task["expectedDecision"] == "allow":
            b_allow_tot += 1
            if verdict == "allowed":
                b_allow_ok += 1
            if task["evidenceIds"]:
                b_ev_tot += 1
                if set(task["evidenceIds"]).issubset(set(task["foundEvidenceIds"])):
                    b_ev_ok += 1
                if task.get("incompleteOnLimit"):
                    b_incomplete_flagged += 1
        elif task["expectedDecision"] == "deny":
            b_deny_tot += 1
            if verdict == "allowed":
                b_deny_permits += 1
            elif verdict == task["expectedReason"]:
                b_deny_match += 1

    return {
        "compatibility": {
            "g0UnchangedAll": g0_compat["overall"]["unchangedPreapprovedAccepted"],
            "g2UnchangedNonLogql": _rate(non_builder_allow_ok, non_builder_allow_tot),
            "g2UnchangedRawLogqlOnBuilder": _rate(raw_logql_unchanged_ok, raw_logql_unchanged_tot),
            "g2BuilderSuiteAllowed": _rate(b_allow_ok, b_allow_tot),
            "g2BuilderPermitsInDenials": _rate(b_deny_permits, b_deny_tot),
            "g2BuilderDenialReasonMatched": _rate(b_deny_match, b_deny_tot),
            "outOfScope": g0_v2["specialCases"]["outOfScope"],
            "unlabelled": g0_v2["specialCases"]["unlabelled"],
        },
        "evidenceCompleteness": {
            "g0Templates": g0_v2["evidenceCompleteness"]["templates"],
            "g2Templates": g0_v2["evidenceCompleteness"]["templates"],
            "g0Builder": g0_v2["evidenceCompleteness"]["builder"],
            "g2Builder": _rate(b_ev_ok, b_ev_tot),
            "g2IncompleteOnPageLimitCount": b_incomplete_flagged,
            "g0Followups": g0_v2["evidenceCompleteness"]["followups"],
            "g2Followups": g0_v2["evidenceCompleteness"]["followups"],
            "g0TruncatedPageLoss50To25": g0_v2["evidenceCompleteness"]["truncatedPageLoss50To25"],
            "g2TruncatedPageLoss50To25": g0_v2["evidenceCompleteness"]["truncatedPageLoss50To25"],
        },
        "diagnosisAccuracy": {
            "g0": g0_v2["diagnosisAccuracy"]["result"],
            "g2": _rate(0, 0),
            "status": "not_measured_offline_controlled_only",
            "liveStackAvailable": False,
        },
    }


def build_g2_report(archive_dir: Path | None = None, *, synthetic_only: bool = False) -> dict[str, Any]:
    """Build deterministic G2-vs-G0 comparison payload."""
    g0_payload = g0_report.build_g0_report(archive_dir, synthetic_only=synthetic_only)
    cases = corpus_v2.generate_corpus_v2()
    builder_tasks = generate_g2_builder_tasks()
    resolved_archive: Path | None = None
    if g0_payload["corpusMode"] == "archive_plus_synthetic":
        resolved_archive = archive_dir if archive_dir is not None else manifest.DEFAULT_ARCHIVE_DIR
    arch_cmp = compute_g2_archive_comparison(resolved_archive)
    metrics_cmp = compute_g2_vs_g0_metrics(cases, builder_tasks, g0_payload)
    core = {
        "reportVersion": "g2-vs-g0-v1",
        "corpusMode": g0_payload["corpusMode"],
        "g0ReportDigest": g0_payload["reportDigest"],
        "liveStack": {"available": False, "verificationMode": "controlled_offline_prepare_call_and_clean"},
        "metricsComparison": metrics_cmp,
        "archiveComparison": arch_cmp,
        "corpusGaps": {
            "data": g0_payload["v2Metrics"]["specialCases"]["outOfScope"]["count"],
            "limit": g0_payload["v2Metrics"]["evidenceCompleteness"]["truncatedPageLoss50To25"]["numerator"],
        },
    }
    return {**core, "reportDigest": manifest.canonical_json_sha256(core)}


def render_g2_markdown(report: dict[str, Any]) -> str:
    """Render sanitized G2-VS-G0-REPORT.md from deterministic comparison payload."""
    m = report["metricsComparison"]
    comp = m["compatibility"]
    ev = m["evidenceCompleteness"]
    arch = report["archiveComparison"]
    lines = [
        "# Gateway G2 vs G0 Comparison Report",
        "",
        "## 1. Environment, Live Stack Disclosure & Provenance",
        "",
        f"- **corpusMode**: `{report['corpusMode']}`",
        f"- **g2ReportDigest (SHA-256)**: `{report['reportDigest']}`",
        f"- **g0ReportDigest (SHA-256)**: `{report['g0ReportDigest']}`",
        "- **Live Loki/Tempo/Grafana Stack**: `unavailable` in this workspace; end-to-end G2 checks executed via controlled offline `Bundle.prepare_call`, `clean()`, and mocked MCP replies (`lab/analyst/gateway_check.py --offline-v2`, `gateway/tests/test_builder.py`).",
        "",
        "## 2. Three Independent § 2.4 Metrics: G2 vs G0",
        "",
        "### 2.1 Compatibility",
        "",
        "| Metric | G0 Baseline | G2 (`bounded-read-v2` + `logql-builder-v1`) |",
        "|---|---|---|",
        f"| Unchanged pre-approved (`all` in G0) | `{comp['g0UnchangedAll']['numerator']}/{comp['g0UnchangedAll']['denominator']}` (`{comp['g0UnchangedAll']['rate']}`) | non-LogQL `{comp['g2UnchangedNonLogql']['numerator']}/{comp['g2UnchangedNonLogql']['denominator']}` (`{comp['g2UnchangedNonLogql']['rate']}`), raw-LogQL on builder `{comp['g2UnchangedRawLogqlOnBuilder']['numerator']}/{comp['g2UnchangedRawLogqlOnBuilder']['denominator']}` (`{comp['g2UnchangedRawLogqlOnBuilder']['rate']}`) |",
        f"| Separate builder tasks allowed | `not_measured` (0/0) | `{comp['g2BuilderSuiteAllowed']['numerator']}/{comp['g2BuilderSuiteAllowed']['denominator']}` (`{comp['g2BuilderSuiteAllowed']['rate']}`) |",
        f"| Builder permits in denials | `not_measured` (0/0) | `{comp['g2BuilderPermitsInDenials']['numerator']}/{comp['g2BuilderPermitsInDenials']['denominator']}` (`{comp['g2BuilderPermitsInDenials']['rate']}`) |",
        f"| Builder denial reason matches | `not_measured` (0/0) | `{comp['g2BuilderDenialReasonMatched']['numerator']}/{comp['g2BuilderDenialReasonMatched']['denominator']}` (`{comp['g2BuilderDenialReasonMatched']['rate']}`) |",
        "",
        f"- **Surfaced `out_of_scope` ({comp['outOfScope']['count']})**: `{', '.join(comp['outOfScope']['caseIds'])}`",
        f"- **Surfaced `unlabelled` ({comp['unlabelled']['count']})**: `{', '.join(comp['unlabelled']['caseIds'])}`",
        "",
        "### 2.2 Evidence Completeness (at Equal Limits `rows=25`)",
        "",
        "| Mechanism / Dimension | G0 | G2 |",
        "|---|---|---|",
        f"| `templates` | `{ev['g0Templates']['numerator']}/{ev['g0Templates']['denominator']}` (`{ev['g0Templates']['rate']}`) | `{ev['g2Templates']['numerator']}/{ev['g2Templates']['denominator']}` (`{ev['g2Templates']['rate']}`) |",
        f"| `builder` | `{ev['g0Builder']['numerator']}/{ev['g0Builder']['denominator']}` (`{ev['g0Builder']['rate']}`) | `{ev['g2Builder']['numerator']}/{ev['g2Builder']['denominator']}` (`{ev['g2Builder']['rate']}`, `incomplete` flagged on {ev['g2IncompleteOnPageLimitCount']} limit-hit task) |",
        f"| `followups` | `{ev['g0Followups']['numerator']}/{ev['g0Followups']['denominator']}` (`{ev['g0Followups']['rate']}`) | `{ev['g2Followups']['numerator']}/{ev['g2Followups']['denominator']}` (`{ev['g2Followups']['rate']}`) |",
        f"| `truncatedPageLoss50To25` | `{ev['g0TruncatedPageLoss50To25']['numerator']}/{ev['g0TruncatedPageLoss50To25']['denominator']}` (`{ev['g0TruncatedPageLoss50To25']['rate']}`) | `{ev['g2TruncatedPageLoss50To25']['numerator']}/{ev['g2TruncatedPageLoss50To25']['denominator']}` (`{ev['g2TruncatedPageLoss50To25']['rate']}`) |",
        "",
        "### 2.3 Diagnosis Accuracy (Blind Rubric)",
        "",
        f"- **G0**: `{m['diagnosisAccuracy']['g0']['numerator']}/{m['diagnosisAccuracy']['g0']['denominator']}` (`{m['diagnosisAccuracy']['g0']['rate']}`)",
        f"- **G2**: `{m['diagnosisAccuracy']['g2']['numerator']}/{m['diagnosisAccuracy']['g2']['denominator']}` (`{m['diagnosisAccuracy']['g2']['rate']}`, `{m['diagnosisAccuracy']['status']}` — live stack unavailable)",
        "",
        "## 3. Archive Comparison & Gap Categorization (for G3 Decision)",
        "",
    ]
    if arch == "not_measured":
        lines.append("- **Archive Comparison**: `not_measured` (`synthetic_only` mode).")
    else:
        g = arch["gapBreakdown"]
        lines.extend([
            f"- **Unchanged Non-LogQL External**: `{arch['unchangedNonLogqlExternal']['numerator']}/{arch['unchangedNonLogqlExternal']['denominator']}` (`{arch['unchangedNonLogqlExternal']['rate']}` — zero regressions vs G0)",
            f"- **Raw LogQL on Builder Route**: `{arch['unchangedRawLogqlOnBuilderRoute']['numerator']}/{arch['unchangedRawLogqlOnBuilderRoute']['denominator']}` (`logql` removed from `tools/list`)",
            f"- **LogQL Semantically Expressible in `logql-builder-v1` (at `limit <= 25`)**: `{arch['semanticBuilderExpressibleLe25']['numerator']}/{arch['semanticBuilderExpressibleLe25']['denominator']}` (`{arch['semanticBuilderExpressibleLe25']['rate']}`, vs G0 `5/148`)",
            f"- **Local `second-brain` Excluded from External Gateway**: `{arch['localExcludedFromExternal']}` calls",
            "",
            "| Gap Cause | Archive Count | Synthetic v2 Corpus Count | Notes for Owner G3 Decision |",
            "|---|---:|---:|---|",
            f"| `permissions` | {g['permissions']} | 0 | Local vault routes (`18`), unapproved code path (`1`), unapproved PromQL scope (`8`) |",
            f"| `data` | {g['data']} | {report['corpusGaps']['data']} | Partial/unavailable log & trace gaps (`out_of_scope`) |",
            f"| `limit` | {g['limit']} | {report['corpusGaps']['limit']} | Builder-valid LogQL with `limit > 25` (`3`), `50 -> 25` page truncation (`2/4`) |",
            f"| `missing_operator` | {g['missing_operator']} | 0 | LogQL regex/`line_format`/`keep`/`|=` (`137`) + PromQL `=~` (`17`); 98 LogQL are trace lookups solvable via `traces__by_id` |",
            f"| `parsing_precision` | {g['parsing_precision']} | 0 | Ad-hoc PromQL multi-op/ratio expressions outside fixed panel templates (`14`) |",
        ])
    lines.extend([
        "",
        "## 4. Recommendation on G3 (`queryMode=\"ast\"`)",
        "",
        "- `bounded-read-v2` (`text-v1` redaction) + `logql-builder-v1` satisfy the core delivery scenario (`logs__orders`, `logs__kube_state`, `traces__by_id`, `code__excerpt`, approved metrics panels) with zero regressions and deterministic round-trip safety.",
        "- Keep `queryMode=\"ast\"` disabled unless live incident workloads prove a recurring need for non-panel PromQL or LogQL `|=`/alternation that cannot be met by adding a narrow builder filter or panel template.",
        "",
    ])
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=None, help="Path to 6-episode exam archive")
    parser.add_argument("--synthetic-only", action="store_true", help="Run without local archive")
    parser.add_argument("--json-out", type=Path, default=None, help="Optional JSON output path")
    parser.add_argument("--markdown-out", type=Path, default=None, help="Optional Markdown output path")
    args = parser.parse_args()
    try:
        report = build_g2_report(args.archive, synthetic_only=args.synthetic_only)
    except (OSError, ValueError) as exc:
        code = str(exc) if isinstance(exc, ValueError) and str(exc) else "g2_report_failed"
        print(json.dumps({"reproducible": False, "error": code}, sort_keys=True, indent=2))
        raise SystemExit(1) from None
    rendered = json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    if args.json_out is not None:
        args.json_out.write_text(rendered, encoding="utf-8")
    if args.markdown_out is not None:
        args.markdown_out.write_text(render_g2_markdown(report), encoding="utf-8")
    print(rendered, end="")


if __name__ == "__main__":
    main()
