"""Filesystem repository, integrity validation, and transaction-aware loader for context skills."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import os
from pathlib import Path, PurePath
import re
import stat
from typing import Any, Callable, Mapping
import unicodedata
import uuid

from ..core import storage
from .context_cards import inspect_context_card, parse_context_card
from .context_model import (
    RECORD_KINDS,
    UUIDV4_LOWER_RE,
    context_digest,
    context_now_utc,
    parse_strict_utc,
    record_revision,
    registry_revision,
)
from .context_schemas import (
    default_context_control as default_context_control,
    parse_json_bytes,
    serialize_context_json as serialize_context_json,
    validate_control_dict,
    validate_state_item,
)

CONTEXT_WORKFLOW_DIR = "Settings/Workflows/Context"
SKILLS_DIR = "Settings/Workflows/Context/Skills"
BINDINGS_DIR = "Settings/Workflows/Context/Bindings"
VERSIONS_DIR = "Settings/Workflows/Context/Versions"
PROPOSALS_DIR = "Settings/Workflows/Context/Proposals"
CONTEXT_STATE_DIR = "Settings/State/preferences/context"
CONTEXT_CONTROL_PATH = "Settings/State/preferences/context/control.json"
_CARD_FOLDERS = {"context_skill": SKILLS_DIR, "context_binding": BINDINGS_DIR, "context_proposal": PROPOSALS_DIR}
_VERSION_FILE_RE = re.compile(r"^[1-9][0-9]*\.md$")
_IGNORED_NAMES = frozenset({".DS_Store"})

ScopeChecker = Callable[[Mapping[str, Any]], "str | Mapping[str, Any]"]


def is_context_rel_path(relative: str | PurePath) -> bool:
    """Return True if relative path is Settings/Workflows/Context or Settings/State/preferences/context (or inside)."""
    parts = [p.rstrip(" .").casefold() for p in PurePath(relative).parts]
    if len(parts) >= 3 and parts[:3] == ["settings", "workflows", "context"]:
        return True
    return len(parts) >= 4 and parts[:4] == ["settings", "state", "preferences", "context"]


def skill_path(root: Path, skill_id: str) -> Path:
    return root / SKILLS_DIR / f"{skill_id}.md"


def binding_path(root: Path, binding_id: str) -> Path:
    return root / BINDINGS_DIR / f"{binding_id}.md"


def proposal_path(root: Path, proposal_id: str) -> Path:
    return root / PROPOSALS_DIR / f"{proposal_id}.md"


def version_path(root: Path, record_id: str, version: int) -> Path:
    return root / VERSIONS_DIR / record_id / f"{version}.md"


def state_path(root: Path, record_id: str) -> Path:
    return root / CONTEXT_STATE_DIR / f"{record_id}.json"


def card_path_for(root: Path, kind: str, record_id: str) -> Path:
    return root / _CARD_FOLDERS[kind] / f"{record_id}.md"


def _record_snapshot_hashes(item: Mapping[str, Any]) -> list[Any]:
    return [
        [entry["version"], entry.get("digest"), bool(entry.get("unavailable", False))]
        for entry in item.get("versions", [])
    ]


@dataclass
class ContextBook:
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
    issue_counts: Counter[str] = field(default_factory=Counter)
    issues: set[str] = field(default_factory=set)
    changes: dict[Path, bytes | None] = field(default_factory=dict)
    cleanup_dirs: set[Path] = field(default_factory=set)
    fatal: bool = False
    complete: bool = True
    scope_checker: ScopeChecker | None = field(default=None, repr=False, compare=False)

    def add_issue(self, code: str) -> None:
        self.issues.add(code)
        self.issue_counts[code] += 1

    def status(self, item: Mapping[str, Any]) -> str:
        """Compute effective status ('needs_review'/'expired') without mutating stored item['status']."""
        state = str(item["status"])
        rec_id = str(item["id"])
        if state in ("active", "paused", "proposed"):
            if rec_id in self.review or (item.get("kind") == "context_binding" and item.get("brokenScope")):
                return "needs_review"
        if state in ("active", "paused") and item.get("kind") == "context_binding":
            card = self.cards.get(rec_id)
            valid_until = card.get("validUntil") if card else None
            if isinstance(valid_until, str) and parse_strict_utc(valid_until) <= parse_strict_utc(self.now):
                return "expired"
        return state

    def compute_record_revision(
        self,
        rec_id: str,
        item: Mapping[str, Any],
        *,
        md_bytes: bytes | None = None,
        state_bytes: bytes | None = None,
    ) -> str:
        if md_bytes is None:
            md_path = card_path_for(self.root, item["kind"], rec_id)
            md_bytes = self.changes.get(md_path, self.raw.get(md_path))
        if state_bytes is None:
            st_path = state_path(self.root, rec_id)
            state_bytes = self.changes.get(st_path, self.raw.get(st_path))
        md_hash = context_digest(md_bytes) if isinstance(md_bytes, bytes) else "0" * 64
        st_hash = context_digest(state_bytes) if isinstance(state_bytes, bytes) else "0" * 64
        return record_revision(rec_id, md_hash, st_hash, _record_snapshot_hashes(item))

    def revision(self) -> str:
        records = {rec_id: (self.revisions[rec_id], self.status(item)) for rec_id, item in self.items.items()}
        return registry_revision(
            self.root,
            self.control["generation"],
            self.control["enabled"],
            self.control["proposals"],
            records,
        )

    def prepare_publish(self) -> tuple[list[tuple[Path, bytes | None, bytes | None]], list[Path]]:
        """Prepare atomic publish_transaction updates and post-commit cleanup directories."""
        if self.fatal:
            raise ValueError("damaged")
        ctrl_path = storage.inside_vault(self.root, CONTEXT_CONTROL_PATH)
        if not self.changes:
            return [], []
        ctrl = {k: v for k, v in self.control.items() if k != "seal"}
        new_gen = str(uuid.uuid4())
        ctrl["generation"] = new_gen
        ctrl["seal"] = context_digest(ctrl)
        self.control["generation"] = new_gen
        self.control["seal"] = ctrl["seal"]
        staged = dict(self.changes)
        staged[ctrl_path] = serialize_context_json(ctrl)

        updates: list[tuple[Path, bytes | None, bytes | None]] = []
        for path, after in staged.items():
            safe = storage.inside_vault(self.root, path.relative_to(self.root))
            before = self.raw.get(path)
            if before != after:
                updates.append((safe, before, after))
        return updates, sorted(self.cleanup_dirs)

    def publish(self) -> None:
        """Commit staged changes via storage.publish_transaction and remove empty deleted version dirs post-commit."""
        updates, cleanup_dirs = self.prepare_publish()
        if updates:
            storage.publish_transaction(self.root, updates)
        for directory in cleanup_dirs:
            if directory.exists() and not directory.is_symlink() and directory.is_dir():
                if not any(directory.iterdir()):
                    directory.rmdir()


def _check_safe_dir_entry(entry: Path) -> bool:
    info = entry.lstat()
    if stat.S_ISLNK(info.st_mode):
        raise ValueError("damaged")
    if stat.S_ISDIR(info.st_mode):
        return True
    if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
        return False
    raise ValueError("damaged")


def _walk_flat_dir(
    folder: Path,
    versions: storage.PreviousVersions,
    *,
    expected_suffix: str,
    require_uuid_stem: bool,
    allow_control: bool = False,
) -> list[Path]:
    if os.path.lexists(folder):
        if not _check_safe_dir_entry(folder):
            raise ValueError("damaged")
        seen_folded: set[str] = set()
        disk_files: list[Path] = []
        for entry in sorted(folder.iterdir()):
            folded = unicodedata.normalize("NFC", entry.name).casefold()
            if folded in seen_folded:
                raise ValueError("damaged")
            seen_folded.add(folded)
            if _check_safe_dir_entry(entry):
                raise ValueError("damaged")
            if entry.name in _IGNORED_NAMES:
                continue
            if entry.name.startswith(".") or entry.suffix != expected_suffix:
                raise ValueError("damaged")
            if not (allow_control and entry.name == "control.json") and require_uuid_stem:
                if UUIDV4_LOWER_RE.fullmatch(entry.stem) is None:
                    raise ValueError("damaged")
            disk_files.append(entry)
    else:
        disk_files = []
    return list(storage.visible_paths(disk_files, versions, (folder,)))


def _walk_versions_dir(versions_root: Path, versions: storage.PreviousVersions) -> dict[Path, bytes]:
    found_files: list[Path] = []
    if os.path.lexists(versions_root):
        if not _check_safe_dir_entry(versions_root):
            raise ValueError("damaged")
        seen_dirs: set[str] = set()
        for entry in sorted(versions_root.iterdir()):
            is_dir = _check_safe_dir_entry(entry)
            if not is_dir:
                if entry.name in _IGNORED_NAMES:
                    continue
                raise ValueError("damaged")
            if UUIDV4_LOWER_RE.fullmatch(entry.name) is None:
                raise ValueError("damaged")
            folded_dir = unicodedata.normalize("NFC", entry.name).casefold()
            if folded_dir in seen_dirs:
                raise ValueError("damaged")
            seen_dirs.add(folded_dir)
            seen_files: set[str] = set()
            for ver_entry in sorted(entry.iterdir()):
                if _check_safe_dir_entry(ver_entry):
                    raise ValueError("damaged")
                if ver_entry.name in _IGNORED_NAMES:
                    continue
                if _VERSION_FILE_RE.fullmatch(ver_entry.name) is None:
                    raise ValueError("damaged")
                folded_file = unicodedata.normalize("NFC", ver_entry.name).casefold()
                if folded_file in seen_files:
                    raise ValueError("damaged")
                seen_files.add(folded_file)
                found_files.append(ver_entry)
    out: dict[Path, bytes] = {}
    for vp in storage.visible_paths(found_files, versions, (versions_root,)):
        if vp.parent.parent != versions_root or UUIDV4_LOWER_RE.fullmatch(vp.parent.name) is None or _VERSION_FILE_RE.fullmatch(vp.name) is None:
            raise ValueError("damaged")
        out[vp] = storage.read_version(vp, versions)
    return out


def _validate_workflows_context_dir(root: Path) -> None:
    wf_dir = storage.inside_vault(root, CONTEXT_WORKFLOW_DIR)
    if os.path.lexists(wf_dir):
        if not _check_safe_dir_entry(wf_dir):
            raise ValueError("damaged")
        seen_top: set[str] = set()
        for entry in sorted(wf_dir.iterdir()):
            if not _check_safe_dir_entry(entry):
                if entry.name in _IGNORED_NAMES:
                    continue
                raise ValueError("damaged")
            if entry.name not in ("Skills", "Bindings", "Versions", "Proposals"):
                raise ValueError("damaged")
            folded = unicodedata.normalize("NFC", entry.name).casefold()
            if folded in seen_top:
                raise ValueError("damaged")
            seen_top.add(folded)


def _collect_context_files(book: ContextBook, versions: storage.PreviousVersions) -> tuple[dict[str, dict[Path, bytes]], dict[Path, bytes], dict[Path, bytes]]:
    _validate_workflows_context_dir(book.root)

    cards_raw: dict[str, dict[Path, bytes]] = {kind: {} for kind in RECORD_KINDS}
    for kind, folder_rel in _CARD_FOLDERS.items():
        folder = storage.inside_vault(book.root, folder_rel)
        for p in _walk_flat_dir(folder, versions, expected_suffix=".md", require_uuid_stem=True):
            raw_bytes = storage.read_version(p, versions)
            cards_raw[kind][p] = raw_bytes
            book.raw[p] = raw_bytes

    ver_dir = storage.inside_vault(book.root, VERSIONS_DIR)
    versions_raw = _walk_versions_dir(ver_dir, versions)
    book.raw.update(versions_raw)

    st_dir = storage.inside_vault(book.root, CONTEXT_STATE_DIR)
    states_raw: dict[Path, bytes] = {}
    for p in _walk_flat_dir(st_dir, versions, expected_suffix=".json", require_uuid_stem=True, allow_control=True):
        raw_bytes = storage.read_version(p, versions)
        states_raw[p] = raw_bytes
        book.raw[p] = raw_bytes
    return cards_raw, versions_raw, states_raw


def _load_member_versions(
    book: ContextBook,
    rec_id: str,
    item: dict[str, Any],
    versions_raw: dict[Path, bytes],
    expected_version_paths: set[Path],
) -> dict[int, dict[str, Any]]:
    snapshots: dict[int, dict[str, Any]] = {}
    saw_invalid_version = False
    for entry in item["versions"]:
        ver = int(entry["version"])
        vp = version_path(book.root, rec_id, ver)
        if entry.get("unavailable"):
            if vp in versions_raw:
                book.add_issue("context.unpaired")
            continue
        expected_version_paths.add(vp)
        snap_raw = versions_raw.get(vp)
        if snap_raw is None or context_digest(snap_raw) != entry["digest"]:
            book.add_issue("context.invalid_version")
            saw_invalid_version = True
            book.review.add(rec_id)
            continue
        try:
            snapshots[ver] = parse_context_card(snap_raw, expected_kind=item["kind"], expected_id=rec_id, expected_version=ver)
        except ValueError as exc:
            if str(exc) == "incompatible":
                book.add_issue("context.incompatible")
            else:
                book.add_issue("context.invalid_version")
                saw_invalid_version = True
            book.review.add(rec_id)
    if item["version"] not in snapshots or item["versions"][-1].get("digest") != item["approvedDigest"]:
        if not saw_invalid_version:
            book.add_issue("context.invalid_version")
        book.review.add(rec_id)
    return snapshots


def _verify_loaded_members(
    book: ContextBook,
    cards_raw: dict[str, dict[Path, bytes]],
    versions_raw: dict[Path, bytes],
    states_raw: dict[Path, bytes],
    scope_checker: ScopeChecker | None,
    require_scopes: bool,
) -> None:
    expected_cards: dict[str, set[Path]] = {kind: set() for kind in RECORD_KINDS}
    expected_states: set[Path] = {storage.inside_vault(book.root, CONTEXT_CONTROL_PATH)}
    expected_versions: set[Path] = set()
    latest_snapshots: dict[str, dict[str, Any]] = {}

    for rec_id, expected_fp in book.control["members"].items():
        sp = state_path(book.root, rec_id)
        expected_states.add(sp)
        raw_state = states_raw.get(sp)
        if raw_state is None:
            book.add_issue("context.missing_pair")
            book.fatal = True
            continue
        try:
            item = parse_json_bytes(raw_state)
            validate_state_item(item, rec_id)
        except ValueError as exc:
            book.add_issue("context.incompatible" if str(exc) == "incompatible" else "context.damaged")
            book.fatal = True
            continue
        if context_digest(raw_state) != expected_fp:
            book.add_issue("context.damaged")
            book.fatal = True
            continue
        book.items[rec_id] = item
        kind = item["kind"]
        if kind in ("context_skill", "context_binding"):
            snaps = _load_member_versions(book, rec_id, item, versions_raw, expected_versions)
            if item["version"] in snaps:
                latest_snapshots[rec_id] = snaps[item["version"]]

        cp = card_path_for(book.root, kind, rec_id)
        expected_cards[kind].add(cp)
        md_raw = cards_raw[kind].get(cp)
        if md_raw is None:
            book.add_issue("context.missing_pair")
            book.review.add(rec_id)
            book.revisions[rec_id] = book.compute_record_revision(rec_id, item, md_bytes=None, state_bytes=raw_state)
            continue

        md_digest = context_digest(md_raw)
        if kind == "context_proposal":
            expected_md = item.get("reviewedDigest", item["digest"]) if item["status"] in ("accepted", "rejected") else item["digest"]
        else:
            expected_md = item.get("reviewedDigest", item["digest"]) if item["status"] == "revoked" else item["approvedDigest"]
        closed_reviewed = (
            item["status"] in ("rejected", "revoked")
            and "reviewedDigest" in item
            and md_digest == item["reviewedDigest"]
        )

        try:
            parsed = parse_context_card(md_raw, expected_kind=kind, expected_id=rec_id)
        except ValueError as exc:
            insp = inspect_context_card(md_raw, kind=kind, expected_id=rec_id)
            book.inspected[rec_id] = insp
            if str(exc) == "incompatible" or "incompatible" in insp["errors"]:
                book.add_issue("context.incompatible")
                book.review.add(rec_id)
            elif not closed_reviewed:
                book.add_issue("context.changed_card")
                book.review.add(rec_id)
        else:
            if md_digest != expected_md:
                book.add_issue("context.changed_card")
                book.review.add(rec_id)
                book.inspected[rec_id] = inspect_context_card(md_raw, kind=kind, expected_id=rec_id)
            elif kind in ("context_skill", "context_binding") and parsed["version"] != item["version"]:
                book.inspected[rec_id] = inspect_context_card(md_raw, kind=kind, expected_id=rec_id)
                if not closed_reviewed:
                    book.add_issue("context.invalid_version")
                    book.review.add(rec_id)
            else:
                book.cards[rec_id] = parsed
        book.revisions[rec_id] = book.compute_record_revision(rec_id, item, md_bytes=md_raw, state_bytes=raw_state)

    for kind, paths in cards_raw.items():
        for _ in sorted(paths.keys() - expected_cards[kind]):
            book.add_issue("context.unpaired")
    for _ in sorted(states_raw.keys() - expected_states):
        book.add_issue("context.unpaired")
        book.fatal = True
    for _ in sorted(versions_raw.keys() - expected_versions):
        book.add_issue("context.unpaired")

    for rec_id, item in book.items.items():
        if item["kind"] != "context_binding" or item["status"] not in ("active", "paused"):
            continue
        binding_card = book.cards.get(rec_id) or latest_snapshots.get(rec_id)
        if binding_card is not None:
            skill_item = book.items.get(binding_card["skillId"])
            if skill_item is None or skill_item["kind"] != "context_skill":
                book.add_issue("context.missing_pair")
                book.review.add(rec_id)
        if item.get("brokenScope"):
            book.add_issue("context.invalid_scope")
            book.review.add(rec_id)
        elif require_scopes and scope_checker is not None and binding_card is not None:
            try:
                res = scope_checker(binding_card)
                fp = res["scopeFingerprint"] if isinstance(res, Mapping) else str(res)
                if fp != item["scopeFingerprint"]:
                    raise ValueError("invalid_scope")
            except ValueError:
                book.add_issue("context.invalid_scope")
                book.review.add(rec_id)


def _has_context_presence(root: Path, versions: storage.PreviousVersions) -> bool:
    for rel in (CONTEXT_WORKFLOW_DIR, CONTEXT_STATE_DIR):
        if os.path.lexists(root / rel):
            return True
    for p in versions:
        try:
            rel_p = p.relative_to(root)
        except ValueError:
            continue
        if is_context_rel_path(rel_p):
            return True
    return False


def _load_context_unlocked(
    root: Path,
    *,
    now: str | None = None,
    scope_checker: ScopeChecker | None = None,
    require_scopes: bool = True,
) -> ContextBook:
    effective_now = now if now is not None else context_now_utc()
    parse_strict_utc(effective_now)
    book = ContextBook(
        root=root,
        control=default_context_control(),
        now=effective_now,
        initialized=False,
        scope_checker=(scope_checker if require_scopes else None),
    )
    try:
        versions = storage.previous_versions(root)
    except (OSError, ValueError):
        book.fatal = True
        book.complete = False
        book.add_issue("context.damaged")
        return book
    if not _has_context_presence(root, versions):
        return book
    book.initialized = True
    try:
        cards_raw, versions_raw, states_raw = _collect_context_files(book, versions)
    except OSError:
        book.fatal = True
        book.complete = False
        book.add_issue("context.damaged")
        return book
    except ValueError:
        book.fatal = True
        book.add_issue("context.damaged")
        return book
    if not book.raw:
        book.initialized = False
        return book
    ctrl_path = storage.inside_vault(root, CONTEXT_CONTROL_PATH)
    ctrl_raw = states_raw.get(ctrl_path)
    if ctrl_raw is None:
        book.fatal = True
        book.add_issue("context.damaged")
        return book
    try:
        ctrl = parse_json_bytes(ctrl_raw)
        validate_control_dict(ctrl)
    except ValueError as exc:
        book.fatal = True
        book.add_issue("context.incompatible" if str(exc) == "incompatible" else "context.damaged")
        return book
    book.control = ctrl
    _verify_loaded_members(book, cards_raw, versions_raw, states_raw, scope_checker, require_scopes)
    return book


def _read_context_control_status_unlocked(vault_root: Path) -> dict[str, Any]:
    try:
        versions = storage.previous_versions(vault_root)
    except (OSError, ValueError):
        return {"initialized": True, "enabled": False, "proposals": False, "status": "damaged"}
    if not _has_context_presence(vault_root, versions):
        return {"initialized": False, "enabled": True, "proposals": True, "status": "ok"}
    try:
        _validate_workflows_context_dir(vault_root)
        st_dir = storage.inside_vault(vault_root, CONTEXT_STATE_DIR)
        visible_st = _walk_flat_dir(st_dir, versions, expected_suffix=".json", require_uuid_stem=True, allow_control=True)
        ctrl_path = storage.inside_vault(vault_root, CONTEXT_CONTROL_PATH)
        if ctrl_path not in visible_st:
            if visible_st:
                return {"initialized": True, "enabled": False, "proposals": False, "status": "damaged"}
            for folder_rel in _CARD_FOLDERS.values():
                folder = storage.inside_vault(vault_root, folder_rel)
                if _walk_flat_dir(folder, versions, expected_suffix=".md", require_uuid_stem=True):
                    return {"initialized": True, "enabled": False, "proposals": False, "status": "damaged"}
            if _walk_versions_dir(storage.inside_vault(vault_root, VERSIONS_DIR), versions):
                return {"initialized": True, "enabled": False, "proposals": False, "status": "damaged"}
            return {"initialized": False, "enabled": True, "proposals": True, "status": "ok"}
        ctrl_raw = storage.read_version(ctrl_path, versions)
        ctrl = parse_json_bytes(ctrl_raw)
        validate_control_dict(ctrl)
    except ValueError as exc:
        status = "incompatible" if str(exc) == "incompatible" else "damaged"
        return {"initialized": True, "enabled": False, "proposals": False, "status": status}
    except OSError:
        return {"initialized": True, "enabled": False, "proposals": False, "status": "damaged"}
    return {
        "initialized": True,
        "enabled": bool(ctrl["enabled"]),
        "proposals": bool(ctrl["proposals"]),
        "status": "ok",
    }


def read_context_control_status(root: Path, *, use_lock: bool = False) -> dict[str, Any]:
    """Read autonomous context-skills control flags without reading cards or creating files."""
    vault_root = Path(root).resolve()
    if use_lock:
        with storage.vault_lock(vault_root, write=False):
            return _read_context_control_status_unlocked(vault_root)
    return _read_context_control_status_unlocked(vault_root)


def load_context(
    root: Path,
    *,
    now: str | None = None,
    scope_checker: ScopeChecker | None = None,
    require_scopes: bool = True,
    use_lock: bool = False,
) -> ContextBook:
    """Load ContextBook cleanly without writing anything on empty/read-only vaults."""
    vault_root = Path(root).resolve()
    if use_lock:
        with storage.vault_lock(vault_root, write=False):
            return _load_context_unlocked(vault_root, now=now, scope_checker=scope_checker, require_scopes=require_scopes)
    return _load_context_unlocked(vault_root, now=now, scope_checker=scope_checker, require_scopes=require_scopes)


def check_context_issues(
    root: Path,
    *,
    scope_checker: ScopeChecker | None = None,
    use_lock: bool = True,
) -> dict[str, Any]:
    """Return safe, PII/path-free integrity diagnostics for situational context skills."""
    book = load_context(root, scope_checker=scope_checker, require_scopes=(scope_checker is not None), use_lock=use_lock)
    by_code = dict(sorted(book.issue_counts.items()))
    issues = [{"code": code, "count": count} for code, count in by_code.items()]
    skills = sum(1 for item in book.items.values() if item["kind"] == "context_skill")
    bindings = sum(1 for item in book.items.values() if item["kind"] == "context_binding")
    proposals = sum(1 for item in book.items.values() if item["kind"] == "context_proposal")
    status = "incomplete" if not book.complete else ("issues" if issues else "ok")
    return {
        "status": status,
        "complete": book.complete,
        "counts": {
            "total": sum(by_code.values()),
            "skills": skills,
            "bindings": bindings,
            "proposals": proposals,
            "byCode": by_code,
        },
        "issues": issues,
    }
