"""Deterministic external-scheduler job orchestrator (Stage 1A.5)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from ..core import api as core_api, op_log_db, primitives, schedule_store, storage
from ..personalization import api as personalization_api
from ..planning import api as planning_api
from ..reports import api as reports_api
from . import context_gate_apply, draft_tx, egress_policy, glossary_triage, ops_recovery, vault_check

SUPPORTED_JOBS = core_api.VALID_JOBS


def _zone(tz_name: str) -> ZoneInfo | timezone:
    return timezone.utc if tz_name == "UTC" else ZoneInfo(tz_name)


def _period_for_day(now_utc: datetime, tz_name: str) -> tuple[str, str, bool]:
    z = _zone(tz_name)
    d = now_utc.astimezone(z).date()
    nd = d + timedelta(days=1)
    dst = datetime(d.year, d.month, d.day, tzinfo=z).utcoffset() != datetime(nd.year, nd.month, nd.day, tzinfo=z).utcoffset()
    iso = d.isoformat()
    return iso, iso, dst


def _period_spans_dst(start_iso: str, end_iso: str, tz_name: str) -> bool:
    z = _zone(tz_name)
    sd, ed = datetime.fromisoformat(start_iso).date(), datetime.fromisoformat(end_iso).date() + timedelta(days=1)
    return datetime(sd.year, sd.month, sd.day, tzinfo=z).utcoffset() != datetime(ed.year, ed.month, ed.day, tzinfo=z).utcoffset()


def _base_meta(
    job: str, *, tz_name: str, p_start: str, p_end: str, dst: bool, egress: Mapping[str, Any], dry_run: bool,
) -> dict[str, Any]:
    return {
        "job": job, "dryRun": dry_run, "timezone": tz_name, "periodStart": p_start, "periodEnd": p_end,
        "dstTransition": dst, "egress": dict(egress), "mode": egress.get("effectiveMode", "local_only"),
        "bytesOutbound": 0, "exitCode": 0,
    }


def _existing_run_outcome(
    job: str, existing: Mapping[str, Any], *, tz_name: str, dst: bool, egress: Mapping[str, Any],
) -> dict[str, Any] | None:
    st = str(existing["status"])
    insp = {
        "runId": existing["runId"], "runStatus": st, "startedAt": existing["startedAt"],
        "finishedAt": existing.get("finishedAt"), "draftId": existing.get("draftId"),
        "draftStatus": existing.get("draftStatus"), "opId": existing.get("opId"),
        "opStatus": existing.get("opStatus"), "decisionStatus": existing.get("decisionStatus"),
        "discardReason": existing.get("discardReason"),
    }
    base = _base_meta(job, tz_name=tz_name, p_start=existing["periodStart"], p_end=existing["periodEnd"], dst=dst, egress=egress, dry_run=False)
    if st == "running":
        return {**base, "jobKey": existing["jobKey"], "runId": existing["runId"], "status": "already_running",
                "diagnosticReason": "already_running", "skipped": True, "inspection": insp,
                "draftId": existing.get("draftId"), "opId": existing.get("opId")}
    if st in schedule_store.HANDLED_RUN_STATUSES or existing.get("draftStatus") in ("committed", "discarded"):
        return {**base, "jobKey": existing["jobKey"], "runId": existing["runId"], "status": "already_handled",
                "previousStatus": st, "diagnosticReason": "already_handled", "skipped": True, "inspection": insp,
                "draftId": existing.get("draftId"), "opId": existing.get("opId"),
                "decisionStatus": existing.get("decisionStatus"), "discardReason": existing.get("discardReason")}
    return None


def _dry_status_for_existing(existing: Mapping[str, Any] | None, default_action: str, dst: bool) -> tuple[str, str | None]:
    if existing is not None:
        if existing["status"] == "running":
            return "already_running", "already_running"
        if existing["status"] in schedule_store.HANDLED_RUN_STATUSES or existing.get("draftStatus") in ("committed", "discarded"):
            return "already_handled", "already_handled"
    return default_action, ("dst_transition" if dst else None)


def _run_health_check(
    root: Path, *, binding: str, policy: Mapping[str, Any], dry_run: bool, include_links: bool,
    now_utc: datetime, tz_name: str, state_home: Path | str | None,
) -> dict[str, Any]:
    job_cfg = (policy.get("jobs") or {}).get("health-check") or {}
    if job_cfg.get("enabled") is False:
        return {"job": "health-check", "status": "disabled", "diagnosticReason": "job_disabled", "skipped": True, "dryRun": dry_run, "timezone": tz_name, "exitCode": 0}
    eff_links = bool(include_links or job_cfg.get("include_links", False))
    p_start, p_end, dst = _period_for_day(now_utc, tz_name)
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    job_key = f"{binding}:health-check:{p_start}:{p_end}:{tz_name}"
    egress = egress_policy.evaluate_egress(root, job="health-check", require_external=False, policy=policy)
    meta = _base_meta("health-check", tz_name=tz_name, p_start=p_start, p_end=p_end, dst=dst, egress=egress, dry_run=dry_run)
    if dry_run:
        existing = schedule_store.get_schedule_run(root, job_key, state_home=state_home)
        planned, reason = _dry_status_for_existing(existing, "run_health_check", dst)
        planned_expired = glossary_triage.plan_expired_glossary_archive(root, now=now_iso)
        dead_audit = context_gate_apply.audit_dead_context_skills(root, now=now_iso)
        return {
            **meta, "jobKey": job_key, "status": "dry_run", "plannedAction": planned,
            "includeLinks": eff_links, "plannedExpiredGlossaryCount": int(planned_expired["count"]),
            "deadSkillsCount": int(dead_audit["deadSkillsCount"]),
            "deadSkills": dead_audit["deadSkills"],
            "diagnosticReason": reason,
        }
    res = schedule_store.reserve_schedule_run(
        root, job_key=job_key, job="health-check", tz_name=tz_name, period_start=p_start, period_end=p_end,
        allow_reclaim_statuses=("failed", "refused_egress"), state_home=state_home,
    )
    if not res["reserved"]:
        return _existing_run_outcome("health-check", res["existing"], tz_name=tz_name, dst=dst, egress=egress) or {}
    run_id = res["run"]["runId"]
    try:
        auto_arch = glossary_triage.auto_archive_expired_glossary(root, now=now_iso, state_home=state_home)
        dead_audit = context_gate_apply.audit_dead_context_skills(root, now=now_iso)
        chk = vault_check.check_vault(root, snapshot="new", links=False)
        links_res = vault_check.check_vault(root, links=True) if eff_links else None
        cst = str(chk.get("status", "incomplete"))
        ecode = 1 if (cst in ("issues", "incomplete") or (links_res is not None and links_res.get("status") in ("issues", "incomplete"))) else 0
        arch_count = int(auto_arch.get("archivedCount", 0))
        arch_op_id = auto_arch.get("opId")
        dead_count = int(dead_audit["deadSkillsCount"])
        schedule_store.finalize_schedule_run(
            root, run_id, status="completed", op_id=arch_op_id,
            summary={
                "checkStatus": cst, "exitCode": ecode, "snapshot": chk.get("snapshot"),
                "archivedExpiredGlossaryCount": arch_count, "glossaryAutoArchiveOpId": arch_op_id,
                "deadSkillsCount": dead_count,
            },
            state_home=state_home,
        )
        out = {
            **meta, "runId": run_id, "jobKey": job_key, "status": cst, "runStatus": "completed", "checkStatus": cst,
            "snapshot": chk.get("snapshot"), "exitCode": ecode, "skipped": False,
            "archivedExpiredGlossaryCount": arch_count, "glossaryAutoArchiveOpId": arch_op_id, "opId": arch_op_id,
            "deadSkillsCount": dead_count, "deadSkills": dead_audit["deadSkills"],
            "diagnosticReason": "dst_transition" if dst else None,
        }
        if chk.get("snapshotWarning") is not None:
            out["snapshotWarning"] = chk["snapshotWarning"]
        if links_res is not None:
            out["links"] = links_res
        return out
    except BaseException:
        schedule_store.finalize_schedule_run(root, run_id, status="failed", summary={"error": "health_check_failed"}, state_home=state_home)
        raise


def _select_weekly_plan(root: Path, plan_id: str | None, policy: Mapping[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
    target_id = plan_id if plan_id is not None else ((policy.get("jobs") or {}).get("weekly-review") or {}).get("plan_id")
    svc = planning_api.Planning(root)
    with storage.vault_lock(root, write=False):
        plans = [svc.plan_view(p, rec) for p, _, rec, _ in svc.entries("plan")]
    if target_id is not None:
        matched = [p for p in plans if p["id"] == target_id]
        if not matched:
            raise FileNotFoundError(f"План не найден: {target_id}")
        if matched[0]["status"] != "closed":
            raise ValueError("Для недельного обзора выберите закрытый план. Открытый план не закрывается автоматически.")
        return target_id, matched[0]
    closed = sorted((p for p in plans if p["status"] == "closed"), key=lambda p: (str(p.get("closedAt") or ""), p["id"]), reverse=True)
    if not closed:
        return None, None
    if len(closed) > 1:
        return None, {"_candidates": [{"id": p["id"], "title": p["title"], "closedAt": p.get("closedAt")} for p in closed]}
    return str(closed[0]["id"]), closed[0]


def _run_weekly_review(
    root: Path, *, binding: str, policy: Mapping[str, Any], plan_id: str | None, dry_run: bool, tz_name: str, state_home: Path | str | None,
) -> dict[str, Any]:
    job_cfg = (policy.get("jobs") or {}).get("weekly-review") or {}
    if job_cfg.get("enabled") is False:
        return {"job": "weekly-review", "status": "disabled", "diagnosticReason": "job_disabled", "skipped": True, "dryRun": dry_run, "timezone": tz_name, "exitCode": 0}
    egress = egress_policy.evaluate_egress(root, job="weekly-review", require_external=False, policy=policy)
    target_id, plan_info = _select_weekly_plan(root, plan_id, policy)
    if target_id is None:
        st = "needs_selection" if (plan_info and "_candidates" in plan_info) else "no_work"
        out: dict[str, Any] = {"job": "weekly-review", "status": st, "diagnosticReason": st, "dryRun": dry_run,
                                "skipped": False, "timezone": tz_name, "egress": egress, "mode": "local_only", "exitCode": 0}
        if plan_info and "_candidates" in plan_info:
            out["candidates"] = plan_info["_candidates"]
        return out
    assert plan_info is not None
    prep = reports_api.prepare_weekly_review_plan(root, target_id, timezone_name=tz_name, for_draft=True)
    replayed = bool(prep.get("replayed"))
    info = prep["issue"] if replayed else prep["detail"]
    p_start, p_end = str(info["start"]), str(info["end"])
    dst = _period_spans_dst(p_start, p_end, tz_name)
    job_key = f"{binding}:weekly-review:{target_id}:{p_start}:{p_end}:{tz_name}"
    meta = _base_meta("weekly-review", tz_name=tz_name, p_start=p_start, p_end=p_end, dst=dst, egress=egress, dry_run=dry_run)
    if dry_run:
        existing = schedule_store.get_schedule_run(root, job_key, state_home=state_home)
        planned, reason = _dry_status_for_existing(existing, "return_existing_issue" if replayed else "stage_weekly_review_draft", dst)
        return {**meta, "jobKey": job_key, "planId": target_id, "status": "dry_run", "plannedAction": planned, "replayed": replayed, "diagnosticReason": reason}
    res = schedule_store.reserve_schedule_run(
        root, job_key=job_key, job="weekly-review", tz_name=tz_name, period_start=p_start, period_end=p_end,
        allow_reclaim_statuses=("failed", "refused_egress"), state_home=state_home,
    )
    if not res["reserved"]:
        out = _existing_run_outcome("weekly-review", res["existing"], tz_name=tz_name, dst=dst, egress=egress) or {}
        if replayed:
            out.update({"issue": prep["issue"], "issueId": prep["issueId"]})
        return out
    run_id = res["run"]["runId"]
    try:
        if replayed:
            schedule_store.finalize_schedule_run(
                root, run_id, status="completed", summary={"planId": target_id, "replayed": True, "issueId": prep["issueId"], "path": prep["issue"]["path"]}, state_home=state_home,
            )
            return {**meta, "runId": run_id, "jobKey": job_key, "planId": target_id, "status": "completed", "replayed": True,
                    "issue": prep["issue"], "issueId": prep["issueId"], "path": prep["issue"]["path"], "skipped": False,
                    "diagnosticReason": "dst_transition" if dst else None}
        created = draft_tx.create_draft(
            root, scenario="weekly_review", intent=f"Плановый недельный обзор: {plan_info['title']}",
            approval_mode="owner_review", actor="ai", interface="scheduled", source_job="weekly-review",
            job_key=job_key, target_key=target_id, scope={"planId": target_id, "start": p_start, "end": p_end, "timezone": tz_name}, state_home=state_home,
        )
        staged = draft_tx.stage_weekly_review_draft(root, target_id, draft_id=created["draftId"], generation=0, timezone_name=tz_name, state_home=state_home)
        schedule_store.finalize_schedule_run(
            root, run_id, status="draft_created", draft_id=created["draftId"], decision_status="pending",
            summary={"planId": target_id, "issueId": staged.get("id"), "generation": staged.get("generation"), "approvalMode": "owner_review"}, state_home=state_home,
        )
        return {**meta, "runId": run_id, "jobKey": job_key, "planId": target_id, "status": "draft_created",
                "draftId": created["draftId"], "generation": staged.get("generation"), "approvalMode": "owner_review",
                "staged": True, "saved": False, "replayed": False, "issueId": staged.get("id"), "path": staged.get("path"),
                "skipped": False, "diagnosticReason": "dst_transition" if dst else None}
    except BaseException:
        schedule_store.finalize_schedule_run(root, run_id, status="failed", summary={"error": "weekly_review_failed"}, state_home=state_home)
        raise


def _has_existing_original_or_processed(root: Path, digest: str) -> bool:
    if (root / "Sources" / "Processed" / f"{digest}.md").exists():
        return True
    orig_dir = root / "Sources" / "Originals"
    return orig_dir.is_dir() and not orig_dir.is_symlink() and any(
        (orig_dir / f"{digest}{ext}").is_file() and not (orig_dir / f"{digest}{ext}").is_symlink() for ext in (".md", ".txt")
    )


def scan_nightly_inbox_files(
    root: Path,
    *,
    check_utf8: bool = False,
    include_raw: bool = False,
) -> list[dict[str, Any]]:
    """Walk Inbox/ (excluding Inbox/Transcripts and dotfiles) and classify files for nightly-inbox & attention."""
    inbox_dir = storage.inside_vault(root, "Inbox")
    if not inbox_dir.is_dir() or inbox_dir.is_symlink():
        return []
    found: list[dict[str, Any]] = []
    for parent_name, dirs, files in os.walk(inbox_dir):
        parent = Path(parent_name)
        dirs[:] = sorted(
            d for d in dirs
            if not d.startswith(".") and not (parent / d).is_symlink()
            and (parent / d).relative_to(root).as_posix() != "Inbox/Transcripts"
        )
        for fname in sorted(files):
            if fname.startswith("."):
                continue
            fpath = parent / fname
            rel = fpath.relative_to(root).as_posix()
            if fpath.is_symlink() or not fpath.is_file():
                found.append({"path": rel, "kind": "unknown_visibility", "sourceId": None, "hasArrival": False, "raw": None})
                continue
            if fpath.suffix.lower() != ".md":
                found.append({"path": rel, "kind": "unsupported_material", "sourceId": None, "hasArrival": False, "raw": None})
                continue
            try:
                raw = fpath.read_bytes()
                if check_utf8 and "\0" in raw.decode("utf-8-sig"):
                    raise UnicodeDecodeError("utf-8", b"", 0, 1, "nul")
            except (OSError, UnicodeDecodeError):
                if check_utf8:
                    found.append({"path": rel, "kind": "unsupported_material", "sourceId": None, "hasArrival": False, "raw": None})
                    continue
                raise
            digest = primitives.sha256_bytes(raw)
            has_arrival = (root / "Sources" / "Arrivals" / f"{digest}.md").is_file()
            if _has_existing_original_or_processed(root, digest):
                found.append({"path": rel, "kind": "duplicate_original", "sourceId": digest, "hasArrival": has_arrival, "raw": None})
            else:
                found.append({"path": rel, "kind": "candidate", "sourceId": digest, "hasArrival": has_arrival, "raw": raw if include_raw else None})
    return found


def _scan_inbox_candidates(root: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    candidates: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for entry in scan_nightly_inbox_files(root, check_utf8=True, include_raw=True):
        kind = entry["kind"]
        if kind == "candidate":
            candidates.append({"path": entry["path"], "sourceId": entry["sourceId"], "raw": entry["raw"]})
        elif entry["sourceId"] is not None:
            skipped.append({"path": entry["path"], "sourceId": entry["sourceId"], "reason": kind})
        else:
            skipped.append({"path": entry["path"], "reason": kind})
    return candidates, skipped


def _register_arrivals_tx(
    root: Path, arrivals: list[dict[str, Any]], *, now_utc: datetime, tz_name: str, state_home: Path | str | None,
) -> str | None:
    if not arrivals:
        return None
    stamp = now_utc.astimezone(_zone(tz_name)).isoformat()
    entries, guards, tx_ops, tx_reasons = [], [], [], {}
    with storage.write_lock(root):
        ops_recovery.reconcile_before_write(
            root, candidate_paths=[f"Sources/Arrivals/{i['sourceId']}.md" for i in arrivals],
            candidate_target_ids=[i["sourceId"] for i in arrivals], state_home=state_home,
        )
        for item in arrivals:
            digest = str(item["sourceId"])
            arr_rel = f"Sources/Arrivals/{digest}.md"
            arr_path = storage.inside_vault(root, arr_rel)
            if arr_path.exists():
                continue
            arr_bytes = (
                f"---\ntype: inbox_arrival\nschema_version: 1\nsource_id: \"{digest}\"\n"
                f"inbox_path: {json.dumps(item['path'], ensure_ascii=False)}\nreceived_at: \"{stamp}\"\ndate_basis: scheduled\n---\n"
            ).encode("utf-8")
            entries.append({"rel_path": arr_rel, "record_kind": "inbox_arrival", "record_id": digest,
                            "action": "create", "before_bytes": None, "after_bytes": arr_bytes, "paired_path": None, "private": False})
            guards.append({"guard_type": "file_absent", "target_kind": "inbox_arrival", "target_id": digest,
                           "rel_path": arr_rel, "expected": {"absent": True}})
            tx_ops.append((arr_path, None, arr_bytes))
            tx_reasons[arr_path] = "inbox_arrival"
        if not entries:
            return None
        fp = hashlib.sha256(json.dumps({"paths": [e["rel_path"] for e in entries]}, sort_keys=True).encode("utf-8")).hexdigest()
        outcome, _ = ops_recovery.commit_journaled_tx(
            root, command="schedule.nightly_inbox", interface="scheduled", actor="ai",
            owner_confirmed=False, target_kind="inbox_arrival", target_id=arrivals[0]["sourceId"],
            summary={"action": "schedule.nightly_inbox", "arrivalCount": len(entries)}, entries=entries, guards=guards,
            tx_ops=tx_ops, request_id=None, request_fingerprint=fp,
            build_receipt=lambda oid, seq, _p: {"opId": oid, "seq": seq, "status": "COMMITTED"},
            pending_history_payload=lambda oid, seq: {"opId": oid, "seq": seq, "status": "applied_pending_history", "appliedPendingHistory": True},
            tx_original_hash=arrivals[0]["sourceId"], tx_reasons=tx_reasons, state_home=state_home,
        )
        return str(outcome["opId"])


def _execute_nightly_local(
    root: Path, *, binding: str, candidates: list[dict[str, Any]], skipped: list[dict[str, Any]],
    job_egress: Mapping[str, Any], now_utc: datetime, tz_name: str, p_start: str, p_end: str,
    dst: bool, state_home: Path | str | None,
) -> dict[str, Any]:
    meta = _base_meta("nightly-inbox", tz_name=tz_name, p_start=p_start, p_end=p_end, dst=dst, egress=job_egress, dry_run=False)
    reserved: list[tuple[dict[str, Any], str]] = []
    already_running: list[dict[str, Any]] = []
    already_handled: list[dict[str, Any]] = []
    for item in candidates:
        jkey = f"{binding}:nightly-inbox:{item['path']}:{item['sourceId']}"
        res = schedule_store.reserve_schedule_run(
            root, job_key=jkey, job="nightly-inbox", tz_name=tz_name, period_start=p_start, period_end=p_end,
            allow_reclaim_statuses=("failed", "refused_egress"), state_home=state_home,
        )
        if not res["reserved"]:
            out = _existing_run_outcome("nightly-inbox", res["existing"], tz_name=tz_name, dst=dst, egress=job_egress)
            assert out is not None
            (already_running if out["status"] == "already_running" else already_handled).append(out)
        else:
            reserved.append((item, str(res["run"]["runId"])))
    if not reserved:
        if already_running:
            return {**already_running[0], "skippedItems": skipped, "skippedCount": len(skipped)}
        if already_handled:
            return {**already_handled[0], "skippedItems": skipped, "skippedCount": len(skipped)}
        return {**meta, "status": "no_work", "diagnosticReason": "no_work", "skipped": skipped, "skippedCount": len(skipped)}
    try:
        to_reg = [item for item, _ in reserved]
        op_id = _register_arrivals_tx(root, to_reg, now_utc=now_utc, tz_name=tz_name, state_home=state_home)
        for item, run_id in reserved:
            schedule_store.finalize_schedule_run(
                root, run_id, status="completed", op_id=op_id,
                summary={"mode": "local_only", "path": item["path"], "sourceId": item["sourceId"]}, state_home=state_home,
            )
        return {**meta, "status": "completed", "opId": op_id,
                "jobKey": f"{binding}:nightly-inbox:{reserved[0][0]['path']}:{reserved[0][0]['sourceId']}",
                "registeredArrivals": [i["path"] for i in to_reg], "registeredCount": len(to_reg),
                "skipped": skipped, "skippedCount": len(skipped), "alreadyHandledCount": len(already_handled),
                "diagnosticReason": "dst_transition" if dst else None}
    except BaseException:
        for _, run_id in reserved:
            schedule_store.finalize_schedule_run(root, run_id, status="failed", summary={"error": "nightly_local_failed"}, state_home=state_home)
        raise


def _execute_nightly_opt_in(
    root: Path, *, binding: str, policy: Mapping[str, Any], candidates: list[dict[str, Any]],
    skipped: list[dict[str, Any]], job_egress: Mapping[str, Any], tz_name: str, p_start: str, p_end: str,
    dst: bool, state_home: Path | str | None,
) -> dict[str, Any]:
    meta = {**_base_meta("nightly-inbox", tz_name=tz_name, p_start=p_start, p_end=p_end, dst=dst, egress=job_egress, dry_run=False), "mode": "opt_in"}
    out_skipped: list[dict[str, Any]] = list(skipped)
    created_drafts: list[dict[str, Any]] = []
    already_running: list[dict[str, Any]] = []
    already_handled: list[dict[str, Any]] = []
    total_bytes = 0
    for item in candidates:
        rel, digest, raw = str(item["path"]), str(item["sourceId"]), bytes(item["raw"])
        jkey = f"{binding}:nightly-inbox:{rel}:{digest}"
        src_egress = egress_policy.evaluate_egress(root, job="nightly-inbox", sources=[rel], require_external=True, policy=policy)
        if not src_egress["allowed"]:
            reason = "unknown_visibility" if src_egress.get("reason") == "unknown_visibility" else "refused_egress"
            out_skipped.append({"path": rel, "sourceId": digest, "reason": reason})
            continue
        res = schedule_store.reserve_schedule_run(
            root, job_key=jkey, job="nightly-inbox", tz_name=tz_name, period_start=p_start, period_end=p_end,
            allow_reclaim_statuses=("failed", "refused_egress"), state_home=state_home,
        )
        if not res["reserved"]:
            out = _existing_run_outcome("nightly-inbox", res["existing"], tz_name=tz_name, dst=dst, egress=src_egress)
            assert out is not None
            (already_running if out["status"] == "already_running" else already_handled).append(out)
            continue
        run_id = res["run"]["runId"]
        try:
            sanitized = egress_policy.sanitize_inbox_context(root, rel, raw, incomplete_coverage=bool(src_egress.get("incompleteCoverage")))
            payload_bytes = json.dumps(sanitized, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            rev = egress_policy.reverify_egress_before_send(root, src_egress, job="nightly-inbox", sources=[rel], recipient=src_egress.get("recipient"))
            if not rev["allowed"] or rev.get("halted"):
                schedule_store.finalize_schedule_run(root, run_id, status="refused_egress", summary={"reason": rev.get("reason", "policy_revoked"), "path": rel}, state_home=state_home)
                out_skipped.append({"path": rel, "sourceId": digest, "reason": "refused_egress"})
                continue
            created = draft_tx.create_draft(
                root, scenario="inbox_batch", intent=f"Ночной разбор Inbox: {Path(rel).name}",
                approval_mode="owner_review", actor="ai", interface="scheduled", source_job="nightly-inbox",
                job_key=jkey, target_key=digest,
                scope={"path": rel, "revision": digest, "mode": "opt_in", "personal": False, "incompleteCoverage": bool(rev.get("incompleteCoverage"))},
                state_home=state_home,
            )
            egress_policy.record_egress_context(root, rev, target="nightly-inbox", byte_volume=len(payload_bytes), state_home=state_home)
            total_bytes += len(payload_bytes)
            schedule_store.finalize_schedule_run(
                root, run_id, status="draft_created", draft_id=created["draftId"], decision_status="pending",
                summary={"mode": "opt_in", "path": rel, "sourceId": digest, "approvalMode": "owner_review", "byteVolume": len(payload_bytes)}, state_home=state_home,
            )
            created_drafts.append({"draftId": created["draftId"], "jobKey": jkey, "path": rel, "sourceId": digest,
                                   "approvalMode": "owner_review", "sanitizedContext": sanitized, "byteVolume": len(payload_bytes)})
        except BaseException:
            schedule_store.finalize_schedule_run(root, run_id, status="failed", summary={"error": "nightly_opt_in_failed"}, state_home=state_home)
            raise
    if not created_drafts:
        if already_running:
            return {**already_running[0], "skippedItems": out_skipped, "skippedCount": len(out_skipped)}
        if already_handled:
            return {**already_handled[0], "skippedItems": out_skipped, "skippedCount": len(out_skipped)}
        refused = any(s.get("reason") == "refused_egress" for s in out_skipped)
        st = "refused_egress" if refused else "no_work"
        return {**meta, "status": st, "diagnosticReason": st, "skipped": out_skipped, "skippedCount": len(out_skipped)}
    return {**meta, "status": "draft_created", "draftId": created_drafts[0]["draftId"],
            "draftIds": [d["draftId"] for d in created_drafts], "drafts": created_drafts,
            "approvalMode": "owner_review", "jobKey": created_drafts[0]["jobKey"], "jobKeys": [d["jobKey"] for d in created_drafts],
            "skipped": out_skipped, "skippedCount": len(out_skipped), "alreadyHandledCount": len(already_handled),
            "diagnosticReason": "dst_transition" if dst else None, "bytesOutbound": total_bytes}


def _run_nightly_inbox(
    root: Path, *, binding: str, policy: Mapping[str, Any], dry_run: bool, now_utc: datetime, tz_name: str, state_home: Path | str | None,
) -> dict[str, Any]:
    job_cfg = (policy.get("jobs") or {}).get("nightly-inbox") or {}
    if job_cfg.get("enabled") is False:
        return {"job": "nightly-inbox", "status": "disabled", "diagnosticReason": "job_disabled", "skipped": True, "dryRun": dry_run, "timezone": tz_name, "exitCode": 0}
    p_start, p_end, dst = _period_for_day(now_utc, tz_name)
    candidates, skipped = _scan_inbox_candidates(root)
    job_egress = egress_policy.evaluate_egress(root, job="nightly-inbox", require_external=False, policy=policy)
    opt_in = bool(job_egress["allowed"] and job_egress["egressMode"] == "opt_in")
    meta = {**_base_meta("nightly-inbox", tz_name=tz_name, p_start=p_start, p_end=p_end, dst=dst, egress=job_egress, dry_run=dry_run),
            "mode": "opt_in" if opt_in else "local_only"}
    if not candidates and not skipped:
        return {**meta, "status": "no_work", "diagnosticReason": "no_work",
                "jobKey": f"{binding}:nightly-inbox:queue:{p_start}:{p_end}:{tz_name}", "skipped": [], "skippedCount": 0}
    if dry_run:
        planned_items, dry_skipped = [], list(skipped)
        for item in candidates:
            jkey = f"{binding}:nightly-inbox:{item['path']}:{item['sourceId']}"
            existing = schedule_store.get_schedule_run(root, jkey, state_home=state_home)
            src_eg = egress_policy.evaluate_egress(root, job="nightly-inbox", sources=[item["path"]], require_external=True, policy=policy) if opt_in else job_egress
            if opt_in and not src_eg["allowed"]:
                dry_skipped.append({"path": item["path"], "sourceId": item["sourceId"], "reason": "refused_egress"})
                continue
            action, _ = _dry_status_for_existing(existing, "create_owner_review_draft" if opt_in else "register_arrival_local", dst)
            planned_items.append({"path": item["path"], "sourceId": item["sourceId"], "jobKey": jkey, "plannedAction": action, "egress": src_eg})
        return {**meta, "status": "dry_run", "jobKey": planned_items[0]["jobKey"] if planned_items else f"{binding}:nightly-inbox:queue:{p_start}:{p_end}:{tz_name}",
                "jobKeys": [p["jobKey"] for p in planned_items], "plannedAction": "opt_in_drafts" if opt_in else "local_arrivals",
                "plannedItems": planned_items, "skipped": dry_skipped, "skippedCount": len(dry_skipped),
                "diagnosticReason": "dst_transition" if dst else ("no_work" if not planned_items else None)}
    if not opt_in:
        return _execute_nightly_local(root, binding=binding, candidates=candidates, skipped=skipped, job_egress=job_egress,
                                      now_utc=now_utc, tz_name=tz_name, p_start=p_start, p_end=p_end, dst=dst, state_home=state_home)
    return _execute_nightly_opt_in(root, binding=binding, policy=policy, candidates=candidates, skipped=skipped, job_egress=job_egress,
                                   tz_name=tz_name, p_start=p_start, p_end=p_end, dst=dst, state_home=state_home)


def schedule_run(
    vault_root: Path | str, *, job: str, plan_id: str | None = None, dry_run: bool = False,
    include_links: bool = False, now: datetime | None = None, state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Run one deterministic scheduled job with atomic local reservation and fail-closed egress."""
    if job not in SUPPORTED_JOBS:
        raise ValueError(f"Неподдерживаемое задание расписания: {job}")
    if type(dry_run) is not bool or type(include_links) is not bool:
        raise ValueError("Параметры dry_run и include_links должны быть логическими значениями.")
    root = Path(vault_root).expanduser().resolve()
    now_utc = (now if now is not None else datetime.now(timezone.utc))
    now_utc = now_utc.replace(tzinfo=timezone.utc) if now_utc.tzinfo is None else now_utc.astimezone(timezone.utc)
    with glossary_triage.background_execution(), ops_recovery.translate_op_log_errors():
        binding, _, _ = op_log_db.compute_directory_binding(root)
        policy = personalization_api.read_schedule_policy(root, strict=False)
        tz_name = str(policy.get("timezone") or "UTC")
        if job == "health-check":
            return _run_health_check(root, binding=binding, policy=policy, dry_run=dry_run, include_links=include_links,
                                     now_utc=now_utc, tz_name=tz_name, state_home=state_home)
        if job == "weekly-review":
            return _run_weekly_review(root, binding=binding, policy=policy, plan_id=plan_id, dry_run=dry_run,
                                      tz_name=tz_name, state_home=state_home)
        return _run_nightly_inbox(root, binding=binding, policy=policy, dry_run=dry_run, now_utc=now_utc,
                                  tz_name=tz_name, state_home=state_home)


def list_schedule_runs(
    vault_root: Path | str, *, job: str | None = None, status: str | None = None,
    limit: int = 20, offset: int = 0, state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Read-only list of schedule run records."""
    root = Path(vault_root).expanduser().resolve()
    with ops_recovery.translate_op_log_errors():
        return schedule_store.list_schedule_runs(root, job=job, status=status, limit=limit, offset=offset, state_home=state_home)


def list_egress_audit(
    vault_root: Path | str, *, limit: int = 20, offset: int = 0, state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Read-only list of minimal egress audit records."""
    root = Path(vault_root).expanduser().resolve()
    with ops_recovery.translate_op_log_errors():
        return schedule_store.list_egress_audit(root, limit=limit, offset=offset, state_home=state_home)
