"""Filesystem repository, integrity validation, and zero-write loader for Glossary v2."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from ..core import storage
from .glossary_cards import (
    CARD_FIELD_KEYS, inspect_glossary_card, is_legacy_p5_glossary_card, norm_term,
    parse_glossary_card, sanitize_card_fields, serialize_glossary_card, validate_term_fields,
)
from .glossary_model import (
    GLOSSARY_CARDS_DIR, GLOSSARY_CONTROL_PATH, GLOSSARY_SCHEMA_VERSION, GLOSSARY_STATE_DIR,
    glossary_digest, glossary_now_utc, need, parse_strict_utc, record_revision,
    registry_revision, scope_fingerprint,
)
from .glossary_visibility import (
    ActiveCollisionIndex,
    build_active_collision_index,
    enrich_item_metadata,
    glossary_settings,
)
from .glossary_schemas import (
    IGNORED_NAMES as IGNORED_NAMES,
    card_path as card_path,
    count_legacy_p5_files as count_legacy_p5_files,
    default_glossary_control as default_glossary_control,
    has_glossary_presence as has_glossary_presence,
    is_glossary_rel_path as is_glossary_rel_path,
    parse_json_bytes as parse_json_bytes,
    read_bytes_fast,
    safe_inside_vault,
    serialize_glossary_json as serialize_glossary_json,
    state_path as state_path,
    validate_control_dict as validate_control_dict,
    validate_state_item as validate_state_item,
    walk_glossary_dir,
)
from .repo_fs import prepare_sealed_publish

ScopeResolver = Callable[[Mapping[str, Any]], Mapping[str, Any]]


def _merge_with_snapshot(card: dict[str, Any], snap: dict[str, Any]) -> dict[str, Any]:
    use_snap_scope = card["scope"] == "vault" and snap["scope"] != "vault"
    scope = snap["scope"] if use_snap_scope else card["scope"]
    scope_id = snap["scopeId"] if use_snap_scope else (card["scopeId"] if card["scopeId"] is not None else (snap["scopeId"] if scope == snap["scope"] else None))
    return {
        "term": card["term"] or snap["term"],
        "aliases": list(card["aliases"]) if card["aliases"] else list(snap["aliases"]),
        "definition": card["definition"] or snap["definition"],
        "outputForm": card["outputForm"] if card["outputForm"] is not None else snap["outputForm"],
        "question": card["question"] if card["question"] is not None else snap["question"],
        "sources": list(card["sources"]) if card["sources"] else list(snap["sources"]),
        "scope": scope,
        "scopeId": scope_id,
    }


@dataclass
class GlossaryBook:
    root: Path
    control: dict[str, Any]
    now: str
    initialized: bool = False
    items: dict[str, dict[str, Any]] = field(default_factory=dict)
    cards: dict[str, dict[str, Any]] = field(default_factory=dict)
    inspected: dict[str, dict[str, Any]] = field(default_factory=dict)
    raw: dict[Path, bytes] = field(default_factory=dict)
    revisions: dict[str, str] = field(default_factory=dict)
    review: set[str] = field(default_factory=set)
    scope_mismatches: set[str] = field(default_factory=set)
    issue_counts: Counter[str] = field(default_factory=Counter)
    issues: set[str] = field(default_factory=set)
    legacy_p5_count: int = 0
    changes: dict[Path, bytes | None] = field(default_factory=dict)
    fatal: bool = False
    scope_resolver: ScopeResolver | None = field(default=None, repr=False, compare=False)
    _collision_cache: ActiveCollisionIndex | None = field(default=None, repr=False, compare=False)
    _dir_cache: dict[str, str | None] = field(default_factory=dict, repr=False, compare=False)

    def settings(self) -> dict[str, Any]:
        """Return effective glossary settings from control.json with backward-compatible defaults."""
        return glossary_settings(self.control)

    def invalidate_collision_cache(self) -> None:
        """Clear cached active collision index after mutating items/cards."""
        self._collision_cache = None

    def active_collision_index(self) -> ActiveCollisionIndex:
        """Return cached (scope, scopeId) -> norm_key -> active term lookup index."""
        if self._collision_cache is None:
            self._collision_cache = build_active_collision_index(self.items, self.cards, self.review)
        return self._collision_cache

    def add_issue(self, code: str) -> None:
        self.issues.add(code)
        self.issue_counts[code] += 1

    def status(self, item: Mapping[str, Any]) -> str:
        """Return effective status ('needs_review' when tampered/missing pair/state mismatch)."""
        return "needs_review" if str(item["id"]) in self.review else str(item["status"])

    def compute_record_revision(self, rec_id: str, *, md_bytes: bytes | None = None, state_bytes: bytes | None = None) -> str:
        md_bytes = self.changes.get(cp := card_path(self.root, rec_id), self.raw.get(cp)) if md_bytes is None else md_bytes
        state_bytes = self.changes.get(sp := state_path(self.root, rec_id), self.raw.get(sp)) if state_bytes is None else state_bytes
        return record_revision(rec_id, glossary_digest(md_bytes) if isinstance(md_bytes, bytes) else "0" * 64,
                               glossary_digest(state_bytes) if isinstance(state_bytes, bytes) else "0" * 64)

    def revision(self) -> str:
        records = [(rid, self.revisions.get(rid, "0" * 64), self.status(item)) for rid, item in self.items.items()]
        return registry_revision(self.root, self.control["generation"], bool(self.control["enabled"]), bool(self.control["proposals"]), records, self.control["proposalsQueue"])

    def card_fields(self, rec_id: str) -> dict[str, Any]:
        if rec_id in self.cards:
            card = self.cards[rec_id]
            return {**card, "aliases": list(card["aliases"]), "sources": list(card["sources"])}
        if (insp := self.inspected.get(rec_id)) and isinstance(insp.get("fields"), dict):
            return sanitize_card_fields(insp["fields"])
        if (item := self.items.get(rec_id)) and isinstance(item.get("snapshot"), dict):
            return sanitize_card_fields(item["snapshot"])
        meta = self.control["members"].get(rec_id, {})
        return sanitize_card_fields({"scope": meta.get("scope", "vault"), "scopeId": meta.get("scopeId")})

    def item_view(self, rec_id: str) -> dict[str, Any]:
        item = self.items[rec_id]
        insp = self.inspected.get(rec_id)
        raw_snap = item.get("snapshot")
        snap = sanitize_card_fields(raw_snap) if isinstance(raw_snap, dict) else None
        card = self.card_fields(rec_id)
        if rec_id not in self.cards and snap is not None and (insp is None or not insp.get("valid")):
            card = _merge_with_snapshot(card, snap)
        edited = sanitize_card_fields(insp["fields"]) if isinstance(insp, dict) and isinstance(insp.get("fields"), dict) else None
        meta_extra = enrich_item_metadata(
            item,
            card,
            now_str=self.now,
            settings=self.settings(),
            active_index=self.active_collision_index(),
            scope_resolver=self.scope_resolver,
            dir_cache=self._dir_cache,
            exclude_id=rec_id,
        )
        return {
            "id": rec_id, "term": card["term"], "aliases": list(card["aliases"]),
            "definition": card["definition"], "outputForm": card["outputForm"], "question": card["question"],
            "sources": list(card["sources"]), "scope": card["scope"], "scopeId": card["scopeId"],
            "status": self.status(item), "lifecycleStatus": item["status"],
            "brokenScope": bool(item.get("brokenScope", False) or rec_id in self.scope_mismatches),
            "missingState": bool(item.get("missingState", False)),
            "verifiedScope": bool(item.get("verifiedScope", True)),
            "origin": item["origin"], "revision": self.revisions.get(rec_id, ""),
            "createdAt": item["createdAt"], "updatedAt": item["updatedAt"], "approvedAt": item["approvedAt"],
            "snapshot": snap, "edited": edited, "path": f"{GLOSSARY_CARDS_DIR}/{rec_id}.md",
            **meta_extra,
        }

    def find_conflicts(self, scope: str, scope_id: str | None, term: str, aliases: Sequence[str], *, exclude_id: str | None = None) -> list[dict[str, Any]]:
        t_norm, keys = norm_term(term), {norm_term(term), *(norm_term(a) for a in aliases)}
        conflicts: list[dict[str, Any]] = []
        for rid, item in sorted(self.items.items()):
            if rid == exclude_id or self.status(item) not in ("active", "proposed") or (card := self.cards.get(rid)) is None or card["scope"] != scope or card.get("scopeId") != scope_id:
                continue
            other_t, other_a = norm_term(card["term"]), {norm_term(a) for a in card["aliases"]}
            for k in sorted(keys & ({other_t} | other_a)):
                code = "proposed_exists" if item["status"] == "proposed" else ("duplicate" if k == t_norm and k == other_t else "alias_exists")
                conflicts.append({"code": code, "id": rid, "term": card["term"], "status": item["status"], "matchedKey": k})
        return conflicts

    def assert_unique_active(self, scope: str, scope_id: str | None, term: str, aliases: Sequence[str], *, exclude_id: str | None = None) -> None:
        t_norm, a_norms = norm_term(term), {norm_term(a) for a in aliases}
        for rid, item in self.items.items():
            if rid == exclude_id or self.status(item) != "active" or (card := self.cards.get(rid)) is None or card["scope"] != scope or card.get("scopeId") != scope_id:
                continue
            other_t, other_a = norm_term(card["term"]), {norm_term(a) for a in card["aliases"]}
            need(t_norm != other_t, "duplicate")
            need(t_norm not in other_a and not (a_norms & ({other_t} | other_a)), "alias_exists")

    def stage_card(self, rec_id: str, card: Mapping[str, Any], item: dict[str, Any]) -> None:
        clean = validate_term_fields(card, allow_empty_def_with_question=True)
        md_bytes = serialize_glossary_card({"id": rec_id, **clean})
        item.pop("missingState", None)
        item.pop("verifiedScope", None)
        item["digest"] = glossary_digest(md_bytes)
        if item["status"] == "active":
            item["approvedDigest"] = item["digest"]
        item["snapshot"] = {k: (list(clean[k]) if k in ("aliases", "sources") else clean[k]) for k in CARD_FIELD_KEYS}
        state_bytes = serialize_glossary_json(item)
        self.changes[card_path(self.root, rec_id)] = md_bytes
        self.changes[state_path(self.root, rec_id)] = state_bytes
        self.cards[rec_id] = {"type": "glossary_term", "schema_version": GLOSSARY_SCHEMA_VERSION, "id": rec_id, **clean}
        self.items[rec_id] = item
        self.control["members"][rec_id] = {
            "status": item["status"], "scope": clean["scope"], "scopeId": clean["scopeId"], "stateDigest": glossary_digest(item),
        }
        self.revisions[rec_id] = self.compute_record_revision(rec_id, md_bytes=md_bytes, state_bytes=state_bytes)
        self.invalidate_collision_cache()

    def stage_state(self, rec_id: str, item: dict[str, Any], scope: str, scope_id: str | None) -> None:
        item.pop("missingState", None)
        item.pop("verifiedScope", None)
        state_bytes = serialize_glossary_json(item)
        self.changes[state_path(self.root, rec_id)] = state_bytes
        self.items[rec_id] = item
        self.control["members"][rec_id] = {
            "status": item["status"], "scope": scope, "scopeId": scope_id, "stateDigest": glossary_digest(item),
        }
        self.revisions[rec_id] = self.compute_record_revision(rec_id, state_bytes=state_bytes)
        self.invalidate_collision_cache()

    def prepare_publish(self) -> tuple[list[tuple[Path, bytes | None, bytes | None]], list[Path]]:
        """Prepare atomic publish_transaction updates."""
        updates = prepare_sealed_publish(
            self.root, self.control, GLOSSARY_CONTROL_PATH, self.changes, self.raw, fatal=self.fatal,
        )
        return updates, []

    def publish(self) -> None:
        """Commit staged changes atomically via storage.publish_transaction."""
        if updates := self.prepare_publish()[0]:
            storage.publish_transaction(self.root, updates)


def _synthetic_missing_state_item(
    book: GlossaryBook, rec_id: str, status: str, scope: str, scope_id: str | None,
    md_raw: bytes | None, *, verified_scope: bool,
) -> dict[str, Any]:
    return {
        "schema_version": GLOSSARY_SCHEMA_VERSION,
        "id": rec_id,
        "status": status,
        "missingState": True,
        "verifiedScope": verified_scope,
        "origin": "owner_entry" if status == "active" else "agent_proposal",
        "createdAt": book.now,
        "updatedAt": book.now,
        "approvedAt": None,
        "approvedVia": None,
        "digest": glossary_digest(md_raw) if isinstance(md_raw, bytes) else "",
        "approvedDigest": None,
        "scopeFingerprint": scope_fingerprint(scope, scope_id),
        "events": [],
    }


def _has_member_state_mismatch(item: Mapping[str, Any], meta: Mapping[str, Any]) -> bool:
    if item["status"] != meta["status"]:
        return True
    if "stateDigest" in meta and meta["stateDigest"] != glossary_digest(item):
        return True
    if item["status"] == "active" and (
        item.get("approvedDigest") is None
        or item["approvedDigest"] != item["digest"]
        or item.get("approvedAt") is None
        or item.get("approvedVia") is None
    ):
        return True
    if isinstance(snap := item.get("snapshot"), dict) and (snap.get("scope") != meta["scope"] or snap.get("scopeId") != meta["scopeId"]):
        return True
    return False


def _snapshot_mismatch(item: Mapping[str, Any], parsed: Mapping[str, Any]) -> bool:
    if (snap := item.get("snapshot")) is None:
        return False
    if not isinstance(snap, dict):
        return True
    expected = {k: (list(parsed[k]) if k in ("aliases", "sources") else parsed[k]) for k in CARD_FIELD_KEYS}
    return dict(snap) != expected


def _verify_single_member(
    book: GlossaryBook, rec_id: str, meta: Mapping[str, Any],
    md_raw: bytes | None, raw_state: bytes | None, require_scopes: bool,
) -> None:
    if raw_state is None:
        book.add_issue("glossary.missing_state")
        book.review.add(rec_id)
        if md_raw is not None:
            book.inspected[rec_id] = inspect_glossary_card(md_raw, expected_id=rec_id)
        book.items[rec_id] = _synthetic_missing_state_item(
            book, rec_id, str(meta["status"]), str(meta["scope"]), meta["scopeId"], md_raw, verified_scope=True,
        )
        book.revisions[rec_id] = book.compute_record_revision(rec_id, md_bytes=md_raw, state_bytes=None)
        return
    try:
        validate_state_item(item := parse_json_bytes(raw_state), rec_id)
    except ValueError:
        book.fatal = True
        book.add_issue("glossary.damaged")
        return
    book.items[rec_id] = item
    state_mismatch = _has_member_state_mismatch(item, meta)
    if md_raw is None:
        if state_mismatch:
            book.add_issue("glossary.state_mismatch")
        book.add_issue("glossary.missing_card")
        book.review.add(rec_id)
        book.revisions[rec_id] = book.compute_record_revision(rec_id, md_bytes=None, state_bytes=raw_state)
        return
    md_digest = glossary_digest(md_raw)
    expected_md = item["reviewedDigest"] if "reviewedDigest" in item else (item["digest"] if item["status"] == "proposed" else item["approvedDigest"])
    try:
        parsed: dict[str, Any] | None = parse_glossary_card(md_raw, expected_id=rec_id)
    except ValueError:
        parsed = None
    card_changed = parsed is None or md_digest != expected_md or md_digest != item["digest"] or parsed["scope"] != meta["scope"] or parsed["scopeId"] != meta["scopeId"]
    if not card_changed and parsed is not None and _snapshot_mismatch(item, parsed):
        state_mismatch = True
    if state_mismatch:
        book.add_issue("glossary.state_mismatch")
        book.review.add(rec_id)
    if card_changed:
        book.add_issue("glossary.changed_card")
        book.review.add(rec_id)
    if state_mismatch or card_changed:
        book.inspected[rec_id] = (
            {"valid": True, "fields": sanitize_card_fields(parsed), "errors": []}
            if parsed is not None else inspect_glossary_card(md_raw, expected_id=rec_id)
        )
    elif parsed is not None:
        book.cards[rec_id] = parsed
        if item.get("brokenScope"):
            book.add_issue("glossary.invalid_scope")
        elif require_scopes and book.scope_resolver is not None and item["status"] in ("active", "proposed"):
            try:
                need(book.scope_resolver({"mode": "scope", "scope": parsed["scope"], "scopeId": parsed["scopeId"]}).get("scopeFingerprint") == item["scopeFingerprint"], "invalid_scope")
            except ValueError:
                book.add_issue("glossary.invalid_scope")
                book.scope_mismatches.add(rec_id)
    book.revisions[rec_id] = book.compute_record_revision(rec_id, md_bytes=md_raw, state_bytes=raw_state)


def _verify_members(book: GlossaryBook, cards_raw: dict[Path, bytes], states_raw: dict[Path, bytes], require_scopes: bool) -> None:
    expected_cards: set[Path] = set()
    expected_states: set[Path] = {safe_inside_vault(book.root, GLOSSARY_CONTROL_PATH)}
    for rec_id, meta in book.control["members"].items():
        sp, cp = state_path(book.root, rec_id), card_path(book.root, rec_id)
        expected_states.add(sp)
        expected_cards.add(cp)
        _verify_single_member(book, rec_id, meta, cards_raw.get(cp), states_raw.get(sp), require_scopes)
    for stray_cp in sorted(cards_raw.keys() - expected_cards):
        rec_id, md_raw = stray_cp.stem, cards_raw[stray_cp]
        book.add_issue("glossary.missing_state")
        book.review.add(rec_id)
        book.inspected[rec_id] = inspect_glossary_card(md_raw, expected_id=rec_id)
        insp_fields = book.inspected[rec_id]["fields"]
        book.items[rec_id] = _synthetic_missing_state_item(
            book, rec_id, "proposed", str(insp_fields["scope"]), insp_fields["scopeId"], md_raw, verified_scope=False,
        )
        book.revisions[rec_id] = book.compute_record_revision(rec_id, md_bytes=md_raw, state_bytes=None)
    if states_raw.keys() - expected_states:
        book.fatal = True
        book.add_issue("glossary.damaged")
    for q in book.control["proposalsQueue"]:
        pid, action, tid = str(q["proposalId"]), q["action"], q["targetTermId"]
        if action == "save_term" and tid is None:
            if (p_item := book.items.get(pid)) is None or p_item["status"] != "proposed":
                book.add_issue("glossary.state_mismatch")
                book.review.add(pid)
                book.cards.pop(pid, None)
        elif pid in book.items or not isinstance(tid, str) or tid not in book.items:
            book.add_issue("glossary.state_mismatch")
            book.review.add(pid)
            book.cards.pop(pid, None)
    by_scope: dict[tuple[str, str | None], dict[str, list[tuple[str, str]]]] = {}
    for rid, item in book.items.items():
        if book.status(item) == "active" and (card := book.cards.get(rid)) is not None:
            slot = by_scope.setdefault((str(card["scope"]), card.get("scopeId")), {})
            slot.setdefault(norm_term(card["term"]), []).append((rid, "term"))
            for alias in card["aliases"]:
                slot.setdefault(norm_term(alias), []).append((rid, "alias"))
    for entries in by_scope.values():
        for hits in entries.values():
            if len(unique_ids := {rid for rid, _ in hits}) > 1:
                book.add_issue("glossary.duplicate" if {k for _, k in hits} == {"term"} else "glossary.alias_exists")
                book.review.update(unique_ids)


def _load_glossary_unlocked(root: Path, *, now: str | None = None, scope_resolver: ScopeResolver | None = None, require_scopes: bool = True) -> GlossaryBook:
    parse_strict_utc(eff_now := now if now is not None else glossary_now_utc())
    book = GlossaryBook(root=root, control=default_glossary_control(), now=eff_now, scope_resolver=scope_resolver)
    try:
        versions = storage.previous_versions(root)
    except (OSError, ValueError):
        book.fatal = True
        book.add_issue("glossary.damaged")
        return book
    if not has_glossary_presence(root, versions):
        return book
    try:
        cards_raw: dict[Path, bytes] = {}
        for p in walk_glossary_dir(safe_inside_vault(root, GLOSSARY_CARDS_DIR), versions, suffix=".md"):
            if is_legacy_p5_glossary_card(raw_b := read_bytes_fast(p, versions)):
                book.legacy_p5_count += 1
            else:
                book.raw[p] = cards_raw[p] = raw_b
        states_raw = {p: read_bytes_fast(p, versions) for p in walk_glossary_dir(safe_inside_vault(root, GLOSSARY_STATE_DIR), versions, suffix=".json", allow_control=True)}
        book.raw.update(states_raw)
        if not cards_raw and not states_raw:
            return book
        book.initialized = True
        if (ctrl_raw := states_raw.get(safe_inside_vault(root, GLOSSARY_CONTROL_PATH))) is None:
            book.fatal = True
            book.add_issue("glossary.damaged" if states_raw else "glossary.missing_state")
            return book
        validate_control_dict(ctrl := parse_json_bytes(ctrl_raw))
        book.control = ctrl
    except (OSError, ValueError):
        book.fatal = True
        book.add_issue("glossary.damaged")
        return book
    _verify_members(book, cards_raw, states_raw, require_scopes)
    return book


def load_glossary(
    root: Path, *, now: str | None = None, scope_resolver: ScopeResolver | None = None,
    require_scopes: bool = True, use_lock: bool = False,
) -> GlossaryBook:
    """Load GlossaryBook cleanly without writing anything on empty/read-only vaults."""
    vault_root = Path(root).expanduser().resolve()
    if use_lock:
        with storage.vault_lock(vault_root, write=False):
            return _load_glossary_unlocked(vault_root, now=now, scope_resolver=scope_resolver, require_scopes=require_scopes)
    return _load_glossary_unlocked(vault_root, now=now, scope_resolver=scope_resolver, require_scopes=require_scopes)
