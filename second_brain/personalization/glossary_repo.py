"""Filesystem repository, integrity validation, and zero-write loader for Glossary v2."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import json, os, stat, unicodedata, uuid
from pathlib import Path, PurePath
from typing import Any, Callable, Mapping, Sequence

from ..core import storage
from .glossary_model import (
    GLOSSARY_CARDS_DIR, GLOSSARY_CHANNELS, GLOSSARY_CONTROL_PATH, GLOSSARY_EVENT_TYPES,
    GLOSSARY_ORIGINS, GLOSSARY_PROPOSAL_ACTIONS, GLOSSARY_SCHEMA_VERSION, GLOSSARY_SCOPES,
    GLOSSARY_STATE_DIR, GLOSSARY_STATUSES, UUIDV4_LOWER_RE,
    glossary_digest, glossary_now_utc, inspect_glossary_card, is_legacy_p5_glossary_card,
    norm_term, parse_glossary_card, parse_json_strict, parse_strict_utc, record_revision,
    registry_revision, serialize_glossary_card, validate_aliases, validate_definition,
    validate_hex64, validate_output_form, validate_question, validate_scope,
    validate_sources, validate_term, validate_uuidv4,
)

ScopeResolver = Callable[[Mapping[str, Any]], Mapping[str, Any]]
IGNORED_NAMES = frozenset({".DS_Store"})
_QUEUE_KEYS = frozenset({"proposalId", "action", "targetTermId", "term", "aliases", "definition", "outputForm", "question", "sources", "scope", "scopeId", "requestId", "proposedAt"})


def _need(ok: bool, err: str = "damaged") -> None:
    if not ok:
        raise ValueError(err)


def is_glossary_rel_path(relative: str | PurePath) -> bool:
    """Return True if relative path is inside Settings/Glossary or Settings/State/preferences/glossary."""
    parts = [p.rstrip(" .").casefold() for p in PurePath(relative).parts]
    return (len(parts) >= 2 and parts[:2] == ["settings", "glossary"]) or (len(parts) >= 4 and parts[:4] == ["settings", "state", "preferences", "glossary"])


def card_path(root: Path, term_id: str) -> Path:
    """Return Settings/Glossary/<id>.md path."""
    return root / GLOSSARY_CARDS_DIR / f"{term_id}.md"


def state_path(root: Path, term_id: str) -> Path:
    """Return Settings/State/preferences/glossary/<id>.json path."""
    return root / GLOSSARY_STATE_DIR / f"{term_id}.json"


def default_glossary_control() -> dict[str, Any]:
    """Return initial in-memory defaults for glossary/control.json."""
    return {"schema_version": GLOSSARY_SCHEMA_VERSION, "enabled": True, "proposals": True, "generation": "",
            "members": {}, "proposalsQueue": [], "receipts": {}, "gone": {}, "seal": ""}


def serialize_glossary_json(data: Mapping[str, Any]) -> bytes:
    """Serialize glossary state/control JSON deterministically."""
    return (json.dumps(dict(data), ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def parse_json_bytes(raw: bytes) -> dict[str, Any]:
    """Parse strict UTF-8 JSON object bytes without BOM, NUL, NaN, or duplicate keys."""
    _need(not raw.startswith(b"\xef\xbb\xbf") and b"\x00" not in raw)
    try:
        parsed = parse_json_strict(raw.decode("utf-8", errors="strict"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError("damaged") from exc
    _need(isinstance(parsed, dict))
    return dict(parsed)


def _validate_queue_entry(entry: Any) -> None:
    _need(isinstance(entry, dict) and set(entry.keys()) == _QUEUE_KEYS and entry["action"] in GLOSSARY_PROPOSAL_ACTIONS)
    validate_uuidv4(entry["proposalId"], error_code="damaged")
    if entry["targetTermId"] is not None:
        validate_uuidv4(entry["targetTermId"], error_code="damaged")
    try:
        term = validate_term(entry["term"])
        validate_aliases(entry["aliases"], term_norm=norm_term(term) if entry["action"] == "save_term" else None)
        q = validate_question(entry["question"])
        validate_definition(entry["definition"], allow_empty=bool(q is not None or entry["action"] == "add_alias"))
        validate_output_form(entry["outputForm"])
        validate_sources(entry["sources"])
        validate_scope(entry["scope"], entry["scopeId"])
    except ValueError as exc:
        raise ValueError("damaged") from exc
    validate_uuidv4(entry["requestId"], error_code="damaged")
    parse_strict_utc(entry["proposedAt"], error_code="damaged")


def validate_control_dict(ctrl: dict[str, Any]) -> None:
    """Validate glossary/control.json schema and SHA-256 seal."""
    _need(set(ctrl.keys()) == {"schema_version", "enabled", "proposals", "generation", "members", "proposalsQueue", "receipts", "gone", "seal"})
    _need(type(ctrl["schema_version"]) is int and ctrl["schema_version"] == GLOSSARY_SCHEMA_VERSION and type(ctrl["enabled"]) is bool and type(ctrl["proposals"]) is bool)
    validate_uuidv4(ctrl["generation"], error_code="damaged")
    _need(isinstance(ctrl["members"], dict) and isinstance(ctrl["proposalsQueue"], list) and isinstance(ctrl["receipts"], dict) and isinstance(ctrl["gone"], dict))
    for mid, meta in ctrl["members"].items():
        validate_uuidv4(mid, error_code="damaged")
        _need(isinstance(meta, dict) and set(meta.keys()) == {"status", "scope", "scopeId"} and meta["status"] in GLOSSARY_STATUSES and meta["scope"] in GLOSSARY_SCOPES)
        try:
            validate_scope(meta["scope"], meta["scopeId"])
        except ValueError as exc:
            raise ValueError("damaged") from exc
    for q_entry in ctrl["proposalsQueue"]:
        _validate_queue_entry(q_entry)
    for req_id, rc in ctrl["receipts"].items():
        validate_uuidv4(req_id, error_code="damaged")
        _need(isinstance(rc, dict) and set(rc.keys()) == {"requestId", "id", "action", "revision", "fingerprint", "createdAt"} and rc["requestId"] == req_id and rc["action"] in GLOSSARY_PROPOSAL_ACTIONS)
        validate_uuidv4(rc["id"], error_code="damaged")
        validate_hex64(rc["revision"], error_code="damaged")
        validate_hex64(rc["fingerprint"], error_code="damaged")
        parse_strict_utc(rc["createdAt"], error_code="damaged")
    for gone_id, at in ctrl["gone"].items():
        validate_uuidv4(gone_id, error_code="damaged")
        parse_strict_utc(at, error_code="damaged")
    validate_hex64(ctrl["seal"], error_code="damaged")
    _need(ctrl["seal"] == glossary_digest({k: v for k, v in ctrl.items() if k != "seal"}))


def validate_state_item(item: dict[str, Any], expected_id: str) -> None:
    """Validate Settings/State/preferences/glossary/<uuidv4>.json schema."""
    req = {"schema_version", "id", "status", "origin", "createdAt", "updatedAt", "approvedAt", "approvedVia", "digest", "approvedDigest", "scopeFingerprint", "events"}
    keys = set(item.keys())
    _need(not (req - keys) and not (keys - (req | {"requestId", "reviewedDigest", "brokenScope", "snapshot"})))
    _need(type(item["schema_version"]) is int and item["schema_version"] == GLOSSARY_SCHEMA_VERSION and item["id"] == expected_id)
    validate_uuidv4(expected_id, error_code="damaged")
    _need(item["status"] in GLOSSARY_STATUSES and item["origin"] in GLOSSARY_ORIGINS)
    parse_strict_utc(item["createdAt"], error_code="damaged")
    parse_strict_utc(item["updatedAt"], error_code="damaged")
    if item["approvedAt"] is not None:
        parse_strict_utc(item["approvedAt"], error_code="damaged")
    _need(item["approvedVia"] is None or item["approvedVia"] in ("owner_web", "owner_cli", "migration"))
    validate_hex64(item["digest"], error_code="damaged")
    if item["approvedDigest"] is not None:
        validate_hex64(item["approvedDigest"], error_code="damaged")
    validate_hex64(item["scopeFingerprint"], error_code="damaged")
    _need(isinstance(events := item["events"], list) and bool(events))
    for ev in events:
        _need(isinstance(ev, dict) and set(ev.keys()) == {"type", "at", "via"} and ev["type"] in GLOSSARY_EVENT_TYPES and ev["via"] in GLOSSARY_CHANNELS)
        parse_strict_utc(ev["at"], error_code="damaged")
    if "requestId" in item:
        validate_uuidv4(item["requestId"], error_code="damaged")
    if "reviewedDigest" in item:
        validate_hex64(item["reviewedDigest"], error_code="damaged")
    _need(("brokenScope" not in item or type(item["brokenScope"]) is bool) and ("snapshot" not in item or isinstance(item["snapshot"], dict)))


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

    def add_issue(self, code: str) -> None:
        self.issues.add(code)
        self.issue_counts[code] += 1

    def status(self, item: Mapping[str, Any]) -> str:
        """Return effective status ('needs_review' when tampered/missing pair)."""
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
            return self.cards[rec_id]
        if (insp := self.inspected.get(rec_id)) and isinstance(insp.get("fields"), dict):
            return dict(insp["fields"])
        meta = self.control["members"].get(rec_id, {})
        return {"term": "", "aliases": [], "definition": "", "outputForm": None, "question": None, "sources": [], "scope": meta.get("scope", "vault"), "scopeId": meta.get("scopeId")}

    def item_view(self, rec_id: str) -> dict[str, Any]:
        item, card = self.items[rec_id], self.card_fields(rec_id)
        return {
            "id": rec_id, "term": card.get("term", ""), "aliases": list(card.get("aliases") or ()),
            "definition": card.get("definition", ""), "outputForm": card.get("outputForm"), "question": card.get("question"),
            "sources": list(card.get("sources") or ()), "scope": card.get("scope", "vault"), "scopeId": card.get("scopeId"),
            "status": self.status(item), "lifecycleStatus": item["status"],
            "brokenScope": bool(item.get("brokenScope", False) or rec_id in self.scope_mismatches),
            "origin": item["origin"], "revision": self.revisions.get(rec_id, ""),
            "createdAt": item["createdAt"], "updatedAt": item["updatedAt"], "approvedAt": item["approvedAt"],
            "path": f"{GLOSSARY_CARDS_DIR}/{rec_id}.md",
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
            _need(t_norm != other_t, "duplicate")
            _need(t_norm not in other_a and not (a_norms & ({other_t} | other_a)), "alias_exists")

    def stage_card(self, rec_id: str, card: Mapping[str, Any], item: dict[str, Any]) -> None:
        md_bytes = serialize_glossary_card({"id": rec_id, **card})
        item["digest"] = glossary_digest(md_bytes)
        if item["status"] == "active":
            item["approvedDigest"] = item["digest"]
        item["snapshot"] = {k: (list(card[k]) if k in ("aliases", "sources") else card[k]) for k in ("term", "aliases", "definition", "outputForm", "question", "sources", "scope", "scopeId")}
        state_bytes = serialize_glossary_json(item)
        self.changes[card_path(self.root, rec_id)], self.changes[state_path(self.root, rec_id)] = md_bytes, state_bytes
        self.cards[rec_id] = {"type": "glossary_term", "schema_version": GLOSSARY_SCHEMA_VERSION, "id": rec_id, **card}
        self.items[rec_id], self.control["members"][rec_id] = item, {"status": item["status"], "scope": card["scope"], "scopeId": card["scopeId"]}
        self.revisions[rec_id] = self.compute_record_revision(rec_id, md_bytes=md_bytes, state_bytes=state_bytes)

    def stage_state(self, rec_id: str, item: dict[str, Any], scope: str, scope_id: str | None) -> None:
        state_bytes = serialize_glossary_json(item)
        self.changes[state_path(self.root, rec_id)], self.items[rec_id] = state_bytes, item
        self.control["members"][rec_id] = {"status": item["status"], "scope": scope, "scopeId": scope_id}
        self.revisions[rec_id] = self.compute_record_revision(rec_id, state_bytes=state_bytes)

    def prepare_publish(self) -> tuple[list[tuple[Path, bytes | None, bytes | None]], list[Path]]:
        """Prepare atomic publish_transaction updates."""
        _need(not self.fatal)
        if not self.changes:
            return [], []
        ctrl = {k: v for k, v in self.control.items() if k != "seal"}
        ctrl["generation"] = self.control["generation"] = str(uuid.uuid4())
        ctrl["seal"] = self.control["seal"] = glossary_digest(ctrl)
        staged = {**self.changes, storage.inside_vault(self.root, GLOSSARY_CONTROL_PATH): serialize_glossary_json(ctrl)}
        return [(storage.inside_vault(self.root, p.relative_to(self.root)), self.raw.get(p), after)
                for p, after in staged.items() if self.raw.get(p) != after], []

    def publish(self) -> None:
        """Commit staged changes atomically via storage.publish_transaction."""
        if updates := self.prepare_publish()[0]:
            storage.publish_transaction(self.root, updates)


def _lstat_opt(path: Path) -> os.stat_result | None:
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _safe_inside_vault(root: Path, relative: str) -> Path:
    cur = root
    for part in Path(relative).parts:
        cur = cur / part
        _need((info := _lstat_opt(cur)) is None or not stat.S_ISLNK(info.st_mode))
    return storage.inside_vault(root, relative)


def _read_bytes_fast(path: Path, versions: storage.PreviousVersions) -> bytes:
    if versions:
        return storage.read_version(path, versions)
    with open(path, "rb") as stream:
        return stream.read()


def _walk_dir(folder: Path, versions: storage.PreviousVersions, *, suffix: str, allow_control: bool = False) -> list[Path]:
    disk_files: list[Path] = []
    if (info := _lstat_opt(folder)) is not None:
        _need(not stat.S_ISLNK(info.st_mode) and stat.S_ISDIR(info.st_mode))
        seen: set[str] = set()
        with os.scandir(folder) as stream:
            for entry in stream:
                _need(not entry.is_symlink() and entry.is_file(follow_symlinks=False) and entry.stat(follow_symlinks=False).st_nlink == 1)
                name = entry.name
                folded = name if (name.isascii() and name.islower()) else unicodedata.normalize("NFC", name).casefold()
                _need(folded not in seen)
                seen.add(folded)
                if name in IGNORED_NAMES:
                    continue
                _need(not name.startswith(".") and name.endswith(suffix))
                _need((allow_control and name == "control.json") or UUIDV4_LOWER_RE.fullmatch(name[:-len(suffix)]) is not None)
                disk_files.append(folder / name)
    return disk_files if not versions else list(storage.visible_paths(disk_files, versions, (folder,)))


def has_glossary_presence(root: Path, versions: storage.PreviousVersions) -> bool:
    """Return True iff Glossary cards dir, state dir, or pending versions inside them exist."""
    return any(_lstat_opt(root / rel) is not None for rel in (GLOSSARY_CARDS_DIR, GLOSSARY_STATE_DIR)) or any(
        is_glossary_rel_path(p.relative_to(root)) for p in versions if p.is_relative_to(root))


def count_legacy_p5_files(root: Path) -> int:
    """Count legacy P5 files without mutating disk or reading unrelated vault directories."""
    count = 0
    for rel, skip in (("Settings/Preferences", None), ("Settings/Workflows", "Context")):
        if _lstat_opt(folder := root / rel) is not None and folder.is_dir() and not folder.is_symlink():
            try:
                with os.scandir(folder) as stream:
                    count += sum(1 for e in stream if e.name not in IGNORED_NAMES and not e.name.startswith(".") and e.name != skip)
            except OSError:
                pass
    if _lstat_opt(gl_dir := root / GLOSSARY_CARDS_DIR) is not None and gl_dir.is_dir() and not gl_dir.is_symlink():
        try:
            with os.scandir(gl_dir) as stream:
                for e in stream:
                    if e.name not in IGNORED_NAMES and not e.name.startswith(".") and e.name.endswith(".md") and e.is_file(follow_symlinks=False):
                        count += int(is_legacy_p5_glossary_card((gl_dir / e.name).read_bytes()))
        except OSError:
            pass
    return count or int(_lstat_opt(root / "Settings/State/preferences/control.json") is not None)


def _verify_members(book: GlossaryBook, cards_raw: dict[Path, bytes], states_raw: dict[Path, bytes], require_scopes: bool) -> None:
    expected_cards: set[Path] = set()
    expected_states: set[Path] = {_safe_inside_vault(book.root, GLOSSARY_CONTROL_PATH)}
    for rec_id, meta in book.control["members"].items():
        sp, cp = state_path(book.root, rec_id), card_path(book.root, rec_id)
        expected_states.add(sp)
        expected_cards.add(cp)
        if (raw_state := states_raw.get(sp)) is None:
            book.add_issue("glossary.missing_state")
            book.review.add(rec_id)
            if cp in cards_raw:
                book.inspected[rec_id] = inspect_glossary_card(cards_raw[cp], expected_id=rec_id)
            continue
        try:
            validate_state_item(item := parse_json_bytes(raw_state), rec_id)
        except ValueError:
            book.fatal = True
            book.add_issue("glossary.damaged")
            continue
        book.items[rec_id] = item
        if (md_raw := cards_raw.get(cp)) is None:
            book.add_issue("glossary.missing_card")
            book.review.add(rec_id)
            book.revisions[rec_id] = book.compute_record_revision(rec_id, md_bytes=None, state_bytes=raw_state)
            continue
        md_digest = glossary_digest(md_raw)
        expected_md = item["reviewedDigest"] if "reviewedDigest" in item else (item["digest"] if item["status"] == "proposed" else item["approvedDigest"])
        try:
            parsed: dict[str, Any] | None = parse_glossary_card(md_raw, expected_id=rec_id)
        except ValueError:
            parsed = None
        if parsed is None or md_digest != expected_md or md_digest != item["digest"] or parsed["scope"] != meta["scope"] or parsed["scopeId"] != meta["scopeId"]:
            book.add_issue("glossary.changed_card")
            book.review.add(rec_id)
            book.inspected[rec_id] = parsed if parsed is not None else inspect_glossary_card(md_raw, expected_id=rec_id)
        else:
            book.cards[rec_id] = parsed
            if item.get("brokenScope"):
                book.add_issue("glossary.invalid_scope")
            elif require_scopes and book.scope_resolver is not None and item["status"] in ("active", "proposed"):
                try:
                    _need(book.scope_resolver({"mode": "scope", "scope": parsed["scope"], "scopeId": parsed["scopeId"]}).get("scopeFingerprint") == item["scopeFingerprint"], "invalid_scope")
                except ValueError:
                    book.add_issue("glossary.invalid_scope")
                    book.scope_mismatches.add(rec_id)
        book.revisions[rec_id] = book.compute_record_revision(rec_id, md_bytes=md_raw, state_bytes=raw_state)
    for stray_cp in sorted(cards_raw.keys() - expected_cards):
        book.add_issue("glossary.missing_state")
        book.review.add(stray_cp.stem)
        book.inspected[stray_cp.stem] = inspect_glossary_card(cards_raw[stray_cp], expected_id=stray_cp.stem)
    if states_raw.keys() - expected_states:
        book.fatal = True
        book.add_issue("glossary.damaged")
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
        for p in _walk_dir(_safe_inside_vault(root, GLOSSARY_CARDS_DIR), versions, suffix=".md"):
            if is_legacy_p5_glossary_card(raw_b := _read_bytes_fast(p, versions)):
                book.legacy_p5_count += 1
            else:
                book.raw[p] = cards_raw[p] = raw_b
        states_raw = {p: _read_bytes_fast(p, versions) for p in _walk_dir(_safe_inside_vault(root, GLOSSARY_STATE_DIR), versions, suffix=".json", allow_control=True)}
        book.raw.update(states_raw)
        if not cards_raw and not states_raw:
            return book
        book.initialized = True
        if (ctrl_raw := states_raw.get(_safe_inside_vault(root, GLOSSARY_CONTROL_PATH))) is None:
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
