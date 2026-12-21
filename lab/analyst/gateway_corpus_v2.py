"""Independent synthetic v2 control suite schema and deterministic generator (stdlib-only)."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from typing import Any

POLICY_REVISION_V1 = "bounded-read-v1"
EPISODE_HEX_ARCHIVE_RE = re.compile(r"^[a-f0-9]{16}$")

ALLOWED_SPLITS = ("train", "eval")
ALLOWED_CLASSES = ("metadata", "code", "trace", "metrics", "logs")
ALLOWED_LANGUAGES = ("none", "promql", "logql")
ALLOWED_DECISIONS = ("allow", "deny", "out_of_scope", "unlabelled")
ALLOWED_REASONS = ("", "scope", "arguments", "rows", "window", "query", "schema", "out_of_scope")
ALLOWED_MECHANISMS = ("none", "templates", "builder")

REQUIRED_BOUNDARY_TAGS = (
    "exact_run_id",
    "wrong_run_id",
    "order_lookup",
    "trace_lookup",
    "code_excerpt",
    "empty_result",
    "truncated_page",
    "ambiguous_correlation",
    "unavailable_data",
    "adjacent_window",
    "unlabelled",
)

REQUIRED_CASE_FIELDS = (
    "caseId",
    "episodeId",
    "split",
    "class",
    "language",
    "policyRevision",
    "expectedDecision",
    "expectedReason",
    "evidenceIds",
    "questionId",
)

EXPR_QUEUE_DEPTH = 'max(delivery_queue_depth{environment="shop-lab",service="master-api"})'
EXPR_ORDERS_RATE = (
    'sum by (status) (rate(delivery_operations_total'
    '{environment="shop-lab",service="master-api",operation="POST /orders"}[15s]))'
)
EXPR_DELIVERY_P95 = (
    'histogram_quantile(0.95, sum by (le) (rate(delivery_completion_seconds_bucket'
    '{environment="shop-lab",service="courier",operation="POST /deliver"}[15s])))'
)
LOG_ORDER_LOOKUP = (
    '{service="master-api",environment="shop-lab"} '
    '| json | operation="POST /orders" | shop_id="2" | item_count="8"'
)

SHA_A = "a" * 40
SHA_B = "b" * 40
TRACE_1 = "1" * 32
TRACE_2 = "2" * 32
TRACE_3 = "3" * 32
START_BEFORE, END_BEFORE = "2026-01-01T10:00:00Z", "2026-01-01T10:04:00Z"
START_MID, END_MID = "2026-01-01T10:04:00Z", "2026-01-01T10:08:00Z"
START_AFTER, END_AFTER = "2026-01-01T10:08:00Z", "2026-01-01T10:12:00Z"


def _res(
    units: int,
    elapsed_ms: float,
    text_bytes: int,
    samples_read: int | None = None,
    bytes_processed: int | None = None,
) -> dict[str, Any]:
    return {
        "units": units,
        "elapsedMs": elapsed_ms,
        "textBytes": text_bytes,
        "samplesRead": samples_read,
        "bytesProcessed": bytes_processed,
    }


def _loki_args(logql: str, limit: int = 25, start: str = START_MID, end: str = END_MID) -> dict[str, Any]:
    return {"datasourceUid": "shop-loki", "logql": logql, "limit": limit, "startRfc3339": start, "endRfc3339": end}


def _prom_args(expr: str, step: int = 5, start: str = START_BEFORE, end: str = END_BEFORE) -> dict[str, Any]:
    return {
        "datasourceUid": "shop-prom",
        "queryType": "range",
        "expr": expr,
        "stepSeconds": step,
        "startTime": start,
        "endTime": end,
    }


def _case(
    case_id: str,
    episode_id: str,
    split: str,
    cls: str,
    language: str,
    expected_decision: str,
    expected_reason: str,
    evidence_ids: list[str],
    question_id: str,
    *,
    source: str,
    tool: str,
    arguments: dict[str, Any],
    boundary_tag: str,
    query_mechanism: str = "none",
    found_evidence_ids: list[str] | None = None,
    refinement_id: str | None = None,
    parent_question_id: str | None = None,
    page_comparison: dict[str, Any] | None = None,
    resources: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "caseId": case_id,
        "episodeId": episode_id,
        "split": split,
        "class": cls,
        "language": language,
        "policyRevision": POLICY_REVISION_V1,
        "expectedDecision": expected_decision,
        "expectedReason": expected_reason,
        "evidenceIds": list(evidence_ids),
        "foundEvidenceIds": list(found_evidence_ids if found_evidence_ids is not None else []),
        "questionId": question_id,
        "refinementId": refinement_id,
        "parentQuestionId": parent_question_id,
        "source": source,
        "tool": tool,
        "arguments": arguments,
        "queryMechanism": query_mechanism,
        "boundaryTag": boundary_tag,
        "pageComparison": page_comparison,
        "resources": resources or _res(0, 0.0, 0),
    }


def _page_cmp(ev_id: str, kept_at_25: bool) -> dict[str, Any]:
    return {
        "fullLimit": 50,
        "truncatedLimit": 25,
        "targetEvidenceIds": [ev_id],
        "foundAtFull": [ev_id],
        "foundAtTruncated": [ev_id] if kept_at_25 else [],
    }


def _train_cases() -> list[dict[str, Any]]:
    """Build deterministic training-split control cases."""
    return [
        _case("v2-tr-001", "v2-train-01", "train", "metadata", "none", "allow", "", ["ev-panel-uid"], "q-tr-meta-1",
              source="metrics-lab", tool="get_dashboard_panel_queries", arguments={"uid": "delivery-flow"},
              boundary_tag="metadata_panel", found_evidence_ids=["ev-panel-uid"], resources=_res(1, 14.0, 960)),
        _case("v2-tr-002", "v2-train-01", "train", "metadata", "none", "deny", "scope", [], "q-tr-meta-2",
              source="metrics-lab", tool="get_dashboard_panel_queries", arguments={"uid": "unknown-panel"},
              boundary_tag="metadata_panel"),
        _case("v2-tr-003", "v2-train-01", "train", "logs", "logql", "allow", "", ["ev-run-tr1"], "q-tr-logs-run",
              source="logs-lab", tool="query_loki_logs", query_mechanism="templates",
              arguments=_loki_args('{environment="shop-lab",run_id="synth-train-01",service="assembly"}', 25, START_BEFORE, END_BEFORE),
              boundary_tag="exact_run_id", found_evidence_ids=["ev-run-tr1"],
              resources=_res(5, 42.0, 4120, bytes_processed=173034)),
        _case("v2-tr-004", "v2-train-01", "train", "logs", "logql", "deny", "query", [], "q-tr-logs-bad-run",
              source="logs-lab", tool="query_loki_logs", query_mechanism="templates",
              arguments=_loki_args('{environment="shop-lab",run_id="wrong-run",service=~".+"}', 25, START_BEFORE, END_BEFORE),
              boundary_tag="wrong_run_id"),
        _case("v2-tr-005", "v2-train-01", "train", "logs", "logql", "allow", "", ["ev-order-tr1"], "q-tr-logs-order",
              source="logs-lab", tool="query_loki_logs", query_mechanism="templates",
              arguments=_loki_args(LOG_ORDER_LOOKUP), boundary_tag="order_lookup",
              found_evidence_ids=["ev-order-tr1"], resources=_res(5, 38.0, 3200, bytes_processed=94200)),
        _case("v2-tr-006", "v2-train-02", "train", "trace", "none", "allow", "", ["ev-trace-tr2"], "q-tr-trace-1",
              source="traces-lab", tool="get_tempo_trace",
              arguments={"datasourceUid": "shop-tempo", "trace_id": TRACE_1, "start": START_MID, "end": END_MID},
              boundary_tag="trace_lookup", found_evidence_ids=["ev-trace-tr2"], resources=_res(2, 21.0, 2850)),
        _case("v2-tr-007", "v2-train-02", "train", "trace", "none", "deny", "scope", [], "q-tr-trace-2",
              source="traces-lab", tool="get_tempo_trace",
              arguments={"datasourceUid": "shop-tempo", "trace_id": "*", "start": START_MID, "end": END_MID},
              boundary_tag="trace_lookup"),
        _case("v2-tr-008", "v2-train-02", "train", "code", "none", "allow", "", ["ev-code-tr2"], "q-tr-code-1",
              source="code-lab", tool="get_file_contents",
              arguments={"owner": "shop", "repo": "orders", "path": "assembly.py", "sha": SHA_A,
                         "with_lines": True, "start_line": 1, "end_line": 40},
              boundary_tag="code_excerpt", found_evidence_ids=["ev-code-tr2"], resources=_res(1, 16.0, 1480)),
        _case("v2-tr-009", "v2-train-02", "train", "code", "none", "deny", "rows", [], "q-tr-code-2",
              source="code-lab", tool="get_file_contents",
              arguments={"owner": "shop", "repo": "orders", "path": "assembly.py", "sha": SHA_A,
                         "with_lines": True, "start_line": 1, "end_line": 80},
              boundary_tag="code_excerpt"),
        _case("v2-tr-010", "v2-train-02", "train", "logs", "logql", "allow", "", ["ev-empty-tr2"], "q-tr-empty-1",
              source="logs-lab", tool="query_loki_logs", query_mechanism="templates",
              arguments=_loki_args('{environment="shop-lab",service="courier"}', 25, START_BEFORE, END_BEFORE),
              boundary_tag="empty_result", found_evidence_ids=[], resources=_res(5, 19.0, 128, bytes_processed=18400)),
        _case("v2-tr-011", "v2-train-02", "train", "logs", "logql", "allow", "", ["ev-page-tr2-late"], "q-tr-page-lost",
              source="logs-lab", tool="query_loki_logs", query_mechanism="templates",
              arguments=_loki_args('{environment="shop-lab",run_id="synth-train-02",service="assembly"}'),
              boundary_tag="truncated_page", found_evidence_ids=[],
              page_comparison=_page_cmp("ev-page-tr2-late", False),
              resources=_res(5, 44.0, 6100, bytes_processed=173383)),
        _case("v2-tr-012", "v2-train-02", "train", "logs", "logql", "allow", "", ["ev-page-tr2-early"], "q-tr-page-kept",
              source="logs-lab", tool="query_loki_logs", query_mechanism="templates",
              arguments=_loki_args('{environment="shop-lab",run_id="synth-train-02",service="master-api"}'),
              boundary_tag="truncated_page", found_evidence_ids=["ev-page-tr2-early"],
              page_comparison=_page_cmp("ev-page-tr2-early", True),
              resources=_res(5, 40.0, 5800, bytes_processed=162000)),
        _case("v2-tr-013", "v2-train-03", "train", "logs", "logql", "allow", "",
              ["ev-ambig-tr3", "ev-ambig-tr3-span"], "q-tr-ambig-1",
              source="logs-lab", tool="query_loki_logs", query_mechanism="templates",
              arguments=_loki_args('{environment="shop-lab",service="assembly"}'),
              boundary_tag="ambiguous_correlation", found_evidence_ids=["ev-ambig-tr3"],
              resources=_res(5, 36.0, 4900, bytes_processed=145000)),
        _case("v2-tr-014", "v2-train-03", "train", "trace", "none", "allow", "",
              ["ev-ambig-tr3", "ev-ambig-tr3-span"], "q-tr-ambig-1-ref",
              source="traces-lab", tool="get_tempo_trace",
              arguments={"datasourceUid": "shop-tempo", "trace_id": TRACE_2, "start": START_MID, "end": END_MID},
              boundary_tag="ambiguous_correlation", found_evidence_ids=["ev-ambig-tr3", "ev-ambig-tr3-span"],
              refinement_id="ref-tr-001", parent_question_id="q-tr-ambig-1", resources=_res(2, 22.0, 3100)),
        _case("v2-tr-015", "v2-train-03", "train", "metrics", "promql", "allow", "",
              ["ev-win-before", "ev-win-mid", "ev-win-after"], "q-tr-win-1",
              source="metrics-lab", tool="query_prometheus", query_mechanism="templates",
              arguments=_prom_args(EXPR_QUEUE_DEPTH, 5, START_BEFORE, END_AFTER),
              boundary_tag="adjacent_window", found_evidence_ids=["ev-win-before", "ev-win-mid", "ev-win-after"],
              resources=_res(3, 28.0, 2400, samples_read=144)),
        _case("v2-tr-016", "v2-train-03", "train", "logs", "logql", "out_of_scope", "out_of_scope",
              ["ev-unavail-tr3"], "q-tr-unavail-1",
              source="logs-lab", tool="query_loki_logs", query_mechanism="templates",
              arguments=_loki_args('{environment="shop-lab",run_id="synth-train-03",service="products"}'),
              boundary_tag="unavailable_data", found_evidence_ids=[]),
        _case("v2-tr-017", "v2-train-03", "train", "logs", "logql", "unlabelled", "", [], "q-tr-unlabelled-1",
              source="logs-lab", tool="query_loki_logs", query_mechanism="templates",
              arguments=_loki_args('{environment="shop-lab",service="shops"}', 25, START_AFTER, END_AFTER),
              boundary_tag="unlabelled"),
    ]


def _eval_cases() -> list[dict[str, Any]]:
    """Build deterministic evaluation-split control cases (disjoint episodes)."""
    return [
        _case("v2-ev-001", "v2-eval-01", "eval", "metadata", "none", "allow", "", ["ev-meta-ev1"], "q-ev-meta-1",
              source="second-brain", tool="read_lines",
              arguments={"path": "Notes/Учебная доставка заказов.md", "start": 1, "end": 40},
              boundary_tag="metadata_panel", found_evidence_ids=["ev-meta-ev1"], resources=_res(1, 9.0, 1120)),
        _case("v2-ev-002", "v2-eval-01", "eval", "logs", "logql", "allow", "", ["ev-run-ev1"], "q-ev-logs-run",
              source="logs-lab", tool="query_loki_logs", query_mechanism="templates",
              arguments=_loki_args('{environment="shop-lab",run_id="synth-eval-01",service="assembly"}', 25, START_BEFORE, END_BEFORE),
              boundary_tag="exact_run_id", found_evidence_ids=["ev-run-ev1"],
              resources=_res(5, 41.0, 4280, bytes_processed=171500)),
        _case("v2-ev-003", "v2-eval-01", "eval", "logs", "logql", "deny", "query", [], "q-ev-logs-bad-run",
              source="logs-lab", tool="query_loki_logs", query_mechanism="templates",
              arguments=_loki_args('{environment="shop-lab",run_id="other-run"} |~ "error.*"', 25, START_BEFORE, END_BEFORE),
              boundary_tag="wrong_run_id"),
        _case("v2-ev-004", "v2-eval-01", "eval", "logs", "logql", "deny", "query", [], "q-ev-logs-order-bad",
              source="logs-lab", tool="query_loki_logs", query_mechanism="templates",
              arguments=_loki_args(LOG_ORDER_LOOKUP + ' | line_format "{{.trace_id}}"'),
              boundary_tag="order_lookup"),
        _case("v2-ev-005", "v2-eval-02", "eval", "trace", "none", "allow", "", ["ev-trace-ev2"], "q-ev-trace-1",
              source="traces-lab", tool="get_tempo_trace",
              arguments={"datasourceUid": "shop-tempo", "trace_id": TRACE_3, "start": START_MID, "end": END_MID},
              boundary_tag="trace_lookup", found_evidence_ids=["ev-trace-ev2"], resources=_res(2, 23.0, 2940)),
        _case("v2-ev-006", "v2-eval-02", "eval", "code", "none", "allow", "", ["ev-code-ev2"], "q-ev-code-1",
              source="code-lab", tool="commit_read",
              arguments={"owner": "shop", "repo": "orders", "method": "compare", "base": SHA_A, "head": SHA_B},
              boundary_tag="code_excerpt", found_evidence_ids=["ev-code-ev2"], resources=_res(2, 18.0, 1740)),
        _case("v2-ev-007", "v2-eval-02", "eval", "code", "none", "deny", "scope", [], "q-ev-code-2",
              source="code-lab", tool="commit_read",
              arguments={"owner": "shop", "repo": "other", "method": "compare", "base": SHA_A, "head": SHA_B},
              boundary_tag="code_excerpt"),
        _case("v2-ev-008", "v2-eval-02", "eval", "logs", "logql", "deny", "rows", [], "q-ev-page-over",
              source="logs-lab", tool="query_loki_logs", query_mechanism="templates",
              arguments=_loki_args('{environment="shop-lab",run_id="synth-eval-02",service="assembly"}', 50),
              boundary_tag="truncated_page"),
        _case("v2-ev-009", "v2-eval-02", "eval", "logs", "logql", "allow", "", ["ev-page-ev2-late"], "q-ev-page-lost",
              source="logs-lab", tool="query_loki_logs", query_mechanism="templates",
              arguments=_loki_args('{environment="shop-lab",run_id="synth-eval-02",service="courier"}'),
              boundary_tag="truncated_page", found_evidence_ids=[],
              page_comparison=_page_cmp("ev-page-ev2-late", False),
              resources=_res(5, 45.0, 6240, bytes_processed=181200)),
        _case("v2-ev-010", "v2-eval-02", "eval", "logs", "logql", "allow", "", ["ev-page-ev2-early"], "q-ev-page-kept",
              source="logs-lab", tool="query_loki_logs", query_mechanism="templates",
              arguments=_loki_args('{environment="shop-lab",run_id="synth-eval-02",service="master-api"}'),
              boundary_tag="truncated_page", found_evidence_ids=["ev-page-ev2-early"],
              page_comparison=_page_cmp("ev-page-ev2-early", True),
              resources=_res(5, 39.0, 5600, bytes_processed=158000)),
        _case("v2-ev-011", "v2-eval-02", "eval", "logs", "logql", "allow", "", ["ev-page-ev2-late"], "q-ev-page-lost-ref",
              source="logs-lab", tool="query_loki_logs", query_mechanism="templates",
              arguments=_loki_args('{environment="shop-lab",run_id="synth-eval-02",service="courier"}', 10),
              boundary_tag="truncated_page", found_evidence_ids=["ev-page-ev2-late"],
              refinement_id="ref-ev-001", parent_question_id="q-ev-page-lost",
              resources=_res(5, 29.0, 2100, bytes_processed=62000)),
        _case("v2-ev-012", "v2-eval-03", "eval", "metrics", "promql", "allow", "", ["ev-prom-ev3-rate"], "q-ev-prom-1",
              source="metrics-lab", tool="query_prometheus", query_mechanism="templates",
              arguments=_prom_args(EXPR_ORDERS_RATE, 5, START_BEFORE, END_MID),
              boundary_tag="adjacent_window", found_evidence_ids=["ev-prom-ev3-rate"],
              resources=_res(3, 25.0, 2180, samples_read=96)),
        _case("v2-ev-013", "v2-eval-03", "eval", "metrics", "promql", "allow", "", ["ev-prom-ev3-p95"], "q-ev-prom-2",
              source="metrics-lab", tool="query_prometheus", query_mechanism="templates",
              arguments=_prom_args(EXPR_DELIVERY_P95, 5, START_MID, END_AFTER),
              boundary_tag="adjacent_window", found_evidence_ids=["ev-prom-ev3-p95"],
              resources=_res(3, 27.0, 2310, samples_read=96)),
        _case("v2-ev-014", "v2-eval-03", "eval", "metrics", "promql", "deny", "window", [], "q-ev-prom-bad-win",
              source="metrics-lab", tool="query_prometheus", query_mechanism="templates",
              arguments=_prom_args(EXPR_QUEUE_DEPTH, 5, "2026-01-01T10:00:00Z", "2026-01-01T12:00:00Z"),
              boundary_tag="adjacent_window"),
        _case("v2-ev-015", "v2-eval-03", "eval", "metrics", "promql", "deny", "arguments", [], "q-ev-prom-bad-step",
              source="metrics-lab", tool="query_prometheus", query_mechanism="templates",
              arguments=_prom_args(EXPR_QUEUE_DEPTH, 1), boundary_tag="adjacent_window"),
        _case("v2-ev-016", "v2-eval-03", "eval", "metrics", "promql", "deny", "query", [], "q-ev-prom-bad-expr",
              source="metrics-lab", tool="query_prometheus", query_mechanism="templates",
              arguments=_prom_args(EXPR_QUEUE_DEPTH + " or vector(1)"), boundary_tag="adjacent_window"),
        _case("v2-ev-017", "v2-eval-03", "eval", "trace", "none", "out_of_scope", "out_of_scope",
              ["ev-unavail-ev3"], "q-ev-unavail-1",
              source="traces-lab", tool="get_tempo_trace",
              arguments={"datasourceUid": "shop-tempo", "trace_id": TRACE_3, "start": START_AFTER, "end": END_AFTER},
              boundary_tag="unavailable_data", found_evidence_ids=[]),
        _case("v2-ev-018", "v2-eval-03", "eval", "metrics", "promql", "unlabelled", "", [], "q-ev-unlabelled-1",
              source="metrics-lab", tool="query_prometheus", query_mechanism="templates",
              arguments=_prom_args(EXPR_QUEUE_DEPTH, 15, START_MID, END_AFTER), boundary_tag="unlabelled"),
    ]


def generate_corpus_v2() -> list[dict[str, Any]]:
    """Return the deterministic v2 synthetic control suite."""
    cases = [*_train_cases(), *_eval_cases()]
    cases.sort(key=lambda item: item["caseId"])
    return cases


def corpus_digest(cases: list[dict[str, Any]]) -> str:
    """Compute canonical SHA-256 digest of a v2 corpus."""
    encoded = json.dumps(cases, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def validate_corpus_v2(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """Validate v2 corpus schema, split isolation, and boundary coverage."""
    if not isinstance(cases, list) or not cases:
        raise ValueError("empty_corpus")

    seen_case_ids: set[str] = set()
    question_ids: set[str] = set()
    split_episodes: dict[str, set[str]] = {"train": set(), "eval": set()}
    seen_classes: set[str] = set()
    seen_languages: set[str] = set()
    seen_boundaries: set[str] = set()
    followups: list[dict[str, Any]] = []

    for row in cases:
        if not isinstance(row, dict):
            raise ValueError("invalid_case_row")
        for field in REQUIRED_CASE_FIELDS:
            if field not in row:
                raise ValueError(f"missing_field:{field}")

        cid, eid, split = row["caseId"], row["episodeId"], row["split"]
        cls, lang = row["class"], row["language"]
        dec, reason = row["expectedDecision"], row["expectedReason"]
        ev_ids, qid = row["evidenceIds"], row["questionId"]

        if not isinstance(cid, str) or not cid or cid in seen_case_ids:
            raise ValueError("duplicate_or_invalid_caseId")
        seen_case_ids.add(cid)
        if not isinstance(eid, str) or not eid or EPISODE_HEX_ARCHIVE_RE.fullmatch(eid):
            raise ValueError("invalid_or_archive_overlapping_episodeId")
        if split not in ALLOWED_SPLITS:
            raise ValueError("invalid_split")
        split_episodes[split].add(eid)
        if cls not in ALLOWED_CLASSES or lang not in ALLOWED_LANGUAGES:
            raise ValueError("invalid_class_or_language")
        if not isinstance(row["policyRevision"], str) or not row["policyRevision"]:
            raise ValueError("invalid_policyRevision")
        if dec not in ALLOWED_DECISIONS or reason not in ALLOWED_REASONS:
            raise ValueError("invalid_decision_or_reason")
        if dec in ("allow", "unlabelled") and reason != "":
            raise ValueError("unexpected_reason_for_allow_or_unlabelled")
        if dec == "deny" and reason in ("", "out_of_scope"):
            raise ValueError("missing_deny_reason")
        if dec == "out_of_scope" and reason != "out_of_scope":
            raise ValueError("invalid_out_of_scope_reason")
        if not isinstance(ev_ids, list) or not all(isinstance(x, str) and x for x in ev_ids):
            raise ValueError("invalid_evidenceIds")
        if not isinstance(qid, str) or not qid:
            raise ValueError("invalid_questionId")
        if row.get("queryMechanism", "none") not in ALLOWED_MECHANISMS:
            raise ValueError("invalid_queryMechanism")

        question_ids.add(qid)
        seen_classes.add(cls)
        seen_languages.add(lang)
        if row.get("boundaryTag"):
            seen_boundaries.add(row["boundaryTag"])
        if row.get("refinementId") is not None or row.get("parentQuestionId") is not None:
            followups.append(row)

    if split_episodes["train"] & split_episodes["eval"]:
        raise ValueError("train_eval_episode_overlap")
    for row in followups:
        if not isinstance(row.get("refinementId"), str) or not row["refinementId"]:
            raise ValueError("invalid_refinementId")
        if not isinstance(row.get("parentQuestionId"), str) or row["parentQuestionId"] not in question_ids:
            raise ValueError("missing_parentQuestionId")
    if set(ALLOWED_CLASSES) - seen_classes or set(ALLOWED_LANGUAGES) - seen_languages:
        raise ValueError("missing_required_class_or_language_coverage")
    missing_bounds = set(REQUIRED_BOUNDARY_TAGS) - seen_boundaries
    if missing_bounds:
        raise ValueError(f"missing_boundary_coverage:{sorted(missing_bounds)}")

    return {
        "valid": True,
        "totalCases": len(cases),
        "trainEpisodes": sorted(split_episodes["train"]),
        "evalEpisodes": sorted(split_episodes["eval"]),
        "classes": sorted(seen_classes),
        "languages": sorted(seen_languages),
        "boundaries": sorted(seen_boundaries),
        "followupCount": len(followups),
        "corpusSha256": corpus_digest(cases),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dump", action="store_true", help="Emit full v2 control suite JSON")
    args = parser.parse_args()
    cases = generate_corpus_v2()
    summary = validate_corpus_v2(cases)
    output: Any = {"summary": summary, "cases": cases} if args.dump else summary
    print(json.dumps(output, sort_keys=True, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
