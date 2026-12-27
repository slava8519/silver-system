"""Strict Markdown card parsing, sanitization, inspection, serialization, and legacy P5 detection for Glossary v2."""
from __future__ import annotations

import json
import re
from typing import Any, Mapping
import unicodedata

GLOSSARY_SCHEMA_VERSION = 2
GLOSSARY_SCOPES: tuple[str, ...] = ("vault", "direction", "project")
CARD_FIELD_KEYS: tuple[str, ...] = ("term", "aliases", "definition", "outputForm", "question", "sources", "scope", "scopeId")
MAX_TERM_LEN, MAX_ALIASES, MAX_DEFINITION_LEN = 96, 32, 1500
MAX_OUTPUT_FORM_LEN, MAX_QUESTION_LEN, MAX_SOURCES, MAX_SOURCE_LEN, MAX_SCOPE_ID_LEN = 500, 300, 12, 240, 128

UUIDV4_LOWER_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]")
BODY_FORBIDDEN_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\x85\u2028\u2029]")
CARD_FM_KEYS = frozenset({"type", "schema_version", "id", "term", "aliases", "scope", "scope_id", "output_form", "question", "sources"})
FORBIDDEN_CARD_KEYS = frozenset({"meaning", "examples", "notes", "disambiguate", "paused"})


def norm_term(text: str) -> str:
    """Normalize a glossary term or alias via NFKC + casefold + collapsed whitespace (preserving ё)."""
    return " ".join(unicodedata.normalize("NFKC", text).strip().casefold().split())


def validate_uuidv4(value: Any, *, error_code: str = "invalid_fields") -> str:
    """Validate canonical lowercase UUIDv4 string."""
    if not isinstance(value, str) or UUIDV4_LOWER_RE.fullmatch(value) is None:
        raise ValueError(error_code)
    return value


def _validate_single_line(value: Any, *, min_len: int, max_len: int, error_code: str = "invalid_fields") -> str:
    if not isinstance(value, str) or "\ufeff" in value or CONTROL_CHARS_RE.search(value) is not None or value.splitlines() not in ([value], []):
        raise ValueError(error_code)
    if not (min_len <= len(clean := value.strip()) <= max_len):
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
        if not (key := norm_term(clean)) or (term_norm is not None and key == term_norm) or key in seen:
            raise ValueError("invalid_fields")
        seen.add(key)
        out.append(clean)
    return out


def validate_definition(value: Any, *, allow_empty: bool = False) -> str:
    """Validate glossary definition body (1..1500 chars, or 0..1500 when allow_empty=True)."""
    if not isinstance(value, str) or "\ufeff" in value or "\r" in value or BODY_FORBIDDEN_RE.search(value) is not None:
        raise ValueError("invalid_fields")
    if not ((0 if allow_empty else 1) <= len(clean := value.strip()) <= MAX_DEFINITION_LEN):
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
    if raw is not None and (not isinstance(raw, list) or len(raw) > MAX_SOURCES):
        raise ValueError("invalid_fields")
    return [] if raw is None else [_validate_single_line(item, min_len=1, max_len=MAX_SOURCE_LEN) for item in raw]


def validate_scope(scope: Any, scope_id: Any = None) -> tuple[str, str | None]:
    """Validate glossary scope ('vault' | 'direction' | 'project') and scopeId."""
    if not isinstance(scope, str) or scope not in GLOSSARY_SCOPES or (scope == "vault" and scope_id is not None):
        raise ValueError("invalid_scope")
    return ("vault", None) if scope == "vault" else (scope, _validate_single_line(scope_id, min_len=1, max_len=MAX_SCOPE_ID_LEN, error_code="invalid_scope"))


def pick_alias_key(data: Mapping[str, Any], camel: str, snake: str, default: Any = None) -> Any:
    """Read a camelCase or snake_case key while rejecting conflicting duplicates."""
    if camel in data and snake in data and data[camel] != data[snake]:
        raise ValueError("invalid_fields")
    return data[camel] if camel in data else data.get(snake, default)


def validate_term_fields(data: Mapping[str, Any], *, allow_empty_def_with_question: bool = False) -> dict[str, Any]:
    """Validate normalized glossary term fields from an API/proposal payload."""
    if not isinstance(data, Mapping):
        raise ValueError("invalid_fields")
    term, question = validate_term(data.get("term")), validate_question(data.get("question"))
    allow_empty = bool(allow_empty_def_with_question and question is not None)
    scope, scope_id = validate_scope(data.get("scope", "vault"), pick_alias_key(data, "scopeId", "scope_id"))
    return {
        "term": term, "aliases": validate_aliases(data.get("aliases"), term_norm=norm_term(term)),
        "definition": validate_definition(data.get("definition", "" if allow_empty else None), allow_empty=allow_empty),
        "outputForm": validate_output_form(pick_alias_key(data, "outputForm", "output_form")),
        "question": question, "sources": validate_sources(data.get("sources")), "scope": scope, "scopeId": scope_id,
    }


def _no_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("invalid_fields")
        out[k] = v
    return out


def parse_json_strict(text: str) -> Any:
    """Parse JSON rejecting duplicate object keys and NaN/Infinity constants."""
    def _bad(_tok: str) -> Any:
        raise ValueError("invalid_fields")
    try:
        return json.loads(text, parse_constant=_bad) if "{" not in text else json.loads(text, object_pairs_hook=_no_duplicate_pairs, parse_constant=_bad)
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
        if not line or line[0].isspace() or not sep or not key or key != key.strip() or CONTROL_CHARS_RE.search(key) or key in fm or not val_text or val_text[0].isspace() or val_text != val_text.rstrip():
            raise ValueError("invalid_fields")
        fm[key] = parse_json_strict(val_text)
    if ((keys := set(fm.keys())) & FORBIDDEN_CARD_KEYS) or (keys - CARD_FM_KEYS) or fm.get("type") != "glossary_term" or type(fm.get("schema_version")) is not int or fm["schema_version"] != GLOSSARY_SCHEMA_VERSION:
        raise ValueError("invalid_fields")
    rec_id, parts, term = validate_uuidv4(fm.get("id")), "\n".join(lines[end_idx + 1 :])[:-1].split("\n", 2), validate_term(fm.get("term"))
    if (expected_id is not None and rec_id != expected_id) or len(parts) < 2 or not parts[0].startswith("# ") or parts[1] != "" or parts[0][2:] != term:
        raise ValueError("invalid_fields")
    fields = validate_term_fields({"term": term, "aliases": fm.get("aliases", []), "definition": parts[2] if len(parts) == 3 else "", "outputForm": fm.get("output_form"), "question": fm.get("question"), "sources": fm.get("sources", []), "scope": fm.get("scope", "vault"), "scopeId": fm.get("scope_id")}, allow_empty_def_with_question=True)
    return {"type": "glossary_term", "schema_version": GLOSSARY_SCHEMA_VERSION, "id": rec_id, **fields}


def serialize_glossary_card(card: Mapping[str, Any]) -> bytes:
    """Serialize a glossary term card to canonical UTF-8 LF Markdown bytes."""
    rec_id, fields = validate_uuidv4(card.get("id")), validate_term_fields(card, allow_empty_def_with_question=True)
    lines = ["---", 'type: "glossary_term"', f"schema_version: {GLOSSARY_SCHEMA_VERSION}", f"id: {json.dumps(rec_id)}",
             f"term: {json.dumps(fields['term'], ensure_ascii=False)}", f"aliases: {json.dumps(fields['aliases'], ensure_ascii=False)}", f"scope: {json.dumps(fields['scope'])}"]
    lines.extend(f"{fm_k}: {json.dumps(fields[json_k], ensure_ascii=False)}" for fm_k, json_k in (("scope_id", "scopeId"), ("output_form", "outputForm"), ("question", "question")) if fields[json_k] is not None)
    if fields["sources"]:
        lines.append(f"sources: {json.dumps(fields['sources'], ensure_ascii=False)}")
    lines.extend(["---", f"# {fields['term']}", "", *([fields["definition"]] if fields["definition"] else ())])
    return ("\n".join(lines) + "\n").encode("utf-8")


def is_legacy_p5_glossary_card(raw: bytes) -> bool:
    """Return True if raw Markdown bytes represent a legacy P5 v1 preference card."""
    try:
        lines = raw.decode("utf-8").replace("\r\n", "\n").split("\n")
    except UnicodeDecodeError:
        return False
    end_idx = next((i for i, ln in enumerate(lines[1:], 1) if ln.strip() in ("---", "...")), None) if lines and lines[0].strip() == "---" else None
    card_type, sv = None, None
    for line in lines[1:end_idx] if end_idx is not None else ():
        key, sep, rest = line.partition(":")
        if sep and (k := key.strip()) in ("type", "schema_version"):
            v = rest.strip()
            try:
                parsed = json.loads(v) if v.startswith(('"', "'")) or v.isdigit() else v
            except ValueError:
                parsed = v
            card_type, sv = (parsed, sv) if k == "type" else (card_type, parsed)
    return end_idx is not None and (card_type == "preference" or (sv == 1 and card_type != "glossary_term"))


def _clean_single(val: Any) -> str:
    return CONTROL_CHARS_RE.sub(" ", val).strip() if isinstance(val, str) else ""


def sanitize_card_fields(raw_fields: Mapping[str, Any]) -> dict[str, Any]:
    """Sanitize arbitrary card/frontmatter fields into strict Glossary v2 field types."""
    raw_aliases, raw_src, raw_def = raw_fields.get("aliases"), raw_fields.get("sources"), raw_fields.get("definition")
    raw_out = raw_fields["outputForm"] if "outputForm" in raw_fields else raw_fields.get("output_form")
    scope = raw_fields.get("scope") if isinstance(raw_fields.get("scope"), str) and raw_fields.get("scope") in GLOSSARY_SCOPES else "vault"
    raw_sid = raw_fields["scopeId"] if "scopeId" in raw_fields else raw_fields.get("scope_id")
    return {
        "term": _clean_single(raw_fields.get("term")),
        "aliases": [c for x in raw_aliases if isinstance(x, str) and (c := _clean_single(x))] if isinstance(raw_aliases, (list, tuple)) else [],
        "definition": BODY_FORBIDDEN_RE.sub("", raw_def).replace("\r\n", "\n").replace("\r", "\n").strip() if isinstance(raw_def, str) else "",
        "outputForm": co if (co := _clean_single(raw_out)) else None, "question": cq if (cq := _clean_single(raw_fields.get("question"))) else None,
        "sources": [c for x in raw_src if isinstance(x, str) and (c := _clean_single(x))] if isinstance(raw_src, (list, tuple)) else [],
        "scope": scope, "scopeId": None if scope == "vault" else (cs if (cs := _clean_single(raw_sid)) else None),
    }


def _parse_lenient_fm(lines: list[str], end_idx: int) -> dict[str, Any]:
    raw_fields: dict[str, Any] = {}
    for line in lines[1:end_idx]:
        key, sep, rest = line.partition(":")
        if sep and (k := key.strip()):
            try:
                raw_fields[k] = parse_json_strict(rest.strip())
            except ValueError:
                raw_fields[k] = rest.strip()
    return raw_fields


def inspect_glossary_card(raw: bytes, *, expected_id: str | None = None) -> dict[str, Any]:
    """Safely inspect a potentially edited or malformed glossary Markdown card without raising."""
    try:
        return {"valid": True, "fields": sanitize_card_fields(parse_glossary_card(raw, expected_id=expected_id)), "errors": []}
    except ValueError:
        pass
    if not isinstance(raw, (bytes, bytearray)):
        return {"valid": False, "fields": sanitize_card_fields({}), "errors": ["invalid_bytes"]}
    data = bytes(raw)
    errors = [code for flag, code in ((data.startswith(b"\xef\xbb\xbf"), "bom"), (b"\x00" in data, "nul_byte"), (b"\r" in data, "crlf")) if flag]
    cleaned = data.removeprefix(b"\xef\xbb\xbf").replace(b"\x00", b"")
    try:
        text = cleaned.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        errors.append("invalid_encoding")
        text = cleaned.decode("utf-8", errors="replace")
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    end_idx = next((i for i, ln in enumerate(lines[1:], 1) if ln.strip() == "---"), None) if lines and lines[0].strip() == "---" else None
    raw_fields = _parse_lenient_fm(lines, end_idx) if end_idx is not None else {}
    if end_idx is None:
        errors.append("invalid_frontmatter")
    body_lines = lines if end_idx is None else lines[end_idx + 1 :]
    if body_lines and body_lines[0].startswith("# "):
        raw_fields.setdefault("term", body_lines[0][2:].strip())
        body_lines = body_lines[2:] if len(body_lines) > 1 and body_lines[1] == "" else body_lines[1:]
    raw_fields["definition"] = "\n".join(body_lines).strip()
    errors.extend(err for err, cond in (("id_mismatch", expected_id is not None and raw_fields.get("id") != expected_id), ("invalid_aliases", "aliases" in raw_fields and not isinstance(raw_fields["aliases"], list)), ("invalid_sources", "sources" in raw_fields and not isinstance(raw_fields["sources"], list))) if cond)
    return {"valid": False, "fields": sanitize_card_fields(raw_fields), "errors": errors or ["invalid_fields"]}
