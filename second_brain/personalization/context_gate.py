"""Pure Layer 3 GateReport validation, threshold checks, and Variant B escalation routing."""

from __future__ import annotations

from typing import Any, Mapping

from .primitives import CONTROL_CHARS_RE
from .context_repo import ContextBook
from .context_stage import approved_snapshot_card

GATE_VERSION = "v1"
GATE_EXECUTORS: tuple[str, ...] = ("client_subagents", "core_evaluator")
SECURITY_VERDICTS: tuple[str, ...] = ("pass", "escalate_to_ui", "block", "fail", "reject")
CONFLICT_STATUSES: tuple[str, ...] = ("none", "minor", "conflict")
GATE_VERDICTS: tuple[str, ...] = ("pass", "escalate_to_ui", "reject")
BACKGROUND_SOURCES: frozenset[str] = frozenset({
    "schedule-run", "nightly-inbox", "inbox-apply", "scheduled", "background",
})
LIFECYCLE_APPLY_ACTIONS: frozenset[str] = frozenset({
    "pause", "resume", "revoke", "forget_proposal",
})
CLARITY_MIN_SCORE = 80
TRIGGER_MIN_F1 = 0.85
TRIGGER_MAX_UNCLEAR = 0.15
MAX_GATE_ITERATIONS = 2


def _is_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and type(val) is not bool


def is_background_source(session_context: Any) -> bool:
    """Return True if sessionContext.source indicates a forbidden scheduled/background mode."""
    if not isinstance(session_context, Mapping):
        return False
    source = session_context.get("source")
    return isinstance(source, str) and source.strip().lower() in BACKGROUND_SOURCES


def validate_gate_report(raw: Any, *, require_ab: bool = True) -> dict[str, Any]:
    """Strictly validate Stage 4/5 GateReport JSON schema and return a normalized dict."""
    if not isinstance(raw, Mapping):
        raise ValueError("invalid_gate_report")
    required = {
        "gateVersion", "executor", "bodyHash", "iterations", "securityVerdict",
        "clarityScore", "conflictStatus", "triggerF1", "triggerUnclearRate",
        "summaryBullets", "verdict",
    }
    optional = {"abEval", "metrics"}
    keys = set(raw.keys())
    if required - keys or keys - (required | optional):
        raise ValueError("invalid_gate_report")
    if raw["gateVersion"] != GATE_VERSION or raw["executor"] not in GATE_EXECUTORS:
        raise ValueError("invalid_gate_report")
    body_hash = raw["bodyHash"]
    if not isinstance(body_hash, str) or not body_hash.startswith("sha256:") or len(body_hash) != 71:
        raise ValueError("invalid_gate_report")
    iterations = raw["iterations"]
    if type(iterations) is not int or iterations < 1:
        raise ValueError("invalid_gate_report")
    if raw["securityVerdict"] not in SECURITY_VERDICTS:
        raise ValueError("invalid_gate_report")
    clarity = raw["clarityScore"]
    if not _is_num(clarity) or not (0 <= float(clarity) <= 100):
        raise ValueError("invalid_gate_report")
    if raw["conflictStatus"] not in CONFLICT_STATUSES:
        raise ValueError("invalid_gate_report")
    f1 = raw["triggerF1"]
    unclear = raw["triggerUnclearRate"]
    if not _is_num(f1) or not (0.0 <= float(f1) <= 1.0):
        raise ValueError("invalid_gate_report")
    if not _is_num(unclear) or not (0.0 <= float(unclear) <= 1.0):
        raise ValueError("invalid_gate_report")
    bullets_raw = raw["summaryBullets"]
    if not isinstance(bullets_raw, list) or not (1 <= len(bullets_raw) <= 3):
        raise ValueError("invalid_gate_report")
    bullets: list[str] = []
    for b in bullets_raw:
        if not isinstance(b, str) or not b.strip() or len(b.strip()) > 300 or CONTROL_CHARS_RE.search(b) is not None:
            raise ValueError("invalid_gate_report")
        bullets.append(b.strip())
    if raw["verdict"] not in GATE_VERDICTS:
        raise ValueError("invalid_gate_report")

    ab_norm: dict[str, Any] | None = None
    raw_ab = raw.get("abEval")
    if raw_ab is None:
        if require_ab:
            raise ValueError("invalid_gate_report")
    else:
        if not isinstance(raw_ab, Mapping):
            raise ValueError("invalid_gate_report")
        ab_req = {"scenariosRun", "baselinePassRate", "candidatePassRate", "netLift", "regressions", "tokenOverheadPct"}
        if set(raw_ab.keys()) != ab_req:
            raise ValueError("invalid_gate_report")
        if type(raw_ab["scenariosRun"]) is not int or raw_ab["scenariosRun"] < 1:
            raise ValueError("invalid_gate_report")
        if type(raw_ab["regressions"]) is not int or raw_ab["regressions"] < 0:
            raise ValueError("invalid_gate_report")
        for key in ("baselinePassRate", "candidatePassRate"):
            if not _is_num(raw_ab[key]) or not (0.0 <= float(raw_ab[key]) <= 1.0):
                raise ValueError("invalid_gate_report")
        if not _is_num(raw_ab["netLift"]) or not (-1.0 <= float(raw_ab["netLift"]) <= 1.0):
            raise ValueError("invalid_gate_report")
        if not _is_num(raw_ab["tokenOverheadPct"]):
            raise ValueError("invalid_gate_report")
        ab_norm = {
            "scenariosRun": int(raw_ab["scenariosRun"]),
            "baselinePassRate": float(raw_ab["baselinePassRate"]),
            "candidatePassRate": float(raw_ab["candidatePassRate"]),
            "netLift": float(raw_ab["netLift"]),
            "regressions": int(raw_ab["regressions"]),
            "tokenOverheadPct": float(raw_ab["tokenOverheadPct"]),
        }

    out: dict[str, Any] = {
        "gateVersion": GATE_VERSION,
        "executor": str(raw["executor"]),
        "bodyHash": body_hash,
        "iterations": iterations,
        "securityVerdict": str(raw["securityVerdict"]),
        "clarityScore": round(float(clarity), 2) if isinstance(clarity, float) else int(clarity),
        "conflictStatus": str(raw["conflictStatus"]),
        "triggerF1": float(f1),
        "triggerUnclearRate": float(unclear),
        "summaryBullets": bullets,
        "verdict": str(raw["verdict"]),
    }
    if ab_norm is not None:
        out["abEval"] = ab_norm
    if isinstance(raw.get("metrics"), Mapping):
        out["metrics"] = dict(raw["metrics"])
    return out


def check_gate_thresholds(
    gate_report: Mapping[str, Any],
    *,
    expected_body_hash: str,
    require_ab: bool = True,
) -> tuple[str | None, str | None]:
    """Verify Layer 3 core gate invariants; return (errorCode, detail) or (None, None)."""
    if gate_report.get("bodyHash") != expected_body_hash:
        return "body_hash_mismatch", "Хеш тела навыка не совпадает с gateReport.bodyHash."
    if gate_report.get("securityVerdict") != "pass":
        return "security_verdict_failed", f"Аудит безопасности не пройден: {gate_report.get('securityVerdict')}."
    ab = gate_report.get("abEval")
    if require_ab and not isinstance(ab, Mapping):
        return "gate_threshold_not_met", "Отсутствуют результаты слепого A/B-прогона (abEval)."
    if isinstance(ab, Mapping):
        if float(ab["netLift"]) <= 0.0:
            return "zero_net_lift", "Слепой A/B-прогон не показал прироста (Net Lift <= 0%); навык избыточен."
        if int(ab["regressions"]) > 0:
            return "gate_threshold_not_met", f"Обнаружены регрессии активных навыков: {ab['regressions']}."
    if int(gate_report["iterations"]) > MAX_GATE_ITERATIONS:
        return "gate_threshold_not_met", f"Превышен лимит итераций доработки ({gate_report['iterations']} > {MAX_GATE_ITERATIONS})."
    if float(gate_report["clarityScore"]) < CLARITY_MIN_SCORE:
        return "gate_threshold_not_met", f"Clarity score {gate_report['clarityScore']} ниже порога {CLARITY_MIN_SCORE}."
    if float(gate_report["triggerF1"]) < TRIGGER_MIN_F1:
        return "gate_threshold_not_met", f"Trigger F1 {gate_report['triggerF1']} ниже порога {TRIGGER_MIN_F1}."
    if float(gate_report["triggerUnclearRate"]) > TRIGGER_MAX_UNCLEAR:
        return "gate_threshold_not_met", f"Доля unclear {gate_report['triggerUnclearRate']} выше порога {TRIGGER_MAX_UNCLEAR}."
    if gate_report.get("verdict") == "reject":
        return "gate_threshold_not_met", "Гейт вернул вердикт reject."
    return None, None


def enrich_gate_report_with_lint(
    gate_report: Mapping[str, Any],
    lint_result: Mapping[str, Any],
) -> dict[str, Any]:
    """Attach core Layer 0 metrics summary onto GateReport for UI passport cards and #ops audit."""
    metrics = lint_result.get("metrics") or {}
    out = dict(gate_report)
    out["metrics"] = {
        "bodyTokens": int(metrics.get("bodyTokens", 0)),
        "maxTokens": int(metrics.get("maxTokens", 500)),
        "atomicRules": int(metrics.get("atomicRules", 0)),
        "maxRules": int(metrics.get("maxRules", 7)),
    }
    return out


def _collect_change_scopes_and_purposes(
    book: ContextBook,
    norm_change: Mapping[str, Any],
) -> tuple[list[str], list[str]]:
    action = str(norm_change["action"])
    kinds: list[str] = []
    purposes: list[str] = []
    if action in ("save_pair", "save_binding"):
        bd = norm_change["binding"]
        kinds.append(str(bd["target"]["kind"]))
        purposes.append(str(bd["purpose"]))
        if action == "save_binding" and isinstance(bd.get("id"), str):
            existing_id = str(bd["id"])
            existing_item = book.items.get(existing_id)
            if existing_item is not None and existing_item.get("kind") == "context_binding":
                existing_card = approved_snapshot_card(book, existing_item) or book.cards.get(existing_id)
                if isinstance(existing_card, Mapping):
                    ex_target = existing_card.get("target")
                    if isinstance(ex_target, Mapping) and isinstance(ex_target.get("kind"), str):
                        kinds.append(str(ex_target["kind"]))
                    if isinstance(existing_card.get("purpose"), str):
                        purposes.append(str(existing_card["purpose"]))
        return kinds, purposes
    sk = norm_change["skill"]
    sid = sk.get("id")
    if not isinstance(sid, str):
        return kinds, purposes
    for bid, b_item in sorted(book.items.items()):
        if b_item.get("kind") != "context_binding" or b_item.get("status") == "revoked":
            continue
        b_card = approved_snapshot_card(book, b_item) or book.cards.get(bid)
        if not isinstance(b_card, Mapping) or b_card.get("skillId") != sid:
            continue
        t_obj = b_card.get("target")
        if isinstance(t_obj, Mapping) and isinstance(t_obj.get("kind"), str):
            kinds.append(str(t_obj["kind"]))
        if isinstance(b_card.get("purpose"), str):
            purposes.append(str(b_card["purpose"]))
    return kinds, purposes


def evaluate_escalation_reasons(
    book: ContextBook,
    *,
    norm_change: Mapping[str, Any],
    session_context: Any,
    gate_report: Mapping[str, Any],
    lint_result: Mapping[str, Any],
) -> list[str]:
    """Return deterministic list of Variant B escalation reason codes (empty iff AUTO_APPROVE permitted)."""
    reasons: list[str] = []
    if not bool(book.control.get("allowInteractiveSkills", False)):
        reasons.append("interactive_disabled")
    kinds, purposes = _collect_change_scopes_and_purposes(book, norm_change)
    if "vault" in kinds:
        reasons.append("scope_vault")
    if not kinds or any(k not in ("project", "direction", "vault") for k in kinds):
        if "scope_vault" not in reasons or any(k not in ("project", "direction", "vault") for k in kinds):
            if "scope_requires_review" not in reasons:
                reasons.append("scope_requires_review")
    if "deliverable" in purposes:
        reasons.append("purpose_deliverable")
    if not isinstance(session_context, Mapping) or session_context.get("tainted") is not False:
        reasons.append("session_tainted")
    if gate_report.get("conflictStatus") != "none":
        reasons.append("skill_conflict")
    if lint_result.get("triggerOverlaps"):
        reasons.append("trigger_overlap")
    if gate_report.get("verdict") == "escalate_to_ui":
        reasons.append("reviewer_disagreement")
    return reasons
