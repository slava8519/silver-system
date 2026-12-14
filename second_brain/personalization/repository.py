"""A short-lived, lock-scoped view of one vault. No process or disk cache."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
import json
from pathlib import Path
from typing import Any
import stat
import uuid

from ..core import state_store, storage
from .model import (CONTRACT, DIRECTORY, Catalogue, Row, catalogue, digest, fields, now_utc,
                    slot, utc, validate_id, validate_rule)

STATE = "Settings/State/preferences"
CONTROL = STATE + "/control.json"
FOLDERS = ("Settings/Preferences", "Settings/Glossary", "Settings/Workflows", STATE)
STATES = ("proposed", "active", "paused", "superseded", "rejected", "revoked")
BASE = {"id", "kind", "schema_version"}
MODES = {"enabled", "proposals", "learning"}


def defaults() -> Row:
    return dict(enabled=False, proposals=False, learning=False, generation="", members={}, receipts={},
                gone={}, signals=[], cleaned_at=None)


def card_path(root: Path, identifier: str, rule: Row) -> Path:
    return root / "Settings" / DIRECTORY.get(rule["operation"], "Preferences") / (identifier + ".md")


def card_bytes(item: Row) -> bytes:
    rule = item["rule"]
    header = dict(type="preference", schema_version=1, id=item["id"], audience="owner",
                  valid_from=item["created_at"], **rule)
    title = rule.get("term", rule["key"])
    data = "\n".join(f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in header.items())
    body = " → ".join(rule.get("steps", []))
    return (f"---\n{data}\n---\n# {storage.markdown_label(title)}\n\n"
            f"{storage.markdown_label(rule['value'])}\n" + (f"\n{body}\n" if body else "")).encode()


def edited_fields(raw: bytes) -> Row | None:
    try:
        lines = raw.decode().splitlines()
        header: Row = {}
        for line in lines[1:lines.index("---", 1)]:
            k, _, v = line.partition(":")
            if k not in BASE | {"type", "audience", "valid_from"}:
                if k in header:
                    return None
                header[k] = json.loads(v) if k == "steps" else storage.parse_scalar(v)
        validate_rule(header)
        return header
    except (ValueError, TypeError):
        return None


def _validate_control(control: Row) -> None:
    fields(control, BASE | defaults().keys() | {"seal"})
    if control["seal"] != digest({k: v for k, v in control.items() if k not in BASE | {"seal"}}):
        raise ValueError("control")
    validate_id(control["generation"])
    if any(type(control[k]) is not bool for k in MODES):
        raise ValueError("mode")
    if control["cleaned_at"] is not None:
        utc(control["cleaned_at"])
    if any(not isinstance(control[key], dict) for key in ("members", "receipts", "gone")):
        raise ValueError("control")
    for identifier, fingerprint in control["members"].items():
        validate_id(identifier)
        if not isinstance(fingerprint, str) or len(fingerprint) != 64:
            raise ValueError("digest")
    for identifier, receipt in control["receipts"].items():
        validate_id(identifier)
        fields(receipt, {"id", "revision", "fingerprint"})
        if receipt["id"] not in control["members"]:
            raise ValueError("receipt")
    for identifier, at in control["gone"].items():
        validate_id(identifier)
        utc(at)
    if not isinstance(control["signals"], list):
        raise ValueError("signals")
    for signal in control["signals"]:
        fields(signal, {"rule", "task_id", "event_id", "at", "direction_id"})
        validate_rule(signal["rule"], basic=True)
        validate_id(signal["event_id"])
        validate_id(signal["task_id"])
        utc(signal["at"])


def _validate_item(item: Row) -> None:
    fields(item, BASE | {"rule", "direction_id", "status", "created_at", "origin", "channel",
                         "events", "digest", "replaces"}, {"approved_at", "approved_via", "approved_digest",
                                                          "contract", "signal_count", "derived_from", "reviewed_digest"})
    validate_id(item["id"])
    validate_rule(item["rule"])
    utc(item["created_at"])
    if (item["origin"] not in ("owner_entry", "feedback", "agent_proposal")
            or item["channel"] not in ("mcp", "cli", "owner_web") or item["status"] not in STATES):
        raise ValueError("metadata")
    if "approved_at" in item:
        utc(item["approved_at"])
    if item["status"] in ("paused", "active"):
        if "approved_at" not in item:
            raise ValueError("approval")
        if item["approved_via"] != "owner_web" or item["approved_digest"] != item["digest"]:
            raise ValueError("approval")
    for key in ("replaces", "derived_from"):
        if item.get(key) is not None:
            validate_id(item[key])
    if not isinstance(item["events"], list) or not item["events"]:
        raise ValueError("history")
    for event in item["events"]:
        fields(event, {"action", "at"}, {"request_id"})
        utc(event["at"])
        if "request_id" in event:
            validate_id(event["request_id"])


def _parse(root: Path, path: Path, raw: bytes) -> Row:
    data = dict(state_store.parse_state(root, path, raw, expected_kind="preference", expected_id=path.stem))
    if type(data["schema_version"]) is not int:
        raise ValueError("invalid_schema")
    return data


def read_control(root: Path, versions: storage.PreviousVersions) -> Row:
    path = storage.inside_vault(root, CONTROL)
    try:
        info = path.lstat()
    except FileNotFoundError:
        if path not in versions:
            return defaults()
    else:
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("control")
    try:
        raw = storage.read_version(path, versions)
    except FileNotFoundError:
        return defaults()
    control = _parse(root, path, raw)
    _validate_control(control)
    return control


@dataclass
class Book:
    root: Path
    control: Row
    catalog: Catalogue
    now: str
    items: dict[str, Row] = field(default_factory=dict)
    raw: dict[Path, bytes] = field(default_factory=dict)
    revisions: dict[str, str] = field(default_factory=dict)
    review: set[str] = field(default_factory=set)
    issues: set[str] = field(default_factory=set)
    changes: dict[Path, bytes | None] = field(default_factory=dict)
    fatal: bool = False

    def revision(self) -> str:
        # Cover the generation, external edits and current ID bindings, including empty slots.
        now = utc(self.now)
        elapsed = sorted(key for key, i in self.items.items() if self.status(i) == "expired"
                         or i.get("approved_at") and utc(i["approved_at"]) > now)
        expired_signals = [s["event_id"] for s in self.control["signals"] if utc(s["at"]) <= now - timedelta(days=30)]
        return digest([str(self.root), self.control["generation"], elapsed, expired_signals,
                       self.revisions, self.catalog.directions,
                       self.catalog.projects, sorted(self.catalog.ambiguous)])

    def status(self, item: Row) -> str:
        state = str(item["status"])
        if state in ("active", "paused", "proposed"):
            if item["id"] in self.review:
                return "needs_review"
            end = item["rule"].get("valid_until")
            if end and utc(end) <= utc(self.now):
                return "expired"
        return state

    def note(self, item: Row, *, new: bool = False) -> None:
        identifier = item["id"]
        path = card_path(self.root, identifier, item["rule"])
        if new:
            if identifier in self.items or path in self.raw:
                raise ValueError("duplicate")
            self.changes[path] = card_bytes(item)
            item["digest"] = digest(self.changes[path])
            if "approved_at" in item:
                item["approved_digest"] = item["digest"]
        content = self.changes.get(path, self.raw.get(path))
        data = state_store.serialize("preference", identifier, item)
        self.changes[self.root / STATE / (identifier + ".json")] = data
        self.control["members"][identifier] = digest(data)
        self.items[identifier] = item
        self.revisions[identifier] = state_store.effective_revision(
            self.root, "preference", identifier, digest(content), state_bytes=data)

    def remove(self, identifier: str) -> None:
        item = self.items.pop(identifier)
        self.changes[card_path(self.root, identifier, item["rule"])] = None
        self.changes[self.root / STATE / (identifier + ".json")] = None
        del self.control["members"][identifier]
        del self.revisions[identifier]
        self.review.discard(identifier)

    def publish(self) -> None:
        if self.fatal:
            raise ValueError("damaged")
        control = {k: v for k, v in self.control.items() if k not in BASE | {"seal"}}
        self.control["generation"] = control["generation"] = str(uuid.uuid4())
        self.changes[self.root / CONTROL] = state_store.serialize("preference", "control", dict(control, seal=digest(control)))
        updates: list[tuple[Any, ...]] = []
        for path, after in self.changes.items():
            safe = storage.inside_vault(self.root, path.relative_to(self.root))
            before = self.raw.get(path)
            if before != after:
                updates.append((safe, before, after))
        storage.publish_transaction(self.root, updates)


def _validate_links(book: Book) -> None:
    groups: dict[tuple[str, ...], list[Row]] = {}
    seen: set[str] = set()
    for identifier, item in book.items.items():
        chain: set[str] = set()
        current = identifier
        while current and current not in seen:
            if current in chain or current not in book.items:
                book.issues.add("invalid_replacement")
                book.fatal = True
                break
            chain.add(current)
            current = book.items[current]["replaces"]
        seen.update(chain)
        if item.get("derived_from") and item["derived_from"] not in book.items:
            book.fatal = True
            book.issues.add("invalid_replacement")
        if item["status"] not in ("proposed", "active", "paused"):
            continue
        try:
            if item["rule"]["scope"] != "vault" and book.catalog.binding(item["rule"]) != item["direction_id"]:
                raise ValueError("invalid_scope")
        except ValueError:
            book.review.add(identifier)
            book.issues.add("invalid_scope")
        if item["rule"]["operation"] == "workflow" and item.get("contract") != CONTRACT:
            book.issues.add("incompatible")
            book.review.add(identifier)
        if book.status(item) == "active":
            groups.setdefault(slot(item["rule"]), []).append(item)
    for group in groups.values():
        if len(group) > 1:
            if len({(i["rule"]["value"], tuple(i["rule"].get("steps", []))) for i in group}) == 1:
                book.issues.add("duplicate")
            else:
                book.issues.add("conflict")
                book.review.update(i["id"] for i in group)


def _collect(book: Book, versions: storage.PreviousVersions) -> None:
    for folder in FOLDERS:
        base = storage.inside_vault(book.root, folder)
        paths = base.iterdir() if base.exists() else iter(())
        for path in storage.visible_paths(paths, versions, (base,)):
            if path.name.startswith("."):
                continue
            info = None if path in versions else path.lstat()
            if (path.parent != base or path.suffix != (".json" if folder == STATE else ".md")
                    or info and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1) or not info and path.is_symlink()):
                raise ValueError("unexpected_file")
            book.raw[path] = storage.read_version(path, versions)
    if book.raw and book.root / CONTROL not in book.raw:
        book.issues.add("missing_control")
        book.fatal = True
        return
    if not book.raw:
        return
    expected = {book.root / CONTROL}
    if _parse(book.root, book.root / CONTROL, book.raw[book.root / CONTROL]) != book.control:
        raise ValueError("control_changed")
    for identifier, fingerprint in book.control["members"].items():
        state = book.root / STATE / (identifier + ".json")
        if state not in book.raw:
            book.issues.add("missing_state")
            book.fatal = True
            continue
        raw = book.raw[state]
        item = _parse(book.root, state, raw)
        _validate_item(item)
        if digest(raw) != fingerprint:
            book.issues.add("changed_state")
            book.fatal = True
        path = card_path(book.root, identifier, item["rule"])
        expected.update((state, path))
        content = book.raw.get(path)
        md_digest = digest(content)
        historical = item["status"] in ("superseded", "rejected", "revoked")
        expected_digest = item.get("reviewed_digest", item["digest"]) if historical else item["digest"]
        if content is None or md_digest != expected_digest:
            book.review.add(identifier)
            book.issues.add("missing_card" if content is None else "changed_card")
        book.items[identifier] = item
        book.revisions[identifier] = state_store.effective_revision(
            book.root, "preference", identifier, md_digest, state_bytes=raw)
    if book.raw.keys() - expected:
        book.fatal = True
        book.issues.add("unpaired")
    _validate_links(book)


def load(root: Path, *, scopes: bool = True) -> Book:
    book = Book(root, defaults(), Catalogue(), now_utc())
    try:
        versions = storage.previous_versions(root)
        book.control = read_control(root, versions)
        if scopes:
            book.catalog = catalogue(root, versions)
        _collect(book, versions)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        book.fatal = True
        book.issues.add("damaged")
    return book
