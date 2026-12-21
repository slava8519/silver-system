"""Strict UTF-8 serializer, parser, and safe diff inspector for context skill cards."""

from __future__ import annotations

import json
import re
from typing import Any, Mapping

from .context_model import (
    CONTEXT_SCHEMA_VERSION,
    RECORD_KINDS,
    validate_binding_fields,
    validate_body,
    validate_proposal_change,
    validate_title,
    validate_uuidv4,
)

BINDING_H1 = "Связанный навык"
PROPOSAL_BINDING_H1 = "context_proposal"
_SKILL_LINK_RE = re.compile(r"^\[\[Settings/Workflows/Context/Skills/([^\]]+)\]\]$")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]")


def _no_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise ValueError("invalid_fields")
        out[key] = val
    return out


def _reject_non_finite(token: str) -> Any:
    raise ValueError("invalid_fields")


def parse_json_strict(text: str) -> Any:
    """Parse JSON rejecting duplicate object keys and NaN/Infinity constants."""
    try:
        return json.loads(
            text,
            object_pairs_hook=_no_duplicate_pairs,
            parse_constant=_reject_non_finite,
        )
    except ValueError as exc:
        raise ValueError("invalid_fields") from exc


def _dump_json_inline(value: Any, *, sort_keys: bool = False) -> str:
    return json.dumps(
        value,
        allow_nan=False,
        sort_keys=sort_keys,
        ensure_ascii=False,
        separators=(",", ":") if sort_keys else None,
    )


def _skill_link_line(skill_id: str) -> str:
    return f"[[Settings/Workflows/Context/Skills/{skill_id}]]"


def _decode_strict_utf8_lf(raw: bytes) -> str:
    if not isinstance(raw, (bytes, bytearray)):
        raise ValueError("invalid_fields")
    data = bytes(raw)
    if data.startswith(b"\xef\xbb\xbf") or b"\x00" in data or b"\r" in data:
        raise ValueError("invalid_fields")
    try:
        text = data.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise ValueError("invalid_fields") from exc
    if not text.endswith("\n"):
        raise ValueError("invalid_fields")
    return text


def _split_frontmatter_and_rest(text: str) -> tuple[dict[str, Any], str]:
    lines = text.split("\n")
    if not lines or lines[0] != "---":
        raise ValueError("invalid_fields")
    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx] == "---":
            end_idx = idx
            break
    if end_idx is None:
        raise ValueError("invalid_fields")
    fm: dict[str, Any] = {}
    for line in lines[1:end_idx]:
        if not line or line[0].isspace() or ":" not in line:
            raise ValueError("invalid_fields")
        key, _, rest = line.partition(":")
        if not key or key != key.strip() or _CONTROL_CHARS_RE.search(key) is not None:
            raise ValueError("invalid_fields")
        if key in fm:
            raise ValueError("invalid_fields")
        if not rest.startswith(" "):
            raise ValueError("invalid_fields")
        val_text = rest[1:]
        if not val_text or val_text[0].isspace() or val_text != val_text.rstrip():
            raise ValueError("invalid_fields")
        fm[key] = parse_json_strict(val_text)
    rest_text = "\n".join(lines[end_idx + 1 :])
    return fm, rest_text


def _validate_version_int(value: Any) -> int:
    if type(value) is not int or value < 1:
        raise ValueError("invalid_fields")
    return value


def _parse_h1_and_section(rest_text: str) -> tuple[str, str]:
    if not rest_text.endswith("\n"):
        raise ValueError("invalid_fields")
    without_final_nl = rest_text[:-1]
    parts = without_final_nl.split("\n", 2)
    if len(parts) != 3 or not parts[0].startswith("# ") or parts[1] != "":
        raise ValueError("invalid_fields")
    return parts[0][2:], parts[2]


def _parse_skill_card(fm: dict[str, Any], rest_text: str) -> dict[str, Any]:
    if set(fm.keys()) != {"type", "schema_version", "id", "version", "title"}:
        raise ValueError("invalid_fields")
    rec_id = validate_uuidv4(fm["id"])
    version = _validate_version_int(fm["version"])
    title = validate_title(fm["title"])
    h1, body = _parse_h1_and_section(rest_text)
    if h1 != title:
        raise ValueError("invalid_fields")
    clean_body = validate_body(body)
    return {
        "type": "context_skill",
        "schema_version": CONTEXT_SCHEMA_VERSION,
        "id": rec_id,
        "version": version,
        "title": title,
        "body": clean_body,
    }


def _parse_binding_card(fm: dict[str, Any], rest_text: str) -> dict[str, Any]:
    required = {"type", "schema_version", "id", "version", "skillId", "target", "coverage", "operations", "purpose", "match", "order"}
    optional = {"condition", "group", "validUntil"}
    keys = set(fm.keys())
    if required - keys or keys - (required | optional):
        raise ValueError("invalid_fields")
    rec_id = validate_uuidv4(fm["id"])
    version = _validate_version_int(fm["version"])
    raw_binding = {k: v for k, v in fm.items() if k not in {"type", "schema_version", "id", "version"}}
    norm = validate_binding_fields(
        raw_binding,
        require_skill_id=True,
        allow_id=False,
        require_sorted_ops=True,
        require_future=False,
    )
    h1, section = _parse_h1_and_section(rest_text)
    if h1 != BINDING_H1 or section != _skill_link_line(norm["skillId"]):
        raise ValueError("invalid_fields")
    return {
        "type": "context_binding",
        "schema_version": CONTEXT_SCHEMA_VERSION,
        "id": rec_id,
        "version": version,
        **norm,
    }


def _parse_proposal_card(fm: dict[str, Any], rest_text: str) -> dict[str, Any]:
    if set(fm.keys()) != {"type", "schema_version", "id", "change"}:
        raise ValueError("invalid_fields")
    rec_id = validate_uuidv4(fm["id"])
    raw_change = fm["change"]
    if not isinstance(raw_change, Mapping):
        raise ValueError("invalid_fields")
    action = raw_change.get("action")
    h1, section = _parse_h1_and_section(rest_text)
    if action in ("save_pair", "save_skill"):
        skill_meta = raw_change.get("skill")
        if not isinstance(skill_meta, Mapping) or "body" in skill_meta:
            raise ValueError("invalid_fields")
        title = validate_title(skill_meta.get("title"))
        if h1 != title:
            raise ValueError("invalid_fields")
        body = validate_body(section)
        reconstructed = dict(raw_change)
        reconstructed["skill"] = {**skill_meta, "body": body}
        norm_change = validate_proposal_change(reconstructed, allow_existing_id=True, require_record_revision=False, require_future=False)
    elif action == "save_binding":
        norm_change = validate_proposal_change(raw_change, allow_existing_id=True, require_record_revision=False, require_future=False)
        if h1 != PROPOSAL_BINDING_H1 or section != _skill_link_line(norm_change["binding"]["skillId"]):
            raise ValueError("invalid_fields")
    else:
        raise ValueError("invalid_fields")
    return {
        "type": "context_proposal",
        "schema_version": CONTEXT_SCHEMA_VERSION,
        "id": rec_id,
        "change": norm_change,
    }


def parse_context_card(
    raw: bytes,
    *,
    expected_kind: str | None = None,
    expected_id: str | None = None,
    expected_version: int | None = None,
) -> dict[str, Any]:
    """Strictly parse and validate a context skill, binding, or proposal Markdown card."""
    text = _decode_strict_utf8_lf(raw)
    fm, rest_text = _split_frontmatter_and_rest(text)
    card_type = fm.get("type")
    if not isinstance(card_type, str) or card_type not in RECORD_KINDS:
        raise ValueError("invalid_fields")
    if expected_kind is not None and card_type != expected_kind:
        raise ValueError("invalid_fields")
    sv = fm.get("schema_version")
    if type(sv) is not int:
        raise ValueError("invalid_fields")
    if sv != CONTEXT_SCHEMA_VERSION:
        raise ValueError("incompatible")
    if expected_id is not None and fm.get("id") != expected_id:
        raise ValueError("invalid_fields")
    if card_type == "context_skill":
        parsed = _parse_skill_card(fm, rest_text)
    elif card_type == "context_binding":
        parsed = _parse_binding_card(fm, rest_text)
    else:
        parsed = _parse_proposal_card(fm, rest_text)
    if expected_version is not None and parsed.get("version") != expected_version:
        raise ValueError("invalid_version")
    return parsed


def serialize_context_card(card: Mapping[str, Any]) -> bytes:
    """Serialize a context_skill, context_binding, or context_proposal card to canonical UTF-8 LF bytes."""
    card_type = card.get("type")
    if not isinstance(card_type, str) or card_type not in RECORD_KINDS:
        raise ValueError("invalid_fields")
    sv = card.get("schema_version", CONTEXT_SCHEMA_VERSION)
    if type(sv) is not int or sv != CONTEXT_SCHEMA_VERSION:
        raise ValueError("invalid_fields")
    rec_id = validate_uuidv4(card.get("id"))
    lines: list[str] = ["---"]
    if card_type == "context_skill":
        version = _validate_version_int(card.get("version"))
        title = validate_title(card.get("title"))
        body = validate_body(card.get("body"))
        header = {"type": "context_skill", "schema_version": 1, "id": rec_id, "version": version, "title": title}
        lines.extend(f"{k}: {_dump_json_inline(v)}" for k, v in header.items())
        lines.append("---")
        content = "\n".join(lines) + f"\n# {title}\n\n{body}\n"
        return content.encode("utf-8")
    if card_type == "context_binding":
        version = _validate_version_int(card.get("version"))
        raw_binding = {k: v for k, v in card.items() if k not in {"type", "schema_version", "id", "version"}}
        norm = validate_binding_fields(raw_binding, require_skill_id=True, allow_id=False, require_future=False)
        order_keys = (
            "type", "schema_version", "id", "version", "skillId", "target",
            "coverage", "operations", "purpose", "match", "condition", "group", "order", "validUntil",
        )
        full = {"type": "context_binding", "schema_version": 1, "id": rec_id, "version": version, **norm}
        for key in order_keys:
            if key in full:
                val = _dump_json_inline(full[key], sort_keys=(key == "target"))
                lines.append(f"{key}: {val}")
        lines.append("---")
        content = "\n".join(lines) + f"\n# {BINDING_H1}\n\n{_skill_link_line(norm['skillId'])}\n"
        return content.encode("utf-8")

    norm_change = validate_proposal_change(
        card.get("change"),
        allow_existing_id=True,
        require_record_revision=False,
        require_future=False,
    )
    action = norm_change["action"]
    fm_change: dict[str, Any] = {"action": action}
    if "binding" in norm_change:
        fm_change["binding"] = norm_change["binding"]
    if "skill" in norm_change:
        fm_change["skill"] = {k: v for k, v in norm_change["skill"].items() if k != "body"}
    lines.append(f"type: {_dump_json_inline('context_proposal')}")
    lines.append(f"schema_version: {_dump_json_inline(1)}")
    lines.append(f"id: {_dump_json_inline(rec_id)}")
    lines.append(f"change: {_dump_json_inline(fm_change, sort_keys=True)}")
    lines.append("---")
    if action in ("save_pair", "save_skill"):
        skill = norm_change["skill"]
        content = "\n".join(lines) + f"\n# {skill['title']}\n\n{skill['body']}\n"
    else:
        skill_id = norm_change["binding"]["skillId"]
        content = "\n".join(lines) + f"\n# {PROPOSAL_BINDING_H1}\n\n{_skill_link_line(skill_id)}\n"
    return content.encode("utf-8")


def _extract_h1_and_link(rest_text: str) -> tuple[str | None, str | None, str | None]:
    trimmed = rest_text[:-1] if rest_text.endswith("\n") else rest_text
    lines = trimmed.split("\n")
    h1: str | None = None
    body_section: str | None = None
    if lines and lines[0].startswith("# "):
        h1 = lines[0][2:]
        if len(lines) >= 3 and lines[1] == "":
            body_section = "\n".join(lines[2:])
        elif len(lines) == 2 and lines[1] == "":
            body_section = ""
        elif len(lines) >= 2:
            body_section = "\n".join(lines[1:])
    else:
        body_section = trimmed
    link_skill_id: str | None = None
    if body_section is not None:
        m = _SKILL_LINK_RE.fullmatch(body_section.strip())
        if m:
            link_skill_id = m.group(1)
    return h1, body_section, link_skill_id


def inspect_context_card(
    raw: bytes,
    kind: str | None = None,
    *,
    expected_id: str | None = None,
) -> dict[str, Any]:
    """Inspect a raw card for safe diffing/reconciliation without raising on edits or mismatches."""
    result: dict[str, Any] = {
        "valid": False,
        "errors": [],
        "kind": None,
        "id": None,
        "fields": None,
        "body": None,
        "h1": None,
        "expectedH1": None,
        "linkSkillId": None,
        "rawText": None,
    }
    try:
        parsed = parse_context_card(raw, expected_kind=kind, expected_id=expected_id)
        text = raw.decode("utf-8")
        _, rest_text = _split_frontmatter_and_rest(text)
        h1, body_sec, link_id = _extract_h1_and_link(rest_text)
        result["valid"] = True
        result["kind"] = parsed["type"]
        result["id"] = parsed["id"]
        result["fields"] = {k: v for k, v in parsed.items() if k != "body"}
        result["body"] = parsed.get("body") or (
            parsed["change"]["skill"]["body"]
            if parsed["type"] == "context_proposal" and "skill" in parsed.get("change", {})
            else None
        )
        result["h1"] = h1
        result["expectedH1"] = h1
        result["linkSkillId"] = link_id
        result["rawText"] = text
        return result
    except ValueError:
        pass

    errors: list[str] = result["errors"]
    if not isinstance(raw, (bytes, bytearray)):
        errors.append("invalid_bytes")
        return result
    data = bytes(raw)
    if data.startswith(b"\xef\xbb\xbf"):
        errors.append("bom")
    if b"\x00" in data:
        errors.append("nul_byte")
    if b"\r" in data:
        errors.append("crlf")
    try:
        raw_text = data.removeprefix(b"\xef\xbb\xbf").decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        errors.append("invalid_encoding")
        return result
    result["rawText"] = raw_text
    norm_text = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    if not norm_text.endswith("\n"):
        errors.append("missing_trailing_newline")
        norm_text += "\n"
    try:
        fm, rest_text = _split_frontmatter_and_rest(norm_text)
    except ValueError:
        errors.append("invalid_frontmatter")
        return result
    result["fields"] = fm
    card_type = fm.get("type")
    result["kind"] = card_type if isinstance(card_type, str) else None
    result["id"] = fm.get("id") if isinstance(fm.get("id"), str) else None
    if kind is not None and card_type != kind:
        errors.append("kind_mismatch")
    if expected_id is not None and fm.get("id") != expected_id:
        errors.append("id_mismatch")
    sv = fm.get("schema_version")
    if type(sv) is int and sv != CONTEXT_SCHEMA_VERSION:
        errors.append("incompatible")

    h1, body_sec, link_id = _extract_h1_and_link(rest_text)
    result["h1"] = h1
    result["body"] = body_sec
    result["linkSkillId"] = link_id

    if card_type == "context_skill":
        title = fm.get("title")
        if isinstance(title, str):
            result["expectedH1"] = title
            if h1 != title:
                errors.append("h1_mismatch")
    elif card_type == "context_binding":
        result["expectedH1"] = BINDING_H1
        if h1 != BINDING_H1:
            errors.append("h1_mismatch")
        skill_id = fm.get("skillId")
        if isinstance(skill_id, str) and link_id != skill_id:
            errors.append("link_mismatch")
    elif card_type == "context_proposal":
        change = fm.get("change")
        if isinstance(change, Mapping):
            action = change.get("action")
            if action in ("save_pair", "save_skill") and isinstance(change.get("skill"), Mapping):
                title = change["skill"].get("title")
                if isinstance(title, str):
                    result["expectedH1"] = title
                    if h1 != title:
                        errors.append("h1_mismatch")
            elif action == "save_binding" and isinstance(change.get("binding"), Mapping):
                result["expectedH1"] = PROPOSAL_BINDING_H1
                if h1 != PROPOSAL_BINDING_H1:
                    errors.append("h1_mismatch")
                skill_id = change["binding"].get("skillId")
                if isinstance(skill_id, str) and link_id != skill_id:
                    errors.append("link_mismatch")
    if not errors:
        errors.append("invalid_fields")
    return result
