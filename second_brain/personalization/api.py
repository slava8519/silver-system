"""Public personalization boundary."""
from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Iterable, Mapping

from ..core import storage
from .model import KEYS as KEYS, VALUES as VALUES
from .model import (
    EGRESS_MODES as EGRESS_MODES,
    OPTIONAL,
    RULE,
    SCHEDULE_JOBS as SCHEDULE_JOBS,
    SCHEDULE_POLICY_PATH as SCHEDULE_POLICY_PATH,
    TOOLS,
    Row,
    context,
    digest,
    fields,
    validate_id,
    validate_rule,
    validate_schedule_policy as _validate_schedule_policy,
)
from .owner import simulate, view
from .repository import (
    FOLDERS,
    Book,
    load,
    parse_schedule_policy_bytes as _parse_schedule_policy_bytes,
    read_control,
    read_schedule_policy as _read_schedule_policy,
    write_schedule_policy as _write_schedule_policy,
)
from .selection import empty, resolve, validate_query
from .transitions import create, fresh, prune, reconcile, same_slot, valid


def check(root: Path) -> list[str]:
    with storage.vault_lock(root, write=False):
        if not any((root / p).exists() or (root / p).is_symlink() for p in FOLDERS):
            return []
        return sorted(load(root).issues)


def owner_view(root: Path) -> Row:
    with storage.vault_lock(root, write=False):
        return view(load(root))


def owner_preview(root: Path, payload: Row) -> Row:
    with storage.vault_lock(root, write=False):
        return simulate(load(root), payload)


def owner_apply(root: Path, payload: Row, revision: str) -> Row:
    with storage.write_lock(root):
        book = load(root)
        if revision != book.revision():
            raise ValueError("stale_revision")
        result = simulate(book, payload)
        if result["status"] != "duplicate":
            book.publish()
        return {k: v for k, v in result.items() if k in ("id", "status", "count")} | {"revision": book.revision()}


def _proposal(data: Row, write: bool) -> Row:
    required = RULE | {"audience"} | ({"revision", "request_id"} if write else set())
    fields(data, required, OPTIONAL | {"without_personalization"})
    if data["audience"] != "owner" or type(data.get("without_personalization", False)) is not bool:
        raise ValueError("invalid_fields")
    if write:
        validate_id(data["request_id"])
        if not isinstance(data["revision"], str) or not re.fullmatch("[a-f0-9]{64}", data["revision"]):
            raise ValueError("invalid_fields")
    rule = {k: v for k, v in data.items() if k in RULE | OPTIONAL}
    validate_rule(rule, basic=True)
    return rule


def _receipt(book: Book, identifier: str, fingerprint: str | None = None) -> Row:
    gone = book.control["gone"].get(identifier)
    if gone and fresh(book, gone):
        return {"status": "gone"}
    row = book.control["receipts"].get(identifier)
    if row:
        if fingerprint and row["fingerprint"] != fingerprint:
            raise ValueError("conflict")
        return dict(status="proposed", id=row["id"], revision=row["revision"], request_id=identifier)
    return {"status": "missing"}


def _preview(book: Book, rule: Row) -> Row:
    valid(book, rule)
    current = resolve(book, context(rule))
    if any(entry["key"] == rule["key"] for entry in current["omitted"]):
        raise ValueError("conflict")
    revision = digest([book.revision(), rule])
    matches = [v for v in current["selected"] if v["key"] == rule["key"]]
    return dict(status="preview", rule=rule, revision=revision, current=matches,
                change="replace" if same_slot(book, rule, ("active", "paused")) else "add")


def _disabled(root: Path, action: str) -> bool:
    ctrl = read_control(root, storage.previous_versions(root))
    if not ctrl["generation"]:
        for folder in FOLDERS:
            base = storage.inside_vault(root, folder)
            if base.exists() and any(not p.name.startswith(".") for p in base.iterdir()):
                raise ValueError("damaged")
    return not ctrl["enabled"] or action != "resolve" and not ctrl["proposals"]


def read(root: Path, payload: Row, *, available_tools: Iterable[str] = TOOLS.values()) -> Row:
    if not isinstance(payload, dict):
        raise ValueError("invalid_fields")
    data = dict(payload)
    action = data.pop("action", None)
    if action == "resolve":
        validate_query(data)
        if data["audience"] != "owner" or data.get("without_personalization"):
            return empty("disabled")
    elif action == "receipt":
        fields(data, {"request_id"})
        validate_id(data["request_id"])
    elif action == "preview":
        rule = _proposal(data, False)
        if data.get("without_personalization"):
            return {"status": "disabled"}
    else:
        raise ValueError("invalid_fields")
    with storage.vault_lock(root, write=False):
        try:
            if _disabled(root, action):
                return empty("disabled") if action == "resolve" else {"status": "disabled"}
        except (ValueError, KeyError, TypeError, OSError, AttributeError, RecursionError):
            return empty("partial")
        scopes = action == "preview" or "project_id" in data or "direction_id" in data
        book = load(root, scopes=scopes)
        if book.fatal:
            return empty("partial")
        if action == "receipt":
            return _receipt(book, data["request_id"])
        if action == "preview":
            return _preview(book, rule)
        return resolve(book, data, available_tools)


def propose(root: Path, payload: Row, channel: str = "mcp") -> Row:
    if not isinstance(payload, dict) or payload.get("action") != "propose" or channel not in ("mcp", "cli"):
        raise ValueError("invalid_fields")
    data = dict(payload)
    del data["action"]
    rule = _proposal(data, True)
    if data.get("without_personalization"):
        return {"status": "disabled"}
    with storage.vault_lock(root, write=False):
        try:
            if _disabled(root, "propose"):
                return {"status": "disabled"}
        except (ValueError, KeyError, TypeError, OSError, AttributeError, RecursionError):
            raise ValueError("damaged") from None
    with storage.write_lock(root):
        book = load(root)
        if book.fatal:
            raise ValueError("damaged")
        if not book.control["enabled"] or not book.control["proposals"]:
            return {"status": "disabled"}
        identifier = data["request_id"]
        fingerprint = digest(data)
        receipt = _receipt(book, identifier, fingerprint)
        if receipt["status"] != "missing":
            return receipt
        if data["revision"] != _preview(book, rule)["revision"]:
            raise ValueError("stale_revision")
        prune(book)
        reconcile(book)
        matching = [i for i in same_slot(book, rule, ("proposed",)) if i["origin"] == "agent_proposal"
                    and i["rule"] == rule]
        if len(book.control["receipts"]) >= 10000:
            raise ValueError("queue_full")
        if matching:
            item = matching[0]
        else:
            if sum(book.status(i) == "proposed" and i["origin"] == "agent_proposal"
                   for i in book.items.values()) >= 20:
                raise ValueError("queue_full")
            item = create(book, rule, "agent_proposal", "proposed", channel=channel, request_id=identifier)
        book.control["receipts"][identifier] = dict(id=item["id"], revision=book.revisions[item["id"]],
                                                     fingerprint=fingerprint)
        book.publish()
        return _receipt(book, identifier)


def validate_schedule_policy(data: Mapping[str, Any], *, strict_egress: bool = True) -> Row:
    """Validate and normalize a schedule policy dictionary."""
    return _validate_schedule_policy(data, strict_egress=strict_egress)


def validate_schedule_policy_bytes(raw: bytes, *, strict_egress: bool = True) -> Row:
    """Parse and validate raw Settings/Schedule.md bytes."""
    return _parse_schedule_policy_bytes(raw, strict_egress=strict_egress)


def read_schedule_policy(root: Path | str, *, strict: bool = False) -> Row:
    """Read Settings/Schedule.md under read lock, defaulting to fail-closed local_only."""
    vault_root = Path(root).expanduser().resolve()
    with storage.vault_lock(vault_root, write=False):
        return _read_schedule_policy(vault_root, strict=strict)


def write_schedule_policy(
    root: Path | str,
    data: Mapping[str, Any],
    *,
    expected_revision: str | None = None,
) -> Row:
    """Validate and atomically write Settings/Schedule.md (owner-gated)."""
    vault_root = Path(root).expanduser().resolve()
    return _write_schedule_policy(vault_root, data, expected_revision=expected_revision)
