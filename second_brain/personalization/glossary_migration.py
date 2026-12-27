"""Deterministic P5 v1 -> Glossary v2 preview, atomic migration, and SHA-256 rollback."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from pathlib import Path
from typing import Any, Mapping
import uuid

from ..core import state_store, storage
from .glossary_model import (
    GLOSSARY_CARDS_DIR, GLOSSARY_ORIGINS, GLOSSARY_SCHEMA_VERSION, GLOSSARY_STATE_DIR,
    STRICT_UTC_RE, UUIDV4_LOWER_RE, glossary_digest, glossary_now_utc, is_legacy_p5_glossary_card,
    norm_term, parse_json_strict, scope_fingerprint, serialize_glossary_card, validate_term_fields,
)
from .glossary_repo import (
    GlossaryBook, IGNORED_NAMES, ScopeResolver, card_path, default_glossary_control,
    load_glossary, serialize_glossary_json,
)

_P5_STATE_DIR = "Settings/State/preferences"
_P5_CONTROL_PATH = "Settings/State/preferences/control.json"
_P5_BASE_KEYS = frozenset({"id", "kind", "schema_version"})
_P5_STATUSES = frozenset({"proposed", "active", "paused", "superseded", "rejected", "revoked"})
_EVENT_TYPES = {"save": "created", "propose": "proposed", "accept": "accepted", "pause": "archived", "resume": "restored", "reject": "archived", "revoke": "archived", "replace": "archived"}


def _normalize_utc(value: Any, fallback: str | None = None) -> str | None:
    if not isinstance(value, str):
        return fallback
    text = value.strip()
    if STRICT_UTC_RE.fullmatch(text):
        return text
    try:
        dt = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError:
        return fallback
    out = (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)).isoformat(timespec="seconds").replace("+00:00", "Z")
    return out if STRICT_UTC_RE.fullmatch(out) else fallback


def _deterministic_request_id(rec_id: str) -> str:
    raw = bytearray(hashlib.sha256(f"glossary-v1-migrate:{rec_id}".encode("utf-8")).digest()[:16])
    raw[6], raw[8] = (raw[6] & 0x0F) | 0x40, (raw[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(raw)))


def _map_approved_via(raw_via: Any) -> str:
    return str(raw_via) if raw_via in ("owner_web", "owner_cli", "migration") else ("owner_cli" if raw_via == "cli" else "owner_web")


def _map_event_via(action: Any, raw_origin: Any, raw_channel: Any) -> str:
    if action in ("accept", "pause", "resume", "reject", "revoke", "replace"):
        return "owner_web"
    if action == "save":
        return "owner_cli" if raw_channel == "cli" else "owner_web"
    if action == "propose":
        return "agent_mcp" if raw_channel == "mcp" else (("agent_cli" if raw_origin == "agent_proposal" else "owner_cli") if raw_channel == "cli" else "owner_web")
    return "migration"


def _convert_events(raw_events: Any, raw_origin: Any, raw_channel: Any, mig_now: str, *, broken_scope: bool) -> tuple[list[dict[str, str]], str | None]:
    events: list[dict[str, str]] = []
    found_req_id: str | None = None
    if isinstance(raw_events, list):
        for ev in raw_events:
            if not isinstance(ev, Mapping):
                continue
            action, at = ev.get("action"), _normalize_utc(ev.get("at"), mig_now) or mig_now
            if found_req_id is None and isinstance(req_id := ev.get("request_id"), str) and UUIDV4_LOWER_RE.fullmatch(req_id):
                found_req_id = req_id
            events.append({"type": _EVENT_TYPES.get(str(action), "updated"), "at": at, "via": _map_event_via(action, raw_origin, raw_channel)})
    events.append({"type": "scope_broken" if broken_scope else "updated", "at": mig_now, "via": "migration"})
    return events, found_req_id


def _parse_v1_card(raw: bytes, expected_id: str) -> dict[str, Any] | None:
    try:
        lines = raw.decode("utf-8", errors="strict").replace("\r\n", "\n").split("\n")
    except UnicodeDecodeError:
        return None
    end_idx = next((i for i, ln in enumerate(lines[1:], 1) if ln.strip() in ("---", "...")), None) if lines and lines[0].strip() == "---" else None
    if end_idx is None:
        return None
    header: dict[str, Any] = {}
    for line in lines[1:end_idx]:
        if not line.strip():
            continue
        k, sep, v = line.partition(":")
        key, val_text = k.strip(), v.strip()
        if not sep or not key or key in header:
            return None
        try:
            header[key] = parse_json_strict(val_text)
        except ValueError:
            header[key] = storage.parse_scalar(val_text)
    if header.get("type") != "preference" or header.get("schema_version") != 1 or header.get("id") != expected_id:
        return None
    return header if header.get("operation") == "glossary" and header.get("key") == "glossary.term" else None


def _scan_non_glossary_p5(root: Path) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {"preferences": [], "workflows": []}
    for key, rel, skip in (("preferences", "Settings/Preferences", None), ("workflows", "Settings/Workflows", "Context")):
        if (folder := root / rel).exists() and not folder.is_symlink() and folder.is_dir():
            found[key] = [f"{rel}/{e.name}" for e in sorted(folder.iterdir(), key=lambda p: p.name)
                          if e.name not in IGNORED_NAMES and not e.name.startswith(".") and e.name != skip]
    return found


def _read_p5_state(root: Path) -> tuple[Path, bytes | None, dict[str, Any] | None, dict[str, tuple[Path, bytes, dict[str, Any]]], bool]:
    ctrl_path = storage.inside_vault(root, _P5_CONTROL_PATH)
    ctrl_raw: bytes | None = None
    ctrl_obj: dict[str, Any] | None = None
    ctrl_damaged = False
    if ctrl_path.exists():
        if ctrl_path.is_symlink() or not ctrl_path.is_file():
            ctrl_damaged = True
        else:
            try:
                ctrl_raw = ctrl_path.read_bytes()
                parsed = dict(state_store.parse_state(root, ctrl_path, ctrl_raw, expected_kind="preference", expected_id="control"))
                if parsed.get("seal") != glossary_digest({k: v for k, v in parsed.items() if k not in _P5_BASE_KEYS | {"seal"}}):
                    ctrl_damaged = True
                else:
                    ctrl_obj = parsed
            except (OSError, ValueError):
                ctrl_damaged = True
    items: dict[str, tuple[Path, bytes, dict[str, Any]]] = {}
    st_dir = storage.inside_vault(root, _P5_STATE_DIR)
    if st_dir.exists() and not st_dir.is_symlink() and st_dir.is_dir():
        for e in sorted(st_dir.iterdir(), key=lambda p: p.name):
            if e.name in IGNORED_NAMES or e.name.startswith(".") or e.name in ("control.json", "context", "glossary") or e.is_symlink() or not e.is_file() or e.suffix.lower() != ".json":
                continue
            try:
                raw = e.read_bytes()
                items[e.stem] = (e, raw, dict(state_store.parse_state(root, e, raw, expected_kind="preference", expected_id=e.stem)))
            except (OSError, ValueError):
                ctrl_damaged = True
    return ctrl_path, ctrl_raw, ctrl_obj, items, ctrl_damaged


def _active_v2_keys(book: GlossaryBook) -> dict[tuple[str, str | None, str], tuple[str, str]]:
    keys: dict[tuple[str, str | None, str], tuple[str, str]] = {}
    for rid, item in book.items.items():
        if item["status"] == "active" and (card := book.cards.get(rid)) is not None:
            keys[(str(card["scope"]), card.get("scopeId"), norm_term(card["term"]))] = (rid, "duplicate")
            for alias in card["aliases"]:
                keys[(str(card["scope"]), card.get("scopeId"), norm_term(alias))] = (rid, "alias_exists")
    return keys


def _validate_v1_entry(
    rec_id: str, cp: Path, raw_md: bytes, ctrl_obj: dict[str, Any] | None, ctrl_damaged: bool,
    p5_states: dict[str, tuple[Path, bytes, dict[str, Any]]], book: GlossaryBook,
    active_keys: dict[tuple[str, str | None, str], tuple[str, str]], scope_resolver: ScopeResolver | None,
    conflicts: list[dict[str, Any]], advisories: list[dict[str, Any]],
) -> dict[str, Any] | None:
    def _fail(code: str, msg: str, term: Any = None, **extra: Any) -> dict[str, Any] | None:
        conflicts.append({"id": rec_id, "term": term, "code": code, "message": msg, **extra})
        return None

    if ctrl_damaged or ctrl_obj is None or rec_id not in p5_states:
        return _fail("control_damaged" if ctrl_damaged else "missing_state", "Missing or damaged P5 state or control.json.")
    sp, raw_st, st_obj = p5_states[rec_id]
    if ctrl_obj["members"].get(rec_id) != glossary_digest(raw_st):
        return _fail("changed_card", "P5 state digest mismatch in preferences/control.json.")
    parsed_md, rule = _parse_v1_card(raw_md, rec_id), st_obj.get("rule") if isinstance(st_obj.get("rule"), Mapping) else {}
    raw_term = rule.get("term") if isinstance(rule, Mapping) else None
    if parsed_md is None or not isinstance(rule, Mapping) or rule.get("operation") != "glossary" or st_obj.get("status") not in _P5_STATUSES:
        return _fail("invalid_fields", "Invalid P5 glossary card or state schema.", raw_term)
    md_digest, v1_status = glossary_digest(raw_md), str(st_obj["status"])
    expected_digest = st_obj.get("reviewed_digest", st_obj.get("digest")) if v1_status in ("superseded", "rejected", "revoked") else st_obj.get("digest")
    if md_digest != expected_digest or any(parsed_md.get(k) != rule.get(k) for k in ("term", "value", "scope", "scope_id")):
        return _fail("changed_card", "Card was externally edited vs P5 state.", raw_term)
    if v1_status in ("active", "paused") and (st_obj.get("approved_digest") != st_obj.get("digest") or not st_obj.get("approved_at")):
        return _fail("changed_card", "Missing or invalid approval digest on P5 card.", raw_term)
    try:
        fields = validate_term_fields({"term": rule.get("term"), "aliases": [], "definition": rule.get("value"), "scope": rule.get("scope"), "scopeId": rule.get("scope_id")}, allow_empty_def_with_question=False)
    except ValueError:
        return _fail("invalid_fields", "Card fields failed v2 validation.", raw_term)
    if rec_id in book.items:
        return _fail("duplicate", "Record ID already exists in v2 glossary.", fields["term"], conflictWith=rec_id)
    v2_status = "active" if v1_status == "active" else ("proposed" if v1_status == "proposed" else "archived")
    scope_key = (fields["scope"], fields["scopeId"], norm_term(fields["term"]))
    if v2_status == "active" and scope_key in active_keys:
        return _fail(active_keys[scope_key][1], "Active term collides with existing active term in same scope.", fields["term"], conflictWith=active_keys[scope_key][0])
    broken_scope, fp = False, scope_fingerprint(fields["scope"], fields["scopeId"])
    if scope_resolver is not None:
        try:
            fp = str(scope_resolver({"mode": "scope", "scope": fields["scope"], "scopeId": fields["scopeId"]})["scopeFingerprint"])
        except ValueError:
            broken_scope = True
            _fail("invalid_scope", "Referenced direction or project does not exist.", fields["term"], scope=fields["scope"], scopeId=fields["scopeId"])
    if v2_status == "active" and not broken_scope:
        active_keys[scope_key] = (rec_id, "duplicate")
    if (valid_until := rule.get("valid_until")) is not None:
        advisories.append({"id": rec_id, "term": fields["term"], "code": "valid_until_dropped", "validUntil": str(valid_until), "message": "Glossary v2 omits valid_until; review manually if expiration was intended."})
    return {"id": rec_id, "v1Status": v1_status, "v2Status": v2_status, "brokenScope": broken_scope, "fields": fields, "scopeFingerprint": fp, "cardPath": cp, "v1CardRaw": raw_md, "v1StatePath": sp, "v1StateRaw": raw_st, "v1State": st_obj, "validUntil": valid_until}


def _analyze_migration(root: Path, scope_resolver: ScopeResolver | None, mig_now: str) -> dict[str, Any]:
    book = load_glossary(root, now=mig_now, scope_resolver=scope_resolver, require_scopes=False, use_lock=False)
    ctrl_path, ctrl_raw, ctrl_obj, p5_states, ctrl_damaged = _read_p5_state(root)
    already_v2 = sum(1 for rid in book.items if card_path(root, rid).exists())
    v1_cards: dict[str, tuple[Path, bytes]] = {}
    conflicts: list[dict[str, Any]] = []
    advisories: list[dict[str, Any]] = []
    if ctrl_damaged:
        conflicts.append({"id": None, "term": None, "code": "control_damaged", "message": "Settings/State/preferences/control.json is damaged."})
    if (gl_dir := storage.inside_vault(root, GLOSSARY_CARDS_DIR)).exists() and not gl_dir.is_symlink() and gl_dir.is_dir():
        for e in sorted(gl_dir.iterdir(), key=lambda p: p.name):
            if e.name not in IGNORED_NAMES and not e.name.startswith(".") and e.suffix.lower() == ".md" and not e.is_symlink() and e.is_file() and is_legacy_p5_glossary_card(raw_md := e.read_bytes()):
                if UUIDV4_LOWER_RE.fullmatch(e.stem) is None:
                    conflicts.append({"id": e.stem, "term": None, "code": "invalid_fields", "message": "Non-UUIDv4 legacy glossary filename."})
                else:
                    v1_cards[e.stem] = (e, raw_md)
    for rec_id, (_, _, st_obj) in sorted(p5_states.items()):
        if isinstance(st_obj.get("rule"), Mapping) and st_obj["rule"].get("operation") == "glossary" and rec_id not in v1_cards:
            conflicts.append({"id": rec_id, "term": st_obj["rule"].get("term"), "code": "missing_card", "message": "P5 glossary state exists without Markdown card."})
    active_keys = _active_v2_keys(book)
    plan_items = [it for rid, (cp, raw_md) in sorted(v1_cards.items()) if (it := _validate_v1_entry(rid, cp, raw_md, ctrl_obj, ctrl_damaged, p5_states, book, active_keys, scope_resolver, conflicts, advisories)) is not None]
    return {"book": book, "ctrlPath": ctrl_path, "ctrlRaw": ctrl_raw, "ctrlObj": ctrl_obj, "p5States": p5_states, "nonGlossary": _scan_non_glossary_p5(root), "alreadyV2": already_v2, "v1Count": len(v1_cards), "planItems": plan_items, "conflicts": conflicts, "advisories": advisories}


def _build_v2_item(entry: dict[str, Any], md_digest: str, mig_now: str) -> tuple[dict[str, Any], str]:
    st_obj = entry["v1State"]
    raw_origin, raw_channel = st_obj.get("origin"), st_obj.get("channel")
    origin = "agent_proposal" if raw_origin == "agent_proposal" else "owner_entry"
    if origin not in GLOSSARY_ORIGINS:
        origin = "owner_entry"
    created_at = _normalize_utc(st_obj.get("created_at"), mig_now) or mig_now
    events, found_req_id = _convert_events(st_obj.get("events"), raw_origin, raw_channel, mig_now, broken_scope=bool(entry["brokenScope"]))
    v1_status, v2_status = entry["v1Status"], entry["v2Status"]
    item: dict[str, Any] = {"schema_version": GLOSSARY_SCHEMA_VERSION, "id": entry["id"], "status": v2_status, "origin": origin, "createdAt": created_at, "updatedAt": mig_now, "approvedAt": None, "approvedVia": None, "digest": md_digest, "approvedDigest": None, "scopeFingerprint": entry["scopeFingerprint"], "events": events}
    if v1_status in ("active", "paused"):
        item["approvedAt"], item["approvedVia"] = _normalize_utc(st_obj.get("approved_at"), created_at), _map_approved_via(st_obj.get("approved_via"))
        item["approvedDigest"] = item["reviewedDigest"] = md_digest
    elif v2_status == "archived":
        item["reviewedDigest"] = md_digest
    if entry["brokenScope"]:
        item["brokenScope"] = True
    req_id = found_req_id or _deterministic_request_id(entry["id"])
    if v2_status == "proposed":
        item["requestId"] = req_id
    return item, req_id


def _preview_summary(plan: dict[str, Any]) -> dict[str, Any]:
    non_gl = plan["nonGlossary"]
    return {
        "status": "damaged" if plan["book"].fatal else ("needs_review" if plan["conflicts"] else "ok"),
        "alreadyV2": plan["alreadyV2"], "v1Total": plan["v1Count"], "migratable": len(plan["planItems"]),
        "items": [{"id": p["id"], "term": p["fields"]["term"], "scope": p["fields"]["scope"], "scopeId": p["fields"]["scopeId"], "v1Status": p["v1Status"], "v2Status": p["v2Status"], "brokenScope": p["brokenScope"], **({"validUntil": p["validUntil"]} if p["validUntil"] is not None else {})} for p in plan["planItems"]],
        "conflicts": plan["conflicts"], "advisories": plan["advisories"],
        "nonGlossaryP5": {"preferences": non_gl["preferences"], "workflows": non_gl["workflows"], "preserved": True},
    }


def glossary_migrate_v1_preview(root: Path | str, *, scope_resolver: ScopeResolver | None = None) -> dict[str, Any]:
    """Inspect legacy P5 glossary v1 cards and return a zero-write migration preview."""
    vault_root = Path(root).expanduser().resolve()
    with storage.vault_lock(vault_root, write=False):
        return _preview_summary(_analyze_migration(vault_root, scope_resolver, glossary_now_utc()))


def _write_backup(bdir: Path, vault_root: Path, updates: list[tuple[Path, bytes | None, bytes | None]], created_at: str) -> Path:
    bdir.mkdir(parents=True, exist_ok=True)
    files_manifest: list[dict[str, Any]] = []
    for vault_path, before, _ in sorted(updates, key=lambda row: row[0].relative_to(vault_root).as_posix()):
        rel = vault_path.relative_to(vault_root).as_posix()
        if before is None:
            files_manifest.append({"path": rel, "existed": False, "sha256": None, "backupRelPath": None})
        else:
            backup_rel = f"files/{rel}"
            dst = bdir / backup_rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(before)
            files_manifest.append({"path": rel, "existed": True, "sha256": glossary_digest(before), "backupRelPath": backup_rel})
    manifest = {"schema_version": 1, "vaultRoot": str(vault_root), "createdAt": created_at, "glossaryStateDirExisted": (vault_root / GLOSSARY_STATE_DIR).exists(), "files": files_manifest}
    manifest_path = bdir / "manifest.json"
    manifest_path.write_bytes(serialize_glossary_json(manifest))
    return manifest_path


def glossary_migrate_v1_apply(
    root: Path | str, *, backup_dir: Path | str, scope_resolver: ScopeResolver | None = None, now: str | None = None,
) -> dict[str, Any]:
    """Atomically migrate migratable P5 v1 glossary cards to v2 after writing a SHA-256 backup."""
    vault_root = Path(root).expanduser().resolve()
    mig_now = now if now is not None else glossary_now_utc()
    with storage.write_lock(vault_root):
        plan = _analyze_migration(vault_root, scope_resolver, mig_now)
        book: GlossaryBook = plan["book"]
        if book.fatal:
            raise ValueError("damaged")
        summary = _preview_summary(plan)
        if not plan["planItems"]:
            return {**summary, "changed": False, "migrated": 0, "backupDir": None, "manifestPath": None}
        bdir = Path(backup_dir).expanduser().resolve()
        if bdir == vault_root or bdir.is_relative_to(vault_root) or bdir.is_symlink():
            raise ValueError("invalid_backup_dir")
        if (bdir / "manifest.json").exists():
            raise ValueError("backup_exists")
        if not book.initialized:
            book.control = default_glossary_control()
        migrated_ids: set[str] = set()
        for entry in plan["planItems"]:
            rec_id, fields = entry["id"], entry["fields"]
            md_digest = glossary_digest(serialize_glossary_card({"id": rec_id, **fields}))
            item, req_id = _build_v2_item(entry, md_digest, mig_now)
            book.raw[entry["cardPath"]] = entry["v1CardRaw"]
            book.stage_card(rec_id, fields, item)
            if item["status"] == "proposed":
                book.control["proposalsQueue"].append({
                    "proposalId": rec_id, "action": "save_term", "targetTermId": None, "term": fields["term"],
                    "aliases": fields["aliases"], "definition": fields["definition"], "outputForm": fields["outputForm"],
                    "question": fields["question"], "sources": fields["sources"], "scope": fields["scope"],
                    "scopeId": fields["scopeId"], "requestId": req_id, "proposedAt": item["createdAt"],
                })
            migrated_ids.add(rec_id)
        updates, _ = book.prepare_publish()
        updates.extend((entry["v1StatePath"], entry["v1StateRaw"], None) for entry in plan["planItems"])
        if (ctrl_obj := plan["ctrlObj"]) is not None and (ctrl_raw := plan["ctrlRaw"]) is not None:
            new_ctrl = {**ctrl_obj, "members": {k: v for k, v in ctrl_obj["members"].items() if k not in migrated_ids}, "receipts": {k: v for k, v in ctrl_obj["receipts"].items() if v.get("id") not in migrated_ids}}
            if plan["nonGlossary"]["preferences"] or plan["nonGlossary"]["workflows"] or new_ctrl["members"] or any(k not in migrated_ids for k in plan["p5States"]):
                payload = {k: v for k, v in new_ctrl.items() if k not in _P5_BASE_KEYS | {"seal"}}
                payload["seal"] = glossary_digest(payload)
                updates.append((plan["ctrlPath"], ctrl_raw, state_store.serialize("preference", "control", payload)))
            else:
                updates.append((plan["ctrlPath"], ctrl_raw, None))
        manifest_path = _write_backup(bdir, vault_root, updates, mig_now)
        storage.publish_transaction(vault_root, updates)
        return {**summary, "changed": True, "migrated": len(migrated_ids), "alreadyV2": plan["alreadyV2"], "backupDir": str(bdir), "manifestPath": str(manifest_path)}


def _is_migration_managed_rel(rel: str) -> bool:
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts:
        return False
    parts = p.parts
    return (len(parts) == 3 and parts[:2] == ("Settings", "Glossary")) or (len(parts) == 4 and parts[:3] == ("Settings", "State", "preferences") and parts[3] != "context") or (len(parts) == 5 and parts[:4] == ("Settings", "State", "preferences", "glossary"))


def glossary_migrate_v1_rollback(root: Path | str, *, backup_dir: Path | str) -> dict[str, Any]:
    """Verify backup manifest + SHA-256 checksums and restore exact pre-migration bytes."""
    vault_root, bdir = Path(root).expanduser().resolve(), Path(backup_dir).expanduser().resolve()
    manifest_path = bdir / "manifest.json"
    if bdir.is_symlink() or not manifest_path.is_file() or manifest_path.is_symlink():
        raise ValueError("invalid_backup")
    manifest = parse_json_strict(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1 or Path(str(manifest.get("vaultRoot", ""))).resolve() != vault_root or not isinstance(files := manifest.get("files"), list):
        raise ValueError("invalid_backup")
    with storage.write_lock(vault_root):
        updates: list[tuple[Path, bytes | None, bytes | None]] = []
        for entry in files:
            if not isinstance(entry, Mapping) or not isinstance(rel := entry.get("path"), str) or not _is_migration_managed_rel(rel):
                raise ValueError("invalid_backup")
            v_path = storage.inside_vault(vault_root, rel)
            cur = v_path.read_bytes() if v_path.exists() and not v_path.is_symlink() and v_path.is_file() else None
            if entry.get("existed"):
                if not isinstance(b_rel := entry.get("backupRelPath"), str):
                    raise ValueError("invalid_backup")
                b_file = (bdir / b_rel).resolve()
                if not b_file.is_relative_to(bdir) or b_file.is_symlink() or not b_file.is_file():
                    raise ValueError("invalid_backup")
                if glossary_digest(orig := b_file.read_bytes()) != entry.get("sha256"):
                    raise ValueError("checksum_mismatch")
                if cur != orig:
                    updates.append((v_path, cur, orig))
            elif cur is not None:
                updates.append((v_path, cur, None))
        if updates:
            storage.publish_transaction(vault_root, updates)
        if not manifest.get("glossaryStateDirExisted", True) and (gl_st := vault_root / GLOSSARY_STATE_DIR).exists() and not gl_st.is_symlink() and gl_st.is_dir() and not any(gl_st.iterdir()):
            gl_st.rmdir()
        return {"status": "ok", "changed": bool(updates), "restoredFiles": len(updates), "backupDir": str(bdir)}
