"""Pure Glossary v2 triage validation, conflict checking, diff grouping, and in-memory execution."""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from .glossary_cards import (
    CARD_FIELD_KEYS,
    CONTROL_CHARS_RE,
    MAX_ALIASES,
    MAX_SOURCES,
    norm_term,
    pick_alias_key,
    validate_aliases,
    validate_sources,
    validate_term_fields,
    validate_uuidv4,
)
from .glossary_model import MAX_BULK_ITEMS, validate_hex64
from .glossary_repo import GlossaryBook, ScopeResolver
from .glossary_transitions import (
    archive_glossary_state,
    drop_queue_entry,
    need,
    resolve_glossary_scope,
    sync_queue_from_book,
)
from .glossary_visibility import unique_source_count

TRIAGE_ACTIONS: tuple[str, ...] = ("reject", "defer", "merge_alias", "approve")
TRIAGE_REASON_CODES: tuple[str, ...] = (
    "duplicate_active",
    "single_source_noise",
    "stale",
    "ambiguous_unneeded",
    "other",
)
MAX_RATIONALE_LEN = 500
MAX_MERGE_ALIASES = 20
_SCOPE_RANK: dict[str, int] = {"project": 0, "direction": 1, "vault": 2}
_APPROVE_OVERRIDE_KEYS = frozenset({"term", "aliases", "definition", "outputForm", "scope", "scopeId"})


def validate_rationale(raw: Any) -> str:
    """Validate non-empty rationale string (1..500 chars, no control chars except newline)."""
    if not isinstance(raw, str) or "\ufeff" in raw or "\r" in raw:
        raise ValueError("invalid_fields")
    cleaned = raw.strip()
    if not (1 <= len(cleaned) <= MAX_RATIONALE_LEN):
        raise ValueError("invalid_fields")
    if any(CONTROL_CHARS_RE.search(line) is not None for line in cleaned.split("\n")):
        raise ValueError("invalid_fields")
    return cleaned


def validate_reject_reason_code(raw: Any) -> str:
    """Validate closed triage/reject reasonCode."""
    if not isinstance(raw, str) or raw not in TRIAGE_REASON_CODES:
        raise ValueError("invalid_fields")
    return raw


def is_scope_widened(orig_scope: str, new_scope: str) -> bool:
    """Return True when new_scope is strictly broader than orig_scope (project -> direction/vault, direction -> vault)."""
    return _SCOPE_RANK.get(new_scope, 0) > _SCOPE_RANK.get(orig_scope, 0)


def validate_reject_item_schema(raw: Any) -> dict[str, Any]:
    """Validate closed schema for one glossary reject-proposed item."""
    if not isinstance(raw, Mapping):
        raise ValueError("invalid_fields")
    allowed = {"proposedId", "proposedRevision", "reasonCode", "duplicateOfActiveId", "rationale"}
    required = {"proposedId", "proposedRevision", "reasonCode", "rationale"}
    keys = set(raw.keys())
    if (required - keys) or (keys - allowed):
        raise ValueError("invalid_fields")
    dup_id = raw.get("duplicateOfActiveId")
    return {
        "proposedId": validate_uuidv4(raw["proposedId"]),
        "proposedRevision": validate_hex64(raw["proposedRevision"]),
        "reasonCode": validate_reject_reason_code(raw["reasonCode"]),
        "duplicateOfActiveId": None if dup_id is None else validate_uuidv4(dup_id),
        "rationale": validate_rationale(raw["rationale"]),
    }


def _validate_target_proposed(book: GlossaryBook, proposed_id: str, context_ids: frozenset[str]) -> tuple[dict[str, Any], dict[str, Any]]:
    if proposed_id not in book.items:
        raise ValueError("invalid_target_status" if proposed_id in context_ids else "missing")
    item = book.items[proposed_id]
    if book.status(item) == "needs_review":
        raise ValueError("needs_review")
    if item["status"] != "proposed":
        raise ValueError("invalid_target_status")
    card = book.cards.get(proposed_id)
    if card is None:
        raise ValueError("needs_review")
    return item, card


def _validate_target_active(book: GlossaryBook, active_id: str, context_ids: frozenset[str]) -> tuple[dict[str, Any], dict[str, Any]]:
    if active_id not in book.items:
        raise ValueError("invalid_target_status" if active_id in context_ids else "missing")
    item = book.items[active_id]
    if book.status(item) == "needs_review":
        raise ValueError("needs_review")
    if item["status"] != "active":
        raise ValueError("invalid_target_status")
    card = book.cards.get(active_id)
    if card is None:
        raise ValueError("needs_review")
    return item, card


def validate_triage_operation(
    raw: Any,
    book: GlossaryBook,
    resolver: ScopeResolver,
    *,
    context_ids: frozenset[str] = frozenset(),
) -> tuple[dict[str, Any], list[str], list[dict[str, Any]]]:
    """Validate one glossary triage-stage operation; return (normalized_op, explicit_sources, warnings)."""
    if not isinstance(raw, Mapping):
        raise ValueError("invalid_fields")
    action = raw.get("action")
    if action not in TRIAGE_ACTIONS:
        raise ValueError("invalid_fields")
    keys = set(raw.keys())
    warnings: list[dict[str, Any]] = []
    explicit_sources: list[str] = []

    if action == "reject":
        req = {"action", "proposedId", "proposedRevision", "reasonCode", "rationale"}
        need(not (req - keys) and not (keys - (req | {"duplicateOfActiveId"})))
        pid = validate_uuidv4(raw["proposedId"])
        prev = validate_hex64(raw["proposedRevision"])
        _, p_card = _validate_target_proposed(book, pid, context_ids)
        need(book.revisions.get(pid) == prev, "stale_revision")
        dup_id = None if raw.get("duplicateOfActiveId") is None else validate_uuidv4(raw["duplicateOfActiveId"])
        if dup_id is not None:
            _validate_target_active(book, dup_id, context_ids)
        op = {
            "action": "reject", "proposedId": pid, "proposedRevision": prev,
            "reasonCode": validate_reject_reason_code(raw["reasonCode"]),
            "duplicateOfActiveId": dup_id, "rationale": validate_rationale(raw["rationale"]),
            "originalTerm": p_card["term"], "originalScope": p_card["scope"], "originalScopeId": p_card["scopeId"],
            "defaultSelected": True,
        }
        return op, explicit_sources, warnings

    if action == "defer":
        need(keys == {"action", "proposedId", "proposedRevision", "rationale"})
        pid = validate_uuidv4(raw["proposedId"])
        prev = validate_hex64(raw["proposedRevision"])
        _, p_card = _validate_target_proposed(book, pid, context_ids)
        need(book.revisions.get(pid) == prev, "stale_revision")
        op = {
            "action": "defer", "proposedId": pid, "proposedRevision": prev,
            "rationale": validate_rationale(raw["rationale"]),
            "originalTerm": p_card["term"], "originalScope": p_card["scope"], "originalScopeId": p_card["scopeId"],
            "defaultSelected": True,
        }
        return op, explicit_sources, warnings

    if action == "merge_alias":
        req = {"action", "proposedId", "proposedRevision", "targetActiveId", "targetActiveRevision", "aliasesToAdd", "rationale"}
        need(not (req - keys) and not (keys - (req | {"sourcesToAdd"})))
        pid = validate_uuidv4(raw["proposedId"])
        prev = validate_hex64(raw["proposedRevision"])
        tid = validate_uuidv4(raw["targetActiveId"])
        trev = validate_hex64(raw["targetActiveRevision"])
        need(pid != tid, "invalid_fields")
        _, p_card = _validate_target_proposed(book, pid, context_ids)
        need(book.revisions.get(pid) == prev, "stale_revision")
        _, t_card = _validate_target_active(book, tid, context_ids)
        need(book.revisions.get(tid) == trev, "stale_revision")
        aliases_to_add = validate_aliases(raw["aliasesToAdd"], term_norm=norm_term(t_card["term"]))
        need(1 <= len(aliases_to_add) <= MAX_MERGE_ALIASES)
        sources_to_add = validate_sources(raw.get("sourcesToAdd"))
        explicit_sources = list(sources_to_add)
        existing_al = list(t_card["aliases"])
        seen_al = {norm_term(t_card["term"]), *(norm_term(a) for a in existing_al)}
        merged_al = list(existing_al)
        for a in aliases_to_add:
            if (ak := norm_term(a)) not in seen_al:
                seen_al.add(ak)
                merged_al.append(a)
        merged_src = list(dict.fromkeys([*(t_card.get("sources") or ()), *sources_to_add]))
        need(len(merged_al) <= MAX_ALIASES and len(merged_src) <= MAX_SOURCES)
        book.assert_unique_active(t_card["scope"], t_card["scopeId"], t_card["term"], merged_al, exclude_id=tid)
        op = {
            "action": "merge_alias", "proposedId": pid, "proposedRevision": prev,
            "targetActiveId": tid, "targetActiveRevision": trev,
            "aliasesToAdd": aliases_to_add, "sourcesToAdd": sources_to_add,
            "rationale": validate_rationale(raw["rationale"]),
            "originalTerm": p_card["term"], "originalScope": p_card["scope"], "originalScopeId": p_card["scopeId"],
            "defaultSelected": True,
        }
        return op, explicit_sources, warnings

    # action == "approve"
    req = {"action", "proposedId", "proposedRevision", "term", "definition", "scope", "rationale"}
    opt = {"aliases", "outputForm", "scopeId", "sources"}
    need(not (req - keys) and not (keys - (req | opt)))
    pid = validate_uuidv4(raw["proposedId"])
    prev = validate_hex64(raw["proposedRevision"])
    _, p_card = _validate_target_proposed(book, pid, context_ids)
    need(book.revisions.get(pid) == prev, "stale_revision")
    sources_val = raw["sources"] if "sources" in raw else list(p_card.get("sources") or ())
    if "sources" in raw:
        explicit_sources = validate_sources(raw["sources"])
    fields = validate_term_fields(
        {
            "term": raw["term"],
            "aliases": raw.get("aliases", []),
            "definition": raw["definition"],
            "outputForm": raw.get("outputForm"),
            "question": None,
            "sources": sources_val,
            "scope": raw["scope"],
            "scopeId": raw.get("scopeId"),
        },
        allow_empty_def_with_question=False,
    )
    resolve_glossary_scope(resolver, fields["scope"], fields["scopeId"])
    book.assert_unique_active(fields["scope"], fields["scopeId"], fields["term"], fields["aliases"], exclude_id=pid)
    widened = is_scope_widened(str(p_card["scope"]), str(fields["scope"]))
    if widened:
        warnings.append({
            "code": "scope_widened",
            "proposedId": pid,
            "fromScope": p_card["scope"],
            "toScope": fields["scope"],
            "message": f"Расширение области термина «{fields['term']}» с {p_card['scope']} на {fields['scope']}.",
        })
    op = {
        "action": "approve", "proposedId": pid, "proposedRevision": prev,
        "term": fields["term"], "aliases": fields["aliases"], "definition": fields["definition"],
        "outputForm": fields["outputForm"], "scope": fields["scope"], "scopeId": fields["scopeId"],
        "sources": fields["sources"], "rationale": validate_rationale(raw["rationale"]),
        "originalTerm": p_card["term"], "originalScope": p_card["scope"], "originalScopeId": p_card["scopeId"],
        "scopeWidened": widened, "defaultSelected": not widened,
    }
    return op, explicit_sources, warnings


def find_intra_draft_conflicts(
    ops: Sequence[Mapping[str, Any]],
    book: GlossaryBook,
) -> list[dict[str, Any]]:
    """Detect colliding (scope, scopeId, norm_key) claims and overflow across approve/merge_alias ops."""
    claimed: dict[tuple[str, str | None, str], tuple[str, str, str]] = {}
    conflicts: list[dict[str, Any]] = []
    merge_aliases_by_target: dict[str, set[str]] = {}
    merge_sources_by_target: dict[str, set[str]] = {}

    for op in ops:
        action = str(op["action"])
        pid = str(op["proposedId"])
        if action == "approve":
            scope, scope_id = str(op["scope"]), op.get("scopeId")
            keys_to_claim = [(norm_term(str(op["term"])), str(op["term"]))]
            keys_to_claim.extend((norm_term(str(a)), str(a)) for a in op.get("aliases") or ())
            for norm_k, label in keys_to_claim:
                if not norm_k:
                    continue
                slot = (scope, scope_id, norm_k)
                if slot in claimed and claimed[slot][0] != pid:
                    other_pid, other_act, other_label = claimed[slot]
                    conflicts.append({
                        "code": "intra_draft_conflict",
                        "proposedId": pid,
                        "conflictWith": other_pid,
                        "action": action,
                        "conflictAction": other_act,
                        "scope": scope,
                        "scopeId": scope_id,
                        "matchedKey": norm_k,
                        "message": f"Внутрипакетная коллизия ключа «{label}» (конфликт с «{other_label}»).",
                    })
                else:
                    claimed[slot] = (pid, action, label)
        elif action == "merge_alias":
            tid = str(op["targetActiveId"])
            t_card = book.cards.get(tid)
            if t_card is None:
                continue
            scope, scope_id = str(t_card["scope"]), t_card.get("scopeId")
            al_set = merge_aliases_by_target.setdefault(tid, {norm_term(str(a)) for a in t_card["aliases"]})
            src_set = merge_sources_by_target.setdefault(tid, {str(s) for s in (t_card.get("sources") or ())})
            for a in op.get("aliasesToAdd") or ():
                norm_k = norm_term(str(a))
                if not norm_k:
                    continue
                al_set.add(norm_k)
                slot = (scope, scope_id, norm_k)
                if slot in claimed and claimed[slot][0] != pid:
                    other_pid, other_act, other_label = claimed[slot]
                    conflicts.append({
                        "code": "intra_draft_conflict",
                        "proposedId": pid,
                        "conflictWith": other_pid,
                        "action": action,
                        "conflictAction": other_act,
                        "scope": scope,
                        "scopeId": scope_id,
                        "matchedKey": norm_k,
                        "message": f"Внутрипакетная коллизия алиаса «{a}» (конфликт с «{other_label}»).",
                    })
                else:
                    claimed[slot] = (pid, action, str(a))
            for s in op.get("sourcesToAdd") or ():
                src_set.add(str(s))
            if len(al_set) > MAX_ALIASES or len(src_set) > MAX_SOURCES:
                conflicts.append({
                    "code": "intra_draft_conflict",
                    "proposedId": pid,
                    "targetActiveId": tid,
                    "message": "Суммарное число алиасов или источников превышает допустимый предел карточки.",
                })
    return conflicts


def count_by_action(ops: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Return {approve, merge_alias, defer, reject} counts."""
    counts = {"approve": 0, "merge_alias": 0, "defer": 0, "reject": 0}
    for op in ops:
        act = str(op.get("action") or "")
        if act in counts:
            counts[act] += 1
    return counts


def merge_approve_override(op: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and apply owner inline overrides onto a staged approve operation."""
    if not isinstance(override, Mapping) or (set(override.keys()) - _APPROVE_OVERRIDE_KEYS):
        raise ValueError("invalid_fields")
    merged = dict(op)
    for k in ("term", "aliases", "definition", "outputForm", "scope"):
        if k in override:
            merged[k] = override[k]
    if "scopeId" in override:
        merged["scopeId"] = override["scopeId"]
    elif "scope" in override and override["scope"] == "vault":
        merged["scopeId"] = None
    fields = validate_term_fields(
        {
            "term": merged["term"],
            "aliases": merged.get("aliases", []),
            "definition": merged["definition"],
            "outputForm": merged.get("outputForm"),
            "question": None,
            "sources": merged.get("sources", []),
            "scope": merged["scope"],
            "scopeId": merged.get("scopeId"),
        },
        allow_empty_def_with_question=False,
    )
    merged.update(fields)
    merged["scopeWidened"] = is_scope_widened(str(op.get("originalScope") or "vault"), str(fields["scope"]))
    return merged


def apply_triage_ops_to_book(
    book: GlossaryBook,
    ops: Sequence[Mapping[str, Any]],
    *,
    via: str,
    resolver: ScopeResolver,
    overrides: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Apply validated triage operations atomically in-memory onto GlossaryBook."""
    eff_ops: list[dict[str, Any]] = []
    ov_map = overrides or {}
    for op in ops:
        pid = str(op["proposedId"])
        if pid in ov_map:
            need(op["action"] == "approve", "invalid_fields")
            eff_ops.append(merge_approve_override(op, ov_map[pid]))
        else:
            eff_ops.append(dict(op))

    intra = find_intra_draft_conflicts(eff_ops, book)
    if intra:
        raise ValueError("intra_draft_conflict")

    initial_revs = dict(book.revisions)
    for op in eff_ops:
        pid = str(op["proposedId"])
        p_item = book.items.get(pid)
        need(p_item is not None and book.status(p_item) == "proposed" and initial_revs.get(pid) == op["proposedRevision"], "stale_revision")
        if op["action"] == "merge_alias":
            tid = str(op["targetActiveId"])
            t_item = book.items.get(tid)
            need(t_item is not None and book.status(t_item) == "active" and initial_revs.get(tid) == op["targetActiveRevision"], "stale_revision")

    applied: list[dict[str, Any]] = []
    for op in eff_ops:
        action = str(op["action"])
        pid = str(op["proposedId"])
        p_item = book.items[pid]
        p_card = book.cards[pid]

        if action == "reject":
            drop_queue_entry(book, pid)
            archive_glossary_state(book, pid, p_item, p_card["scope"], p_card["scopeId"], via, archive_reason="triage_rejected")
            applied.append({"proposedId": pid, "action": "reject", "term": p_card["term"]})
        elif action == "defer":
            p_item["visibility"] = "backlog"
            p_item["visibilityManual"] = True
            p_item["updatedAt"] = book.now
            p_item["events"].append({"type": "deferred", "at": book.now, "via": via})
            book.stage_state(pid, p_item, p_card["scope"], p_card["scopeId"])
            applied.append({"proposedId": pid, "action": "defer", "term": p_card["term"]})
        elif action == "merge_alias":
            tid = str(op["targetActiveId"])
            t_item = book.items.get(tid)
            need(t_item is not None and book.status(t_item) == "active", "stale_revision")
            assert t_item is not None
            t_card = dict(book.cards[tid])
            merged_al = list(t_card["aliases"])
            seen_al = {norm_term(t_card["term"]), *(norm_term(a) for a in merged_al)}
            for a in op.get("aliasesToAdd") or ():
                if (ak := norm_term(str(a))) != norm_term(t_card["term"]) and ak not in seen_al:
                    seen_al.add(ak)
                    merged_al.append(str(a))
            merged_src = list(dict.fromkeys([*(t_card.get("sources") or ()), *(op.get("sourcesToAdd") or ())]))
            need(len(merged_al) <= MAX_ALIASES and len(merged_src) <= MAX_SOURCES)
            book.assert_unique_active(t_card["scope"], t_card["scopeId"], t_card["term"], merged_al, exclude_id=tid)
            t_card["aliases"], t_card["sources"] = merged_al, merged_src
            t_item["updatedAt"] = book.now
            t_item.pop("reviewedDigest", None)
            t_item["events"].append({"type": "merged_alias", "at": book.now, "via": via})
            book.stage_card(tid, {k: t_card[k] for k in CARD_FIELD_KEYS}, t_item)
            sync_queue_from_book(book, tid)
            drop_queue_entry(book, pid)
            archive_glossary_state(
                book, pid, p_item, p_card["scope"], p_card["scopeId"], via,
                archive_reason="merged_into_active", merged_into_id=tid,
            )
            applied.append({"proposedId": pid, "action": "merge_alias", "targetActiveId": tid, "term": p_card["term"]})
        elif action == "approve":
            fields = validate_term_fields(
                {
                    "term": op["term"], "aliases": op.get("aliases", []), "definition": op["definition"],
                    "outputForm": op.get("outputForm"), "question": None, "sources": op.get("sources", []),
                    "scope": op["scope"], "scopeId": op.get("scopeId"),
                },
                allow_empty_def_with_question=False,
            )
            fp = resolve_glossary_scope(resolver, fields["scope"], fields["scopeId"])
            book.assert_unique_active(fields["scope"], fields["scopeId"], fields["term"], fields["aliases"], exclude_id=pid)
            drop_queue_entry(book, pid)
            p_item.update({
                "status": "active", "updatedAt": book.now, "approvedAt": book.now,
                "approvedVia": via, "scopeFingerprint": fp,
            })
            for k in ("brokenScope", "reviewedDigest", "visibility", "visibilityManual", "archiveReason", "mergedIntoId"):
                p_item.pop(k, None)
            p_item["events"].append({"type": "accepted", "at": book.now, "via": via})
            book.stage_card(pid, fields, p_item)
            applied.append({"proposedId": pid, "action": "approve", "term": fields["term"]})
    return applied


def evaluate_triage_rows(
    book: GlossaryBook,
    ops: Sequence[Mapping[str, Any]],
    *,
    directions: Sequence[Mapping[str, Any]] = (),
    projects: Sequence[Mapping[str, Any]] = (),
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Evaluate live revision/collision status for every staged triage op and build structured UI diff."""
    intra = find_intra_draft_conflicts(ops, book)
    intra_by_pid: dict[str, dict[str, Any]] = {}
    for c in intra:
        intra_by_pid.setdefault(str(c["proposedId"]), c)
        if isinstance(other := c.get("conflictWith"), str):
            intra_by_pid.setdefault(other, c)

    groups: dict[str, list[dict[str, Any]]] = {"approve": [], "merge_alias": [], "defer": [], "reject": []}
    conflicts: list[dict[str, Any]] = list(intra)
    valid_count = 0
    stale_count = 0

    for op in ops:
        action = str(op["action"])
        pid = str(op["proposedId"])
        p_item = book.items.get(pid)
        p_card = book.cards.get(pid)
        p_rev = book.revisions.get(pid)
        row_status = "valid"
        conflict_code: str | None = None
        row_conflicts: list[dict[str, Any]] = []

        if p_item is None or book.status(p_item) != "proposed" or p_rev != op["proposedRevision"]:
            row_status = "stale_revision"
            conflict_code = "stale_revision"
            c_entry = {
                "code": "stale_revision", "proposedId": pid, "action": action,
                "message": f"Предложение «{op.get('originalTerm') or pid}» изменилось после подготовки черновика.",
            }
            row_conflicts.append(c_entry)
            conflicts.append(c_entry)
        elif action == "merge_alias":
            tid = str(op["targetActiveId"])
            t_item = book.items.get(tid)
            if t_item is None or book.status(t_item) != "active" or book.revisions.get(tid) != op["targetActiveRevision"]:
                row_status = "stale_revision"
                conflict_code = "stale_revision"
                c_entry = {
                    "code": "stale_revision", "proposedId": pid, "targetActiveId": tid, "action": action,
                    "message": "Целевой активный термин изменился после подготовки черновика.",
                }
                row_conflicts.append(c_entry)
                conflicts.append(c_entry)
        if row_status == "valid" and pid in intra_by_pid:
            row_status = "conflict"
            conflict_code = "intra_draft_conflict"
            row_conflicts.append(dict(intra_by_pid[pid]))
        if row_status == "valid" and action == "approve":
            try:
                book.assert_unique_active(str(op["scope"]), op.get("scopeId"), str(op["term"]), op.get("aliases") or (), exclude_id=pid)
            except ValueError as err:
                row_status = "conflict"
                conflict_code = str(err)
                c_entry = {
                    "code": conflict_code, "proposedId": pid, "action": action,
                    "message": f"Термин «{op['term']}» конфликтует с активным словарём ({conflict_code}).",
                }
                row_conflicts.append(c_entry)
                conflicts.append(c_entry)

        if row_status == "valid":
            valid_count += 1
        elif row_status == "stale_revision":
            stale_count += 1

        orig_sources = list(p_card["sources"]) if p_card else []
        orig_scope = str(op.get("originalScope") or (p_card["scope"] if p_card else "vault"))
        orig_scope_id = op.get("originalScopeId") if "originalScopeId" in op else (p_card.get("scopeId") if p_card else None)
        row: dict[str, Any] = {
            "proposedId": pid,
            "proposedRevision": str(op["proposedRevision"]),
            "action": action,
            "rationale": str(op["rationale"]),
            "term": str(op.get("term") or op.get("originalTerm") or (p_card["term"] if p_card else "")),
            "originalTerm": str(op.get("originalTerm") or (p_card["term"] if p_card else "")),
            "originalScope": orig_scope,
            "originalScopeId": orig_scope_id,
            "originalSources": orig_sources,
            "originalQuestion": p_card.get("question") if p_card else None,
            "sourceCount": unique_source_count(orig_sources),
            "status": row_status,
            "rowStatus": row_status,
            "conflictCode": conflict_code,
            "conflicts": row_conflicts,
            "defaultSelected": bool(op.get("defaultSelected", True)) and row_status == "valid",
        }
        if action == "approve":
            row.update({
                "aliases": list(op.get("aliases") or ()),
                "definition": str(op["definition"]),
                "outputForm": op.get("outputForm"),
                "scope": str(op["scope"]),
                "scopeId": op.get("scopeId"),
                "currentScope": orig_scope,
                "currentScopeId": orig_scope_id,
                "sources": list(op.get("sources") or ()),
                "scopeWidened": bool(op.get("scopeWidened", False)),
            })
        elif action == "merge_alias":
            tid = str(op["targetActiveId"])
            t_card = book.cards.get(tid)
            t_term = str(t_card["term"]) if t_card else ""
            t_def = str(t_card["definition"]) if t_card else ""
            t_aliases = list(t_card["aliases"]) if t_card else []
            row.update({
                "targetActiveId": tid,
                "targetActiveRevision": str(op["targetActiveRevision"]),
                "targetTerm": t_term,
                "targetDefinition": t_def,
                "targetAliases": t_aliases,
                "targetActiveTerm": t_term,
                "targetActiveDefinition": t_def,
                "targetActiveAliases": t_aliases,
                "targetScope": str(t_card["scope"]) if t_card else "vault",
                "targetScopeId": t_card.get("scopeId") if t_card else None,
                "aliasesToAdd": list(op.get("aliasesToAdd") or ()),
                "sourcesToAdd": list(op.get("sourcesToAdd") or ()),
            })
        elif action == "reject":
            dup_id = op.get("duplicateOfActiveId")
            dup_card = book.cards.get(str(dup_id)) if isinstance(dup_id, str) else None
            dup_term = str(dup_card["term"]) if dup_card else None
            row.update({
                "reasonCode": str(op["reasonCode"]),
                "duplicateOfActiveId": dup_id,
                "duplicateActiveTerm": dup_term,
                "duplicateOfActiveTerm": dup_term,
            })
        groups[action].append(row)

    payload = {
        "totalOperations": len(ops),
        "validCount": valid_count,
        "staleCount": stale_count,
        "byAction": count_by_action(ops),
        "groups": groups,
        "directions": [dict(d) for d in directions],
        "projects": [dict(p) for p in projects],
    }
    return payload, conflicts
