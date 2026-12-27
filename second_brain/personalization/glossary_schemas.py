"""Control/state JSON schemas, safe path/dir helpers, and legacy P5 detection for Glossary v2."""
from __future__ import annotations

import json
import os
from pathlib import Path, PurePath
import stat
from typing import Any, Mapping
import unicodedata

from ..core import storage
from .glossary_cards import (
    is_legacy_p5_glossary_card, norm_term, parse_json_strict, validate_aliases, validate_definition,
    validate_output_form, validate_question, validate_scope, validate_sources, validate_term, validate_uuidv4,
)
from .glossary_model import (
    GLOSSARY_CARDS_DIR, GLOSSARY_CHANNELS, GLOSSARY_EVENT_TYPES, GLOSSARY_ORIGINS,
    GLOSSARY_PROPOSAL_ACTIONS, GLOSSARY_SCHEMA_VERSION, GLOSSARY_SCOPES, GLOSSARY_STATE_DIR,
    GLOSSARY_STATUSES, UUIDV4_LOWER_RE, glossary_digest, need, parse_strict_utc, validate_hex64,
)

IGNORED_NAMES = frozenset({".DS_Store"})
QUEUE_ENTRY_KEYS = frozenset({
    "proposalId", "action", "targetTermId", "term", "aliases", "definition",
    "outputForm", "question", "sources", "scope", "scopeId", "requestId", "proposedAt",
})


def is_glossary_rel_path(relative: str | PurePath) -> bool:
    """Return True if relative path is inside Settings/Glossary or Settings/State/preferences/glossary."""
    parts = [p.rstrip(" .").casefold() for p in PurePath(relative).parts]
    return (len(parts) >= 2 and parts[:2] == ["settings", "glossary"]) or (
        len(parts) >= 4 and parts[:4] == ["settings", "state", "preferences", "glossary"]
    )


def card_path(root: Path, term_id: str) -> Path:
    """Return Settings/Glossary/<id>.md path."""
    return root / GLOSSARY_CARDS_DIR / f"{term_id}.md"


def state_path(root: Path, term_id: str) -> Path:
    """Return Settings/State/preferences/glossary/<id>.json path."""
    return root / GLOSSARY_STATE_DIR / f"{term_id}.json"


def default_glossary_control() -> dict[str, Any]:
    """Return initial in-memory defaults for glossary/control.json."""
    return {
        "schema_version": GLOSSARY_SCHEMA_VERSION, "enabled": True, "proposals": True, "generation": "",
        "members": {}, "proposalsQueue": [], "receipts": {}, "gone": {}, "seal": "",
    }


def serialize_glossary_json(data: Mapping[str, Any]) -> bytes:
    """Serialize glossary state/control JSON deterministically."""
    return (json.dumps(dict(data), ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def parse_json_bytes(raw: bytes) -> dict[str, Any]:
    """Parse strict UTF-8 JSON object bytes without BOM, NUL, NaN, or duplicate keys."""
    need(not raw.startswith(b"\xef\xbb\xbf") and b"\x00" not in raw)
    try:
        parsed = parse_json_strict(raw.decode("utf-8", errors="strict"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError("damaged") from exc
    need(isinstance(parsed, dict))
    return dict(parsed)


def validate_queue_entry(entry: Any) -> None:
    """Validate an entry inside control['proposalsQueue']."""
    need(isinstance(entry, dict) and set(entry.keys()) == QUEUE_ENTRY_KEYS and entry["action"] in GLOSSARY_PROPOSAL_ACTIONS)
    validate_uuidv4(entry["proposalId"], error_code="damaged")
    if entry["action"] == "add_alias":
        need(entry["targetTermId"] is not None, "damaged")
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
    need(set(ctrl.keys()) == {"schema_version", "enabled", "proposals", "generation", "members", "proposalsQueue", "receipts", "gone", "seal"})
    need(type(ctrl["schema_version"]) is int and ctrl["schema_version"] == GLOSSARY_SCHEMA_VERSION and type(ctrl["enabled"]) is bool and type(ctrl["proposals"]) is bool)
    validate_uuidv4(ctrl["generation"], error_code="damaged")
    need(isinstance(ctrl["members"], dict) and isinstance(ctrl["proposalsQueue"], list) and isinstance(ctrl["receipts"], dict) and isinstance(ctrl["gone"], dict))
    for mid, meta in ctrl["members"].items():
        validate_uuidv4(mid, error_code="damaged")
        need(isinstance(meta, dict))
        m_keys = set(meta.keys())
        need(not ({"status", "scope", "scopeId"} - m_keys) and not (m_keys - {"status", "scope", "scopeId", "stateDigest"}))
        need(meta["status"] in GLOSSARY_STATUSES and meta["scope"] in GLOSSARY_SCOPES)
        try:
            validate_scope(meta["scope"], meta["scopeId"])
        except ValueError as exc:
            raise ValueError("damaged") from exc
        if "stateDigest" in meta:
            validate_hex64(meta["stateDigest"], error_code="damaged")
    for q_entry in ctrl["proposalsQueue"]:
        validate_queue_entry(q_entry)
    rc_req = {"requestId", "id", "action", "revision", "fingerprint", "createdAt"}
    for req_id, rc in ctrl["receipts"].items():
        validate_uuidv4(req_id, error_code="damaged")
        need(isinstance(rc, dict))
        rc_keys = set(rc.keys())
        need(not (rc_req - rc_keys) and not (rc_keys - (rc_req | {"targetTermId"})) and rc["requestId"] == req_id and rc["action"] in GLOSSARY_PROPOSAL_ACTIONS)
        validate_uuidv4(rc["id"], error_code="damaged")
        if rc.get("targetTermId") is not None:
            validate_uuidv4(rc["targetTermId"], error_code="damaged")
        validate_hex64(rc["revision"], error_code="damaged")
        validate_hex64(rc["fingerprint"], error_code="damaged")
        parse_strict_utc(rc["createdAt"], error_code="damaged")
    for gone_id, at in ctrl["gone"].items():
        validate_uuidv4(gone_id, error_code="damaged")
        parse_strict_utc(at, error_code="damaged")
    validate_hex64(ctrl["seal"], error_code="damaged")
    need(ctrl["seal"] == glossary_digest({k: v for k, v in ctrl.items() if k != "seal"}))


def validate_state_item(item: dict[str, Any], expected_id: str) -> None:
    """Validate Settings/State/preferences/glossary/<uuidv4>.json schema."""
    req = {"schema_version", "id", "status", "origin", "createdAt", "updatedAt", "approvedAt", "approvedVia", "digest", "approvedDigest", "scopeFingerprint", "events"}
    keys = set(item.keys())
    need(not (req - keys) and not (keys - (req | {"requestId", "reviewedDigest", "brokenScope", "snapshot"})))
    need(type(item["schema_version"]) is int and item["schema_version"] == GLOSSARY_SCHEMA_VERSION and item["id"] == expected_id)
    validate_uuidv4(expected_id, error_code="damaged")
    need(item["status"] in GLOSSARY_STATUSES and item["origin"] in GLOSSARY_ORIGINS)
    parse_strict_utc(item["createdAt"], error_code="damaged")
    parse_strict_utc(item["updatedAt"], error_code="damaged")
    if item["approvedAt"] is not None:
        parse_strict_utc(item["approvedAt"], error_code="damaged")
    need(item["approvedVia"] is None or item["approvedVia"] in ("owner_web", "owner_cli", "migration"))
    validate_hex64(item["digest"], error_code="damaged")
    if item["approvedDigest"] is not None:
        validate_hex64(item["approvedDigest"], error_code="damaged")
    validate_hex64(item["scopeFingerprint"], error_code="damaged")
    need(isinstance(events := item["events"], list) and bool(events))
    for ev in events:
        need(isinstance(ev, dict) and set(ev.keys()) == {"type", "at", "via"} and ev["type"] in GLOSSARY_EVENT_TYPES and ev["via"] in GLOSSARY_CHANNELS)
        parse_strict_utc(ev["at"], error_code="damaged")
    if "requestId" in item:
        validate_uuidv4(item["requestId"], error_code="damaged")
    if "reviewedDigest" in item:
        validate_hex64(item["reviewedDigest"], error_code="damaged")
    need(("brokenScope" not in item or type(item["brokenScope"]) is bool) and ("snapshot" not in item or isinstance(item["snapshot"], dict)))


def lstat_opt(path: Path) -> os.stat_result | None:
    """Return lstat result or None if path does not exist."""
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def safe_inside_vault(root: Path, relative: str) -> Path:
    """Resolve relative path inside vault rejecting any symlink component."""
    cur = root
    for part in Path(relative).parts:
        cur = cur / part
        need((info := lstat_opt(cur)) is None or not stat.S_ISLNK(info.st_mode))
    return storage.inside_vault(root, relative)


def read_bytes_fast(path: Path, versions: storage.PreviousVersions) -> bytes:
    """Read raw file bytes directly or from pending transaction versions."""
    if versions:
        return storage.read_version(path, versions)
    with open(path, "rb") as stream:
        return stream.read()


def walk_glossary_dir(
    folder: Path, versions: storage.PreviousVersions, *, suffix: str, allow_control: bool = False,
) -> list[Path]:
    """List valid UUIDv4 (and optional control.json) regular non-hardlinked files in a glossary dir."""
    disk_files: list[Path] = []
    if (info := lstat_opt(folder)) is not None:
        need(not stat.S_ISLNK(info.st_mode) and stat.S_ISDIR(info.st_mode))
        seen: set[str] = set()
        with os.scandir(folder) as stream:
            for entry in stream:
                need(not entry.is_symlink() and entry.is_file(follow_symlinks=False) and entry.stat(follow_symlinks=False).st_nlink == 1)
                name = entry.name
                folded = name if (name.isascii() and name.islower()) else unicodedata.normalize("NFC", name).casefold()
                need(folded not in seen)
                seen.add(folded)
                if name in IGNORED_NAMES:
                    continue
                need(not name.startswith(".") and name.endswith(suffix))
                need((allow_control and name == "control.json") or UUIDV4_LOWER_RE.fullmatch(name[: -len(suffix)]) is not None)
                disk_files.append(folder / name)
    return disk_files if not versions else list(storage.visible_paths(disk_files, versions, (folder,)))


def has_glossary_presence(root: Path, versions: storage.PreviousVersions) -> bool:
    """Return True iff Glossary cards dir, state dir, or pending versions inside them exist."""
    return any(lstat_opt(root / rel) is not None for rel in (GLOSSARY_CARDS_DIR, GLOSSARY_STATE_DIR)) or any(
        is_glossary_rel_path(p.relative_to(root)) for p in versions if p.is_relative_to(root)
    )


def count_legacy_p5_files(root: Path) -> int:
    """Count legacy P5 files without mutating disk or reading unrelated vault directories."""
    count = 0
    for rel, skip in (("Settings/Preferences", None), ("Settings/Workflows", "Context")):
        if lstat_opt(folder := root / rel) is not None and folder.is_dir() and not folder.is_symlink():
            try:
                with os.scandir(folder) as stream:
                    count += sum(1 for e in stream if e.name not in IGNORED_NAMES and not e.name.startswith(".") and e.name != skip)
            except OSError:
                pass
    if lstat_opt(gl_dir := root / GLOSSARY_CARDS_DIR) is not None and gl_dir.is_dir() and not gl_dir.is_symlink():
        try:
            with os.scandir(gl_dir) as stream:
                for e in stream:
                    if e.name not in IGNORED_NAMES and not e.name.startswith(".") and e.name.endswith(".md") and e.is_file(follow_symlinks=False):
                        count += int(is_legacy_p5_glossary_card((gl_dir / e.name).read_bytes()))
        except OSError:
            pass
    return count or int(lstat_opt(root / "Settings/State/preferences/control.json") is not None)
