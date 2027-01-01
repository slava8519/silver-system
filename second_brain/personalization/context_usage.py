"""Lightweight non-sealed runtime usage telemetry and 60-day dead skills audit."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..core import storage
from .context_model import context_now_utc, parse_strict_utc, validate_uuidv4
from .context_repo import ContextBook
from .context_stage import approved_snapshot_card
from .repo_fs import lstat_optional

CONTEXT_USAGE_PATH = "Settings/State/preferences/context_usage.json"
DEAD_SKILL_DAYS = 60
_USAGE_SCHEMA_VERSION = 1


def read_context_usage(root: Path) -> dict[str, dict[str, Any]]:
    """Read non-sealed skill usage telemetry without writing or failing on missing/corrupt files."""
    try:
        path = storage.inside_vault(Path(root).resolve(), CONTEXT_USAGE_PATH)
        info = lstat_optional(path)
        if info is None or path.is_symlink() or not path.is_file():
            return {}
        data = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or not isinstance(data.get("skills"), dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for raw_id, entry in data["skills"].items():
        if not isinstance(raw_id, str) or not isinstance(entry, dict):
            continue
        try:
            sid = validate_uuidv4(raw_id)
        except ValueError:
            continue
        last_at = entry.get("lastTriggeredAt")
        clean_last: str | None = None
        if isinstance(last_at, str):
            try:
                parse_strict_utc(last_at)
                clean_last = last_at
            except ValueError:
                clean_last = None
        raw_count = entry.get("triggerCount", 0)
        count = raw_count if type(raw_count) is int and raw_count >= 0 else 0
        out[sid] = {"lastTriggeredAt": clean_last, "triggerCount": count}
    return out


def record_skill_triggers(
    root: Path,
    skill_ids: Sequence[str],
    *,
    now: str | None = None,
) -> None:
    """Best-effort atomic update of lastTriggeredAt & triggerCount outside context/ seals."""
    clean_ids: list[str] = []
    seen: set[str] = set()
    for raw in skill_ids:
        if not isinstance(raw, str):
            continue
        try:
            sid = validate_uuidv4(raw)
        except ValueError:
            continue
        if sid not in seen:
            seen.add(sid)
            clean_ids.append(sid)
    if not clean_ids:
        return
    try:
        vault_root = Path(root).resolve()
        ts = now if now is not None else context_now_utc()
        parse_strict_utc(ts)
        path = storage.inside_vault(vault_root, CONTEXT_USAGE_PATH)
        if path.is_symlink():
            return
        parent = path.parent
        if parent.is_symlink():
            return
        parent.mkdir(parents=True, exist_ok=True)
        current = read_context_usage(vault_root)
        for sid in clean_ids:
            row = current.get(sid) or {"lastTriggeredAt": None, "triggerCount": 0}
            current[sid] = {
                "lastTriggeredAt": ts,
                "triggerCount": int(row.get("triggerCount", 0)) + 1,
            }
        payload = {
            "schema_version": _USAGE_SCHEMA_VERSION,
            "skills": dict(sorted(current.items())),
        }
        raw_bytes = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
        with storage.staged_write(path, raw_bytes) as tmp_path:
            os.replace(tmp_path, path)
    except (OSError, ValueError):
        return


def compute_dead_skills(
    book: ContextBook,
    usage: Mapping[str, Mapping[str, Any]],
    *,
    now: str | None = None,
    threshold_days: int = DEAD_SKILL_DAYS,
) -> list[dict[str, Any]]:
    """Return active skills with zero triggers for at least threshold_days (read-only audit)."""
    if not book.initialized or book.fatal:
        return []
    now_iso = now if now is not None else book.now
    now_dt = parse_strict_utc(now_iso)
    dead: list[dict[str, Any]] = []
    for rec_id, item in book.items.items():
        if item.get("kind") != "context_skill" or book.status(item) != "active":
            continue
        card = book.cards.get(rec_id) or approved_snapshot_card(book, item)
        title = str(card.get("title") or "") if isinstance(card, Mapping) else ""
        u_row = usage.get(rec_id) if isinstance(usage, Mapping) else None
        raw_last = u_row.get("lastTriggeredAt") if isinstance(u_row, Mapping) else None
        last_trig: str | None = None
        if isinstance(raw_last, str):
            try:
                parse_strict_utc(raw_last)
                last_trig = raw_last
            except ValueError:
                last_trig = None
        approved_at = item.get("approvedAt")
        ref_iso = last_trig or (approved_at if isinstance(approved_at, str) else item.get("createdAt"))
        if not isinstance(ref_iso, str):
            continue
        try:
            ref_dt = parse_strict_utc(ref_iso)
        except ValueError:
            continue
        days_since = max(0, int((now_dt - ref_dt).total_seconds() // 86400))
        if days_since >= threshold_days:
            dead.append({
                "id": rec_id,
                "title": title,
                "lastTriggeredAt": last_trig,
                "approvedAt": approved_at if isinstance(approved_at, str) else None,
                "daysSinceLastUse": days_since,
            })
    dead.sort(key=lambda row: (-int(row["daysSinceLastUse"]), str(row["id"])))
    return dead


def count_legacy_spec_skills(book: ContextBook) -> int:
    """Count active context_skill records without specVersion == 'skill-spec/v2'."""
    if not book.initialized or book.fatal:
        return 0
    count = 0
    for rec_id, item in book.items.items():
        if item.get("kind") != "context_skill" or book.status(item) != "active":
            continue
        card = book.cards.get(rec_id) or approved_snapshot_card(book, item)
        if not isinstance(card, Mapping) or card.get("specVersion") != "skill-spec/v2":
            count += 1
    return count
