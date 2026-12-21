"""A short-lived, lock-scoped view of one vault. No process or disk cache."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
import json
import os
from pathlib import Path
import stat
from typing import Any, Mapping
import uuid

from ..core import state_store, storage
from .context_repo import CONTEXT_STATE_DIR, CONTEXT_WORKFLOW_DIR, is_context_rel_path
from .model import (
    CONTRACT,
    DIRECTORY,
    SCHEDULE_POLICY_PATH,
    Catalogue,
    Row,
    catalogue,
    default_schedule_policy,
    digest,
    fields,
    now_utc,
    slot,
    utc,
    validate_id,
    validate_rule,
    validate_schedule_policy,
)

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


def _is_context_subtree(root: Path, path: Path) -> bool:
    try:
        rel = path.relative_to(root)
    except ValueError:
        return False
    return is_context_rel_path(rel)


def _collect(book: Book, versions: storage.PreviousVersions) -> None:
    for ctx_rel in (CONTEXT_WORKFLOW_DIR, CONTEXT_STATE_DIR):
        ctx_path = storage.inside_vault(book.root, ctx_rel)
        if os.path.lexists(ctx_path):
            ctx_info = ctx_path.lstat()
            if stat.S_ISLNK(ctx_info.st_mode) or not stat.S_ISDIR(ctx_info.st_mode):
                raise ValueError("unexpected_file")
    filtered_versions = {p: v for p, v in versions.items() if not _is_context_subtree(book.root, p)}
    for folder in FOLDERS:
        base = storage.inside_vault(book.root, folder)
        non_context: list[Path] = []
        if os.path.lexists(base):
            base_info = base.lstat()
            if stat.S_ISLNK(base_info.st_mode) or not stat.S_ISDIR(base_info.st_mode):
                raise ValueError("unexpected_file")
            for p in base.iterdir():
                if _is_context_subtree(book.root, p):
                    p_info = p.lstat()
                    if stat.S_ISLNK(p_info.st_mode) or not stat.S_ISDIR(p_info.st_mode):
                        raise ValueError("unexpected_file")
                else:
                    non_context.append(p)
        for path in storage.visible_paths(non_context, filtered_versions, (base,)):
            if path.name.startswith("."):
                continue
            info = None if path in filtered_versions else path.lstat()
            if (path.parent != base or path.suffix != (".json" if folder == STATE else ".md")
                    or info and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1) or not info and path.is_symlink()):
                raise ValueError("unexpected_file")
            book.raw[path] = storage.read_version(path, filtered_versions)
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


def _strip_yaml_comment(text: str) -> str:
    in_quote: str | None = None
    escaped = False
    for idx, ch in enumerate(text):
        if escaped:
            escaped = False
            continue
        if in_quote == '"' and ch == "\\":
            escaped = True
            continue
        if ch in ('"', "'"):
            if in_quote is None:
                in_quote = ch
            elif in_quote == ch:
                in_quote = None
        elif ch == "#" and in_quote is None and (idx == 0 or text[idx - 1].isspace()):
            return text[:idx].rstrip()
    return text.rstrip()


def _parse_yaml_scalar(raw_val: str) -> Any:
    val = _strip_yaml_comment(raw_val.strip())
    if val in ("null", "~", ""):
        return None
    if val == "true":
        return True
    if val == "false":
        return False
    if val.startswith(("{", "[")):
        return json.loads(val)
    if val.isdigit() or (val.startswith("-") and val[1:].isdigit()):
        return int(val)
    return storage.parse_scalar(val)


def _parse_yaml_block(lines: list[tuple[int, str]], start: int, min_indent: int) -> tuple[Any, int]:
    if start >= len(lines):
        return {}, start
    first_indent, first_text = lines[start]
    if first_text.startswith("- ") or first_text == "-":
        items: list[Any] = []
        idx = start
        while idx < len(lines):
            ind, txt = lines[idx]
            if ind != first_indent or not (txt.startswith("- ") or txt == "-"):
                break
            rest = txt[2:].strip() if txt.startswith("- ") else ""
            idx += 1
            items.append(_parse_yaml_scalar(rest) if rest else None)
        return items, idx
    mapping: dict[str, Any] = {}
    idx = start
    while idx < len(lines):
        ind, txt = lines[idx]
        if ind < min_indent or ind != first_indent or txt.startswith("- "):
            break
        key, sep, raw_val = txt.partition(":")
        if not sep:
            raise ValueError("invalid_yaml")
        clean_key = key.strip(" \"'")
        if not clean_key or clean_key in mapping:
            raise ValueError("invalid_yaml")
        val_str = _strip_yaml_comment(raw_val.strip())
        idx += 1
        if val_str:
            mapping[clean_key] = _parse_yaml_scalar(val_str)
        elif idx < len(lines) and lines[idx][0] > ind:
            nested, idx = _parse_yaml_block(lines, idx, ind + 1)
            mapping[clean_key] = nested
        else:
            mapping[clean_key] = [] if clean_key in ("tagged_sources", "opt_in_recipients") else {}
    return mapping, idx


def parse_schedule_policy_bytes(raw: bytes, *, strict_egress: bool = True) -> Row:
    """Parse Settings/Schedule.md YAML frontmatter and validate schema strictly."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("invalid_encoding") from exc
    raw_lines = text.splitlines()
    if not raw_lines or raw_lines[0].strip() != "---":
        raise ValueError("missing_frontmatter")
    end_idx = next((i for i, ln in enumerate(raw_lines[1:], 1) if ln.strip() in ("---", "...")), None)
    if end_idx is None:
        raise ValueError("unclosed_frontmatter")
    parsed_lines: list[tuple[int, str]] = []
    for ln in raw_lines[1:end_idx]:
        stripped = ln.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(ln) - len(ln.lstrip(" "))
        if "\t" in ln[:indent]:
            raise ValueError("invalid_yaml")
        parsed_lines.append((indent, stripped))
    if not parsed_lines:
        raise ValueError("empty_frontmatter")
    parsed, next_idx = _parse_yaml_block(parsed_lines, 0, 0)
    if not isinstance(parsed, dict) or next_idx != len(parsed_lines):
        raise ValueError("invalid_yaml")
    if "schema_version" not in parsed or "type" not in parsed:
        raise ValueError("missing_required_fields")
    return validate_schedule_policy(parsed, strict_egress=strict_egress)


def serialize_schedule_policy(policy: Mapping[str, Any]) -> bytes:
    """Validate and serialize Settings/Schedule.md deterministically."""
    clean = validate_schedule_policy(policy, strict_egress=True)
    order = (
        "schema_version", "type", "policy_version", "egress_mode", "timezone",
        "allow_general_inbox", "tagged_sources", "opt_in_recipients", "jobs",
    )
    header = "\n".join(f"{key}: {json.dumps(clean[key], ensure_ascii=False)}" for key in order)
    body = "# Политика расписания и передачи данных\n"
    return f"---\n{header}\n---\n{body}".encode("utf-8")


def read_schedule_policy(root: Path, *, strict: bool = False) -> Row:
    """Read Settings/Schedule.md or return fail-closed local_only defaults when absent."""
    path = storage.inside_vault(root, SCHEDULE_POLICY_PATH)
    if not path.exists() and not path.is_symlink():
        return {**default_schedule_policy(), "exists": False, "path": SCHEDULE_POLICY_PATH, "revision": None}
    if path.is_symlink() or not path.is_file():
        if strict:
            raise ValueError("invalid_schedule_policy")
        return {**default_schedule_policy(), "exists": False, "path": SCHEDULE_POLICY_PATH, "revision": None, "valid": False}
    raw = path.read_bytes()
    rev = digest(raw)
    try:
        parsed = parse_schedule_policy_bytes(raw, strict_egress=strict)
    except ValueError:
        if strict:
            raise
        return {**default_schedule_policy(), "exists": True, "path": SCHEDULE_POLICY_PATH, "revision": rev, "valid": False}
    return {**parsed, "exists": True, "path": SCHEDULE_POLICY_PATH, "revision": rev}


def write_schedule_policy(
    root: Path, data: Mapping[str, Any], *, expected_revision: str | None = None,
) -> Row:
    """Atomically write validated Settings/Schedule.md under vault write_lock."""
    with storage.write_lock(root):
        path = storage.inside_vault(root, SCHEDULE_POLICY_PATH)
        if path.is_symlink():
            raise ValueError("invalid_schedule_policy")
        before = path.read_bytes() if path.exists() else None
        cur_rev = digest(before) if before is not None else None
        if expected_revision is not None and expected_revision != cur_rev:
            raise storage.ConflictError("stale_revision")
        merged = dict(data)
        if before is not None and "policy_version" not in merged:
            try:
                cur_pol = parse_schedule_policy_bytes(before, strict_egress=False)
                merged["policy_version"] = int(cur_pol["policy_version"]) + 1
            except ValueError:
                merged["policy_version"] = 1
        after = serialize_schedule_policy(merged)
        if before != after:
            path.parent.mkdir(parents=True, exist_ok=True)
            storage.replace_bytes(path, before, after)
        return {
            **parse_schedule_policy_bytes(after, strict_egress=True),
            "exists": True,
            "path": SCHEDULE_POLICY_PATH,
            "revision": digest(after),
        }
