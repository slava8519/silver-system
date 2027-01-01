"""Vault-level Layer 0 lint, Variant B context apply with GateReport/opId, bulk forget, and dead-skills audit."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from ..core import op_log, primitives, storage
from ..personalization import api as personalization_api
from . import context_owner_views, context_targets, glossary_triage, ops_common, ops_recovery


def _vault_root(root: str | Path) -> Path:
    return Path(root).expanduser().resolve()


def _context_record_kind(rel: str) -> str:
    if rel.startswith("Settings/Workflows/Context/Skills/"):
        return "context_skill"
    if rel.startswith("Settings/Workflows/Context/Bindings/"):
        return "context_binding"
    if rel.startswith("Settings/Workflows/Context/Proposals/"):
        return "context_proposal"
    if rel.startswith("Settings/Workflows/Context/Versions/"):
        return "context_version"
    return "context_skill"


def build_context_tx_payload(
    root: Path,
    updates: Sequence[tuple[Path, bytes | None, bytes | None]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[tuple[Any, ...]]]:
    """Convert ContextBook.prepare_publish() updates into journaled tx entries, guards, and tx_ops."""
    entries: list[dict[str, Any]] = []
    tx_ops: list[tuple[Any, ...]] = []
    for path, before, after in sorted(updates, key=lambda u: u[0].relative_to(root).as_posix()):
        rel = path.relative_to(root).as_posix()
        action = "create" if before is None else ("delete" if after is None else "update")
        rec_id = path.parent.name if rel.startswith("Settings/Workflows/Context/Versions/") else path.stem
        entries.append({
            "rel_path": rel,
            "record_kind": _context_record_kind(rel),
            "record_id": rec_id,
            "action": action,
            "before_bytes": before,
            "after_bytes": after,
            "paired_path": None,
            "private": True,
        })
        tx_ops.append((path, before, after))
    return entries, ops_common.build_file_guards(entries), tx_ops


def cleanup_empty_dirs(dirs: Sequence[Path]) -> None:
    """Remove empty post-commit cleanup directories safely without following symlinks."""
    for directory in dirs:
        if directory.exists() and not directory.is_symlink() and directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()


def commit_context_journaled_tx(
    root: Path,
    book: personalization_api.ContextBook,
    *,
    command: str,
    interface: str,
    actor: str,
    owner_confirmed: bool,
    target_kind: str,
    target_id: str,
    summary_extra: Mapping[str, Any],
    request_id: str | None,
    fp: str,
    build_receipt: Callable[[str, int, bool], dict[str, Any]],
    pending_payload: Callable[[str, int], dict[str, Any]],
    entry_count_box: list[int] | None = None,
    draft_id: str | None = None,
    generation: int | None = None,
    draft_commit: Mapping[str, Any] | None = None,
    state_home: Path | str | None = None,
) -> tuple[dict[str, Any], bool, int]:
    """Commit staged ContextBook updates atomically through ops_recovery.commit_journaled_tx."""
    updates, cleanup_dirs = book.prepare_publish()
    entries, guards, tx_ops = build_context_tx_payload(root, updates)
    if entry_count_box is not None:
        entry_count_box[0] = len(entries)
    ops_recovery.reconcile_before_write(
        root,
        candidate_paths=[e["rel_path"] for e in entries],
        candidate_target_ids=[e["record_id"] for e in entries if e["record_id"]],
        state_home=state_home,
    )
    summary = {"action": command, "entryCount": len(entries), **summary_extra}
    outcome, pending = ops_recovery.commit_journaled_tx(
        root, command=command, interface=interface, actor=actor, owner_confirmed=owner_confirmed,
        target_kind=target_kind, target_id=target_id, summary=summary, entries=entries,
        guards=guards, tx_ops=tx_ops, request_id=request_id, request_fingerprint=fp,
        build_receipt=build_receipt, pending_history_payload=pending_payload,
        draft_id=draft_id, generation=generation, draft_commit=draft_commit,
        private=True, state_home=state_home,
    )
    if not pending:
        cleanup_empty_dirs(cleanup_dirs)
    return outcome, pending, len(entries)


def collect_lint_target_chains(
    session: context_targets.TargetResolverSession,
    book: personalization_api.ContextBook,
    change: Mapping[str, Any],
) -> dict[tuple[Any, ...], Sequence[Mapping[str, Any]]]:
    """Resolve target chains needed for Layer 0 budget and trigger-overlap checks."""
    chains: dict[tuple[Any, ...], Sequence[Mapping[str, Any]]] = {}
    targets: list[Mapping[str, Any]] = []
    bd = change.get("binding")
    if isinstance(bd, Mapping) and isinstance(bd.get("target"), Mapping):
        targets.append(bd["target"])
    sk = change.get("skill")
    if change.get("action") == "save_skill" and isinstance(sk, Mapping) and isinstance(sk.get("id"), str):
        sid = sk["id"]
        for bid, b_item in sorted(book.items.items()):
            if b_item.get("kind") != "context_binding" or book.status(b_item) != "active":
                continue
            b_card = personalization_api.approved_snapshot_card(book, b_item) or book.cards.get(bid)
            if isinstance(b_card, Mapping) and b_card.get("skillId") == sid and isinstance(b_card.get("target"), Mapping):
                targets.append(b_card["target"])
    for raw_t in targets:
        try:
            norm_t = personalization_api.validate_target_shape(raw_t)
            key = personalization_api.target_key(norm_t)
            if key not in chains:
                chains[key] = context_owner_views.resolve_target(session, norm_t)["chain"]
        except (ValueError, context_targets.ContextScopeError):
            continue
    return chains


def _parse_audience(payload: Mapping[str, Any]) -> tuple[str, bool]:
    audience = payload.get("audience")
    if not isinstance(audience, str) or audience not in personalization_api.AUDIENCE_VALUES:
        raise ValueError("invalid_fields")
    without_p = payload.get("withoutPersonalization", False)
    if type(without_p) is not bool:
        raise ValueError("invalid_fields")
    return audience, without_p


def context_lint(
    root: str | Path,
    payload: Mapping[str, Any],
    *,
    now: str | None = None,
) -> dict[str, Any]:
    """Run Layer 0 deterministic skill-spec/v2 linter under a shared vault read lock."""
    if not isinstance(payload, Mapping) or set(payload.keys()) - {"audience", "change", "withoutPersonalization"} or "change" not in payload:
        raise ValueError("invalid_fields")
    audience, without_p = _parse_audience(payload)
    if audience != "owner" or without_p:
        return {"status": "disabled"}
    vault_root = _vault_root(root)
    with storage.vault_lock(vault_root, write=False):
        session = context_targets.TargetResolverSession(vault_root)
        book = context_targets.load_context_book_for_session(vault_root, session, now=now, require_scopes=False)
        if book.fatal:
            raise ValueError("damaged")
        change = payload["change"]
        chains = collect_lint_target_chains(session, book, change) if isinstance(change, Mapping) else {}
        return personalization_api.lint_context_change(book, change, target_chains=chains)


def _lifecycle_escalation_reasons(
    book: personalization_api.ContextBook,
    *,
    action: str,
    rec_id: str,
    session_context: Any,
) -> list[str]:
    reasons: list[str] = []
    if not bool(book.control.get("allowInteractiveSkills", False)):
        reasons.append("interactive_disabled")
    if not isinstance(session_context, Mapping) or session_context.get("tainted") is not False:
        reasons.append("session_tainted")
    item = book.items.get(rec_id)
    if action != "forget_proposal" and item is not None:
        bindings_to_check: list[Mapping[str, Any]] = []
        if item["kind"] == "context_binding":
            bc = personalization_api.approved_snapshot_card(book, item) or book.cards.get(rec_id)
            if isinstance(bc, Mapping):
                bindings_to_check.append(bc)
        elif item["kind"] == "context_skill":
            for bid, b_item in sorted(book.items.items()):
                if b_item["kind"] != "context_binding" or b_item["status"] == "revoked":
                    continue
                bc = personalization_api.approved_snapshot_card(book, b_item) or book.cards.get(bid)
                if isinstance(bc, Mapping) and bc.get("skillId") == rec_id:
                    bindings_to_check.append(bc)
        if any(isinstance(b.get("target"), Mapping) and b["target"].get("kind") == "vault" for b in bindings_to_check):
            reasons.append("scope_vault")
        if any(b.get("purpose") == "deliverable" for b in bindings_to_check):
            reasons.append("purpose_deliverable")
    return reasons


def _apply_lifecycle_action(
    vault_root: Path,
    payload: Mapping[str, Any],
    *,
    req_id: str,
    rev: str | None,
    state_home: Path | str | None,
    now: str | None,
) -> dict[str, Any]:
    change = payload["change"]
    action = str(change["action"])
    if set(change.keys()) - {"action", "id", "revision"} or "id" not in change:
        raise ValueError("invalid_fields")
    rec_id = personalization_api.validate_uuidv4(change["id"])
    fp = primitives.sha256_json({"command": "context.interactive_apply", "change": dict(change)}, ensure_ascii=True)
    with storage.write_lock(vault_root), ops_recovery.translate_op_log_errors():
        cached = op_log.check_request(vault_root, "context.interactive_apply", req_id, fp, state_home=state_home)
        if cached is not None:
            return ops_common.replay_simple_receipt(
                cached,
                incomplete_msg="Предыдущее применение навыка завершилось в состоянии INCOMPLETE.",
                aborted_msg="Предыдущее применение навыка было прервано (ABORTED). Используйте новый requestId.",
            )
        session = context_targets.TargetResolverSession(vault_root)
        book = context_targets.load_context_book_for_session(vault_root, session, now=now, require_scopes=False)
        if book.fatal:
            raise ValueError("damaged")
        if not book.control["enabled"]:
            return {"status": "disabled"}
        item = book.items.get(rec_id)
        if item is None:
            raise ValueError("missing")
        if action == "forget_proposal" and (
            item["kind"] != "context_proposal" or book.status(item) not in ("proposed", "needs_review")
        ):
            raise ValueError("invalid_transition")
        if rev is not None and rev not in (book.revision(), book.revisions.get(rec_id)):
            raise ValueError("stale_revision")
        reasons = _lifecycle_escalation_reasons(book, action=action, rec_id=rec_id, session_context=payload.get("sessionContext"))
        if reasons:
            return {"status": "escalated_to_ui", "proposalId": None, "reasonCodes": reasons, "requestId": req_id}
        if action == "forget_proposal":
            personalization_api.context_forget_record(book, rec_id)
            target_kind = "context_proposal"
            ver: int | None = None
        else:
            fn = {"pause": personalization_api.context_pause_record, "resume": personalization_api.context_resume_record, "revoke": personalization_api.context_revoke_record}[action]
            res_item = fn(book, rec_id, channel="cli")
            target_kind = str(res_item["kind"])
            ver = int(res_item["version"])

        def _compact(oid: str, seq: int, _priv: bool) -> dict[str, Any]:
            return {
                "status": "applied", "opId": oid, "seq": seq, "canUndo": True,
                "action": action, "id": rec_id, "version": ver,
                "auditBadge": "chat_gate_verified", "requestId": req_id, "replayed": False,
            }

        def _pending(oid: str, seq: int) -> dict[str, Any]:
            return {
                "status": "applied_pending_history", "appliedPendingHistory": True,
                "opId": oid, "seq": seq, "canUndo": False, "id": rec_id, "requestId": req_id,
            }

        outcome, pending, _ = commit_context_journaled_tx(
            vault_root, book, command="context.interactive_apply", interface="cli", actor="ai",
            owner_confirmed=False, target_kind=target_kind, target_id=rec_id,
            summary_extra={
                "label": f"Ситуативный навык ({action})", "count": 1,
                "auditBadge": "chat_gate_verified", "recordId": rec_id, "subAction": action,
                "requestId": req_id, "requestFingerprint": fp,
            },
            request_id=req_id, fp=fp, build_receipt=_compact, pending_payload=_pending, state_home=state_home,
        )
        return outcome if pending else _compact(outcome["opId"], outcome["seq"], False)


def _apply_direct_change(
    vault_root: Path,
    book: personalization_api.ContextBook,
    session: context_targets.TargetResolverSession,
    *,
    norm_change: Mapping[str, Any],
    enriched_gate: Mapping[str, Any],
    req_id: str,
    fp: str,
    state_home: Path | str | None,
) -> dict[str, Any]:
    action = str(norm_change["action"])
    eval_spec = norm_change.get("evalSpec")
    skill_id: str | None = None
    binding_id: str | None = None
    skill_title = ""
    version = 1

    if action == "save_pair":
        scope_fp = str(context_owner_views.resolve_target(session, norm_change["binding"]["target"])["scopeFingerprint"])
        sk_item, bd_item = personalization_api.context_save_pair(
            book, skill_data=norm_change["skill"], binding_data=norm_change["binding"],
            scope_fingerprint=scope_fp, eval_spec=eval_spec, gate_report=enriched_gate,
            origin="agent_proposal", channel="cli", approved_via="chat_gate_verified",
        )
        skill_id, binding_id = str(sk_item["id"]), str(bd_item["id"])
        skill_title, version = str(norm_change["skill"]["title"]), int(sk_item["version"])
    elif action == "save_skill":
        sk = norm_change["skill"]
        sk_item = personalization_api.context_save_skill(
            book, title=sk["title"], body=sk["body"], spec_version=sk.get("specVersion"),
            eval_spec=eval_spec, gate_report=enriched_gate, skill_id=sk.get("id"),
            expected_revision=sk.get("revision"), origin="agent_proposal", channel="cli",
            approved_via="chat_gate_verified",
        )
        skill_id, skill_title, version = str(sk_item["id"]), str(sk["title"]), int(sk_item["version"])
    else:
        bd = norm_change["binding"]
        scope_fp = str(context_owner_views.resolve_target(session, bd["target"])["scopeFingerprint"])
        bd_item = personalization_api.context_save_binding(
            book, binding_data={k: v for k, v in bd.items() if k not in {"id", "revision"}},
            scope_fingerprint=scope_fp, binding_id=bd.get("id"), expected_revision=bd.get("revision"),
            origin="agent_proposal", channel="cli", approved_via="chat_gate_verified",
        )
        binding_id, skill_id, version = str(bd_item["id"]), str(bd["skillId"]), int(bd_item["version"])
        s_card = book.cards.get(skill_id)
        skill_title = str(s_card.get("title") or "") if isinstance(s_card, Mapping) else ""

    def _compact(oid: str, seq: int, _priv: bool) -> dict[str, Any]:
        return {
            "status": "applied", "opId": oid, "seq": seq, "canUndo": True,
            "skillId": skill_id, "bindingId": binding_id, "version": version,
            "auditBadge": "chat_gate_verified", "requestId": req_id, "replayed": False,
        }

    def _pending(oid: str, seq: int) -> dict[str, Any]:
        return {
            "status": "applied_pending_history", "appliedPendingHistory": True,
            "opId": oid, "seq": seq, "canUndo": False, "skillId": skill_id,
            "bindingId": binding_id, "version": version, "auditBadge": "chat_gate_verified", "requestId": req_id,
        }

    outcome, pending, _ = commit_context_journaled_tx(
        vault_root, book, command="context.interactive_apply", interface="cli", actor="ai",
        owner_confirmed=False, target_kind="context_skill", target_id=skill_id or binding_id or req_id,
        summary_extra={
            "label": skill_title or "Ситуативный навык", "count": 1,
            "auditBadge": "chat_gate_verified", "skillId": skill_id, "skillTitle": skill_title,
            "bindingId": binding_id, "version": version, "gateReport": dict(enriched_gate),
            "requestId": req_id, "requestFingerprint": fp,
        },
        request_id=req_id, fp=fp, build_receipt=_compact, pending_payload=_pending, state_home=state_home,
    )
    return outcome if pending else _compact(outcome["opId"], outcome["seq"], False)


def context_apply(
    root: str | Path,
    payload: Mapping[str, Any],
    *,
    background_mode: bool = False,
    state_home: Path | str | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    """Enforce Layer 0 + GateReport + Variant B routing (AUTO_APPROVE opId vs ESCALATE_TO_UI vs REJECT)."""
    allowed = {"audience", "revision", "requestId", "sessionContext", "change", "gateReport", "withoutPersonalization"}
    if not isinstance(payload, Mapping) or (set(payload.keys()) - allowed) or "change" not in payload or "requestId" not in payload:
        raise ValueError("invalid_fields")
    audience, without_p = _parse_audience(payload)
    if audience != "owner" or without_p:
        return {"status": "disabled"}
    session_ctx = payload.get("sessionContext")
    if background_mode or glossary_triage.is_background_mode() or personalization_api.is_context_background_source(session_ctx):
        return {"status": "rejected", "errorCode": "background_mode_forbidden"}

    req_id = personalization_api.validate_uuidv4(payload["requestId"])
    raw_change = payload["change"]
    if not isinstance(raw_change, Mapping) or not isinstance(raw_change.get("action"), str):
        raise ValueError("invalid_fields")
    action = str(raw_change["action"])
    vault_root = _vault_root(root)

    if action in personalization_api.CONTEXT_LIFECYCLE_APPLY_ACTIONS:
        rev = personalization_api.validate_hex64(payload["revision"]) if payload.get("revision") is not None else None
        return _apply_lifecycle_action(vault_root, payload, req_id=req_id, rev=rev, state_home=state_home, now=now)

    if action not in personalization_api.PROPOSAL_ACTIONS or "revision" not in payload:
        raise ValueError("invalid_fields")
    rev = personalization_api.validate_hex64(payload["revision"])
    fp = primitives.sha256_json(
        {"command": "context.interactive_apply", "change": raw_change, "revision": rev, "gateReport": payload.get("gateReport")},
        ensure_ascii=True,
    )

    with storage.write_lock(vault_root), ops_recovery.translate_op_log_errors():
        cached = op_log.check_request(vault_root, "context.interactive_apply", req_id, fp, state_home=state_home)
        if cached is not None:
            return ops_common.replay_simple_receipt(
                cached,
                incomplete_msg="Предыдущее применение навыка завершилось в состоянии INCOMPLETE.",
                aborted_msg="Предыдущее применение навыка было прервано (ABORTED). Используйте новый requestId.",
            )
        session = context_targets.TargetResolverSession(vault_root)
        book = context_targets.load_context_book_for_session(vault_root, session, now=now, require_scopes=True)
        if book.fatal:
            raise ValueError("damaged")
        if not book.control["enabled"]:
            return {"status": "disabled"}

        chains = collect_lint_target_chains(session, book, raw_change)
        lint_res = personalization_api.lint_context_change(book, raw_change, target_chains=chains)
        if lint_res["status"] != "pass":
            return {"status": "rejected", "errorCode": "layer0_failed", "lint": lint_res}

        require_ab = action in ("save_pair", "save_skill")
        try:
            gate = personalization_api.validate_context_gate_report(payload.get("gateReport"), require_ab=require_ab)
        except ValueError:
            return {"status": "rejected", "errorCode": "gate_threshold_not_met", "detail": "Отсутствует или некорректен gateReport."}
        err_code, detail = personalization_api.check_context_gate_thresholds(
            gate, expected_body_hash=lint_res["bodyHash"], require_ab=require_ab,
        )
        if err_code is not None:
            return {"status": "rejected", "errorCode": err_code, "detail": detail}
        enriched_gate = personalization_api.enrich_context_gate_report(gate, lint_res)

        norm_change = personalization_api.validate_proposal_change(
            raw_change, allow_existing_id=True, require_record_revision=True, now=book.now, require_future=True,
        )
        if norm_change["action"] in ("save_binding", "save_pair"):
            try:
                context_owner_views.resolve_target(session, norm_change["binding"]["target"])
            except context_targets.ContextScopeError:
                return {"status": "invalid_scope"}

        reasons = personalization_api.evaluate_context_escalation_reasons(
            book, norm_change=norm_change, session_context=session_ctx, gate_report=enriched_gate, lint_result=lint_res,
        )
        if reasons:
            if not book.control["proposals"]:
                return {"status": "disabled"}
            prop = personalization_api.context_propose_change(
                book, change=norm_change, revision=rev, request_id=req_id, audience=audience,
                scope_resolver=session.scope_checker(), channel="cli",
                gate_report=enriched_gate, escalation_reasons=reasons,
            )
            if prop.get("status") != "proposed":
                return prop
            book.publish()
            out: dict[str, Any] = {
                "status": "escalated_to_ui",
                "proposalId": prop["proposalId"],
                "reasonCodes": reasons,
                "gateReport": enriched_gate,
                "requestId": req_id,
                "revision": prop["revision"],
            }
            if prop.get("deduplicated"):
                out["deduplicated"] = True
            return out

        preview_res = personalization_api.context_preview_proposal(
            book, change=norm_change, audience=audience, scope_resolver=session.scope_checker(),
        )
        if preview_res.get("status") != "preview" or preview_res.get("revision") != rev:
            raise ValueError("stale_revision")
        return _apply_direct_change(
            vault_root, book, session, norm_change=norm_change, enriched_gate=enriched_gate,
            req_id=req_id, fp=fp, state_home=state_home,
        )


def apply_owner_bulk_forget_proposals(
    root: str | Path,
    payload: Mapping[str, Any],
    revision: str,
    *,
    state_home: Path | str | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    """Atomically forget multiple context proposals in ONE undoable opId from owner Web UI."""
    if not isinstance(revision, str):
        raise ValueError("stale_revision")
    vault_root = _vault_root(root)
    with storage.write_lock(vault_root), ops_recovery.translate_op_log_errors():
        session = context_targets.TargetResolverSession(vault_root)
        book = context_targets.load_context_book_for_session(vault_root, session, now=now, normalize_error_code=True)
        if book.fatal:
            raise ValueError("damaged")
        if revision != book.revision():
            raise ValueError("stale_revision")
        res = personalization_api.context_apply_owner_action(
            book, payload, scope_resolver=session.scope_checker(normalize_error_code=True), channel="owner_web",
        )
        if not book.changes:
            return {**res, "opId": None, "canUndo": False, "revision": book.revision()}
        forgotten = list(res.get("forgotten") or ())
        fp = primitives.sha256_json({"command": "context.bulk_forget", "revision": revision, "ids": forgotten}, ensure_ascii=True)
        outcome, pending, _ = commit_context_journaled_tx(
            vault_root, book, command="context.bulk_forget", interface="web", actor="manual",
            owner_confirmed=True, target_kind="context_batch", target_id=f"context_bulk_forget:{len(forgotten)}",
            summary_extra={"count": len(forgotten), "forgottenIds": forgotten},
            request_id=None, fp=fp,
            build_receipt=lambda oid, seq, _p: {"opId": oid, "seq": seq, "forgottenCount": len(forgotten)},
            pending_payload=lambda oid, seq: {
                **res, "opId": oid, "seq": seq, "canUndo": False, "revision": book.revision(),
                "status": "applied_pending_history", "appliedPendingHistory": True,
            },
            state_home=state_home,
        )
        if pending:
            return outcome
        return {
            **res,
            "changed": True,
            "forgottenCount": len(forgotten),
            "opId": outcome["opId"],
            "canUndo": True,
            "revision": book.revision(),
        }


def audit_dead_context_skills(root: Path | str, *, now: str | None = None) -> dict[str, Any]:
    """Read-only 60-day dead skills audit for health-check and attention summaries."""
    vault_root = _vault_root(root)
    try:
        with storage.vault_lock(vault_root, write=False):
            book = personalization_api.load_context_book(vault_root, now=now, require_scopes=False, use_lock=False)
            if not book.initialized or book.fatal:
                return {"deadSkillsCount": 0, "deadSkills": []}
            usage = personalization_api.read_context_usage(vault_root)
            dead = personalization_api.compute_dead_context_skills(book, usage, now=now)
            return {"deadSkillsCount": len(dead), "deadSkills": dead}
    except (OSError, ValueError):
        return {"deadSkillsCount": 0, "deadSkills": []}
