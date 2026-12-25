"""Data model, constants, NFKC normalization, card parsing, and validators for Glossary v2."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib, json, re, unicodedata
from pathlib import Path
from typing import Any, Mapping, Sequence

GLOSSARY_CARDS_DIR = "Settings/Glossary"
GLOSSARY_STATE_DIR = "Settings/State/preferences/glossary"
GLOSSARY_CONTROL_PATH = "Settings/State/preferences/glossary/control.json"
GLOSSARY_SCHEMA_VERSION = 2
GLOSSARY_SCOPES: tuple[str, ...] = ("vault", "direction", "project")
GLOSSARY_STATUSES: tuple[str, ...] = ("active", "proposed", "archived")
GLOSSARY_ORIGINS: tuple[str, ...] = ("owner_entry", "agent_proposal")
GLOSSARY_PROPOSAL_ACTIONS: tuple[str, ...] = ("save_term", "add_alias")
GLOSSARY_OWNER_ACTIONS: tuple[str, ...] = ("save", "accept", "merge_alias", "archive", "restore", "reconcile", "forget", "configure")
GLOSSARY_RECONCILE_MODES: tuple[str, ...] = ("accept_card", "restore_state", "rebind_scope", "archive")
GLOSSARY_EVENT_TYPES: tuple[str, ...] = ("created", "proposed", "accepted", "updated", "merged_alias", "archived", "restored", "reconciled", "scope_broken")
GLOSSARY_CHANNELS: tuple[str, ...] = ("owner_web", "owner_cli", "agent_cli", "agent_mcp", "migration")

MAX_TERM_LEN, MAX_ALIASES, MAX_DEFINITION_LEN = 96, 32, 1500
MAX_OUTPUT_FORM_LEN, MAX_QUESTION_LEN, MAX_SOURCES, MAX_SOURCE_LEN = 500, 300, 12, 240
MAX_SCOPE_ID_LEN, MAX_LOOKUP_TERMS, MAX_SEARCH_LIMIT, DEFAULT_SEARCH_LIMIT = 128, 50, 100, 25
MAX_OPEN_PROPOSALS, MAX_RECEIPTS, RETENTION_DAYS = 128, 10000, 30

UUIDV4_LOWER_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
STRICT_UTC_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]")
_BODY_FORBIDDEN_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\x85\u2028\u2029]")
_CARD_FM_KEYS = frozenset({"type", "schema_version", "id", "term", "aliases", "scope", "scope_id", "output_form", "question", "sources"})
_FORBIDDEN_CARD_KEYS = frozenset({"meaning", "examples", "notes", "disambiguate", "paused"})


def glossary_now_utc() -> str:
    """Return current UTC timestamp in strict YYYY-MM-DDTHH:MM:SSZ format."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_strict_utc(value: Any, *, error_code: str = "invalid_fields") -> datetime:
    """Parse strict UTC timestamp YYYY-MM-DDTHH:MM:SSZ."""
    if not isinstance(value, str) or STRICT_UTC_RE.fullmatch(value) is None:
        raise ValueError(error_code)
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise ValueError(error_code) from exc


def norm_term(text: str) -> str:
    """Normalize a glossary term or alias via NFKC + casefold + collapsed whitespace (preserving ё)."""
    return " ".join(unicodedata.normalize("NFKC", text).strip().casefold().split())


def glossary_digest(value: Any) -> str:
    """Return SHA-256 hex digest of raw bytes or canonical compact UTF-8 JSON."""
    if isinstance(value, bytes):
        return hashlib.sha256(value).hexdigest()
    try:
        encoded = json.dumps(value, allow_nan=False, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid_fields") from exc
    return hashlib.sha256(encoded).hexdigest()


def validate_uuidv4(value: Any, *, error_code: str = "invalid_fields") -> str:
    """Validate canonical lowercase UUIDv4 string."""
    if not isinstance(value, str) or UUIDV4_LOWER_RE.fullmatch(value) is None:
        raise ValueError(error_code)
    return value


def validate_hex64(value: Any, *, error_code: str = "invalid_fields") -> str:
    """Validate 64-character lowercase SHA-256 hex digest."""
    if not isinstance(value, str) or HEX64_RE.fullmatch(value) is None:
        raise ValueError(error_code)
    return value


def scope_fingerprint(scope: str, scope_id: str | None) -> str:
    """Compute domain-separated SHA-256 fingerprint for a glossary scope."""
    return glossary_digest(["glossary-scope-v2", scope, scope_id])


def record_revision(record_id: str, md_digest: str, state_digest: str) -> str:
    """Compute domain-separated glossary-record-v2 revision hash."""
    return glossary_digest(["glossary-record-v2", record_id, md_digest, state_digest])


def registry_revision(
    root: str | Path, generation: str, enabled: bool, proposals: bool,
    records: Sequence[tuple[str, str, str]], queue: Sequence[Any] = (),
) -> str:
    """Compute domain-separated glossary-registry-v2 revision hash."""
    rows = sorted([rec_id, rev, st] for rec_id, rev, st in records)
    return glossary_digest(["glossary-registry-v2", str(root), generation, enabled, proposals, rows, list(queue)])


def proposal_preview_revision(reg_revision: str, norm_change: Mapping[str, Any], scope_fp: str) -> str:
    """Compute domain-separated glossary-preview-v2 revision hash."""
    return glossary_digest(["glossary-preview-v2", reg_revision, dict(norm_change), scope_fp])


def _validate_single_line(value: Any, *, min_len: int, max_len: int, error_code: str = "invalid_fields") -> str:
    if not isinstance(value, str) or "\ufeff" in value or _CONTROL_CHARS_RE.search(value) is not None or value.splitlines() not in ([value], []):
        raise ValueError(error_code)
    clean = value.strip()
    if not (min_len <= len(clean) <= max_len):
        raise ValueError(error_code)
    return clean


def validate_term(value: Any) -> str:
    """Validate canonical glossary term (1..96 chars, single line, trimmed, no control chars)."""
    return _validate_single_line(value, min_len=1, max_len=MAX_TERM_LEN)


def validate_aliases(raw: Any, *, term_norm: str | None = None) -> list[str]:
    """Validate 0..32 aliases (1..96 chars each, unique by norm_term, distinct from term_norm)."""
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_ALIASES:
        raise ValueError("invalid_fields")
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        clean = _validate_single_line(item, min_len=1, max_len=MAX_TERM_LEN)
        key = norm_term(clean)
        if not key or (term_norm is not None and key == term_norm) or key in seen:
            raise ValueError("invalid_fields")
        seen.add(key)
        out.append(clean)
    return out


def validate_definition(value: Any, *, allow_empty: bool = False) -> str:
    """Validate glossary definition body (1..1500 chars, or 0..1500 when allow_empty=True)."""
    if not isinstance(value, str) or "\ufeff" in value or "\r" in value or _BODY_FORBIDDEN_RE.search(value) is not None:
        raise ValueError("invalid_fields")
    clean = value.strip()
    if not ((0 if allow_empty else 1) <= len(clean) <= MAX_DEFINITION_LEN):
        raise ValueError("invalid_fields")
    return clean


def validate_output_form(value: Any) -> str | None:
    """Validate optional outputForm (None or 1..500 single-line chars)."""
    return None if value is None else _validate_single_line(value, min_len=1, max_len=MAX_OUTPUT_FORM_LEN)


def validate_question(value: Any) -> str | None:
    """Validate optional question (None or 1..300 single-line chars)."""
    return None if value is None else _validate_single_line(value, min_len=1, max_len=MAX_QUESTION_LEN)


def validate_sources(raw: Any) -> list[str]:
    """Validate optional sources list (0..12 single-line strings of 1..240 chars)."""
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_SOURCES:
        raise ValueError("invalid_fields")
    return [_validate_single_line(item, min_len=1, max_len=MAX_SOURCE_LEN) for item in raw]


def validate_scope(scope: Any, scope_id: Any = None) -> tuple[str, str | None]:
    """Validate glossary scope ('vault' | 'direction' | 'project') and scopeId."""
    if not isinstance(scope, str) or scope not in GLOSSARY_SCOPES:
        raise ValueError("invalid_scope")
    if scope == "vault":
        if scope_id is not None:
            raise ValueError("invalid_scope")
        return "vault", None
    return scope, _validate_single_line(scope_id, min_len=1, max_len=MAX_SCOPE_ID_LEN, error_code="invalid_scope")


def pick_alias_key(data: Mapping[str, Any], camel: str, snake: str, default: Any = None) -> Any:
    """Read a camelCase or snake_case key while rejecting conflicting duplicates."""
    if camel in data and snake in data and data[camel] != data[snake]:
        raise ValueError("invalid_fields")
    return data[camel] if camel in data else data.get(snake, default)


def validate_term_fields(data: Mapping[str, Any], *, allow_empty_def_with_question: bool = False) -> dict[str, Any]:
    """Validate normalized glossary term fields from an API/proposal payload."""
    if not isinstance(data, Mapping):
        raise ValueError("invalid_fields")
    term = validate_term(data.get("term"))
    aliases = validate_aliases(data.get("aliases"), term_norm=norm_term(term))
    question = validate_question(data.get("question"))
    allow_empty = bool(allow_empty_def_with_question and question is not None)
    raw_def = data.get("definition", "" if allow_empty else None)
    scope, scope_id = validate_scope(data.get("scope", "vault"), pick_alias_key(data, "scopeId", "scope_id"))
    return {
        "term": term, "aliases": aliases, "definition": validate_definition(raw_def, allow_empty=allow_empty),
        "outputForm": validate_output_form(pick_alias_key(data, "outputForm", "output_form")),
        "question": question, "sources": validate_sources(data.get("sources")), "scope": scope, "scopeId": scope_id,
    }


def validate_proposal_change(change: Any) -> dict[str, Any]:
    """Validate and normalize an agent glossary proposal change ('save_term' or 'add_alias')."""
    if not isinstance(change, Mapping):
        raise ValueError("invalid_fields")
    action = change.get("action")
    if action == "save_term":
        allowed = {"action", "term", "aliases", "definition", "outputForm", "output_form", "question", "sources", "scope", "scopeId", "scope_id", "targetTermId"}
        if set(change.keys()) - allowed:
            raise ValueError("invalid_fields")
        tid = change.get("targetTermId")
        return {"action": "save_term", "targetTermId": None if tid is None else validate_uuidv4(tid), **validate_term_fields(change, allow_empty_def_with_question=True)}
    if action == "add_alias":
        if set(change.keys()) - {"action", "targetTermId", "aliases", "question", "sources"} or "targetTermId" not in change or "aliases" not in change:
            raise ValueError("invalid_fields")
        if not (aliases := validate_aliases(change["aliases"])):
            raise ValueError("invalid_fields")
        return {"action": "add_alias", "targetTermId": validate_uuidv4(change["targetTermId"]), "aliases": aliases,
                "question": validate_question(change.get("question")), "sources": validate_sources(change.get("sources"))}
    raise ValueError("invalid_fields")


def _no_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("invalid_fields")
        out[k] = v
    return out


def _reject_non_finite(_token: str) -> Any:
    raise ValueError("invalid_fields")


def parse_json_strict(text: str) -> Any:
    """Parse JSON rejecting duplicate object keys and NaN/Infinity constants."""
    try:
        return json.loads(text, parse_constant=_reject_non_finite) if "{" not in text else json.loads(
            text, object_pairs_hook=_no_duplicate_pairs, parse_constant=_reject_non_finite)
    except ValueError as exc:
        raise ValueError("invalid_fields") from exc


def parse_glossary_card(raw: bytes, *, expected_id: str | None = None) -> dict[str, Any]:
    """Strictly parse and validate a Settings/Glossary/<uuidv4>.md term card."""
    if not isinstance(raw, (bytes, bytearray)) or raw.startswith(b"\xef\xbb\xbf") or b"\x00" in raw or b"\r" in raw:
        raise ValueError("invalid_fields")
    try:
        text = bytes(raw).decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise ValueError("invalid_fields") from exc
    lines = text.split("\n") if text.endswith("\n") else []
    end_idx = next((idx for idx in range(1, len(lines)) if lines[idx] == "---"), None) if lines and lines[0] == "---" else None
    if end_idx is None:
        raise ValueError("invalid_fields")
    fm: dict[str, Any] = {}
    for line in lines[1:end_idx]:
        key, sep, rest = line.partition(":")
        val_text = rest[1:] if rest.startswith(" ") else ""
        if not line or line[0].isspace() or not sep or not key or key != key.strip() or _CONTROL_CHARS_RE.search(key) or key in fm or not val_text or val_text[0].isspace() or val_text != val_text.rstrip():
            raise ValueError("invalid_fields")
        fm[key] = parse_json_strict(val_text)
    if (keys := set(fm.keys())) & _FORBIDDEN_CARD_KEYS or keys - _CARD_FM_KEYS:
        raise ValueError("invalid_fields")
    if fm.get("type") != "glossary_term" or type(fm.get("schema_version")) is not int or fm["schema_version"] != GLOSSARY_SCHEMA_VERSION:
        raise ValueError("invalid_fields")
    rec_id = validate_uuidv4(fm.get("id"))
    if expected_id is not None and rec_id != expected_id:
        raise ValueError("invalid_fields")
    parts = "\n".join(lines[end_idx + 1 :])[:-1].split("\n", 2)
    term = validate_term(fm.get("term"))
    if len(parts) < 2 or not parts[0].startswith("# ") or parts[1] != "" or parts[0][2:] != term:
        raise ValueError("invalid_fields")
    fields = validate_term_fields({
        "term": term, "aliases": fm.get("aliases", []), "definition": parts[2] if len(parts) == 3 else "",
        "outputForm": fm.get("output_form"), "question": fm.get("question"), "sources": fm.get("sources", []),
        "scope": fm.get("scope", "vault"), "scopeId": fm.get("scope_id"),
    }, allow_empty_def_with_question=True)
    return {"type": "glossary_term", "schema_version": GLOSSARY_SCHEMA_VERSION, "id": rec_id, **fields}


def serialize_glossary_card(card: Mapping[str, Any]) -> bytes:
    """Serialize a glossary term card to canonical UTF-8 LF Markdown bytes."""
    rec_id = validate_uuidv4(card.get("id"))
    fields = validate_term_fields(card, allow_empty_def_with_question=True)
    lines = ["---", 'type: "glossary_term"', f"schema_version: {GLOSSARY_SCHEMA_VERSION}", f"id: {json.dumps(rec_id)}",
             f"term: {json.dumps(fields['term'], ensure_ascii=False)}", f"aliases: {json.dumps(fields['aliases'], ensure_ascii=False)}",
             f"scope: {json.dumps(fields['scope'])}"]
    for fm_k, json_k in (("scope_id", "scopeId"), ("output_form", "outputForm"), ("question", "question")):
        if fields[json_k] is not None:
            lines.append(f"{fm_k}: {json.dumps(fields[json_k], ensure_ascii=False)}")
    if fields["sources"]:
        lines.append(f"sources: {json.dumps(fields['sources'], ensure_ascii=False)}")
    lines.extend(["---", f"# {fields['term']}", ""])
    if fields["definition"]:
        lines.append(fields["definition"])
    return ("\n".join(lines) + "\n").encode("utf-8")


def is_legacy_p5_glossary_card(raw: bytes) -> bool:
    """Return True if raw Markdown bytes represent a legacy P5 v1 preference card."""
    try:
        lines = raw.decode("utf-8").replace("\r\n", "\n").split("\n")
    except UnicodeDecodeError:
        return False
    end_idx = next((i for i, ln in enumerate(lines[1:], 1) if ln.strip() in ("---", "...")), None) if lines and lines[0].strip() == "---" else None
    if end_idx is None:
        return False
    card_type, sv = None, None
    for line in lines[1:end_idx]:
        key, sep, rest = line.partition(":")
        if not sep or key.strip() not in ("type", "schema_version"):
            continue
        v = rest.strip()
        try:
            parsed = json.loads(v) if v.startswith(('"', "'")) or v.isdigit() else v
        except ValueError:
            parsed = v
        card_type, sv = (parsed, sv) if key.strip() == "type" else (card_type, parsed)
    return card_type == "preference" or (sv == 1 and card_type != "glossary_term")


def inspect_glossary_card(raw: bytes, *, expected_id: str | None = None) -> dict[str, Any]:
    """Safely inspect a potentially edited glossary Markdown card without raising."""
    try:
        return {"valid": True, "fields": parse_glossary_card(raw, expected_id=expected_id)}
    except ValueError:
        pass
    out: dict[str, Any] = {"valid": False, "fields": {}}
    lines = raw.decode("utf-8", errors="replace").replace("\r\n", "\n").split("\n")
    end_idx = next((i for i, ln in enumerate(lines[1:], 1) if ln.strip() == "---"), None) if lines and lines[0].strip() == "---" else None
    if end_idx is not None:
        fields: dict[str, Any] = {}
        for line in lines[1:end_idx]:
            key, sep, rest = line.partition(":")
            if sep and key.strip():
                try:
                    fields[key.strip()] = parse_json_strict(rest.strip())
                except ValueError:
                    fields[key.strip()] = rest.strip()
        body_lines = lines[end_idx + 1 :]
        if body_lines and body_lines[0].startswith("# "):
            fields.setdefault("term", body_lines[0][2:].strip())
            body_lines = body_lines[2:] if len(body_lines) > 1 and body_lines[1] == "" else body_lines[1:]
        fields["definition"] = "\n".join(body_lines).strip()
        out["fields"] = fields
    return out
