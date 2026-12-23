"""Lightweight selection-path ContextBook loader skipping Proposals/*.md, old Versions, and unrelated Skills/*.md."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from ..core import storage
from .context_cards import parse_context_card
from .context_model import RECORD_KINDS, context_now_utc, parse_strict_utc
from .context_repo import (
    CARD_FOLDERS,
    CONTEXT_CONTROL_PATH,
    CONTEXT_STATE_DIR,
    VERSIONS_DIR,
    ContextBook,
    ScopeChecker,
    apply_control_bytes,
    has_context_presence,
    mark_load_error,
    read_bytes_fast,
    safe_inside_vault,
    validate_state_member,
    validate_workflows_context_dir,
    verify_card_bytes,
    walk_flat_dir,
    walk_versions_metadata,
)
from .context_schemas import default_context_control


def _check_member_version_paths(
    rec_ver_dir: Path,
    book: ContextBook,
    rec_id: str,
    item: Mapping[str, Any],
    visible_versions: set[Path],
    expected_versions: set[Path],
) -> None:
    saw_missing = False
    for entry in item["versions"]:
        vp = rec_ver_dir / f"{int(entry['version'])}.md"
        if entry.get("unavailable"):
            if vp in visible_versions:
                book.add_issue("context.unpaired")
            continue
        expected_versions.add(vp)
        if vp not in visible_versions:
            book.add_issue("context.invalid_version")
            saw_missing = True
            book.review.add(rec_id)
    if item["versions"][-1].get("digest") != item["approvedDigest"]:
        if not saw_missing:
            book.add_issue("context.invalid_version")
        book.review.add(rec_id)


def _verify_selection_members(
    book: ContextBook,
    visible_cards: dict[str, set[Path]],
    visible_versions: set[Path],
    states_raw: dict[Path, bytes],
    ver_dir: Path,
    st_dir: Path,
    ctrl_path: Path,
    versions: storage.PreviousVersions,
) -> None:
    root = book.root
    card_dirs = {kind: root / folder_rel for kind, folder_rel in CARD_FOLDERS.items()}
    expected_cards: dict[str, set[Path]] = {kind: set() for kind in RECORD_KINDS}
    expected_states: set[Path] = {ctrl_path}
    expected_versions: set[Path] = set()
    latest_snapshots: dict[str, dict[str, Any]] = {}

    for rec_id, expected_fp in book.control["members"].items():
        sp = st_dir / f"{rec_id}.json"
        expected_states.add(sp)
        item = validate_state_member(book, rec_id, expected_fp, states_raw.get(sp))
        if item is None:
            continue
        kind = item["kind"]
        if kind in ("context_skill", "context_binding"):
            _check_member_version_paths(ver_dir / rec_id, book, rec_id, item, visible_versions, expected_versions)
        cp = card_dirs[kind] / f"{rec_id}.md"
        expected_cards[kind].add(cp)

        if kind != "context_binding" or item["status"] != "active":
            if cp not in visible_cards[kind]:
                book.add_issue("context.missing_pair")
                book.review.add(rec_id)
            continue

        if cp not in visible_cards[kind]:
            book.add_issue("context.missing_pair")
            book.review.add(rec_id)
            vp = ver_dir / rec_id / f"{int(item['version'])}.md"
            if vp in visible_versions:
                snap_raw = read_bytes_fast(vp, versions)
                book.raw[vp] = snap_raw
                try:
                    latest_snapshots[rec_id] = parse_context_card(
                        snap_raw, expected_kind=kind, expected_id=rec_id, expected_version=int(item["version"]),
                    )
                except ValueError:
                    pass
            continue

        md_raw = read_bytes_fast(cp, versions)
        book.raw[cp] = md_raw
        if verify_card_bytes(book, rec_id, item, md_raw) is None:
            vp = ver_dir / rec_id / f"{int(item['version'])}.md"
            if vp in visible_versions:
                snap_raw = read_bytes_fast(vp, versions)
                book.raw[vp] = snap_raw
                try:
                    latest_snapshots[rec_id] = parse_context_card(
                        snap_raw, expected_kind=kind, expected_id=rec_id, expected_version=int(item["version"]),
                    )
                except ValueError:
                    pass

    for kind, found_paths in visible_cards.items():
        for _ in sorted(found_paths - expected_cards[kind]):
            book.add_issue("context.unpaired")
    for _ in sorted(states_raw.keys() - expected_states):
        book.add_issue("context.unpaired")
        book.fatal = True
    for _ in sorted(visible_versions - expected_versions):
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


def _load_selection_unlocked(
    root: Path,
    *,
    now: str | None = None,
    scope_checker: ScopeChecker | None = None,
) -> ContextBook:
    effective_now = now if now is not None else context_now_utc()
    parse_strict_utc(effective_now)
    book = ContextBook(
        root=root,
        control=default_context_control(),
        now=effective_now,
        initialized=False,
        lazy_selection=True,
        scope_checker=scope_checker,
    )
    try:
        versions = storage.previous_versions(root)
    except (OSError, ValueError) as exc:
        mark_load_error(book, exc)
        book.complete = False
        return book
    book.pending_versions = versions
    if not has_context_presence(root, versions):
        return book
    book.initialized = True
    try:
        validate_workflows_context_dir(root)
        visible_cards: dict[str, set[Path]] = {
            kind: set(
                walk_flat_dir(
                    safe_inside_vault(root, folder_rel),
                    versions,
                    expected_suffix=".md",
                    require_uuid_stem=True,
                )
            )
            for kind, folder_rel in CARD_FOLDERS.items()
        }
        ver_dir = safe_inside_vault(root, VERSIONS_DIR)
        visible_versions = walk_versions_metadata(ver_dir, versions)
        st_dir = safe_inside_vault(root, CONTEXT_STATE_DIR)
        states_raw: dict[Path, bytes] = {}
        for p in walk_flat_dir(st_dir, versions, expected_suffix=".json", require_uuid_stem=True, allow_control=True):
            raw_bytes = read_bytes_fast(p, versions)
            states_raw[p] = raw_bytes
            book.raw[p] = raw_bytes
        if not states_raw and not visible_versions and not any(visible_cards.values()):
            book.initialized = False
            return book
        ctrl_path = safe_inside_vault(root, CONTEXT_CONTROL_PATH)
        if not apply_control_bytes(book, states_raw.get(ctrl_path)):
            return book
        _verify_selection_members(book, visible_cards, visible_versions, states_raw, ver_dir, st_dir, ctrl_path, versions)
    except (OSError, ValueError) as exc:
        mark_load_error(book, exc)
        return book
    return book


def load_context_selection_book(
    root: Path,
    *,
    now: str | None = None,
    scope_checker: ScopeChecker | None = None,
    use_lock: bool = False,
) -> ContextBook:
    """Load ContextBook for selection queries without reading Proposals/*.md, old Versions, or unrelated Skills/*.md."""
    vault_root = Path(root).resolve()
    if use_lock:
        with storage.vault_lock(vault_root, write=False):
            return _load_selection_unlocked(vault_root, now=now, scope_checker=scope_checker)
    return _load_selection_unlocked(vault_root, now=now, scope_checker=scope_checker)
