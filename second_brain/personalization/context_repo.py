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
from .context_model import RECORD_KINDS, UUIDV4_LOWER_RE, context_digest, context_now_utc, parse_strict_utc, record_revision, registry_revision
from .context_schemas import default_context_control as default_context_control, parse_json_bytes, serialize_context_json as serialize_context_json, validate_control_dict, validate_state_item

CONTEXT_WORKFLOW_DIR = "Settings/Workflows/Context"
SKILLS_DIR = "Settings/Workflows/Context/Skills"
BINDINGS_DIR = "Settings/Workflows/Context/Bindings"
VERSIONS_DIR = "Settings/Workflows/Context/Versions"
PROPOSALS_DIR = "Settings/Workflows/Context/Proposals"
CONTEXT_STATE_DIR = "Settings/State/preferences/context"
CONTEXT_CONTROL_PATH = "Settings/State/preferences/context/control.json"
CARD_FOLDERS = {"context_skill": SKILLS_DIR, "context_binding": BINDINGS_DIR, "context_proposal": PROPOSALS_DIR}
VERSION_FILE_RE = re.compile(r"^[1-9][0-9]*\.md$")
IGNORED_NAMES = frozenset({".DS_Store"})
_ORIG_PATH_ITERDIR = Path.iterdir

ScopeChecker = Callable[[Mapping[str, Any]], "str | Mapping[str, Any]"]


def is_context_rel_path(relative: str | PurePath) -> bool:
    """Return True if relative path is Settings/Workflows/Context or Settings/State/preferences/context (or inside)."""
    parts = [p.rstrip(" .").casefold() for p in PurePath(relative).parts]
    if len(parts) >= 3 and parts[:3] == ["settings", "workflows", "context"]:
        return True
    return len(parts) >= 4 and parts[:4] == ["settings", "state", "preferences", "context"]


def skill_path(root: Path, skill_id: str) -> Path: return root / SKILLS_DIR / f"{skill_id}.md"
def binding_path(root: Path, binding_id: str) -> Path: return root / BINDINGS_DIR / f"{binding_id}.md"
def proposal_path(root: Path, proposal_id: str) -> Path: return root / PROPOSALS_DIR / f"{proposal_id}.md"
def version_path(root: Path, record_id: str, version: int) -> Path: return root / VERSIONS_DIR / record_id / f"{version}.md"
def state_path(root: Path, record_id: str) -> Path: return root / CONTEXT_STATE_DIR / f"{record_id}.json"
def card_path_for(root: Path, kind: str, record_id: str) -> Path: return root / CARD_FOLDERS[kind] / f"{record_id}.md"


def _record_snapshot_hashes(item: Mapping[str, Any]) -> list[Any]:
    return [[e["version"], e.get("digest"), bool(e.get("unavailable", False))] for e in item.get("versions", [])]


class ContextUnreadableError(ValueError):
    """Damaged directory/symlink/non-directory structure that also makes context unreadable."""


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
    scope_mismatches: set[str] = field(default_factory=set)
    issue_counts: Counter[str] = field(default_factory=Counter)
    issues: set[str] = field(default_factory=set)
    changes: dict[Path, bytes | None] = field(default_factory=dict)
    cleanup_dirs: set[Path] = field(default_factory=set)
    fatal: bool = False
    complete: bool = True
    unreadable: bool = False
    lazy_selection: bool = False
    scope_checker: ScopeChecker | None = field(default=None, repr=False, compare=False)
    pending_versions: storage.PreviousVersions | None = field(default=None, repr=False, compare=False)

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
        self, rec_id: str, item: Mapping[str, Any], *, md_bytes: bytes | None = None, state_bytes: bytes | None = None,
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
        return registry_revision(self.root, self.control["generation"], self.control["enabled"], self.control["proposals"], records)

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
            if directory.exists() and not directory.is_symlink() and directory.is_dir() and not any(directory.iterdir()):
                directory.rmdir()


def record_unique_name(name: str, seen: set[str]) -> None:
    folded = name if (name.isascii() and name.islower()) else unicodedata.normalize("NFC", name).casefold()
    if folded in seen:
        raise ValueError("damaged")
    seen.add(folded)


def read_bytes_fast(path: Path, versions: storage.PreviousVersions) -> bytes:
    if not versions:
        with open(path, "rb") as stream:
            return stream.read()
    return storage.read_version(path, versions)


def lstat_optional(path: Path) -> os.stat_result | None:
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def safe_inside_vault(root: Path, relative: str) -> Path:
    cur = root
    for part in Path(relative).parts:
        cur = cur / part
        info = lstat_optional(cur)
        if info is not None and stat.S_ISLNK(info.st_mode):
            raise ContextUnreadableError("damaged")
    return storage.inside_vault(root, relative)


def check_safe_dir_entry(entry: Path) -> bool:
    info = entry.lstat()
    if stat.S_ISLNK(info.st_mode):
        raise ContextUnreadableError("damaged")
    if stat.S_ISDIR(info.st_mode):
        return True
    if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
        return False
    if stat.S_ISREG(info.st_mode):
        raise ValueError("damaged")
    raise ContextUnreadableError("damaged")


def check_scandir_file(entry: os.DirEntry[str]) -> None:
    if entry.is_symlink():
        raise ContextUnreadableError("damaged")
    if not entry.is_file(follow_symlinks=False):
        raise ValueError("damaged") if entry.is_dir(follow_symlinks=False) else ContextUnreadableError("damaged")
    if entry.stat(follow_symlinks=False).st_nlink != 1:
        raise ValueError("damaged")


def _validate_flat_name(
    name: str, expected_suffix: str, suf_len: int, require_uuid_stem: bool, allow_control: bool, seen_folded: set[str],
) -> bool:
    record_unique_name(name, seen_folded)
    if name in IGNORED_NAMES:
        return False
    if name.startswith(".") or not name.endswith(expected_suffix):
        raise ValueError("damaged")
    if not (allow_control and name == "control.json") and require_uuid_stem and UUIDV4_LOWER_RE.fullmatch(name[:-suf_len]) is None:
        raise ValueError("damaged")
    return True


def walk_flat_dir(
    folder: Path, versions: storage.PreviousVersions, *, expected_suffix: str, require_uuid_stem: bool, allow_control: bool = False,
) -> list[Path]:
    disk_files: list[Path] = []
    if lstat_optional(folder) is not None:
        if not check_safe_dir_entry(folder):
            raise ContextUnreadableError("damaged")
        seen_folded: set[str] = set()
        suf_len = len(expected_suffix)
        if Path.iterdir is _ORIG_PATH_ITERDIR:
            with os.scandir(folder) as stream:
                for entry in stream:
                    check_scandir_file(entry)
                    if _validate_flat_name(entry.name, expected_suffix, suf_len, require_uuid_stem, allow_control, seen_folded):
                        disk_files.append(folder / entry.name)
        else:
            for p in folder.iterdir():
                if check_safe_dir_entry(p):
                    raise ValueError("damaged")
                if _validate_flat_name(p.name, expected_suffix, suf_len, require_uuid_stem, allow_control, seen_folded):
                    disk_files.append(p)
    return disk_files if not versions else list(storage.visible_paths(disk_files, versions, (folder,)))


def walk_versions_metadata(versions_root: Path, versions: storage.PreviousVersions) -> set[Path]:
    found_files: list[Path] = []
    if lstat_optional(versions_root) is not None:
        if not check_safe_dir_entry(versions_root):
            raise ContextUnreadableError("damaged")
        seen_dirs: set[str] = set()
        with os.scandir(versions_root) as top_stream:
            for entry in top_stream:
                if entry.is_symlink():
                    raise ContextUnreadableError("damaged")
                if not entry.is_dir(follow_symlinks=False):
                    if entry.name in IGNORED_NAMES and entry.is_file(follow_symlinks=False):
                        if entry.stat(follow_symlinks=False).st_nlink != 1:
                            raise ValueError("damaged")
                        continue
                    raise ValueError("damaged") if entry.is_file(follow_symlinks=False) else ContextUnreadableError("damaged")
                if UUIDV4_LOWER_RE.fullmatch(entry.name) is None or entry.name in seen_dirs:
                    raise ValueError("damaged")
                seen_dirs.add(entry.name)
                seen_files: set[str] = set()
                entry_dir = versions_root / entry.name
                with os.scandir(entry.path) as ver_stream:
                    for ver_entry in ver_stream:
                        check_scandir_file(ver_entry)
                        if ver_entry.name in IGNORED_NAMES:
                            continue
                        if VERSION_FILE_RE.fullmatch(ver_entry.name) is None or ver_entry.name in seen_files:
                            raise ValueError("damaged")
                        seen_files.add(ver_entry.name)
                        found_files.append(entry_dir / ver_entry.name)
    if not versions:
        return set(found_files)
    visible: set[Path] = set()
    for vp in storage.visible_paths(found_files, versions, (versions_root,)):
        if vp.parent.parent != versions_root or UUIDV4_LOWER_RE.fullmatch(vp.parent.name) is None or VERSION_FILE_RE.fullmatch(vp.name) is None:
            raise ValueError("damaged")
        visible.add(vp)
    return visible


def _walk_versions_dir(versions_root: Path, versions: storage.PreviousVersions) -> dict[Path, bytes]:
    return {vp: storage.read_version(vp, versions) for vp in sorted(walk_versions_metadata(versions_root, versions))}


def _check_workflows_parent(root: Path) -> bool:
    wf_parent = lstat_optional(root / "Settings" / "Workflows")
    if wf_parent is not None:
        if stat.S_ISLNK(wf_parent.st_mode):
            raise ContextUnreadableError("damaged")
        if not stat.S_ISDIR(wf_parent.st_mode):
            return False
    return True


def validate_workflows_context_dir(root: Path) -> None:
    if not _check_workflows_parent(root):
        return
    wf_dir = safe_inside_vault(root, CONTEXT_WORKFLOW_DIR)
    if lstat_optional(wf_dir) is not None:
        if not check_safe_dir_entry(wf_dir):
            raise ContextUnreadableError("damaged")
        seen_top: set[str] = set()
        for entry in sorted(wf_dir.iterdir()):
            if not check_safe_dir_entry(entry):
                if entry.name in IGNORED_NAMES:
                    continue
                raise ValueError("damaged")
            if entry.name not in ("Skills", "Bindings", "Versions", "Proposals"):
                raise ValueError("damaged")
            record_unique_name(entry.name, seen_top)


def _collect_context_files(book: ContextBook, versions: storage.PreviousVersions) -> tuple[dict[str, dict[Path, bytes]], dict[Path, bytes], dict[Path, bytes]]:
    validate_workflows_context_dir(book.root)
    cards_raw: dict[str, dict[Path, bytes]] = {kind: {} for kind in RECORD_KINDS}
    for kind, folder_rel in CARD_FOLDERS.items():
        for p in walk_flat_dir(safe_inside_vault(book.root, folder_rel), versions, expected_suffix=".md", require_uuid_stem=True):
            book.raw[p] = cards_raw[kind][p] = storage.read_version(p, versions)
    versions_raw = _walk_versions_dir(safe_inside_vault(book.root, VERSIONS_DIR), versions)
    book.raw.update(versions_raw)
    states_raw: dict[Path, bytes] = {}
    for p in walk_flat_dir(safe_inside_vault(book.root, CONTEXT_STATE_DIR), versions, expected_suffix=".json", require_uuid_stem=True, allow_control=True):
        book.raw[p] = states_raw[p] = storage.read_version(p, versions)
    return cards_raw, versions_raw, states_raw


def _load_member_versions(
    book: ContextBook, rec_id: str, item: dict[str, Any], versions_raw: dict[Path, bytes], expected_version_paths: set[Path],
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


def validate_state_member(book: ContextBook, rec_id: str, expected_fp: str, raw_state: bytes | None) -> dict[str, Any] | None:
    if raw_state is None:
        book.add_issue("context.missing_pair")
        book.fatal = True
        return None
    try:
        item = parse_json_bytes(raw_state)
        validate_state_item(item, rec_id)
    except ValueError as exc:
        book.add_issue("context.incompatible" if str(exc) == "incompatible" else "context.damaged")
        book.fatal = True
        return None
    if context_digest(raw_state) != expected_fp:
        book.add_issue("context.damaged")
        book.fatal = True
        return None
    book.items[rec_id] = item
    return item


def verify_card_bytes(book: ContextBook, rec_id: str, item: Mapping[str, Any], md_raw: bytes) -> dict[str, Any] | None:
    kind = str(item["kind"])
    md_digest = context_digest(md_raw)
    if kind == "context_proposal":
        expected_md = item.get("reviewedDigest", item["digest"]) if item["status"] in ("accepted", "rejected") else item["digest"]
    else:
        expected_md = item.get("reviewedDigest", item["digest"]) if item["status"] == "revoked" else item["approvedDigest"]
    closed_reviewed = item["status"] in ("rejected", "revoked") and "reviewedDigest" in item and md_digest == item["reviewedDigest"]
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
        return None
    if md_digest != expected_md:
        book.add_issue("context.changed_card")
        book.review.add(rec_id)
        book.inspected[rec_id] = inspect_context_card(md_raw, kind=kind, expected_id=rec_id)
        return None
    if kind in ("context_skill", "context_binding"):
        if parsed["version"] != item["version"]:
            book.inspected[rec_id] = inspect_context_card(md_raw, kind=kind, expected_id=rec_id)
            if not closed_reviewed:
                book.add_issue("context.invalid_version")
                book.review.add(rec_id)
            return None
        if md_digest != item["approvedDigest"]:
            book.inspected[rec_id] = inspect_context_card(md_raw, kind=kind, expected_id=rec_id)
            if not closed_reviewed:
                book.add_issue("context.changed_card")
                book.review.add(rec_id)
            return None
    book.cards[rec_id] = parsed
    return parsed


def _verify_loaded_members(
    book: ContextBook, cards_raw: dict[str, dict[Path, bytes]], versions_raw: dict[Path, bytes],
    states_raw: dict[Path, bytes], scope_checker: ScopeChecker | None, require_scopes: bool,
) -> None:
    expected_cards: dict[str, set[Path]] = {kind: set() for kind in RECORD_KINDS}
    expected_states: set[Path] = {storage.inside_vault(book.root, CONTEXT_CONTROL_PATH)}
    expected_versions: set[Path] = set()
    latest_snapshots: dict[str, dict[str, Any]] = {}

    for rec_id, expected_fp in book.control["members"].items():
        sp = state_path(book.root, rec_id)
        expected_states.add(sp)
        raw_state = states_raw.get(sp)
        item = validate_state_member(book, rec_id, expected_fp, raw_state)
        if item is None:
            continue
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
        else:
            verify_card_bytes(book, rec_id, item, md_raw)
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
                book.scope_mismatches.add(rec_id)


def has_context_presence(root: Path, versions: storage.PreviousVersions) -> bool:
    try:
        wf_info = os.lstat(root / "Settings" / "Workflows")
        if stat.S_ISLNK(wf_info.st_mode):
            return True
        if stat.S_ISDIR(wf_info.st_mode):
            os.lstat(root / CONTEXT_WORKFLOW_DIR)
            return True
    except FileNotFoundError:
        pass
    except OSError:
        return True
    try:
        os.lstat(root / CONTEXT_STATE_DIR)
        return True
    except (FileNotFoundError, NotADirectoryError):
        pass
    except OSError:
        return True
    for p in versions:
        try:
            if is_context_rel_path(p.relative_to(root)):
                return True
        except ValueError:
            continue
    return False


def mark_load_error(book: ContextBook, exc: Exception) -> None:
    book.fatal = True
    book.add_issue("context.damaged")
    if isinstance(exc, OSError):
        book.complete = False
        book.unreadable = True
    elif isinstance(exc, ContextUnreadableError):
        book.unreadable = True


def apply_control_bytes(book: ContextBook, ctrl_raw: bytes | None) -> bool:
    if ctrl_raw is None:
        book.fatal = True
        book.add_issue("context.damaged")
        return False
    try:
        ctrl = parse_json_bytes(ctrl_raw)
        validate_control_dict(ctrl)
    except ValueError as exc:
        book.fatal = True
        book.add_issue("context.incompatible" if str(exc) == "incompatible" else "context.damaged")
        return False
    book.control = ctrl
    return True


def _load_context_unlocked(
    root: Path, *, now: str | None = None, scope_checker: ScopeChecker | None = None, require_scopes: bool = True,
) -> ContextBook:
    effective_now = now if now is not None else context_now_utc()
    parse_strict_utc(effective_now)
    book = ContextBook(
        root=root, control=default_context_control(), now=effective_now,
        scope_checker=(scope_checker if require_scopes else None),
    )
    try:
        versions = storage.previous_versions(root)
    except (OSError, ValueError) as exc:
        mark_load_error(book, exc)
        book.complete = False
        return book
    if not has_context_presence(root, versions):
        return book
    book.initialized = True
    try:
        cards_raw, versions_raw, states_raw = _collect_context_files(book, versions)
    except (OSError, ValueError) as exc:
        mark_load_error(book, exc)
        return book
    if not book.raw:
        book.initialized = False
        return book
    if not apply_control_bytes(book, states_raw.get(safe_inside_vault(root, CONTEXT_CONTROL_PATH))):
        return book
    _verify_loaded_members(book, cards_raw, versions_raw, states_raw, scope_checker, require_scopes)
    return book


def _read_context_control_status_unlocked(vault_root: Path) -> dict[str, Any]:
    try:
        versions = storage.previous_versions(vault_root)
    except (OSError, ValueError):
        return {"initialized": True, "enabled": False, "proposals": False, "status": "damaged"}
    if not has_context_presence(vault_root, versions):
        return {"initialized": False, "enabled": True, "proposals": True, "status": "ok"}
    try:
        if _check_workflows_parent(vault_root):
            wf_dir = safe_inside_vault(vault_root, CONTEXT_WORKFLOW_DIR)
            if lstat_optional(wf_dir) is not None and not check_safe_dir_entry(wf_dir):
                raise ContextUnreadableError("damaged")
        st_dir = safe_inside_vault(vault_root, CONTEXT_STATE_DIR)
        if lstat_optional(st_dir) is not None and not check_safe_dir_entry(st_dir):
            raise ContextUnreadableError("damaged")
        ctrl_path = safe_inside_vault(vault_root, CONTEXT_CONTROL_PATH)
        if lstat_optional(ctrl_path) is not None and check_safe_dir_entry(ctrl_path):
            raise ValueError("damaged")
        try:
            ctrl_raw = storage.read_version(ctrl_path, versions)
        except FileNotFoundError:
            validate_workflows_context_dir(vault_root)
            if walk_flat_dir(st_dir, versions, expected_suffix=".json", require_uuid_stem=True, allow_control=True):
                return {"initialized": True, "enabled": False, "proposals": False, "status": "damaged"}
            for folder_rel in CARD_FOLDERS.values():
                if walk_flat_dir(safe_inside_vault(vault_root, folder_rel), versions, expected_suffix=".md", require_uuid_stem=True):
                    return {"initialized": True, "enabled": False, "proposals": False, "status": "damaged"}
            if walk_versions_metadata(safe_inside_vault(vault_root, VERSIONS_DIR), versions):
                return {"initialized": True, "enabled": False, "proposals": False, "status": "damaged"}
            return {"initialized": False, "enabled": True, "proposals": True, "status": "ok"}
        ctrl = parse_json_bytes(ctrl_raw)
        validate_control_dict(ctrl)
    except ValueError as exc:
        return {"initialized": True, "enabled": False, "proposals": False, "status": ("incompatible" if str(exc) == "incompatible" else "damaged")}
    except OSError:
        return {"initialized": True, "enabled": False, "proposals": False, "status": "damaged"}
    return {"initialized": True, "enabled": bool(ctrl["enabled"]), "proposals": bool(ctrl["proposals"]), "status": "ok"}


def read_context_control_status(root: Path, *, use_lock: bool = False) -> dict[str, Any]:
    """Read autonomous context-skills control flags without reading cards or creating files."""
    vault_root = Path(root).resolve()
    if use_lock:
        with storage.vault_lock(vault_root, write=False):
            return _read_context_control_status_unlocked(vault_root)
    return _read_context_control_status_unlocked(vault_root)


def load_context(root: Path, *, now: str | None = None, scope_checker: ScopeChecker | None = None,
                 require_scopes: bool = True, use_lock: bool = False) -> ContextBook:
    """Load ContextBook cleanly without writing anything on empty/read-only vaults."""
    vault_root = Path(root).resolve()
    if use_lock:
        with storage.vault_lock(vault_root, write=False):
            return _load_context_unlocked(vault_root, now=now, scope_checker=scope_checker, require_scopes=require_scopes)
    return _load_context_unlocked(vault_root, now=now, scope_checker=scope_checker, require_scopes=require_scopes)


def check_context_issues(root: Path, *, scope_checker: ScopeChecker | None = None, use_lock: bool = True) -> dict[str, Any]:
    """Return safe, PII/path-free integrity diagnostics for situational context skills."""
    book = load_context(root, scope_checker=scope_checker, require_scopes=(scope_checker is not None), use_lock=use_lock)
    by_code = dict(sorted(book.issue_counts.items()))
    issues = [{"code": code, "count": count} for code, count in by_code.items()]
    kind_counts = Counter(item["kind"] for item in book.items.values())
    status = "incomplete" if not book.complete else ("issues" if issues else "ok")
    return {
        "status": status, "complete": book.complete, "unreadable": bool(book.unreadable),
        "counts": {"total": sum(by_code.values()), "skills": kind_counts["context_skill"],
                   "bindings": kind_counts["context_binding"], "proposals": kind_counts["context_proposal"], "byCode": by_code},
        "issues": issues,
    }
