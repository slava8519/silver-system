"""RE2-safe text-v1 detector runner, overlap merger, and diagnostic ID guard."""
from __future__ import annotations

import re
from typing import Any

from .detectors import (
    CATEGORY_PRIORITY,
    COMPILED_PATTERNS,
    DIAGNOSTIC_HEX_LENGTHS,
    VALUE_ONLY_CATEGORIES,
    DetectionSpan,
    compile_custom_key_pattern,
    valid_card_number,
    valid_email,
    valid_inn,
    valid_ipv4,
    valid_ipv6,
    valid_phone,
    valid_snils,
    valid_us_ssn,
)

_TYPE_NAMES: frozenset[str] = frozenset({
    "str", "int", "float", "bool", "bytes", "object", "any", "none", "null",
    "undefined", "never", "unknown", "void", "string", "number", "boolean",
    "secretstr", "secretbytes",
})
_GENERIC_TYPE_NAMES: frozenset[str] = frozenset({
    "optional", "union", "literal", "annotated", "final", "classvar",
    "list", "dict", "set", "tuple", "sequence", "mapping", "callable", "readonly",
})
_PLACEHOLDER_VALUES: frozenset[str] = frozenset({"", "none", "null", "nil", "undefined"})
_NON_SECRET_PII_CATEGORIES: frozenset[str] = frozenset({
    "PII_EMAIL",
    "PII_PHONE",
    "PII_CARD",
    "PII_NATIONAL_ID",
    "PII_IP",
})
_BEARER_STOP_WORDS: frozenset[str] = frozenset({
    "auth", "authentication", "authorization", "token", "tokens", "scheme",
    "header", "headers", "format", "missing", "required", "invalid", "expired",
    "failed", "none", "null", "true", "false", "is", "was", "are", "for",
    "with", "not", "or", "and", "the", "a", "an", "to", "in", "of", "on", "by",
})


def _is_boundary_end(text: str, end: int, extra_blocked: str = "") -> bool:
    if end >= len(text):
        return True
    ch = text[end]
    return not (ch.isalnum() or ch == "_" or ch in extra_blocked)


def _strip_quotes_span(text: str, start: int, end: int) -> tuple[int, int]:
    if end - start >= 2 and text[start] == text[end - 1] and text[start] in ('"', "'"):
        return start + 1, end - 1
    return start, end


def _is_type_branch(part: str) -> bool:
    token = part.strip()
    if not token:
        return False
    if "[" in token and token.endswith("]"):
        head = token.split("[", 1)[0].strip().rsplit(".", 1)[-1].lower()
        return head in _GENERIC_TYPE_NAMES or token.startswith("typing.")
    return token.rsplit(".", 1)[-1].lower() in _TYPE_NAMES


def _looks_like_type_annotation(expr: str) -> bool:
    stripped = expr.strip()
    if not stripped or stripped[0] in ('"', "'"):
        return False
    parts = stripped.split("|")
    return all(_is_type_branch(part) for part in parts)


def _parse_quoted_value(text: str, pos: int) -> tuple[int, int] | None:
    quote = text[pos]
    idx = pos + 1
    while idx < len(text):
        ch = text[idx]
        if ch in "\r\n":
            return None
        if ch == "\\" and idx + 1 < len(text):
            idx += 2
            continue
        if ch == quote:
            inner = text[pos + 1 : idx]
            if not inner.strip() or inner.startswith("[REDACTED:"):
                return None
            return pos + 1, idx
        idx += 1
    return None


def _is_empty_container_literal(text: str, pos: int) -> bool:
    if text[pos] not in ("{", "["):
        return False
    closing = "}" if text[pos] == "{" else "]"
    idx = pos + 1
    while idx < len(text) and text[idx] in " \t":
        idx += 1
    if idx >= len(text) or text[idx] != closing:
        return False
    after = idx + 1
    return after >= len(text) or text[after] in " \t\r\n,;)}]|#"


def _parse_unquoted_value(text: str, pos: int) -> tuple[int, int] | None:
    if _is_empty_container_literal(text, pos):
        return None
    end = pos
    while end < len(text) and text[end] not in " \t\r\n,;)}]|#":
        end += 1
    raw = text[pos:end]
    if not raw or raw.lower() in _PLACEHOLDER_VALUES or raw.startswith("[REDACTED:"):
        return None
    return pos, end


def _scan_type_before_equals(text: str, pos: int) -> tuple[str, int | None]:
    depth = 0
    idx = pos
    while idx < len(text):
        ch = text[idx]
        if ch in "\r\n":
            break
        if ch == "[":
            depth += 1
        elif ch == "]":
            if depth == 0:
                break
            depth -= 1
        elif depth == 0:
            if ch == "=":
                return text[pos:idx], idx + 1
            if ch in (",", ";", ")", "}"):
                break
        idx += 1
    return text[pos:idx], None


def extract_assignment_value(text: str, sep: str, pos: int) -> tuple[int, int] | None:
    n = len(text)
    while pos < n and text[pos] in " \t":
        pos += 1
    if pos >= n or text[pos] in "\r\n":
        return None
    if text[pos] in ('"', "'"):
        return _parse_quoted_value(text, pos)
    if text[pos:].startswith("[REDACTED:"):
        return None
    if sep == ":":
        prefix, eq_pos = _scan_type_before_equals(text, pos)
        if eq_pos is not None:
            if _looks_like_type_annotation(prefix):
                return extract_assignment_value(text, "=", eq_pos)
            # e.g. YAML/log key: foo=bar — stop before '=' only if it wasn't a type
        elif _looks_like_type_annotation(prefix):
            return None
    return _parse_unquoted_value(text, pos)


def _protected_hex_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for match in COMPILED_PATTERNS["diag_hex_id"].finditer(text):
        key = match.group("key").lower()
        expected_len = DIAGNOSTIC_HEX_LENGTHS.get(key)
        h_start, h_end = match.start("hex"), match.end("hex")
        if expected_len is not None and (h_end - h_start) == expected_len and _is_boundary_end(text, h_end):
            spans.append((h_start, h_end))
    return spans


def _is_protected(span: DetectionSpan, protected: list[tuple[int, int]]) -> bool:
    if span.category not in _NON_SECRET_PII_CATEGORIES:
        return False
    return any(p_start <= span.start and span.end <= p_end for p_start, p_end in protected)


def _collect_private_keys(text: str, spans: list[DetectionSpan]) -> None:
    prio = CATEGORY_PRIORITY["SECRET_PRIVATE_KEY"]
    pattern = COMPILED_PATTERNS["private_key_header"]
    pos = 0
    while pos < len(text):
        match = pattern.search(text, pos)
        if not match:
            break
        footer = f"-----END {match.group('label')}-----"
        end_idx = text.find(footer, match.end())
        if end_idx == -1:
            spans.append(DetectionSpan(match.start(), len(text), "SECRET_PRIVATE_KEY", prio))
            break
        block_end = end_idx + len(footer)
        spans.append(DetectionSpan(match.start(), block_end, "SECRET_PRIVATE_KEY", prio))
        pos = block_end


def _collect_conn_str(text: str, spans: list[DetectionSpan]) -> None:
    prio = CATEGORY_PRIORITY["SECRET_CONN_STR"]
    for match in COMPILED_PATTERNS["conn_str"].finditer(text):
        s, e = match.start("url"), match.end("url")
        while e > s and text[e - 1] in ".,;)]}":
            e -= 1
        if e > s:
            spans.append(DetectionSpan(s, e, "SECRET_CONN_STR", prio))


def _collect_bearer(text: str, spans: list[DetectionSpan], value_only: bool) -> None:
    prio = CATEGORY_PRIORITY["SECRET_BEARER"]
    if not value_only:
        for match in COMPILED_PATTERNS["bearer_header"].finditer(text):
            s, e = _strip_quotes_span(text, match.start("val"), match.end("val"))
            raw = text[s:e].strip()
            if not raw or raw.lower() in _PLACEHOLDER_VALUES or raw.startswith("[REDACTED:"):
                continue
            parts = raw.split()
            if parts[0].lower() in ("bearer", "basic") and len(parts) >= 2 and s == match.start("val"):
                second_end = raw.find(parts[1], len(parts[0])) + len(parts[1])
                e = s + second_end
            spans.append(DetectionSpan(s, e, "SECRET_BEARER", prio))
    for match in COMPILED_PATTERNS["bearer_scheme"].finditer(text):
        secret = match.group("secret")
        if len(secret) < 4 or secret.lower() in _BEARER_STOP_WORDS or secret.startswith("[REDACTED:"):
            continue
        spans.append(DetectionSpan(match.start(), match.end(), "SECRET_BEARER", prio))
    for match in COMPILED_PATTERNS["jwt"].finditer(text):
        spans.append(DetectionSpan(match.start(), match.end(), "SECRET_BEARER", prio))


def _collect_api_keys(text: str, spans: list[DetectionSpan], value_only: bool) -> None:
    prio = CATEGORY_PRIORITY["SECRET_API_KEY"]
    for match in COMPILED_PATTERNS["api_key_token"].finditer(text):
        spans.append(DetectionSpan(match.start(), match.end(), "SECRET_API_KEY", prio))
    if not value_only:
        for match in COMPILED_PATTERNS["api_key_assign"].finditer(text):
            val_span = extract_assignment_value(text, match.group("sep"), match.end())
            if val_span is not None:
                spans.append(DetectionSpan(val_span[0], val_span[1], "SECRET_API_KEY", prio))


def _collect_passwords(
    text: str,
    spans: list[DetectionSpan],
    custom_pattern: re.Pattern[str] | None,
) -> None:
    prio = CATEGORY_PRIORITY["CREDENTIAL_PASSWORD"]
    patterns = [COMPILED_PATTERNS["password_assign"]]
    if custom_pattern is not None:
        patterns.append(custom_pattern)
    for pattern in patterns:
        for match in pattern.finditer(text):
            val_span = extract_assignment_value(text, match.group("sep"), match.end())
            if val_span is not None:
                spans.append(DetectionSpan(val_span[0], val_span[1], "CREDENTIAL_PASSWORD", prio))


def _collect_cookies(text: str, spans: list[DetectionSpan]) -> None:
    prio = CATEGORY_PRIORITY["CREDENTIAL_COOKIE"]
    for match in COMPILED_PATTERNS["cookie_header"].finditer(text):
        s, e = _strip_quotes_span(text, match.start("val"), match.end("val"))
        raw = text[s:e].strip()
        if raw and raw.lower() not in _PLACEHOLDER_VALUES and not raw.startswith("[REDACTED:"):
            spans.append(DetectionSpan(s, e, "CREDENTIAL_COOKIE", prio))
    for match in COMPILED_PATTERNS["cookie_named"].finditer(text):
        s, e = _strip_quotes_span(text, match.start("val"), match.end("val"))
        raw = text[s:e].strip()
        if raw and raw.lower() not in _PLACEHOLDER_VALUES and not raw.startswith("[REDACTED:"):
            spans.append(DetectionSpan(s, e, "CREDENTIAL_COOKIE", prio))


def _collect_pii_text(
    text: str,
    enabled: set[str],
    national_profiles: set[str],
    spans: list[DetectionSpan],
) -> None:
    if "PII_EMAIL" in enabled:
        prio = CATEGORY_PRIORITY["PII_EMAIL"]
        for match in COMPILED_PATTERNS["email"].finditer(text):
            if valid_email(match.group("email")):
                spans.append(DetectionSpan(match.start("email"), match.end("email"), "PII_EMAIL", prio))
    if "PII_PHONE" in enabled:
        prio = CATEGORY_PRIORITY["PII_PHONE"]
        for key in ("phone_intl", "phone_paren", "phone_dashed", "phone_context"):
            for match in COMPILED_PATTERNS[key].finditer(text):
                s, e = match.start("phone"), match.end("phone")
                if _is_boundary_end(text, e) and valid_phone(text[s:e]):
                    spans.append(DetectionSpan(s, e, "PII_PHONE", prio))
    if "PII_CARD" in enabled:
        prio = CATEGORY_PRIORITY["PII_CARD"]
        for match in COMPILED_PATTERNS["card"].finditer(text):
            s, e = match.start("card"), match.end("card")
            if _is_boundary_end(text, e, "-") and valid_card_number(text[s:e]):
                spans.append(DetectionSpan(s, e, "PII_CARD", prio))
    if "PII_NATIONAL_ID" in enabled:
        _collect_national_ids(text, national_profiles, spans)
    if "PII_IP" in enabled:
        prio = CATEGORY_PRIORITY["PII_IP"]
        for match in COMPILED_PATTERNS["ipv4"].finditer(text):
            s, e = match.start("ip"), match.end("ip")
            if _is_boundary_end(text, e, ".") and valid_ipv4(text[s:e]):
                spans.append(DetectionSpan(s, e, "PII_IP", prio))
        for match in COMPILED_PATTERNS["ipv6"].finditer(text):
            s, e = match.start("ip"), match.end("ip")
            while e > s and text[e - 1] == ".":
                e -= 1
            if _is_boundary_end(text, e, ":") and valid_ipv6(text[s:e]):
                spans.append(DetectionSpan(s, e, "PII_IP", prio))


def _collect_national_ids(text: str, profiles: set[str], spans: list[DetectionSpan]) -> None:
    prio = CATEGORY_PRIORITY["PII_NATIONAL_ID"]
    if "ru_snils" in profiles:
        for key in ("snils_formatted", "snils_context"):
            for match in COMPILED_PATTERNS[key].finditer(text):
                s, e = match.start("snils"), match.end("snils")
                if _is_boundary_end(text, e, "-") and valid_snils(text[s:e]):
                    spans.append(DetectionSpan(s, e, "PII_NATIONAL_ID", prio))
    if "ru_inn" in profiles:
        for match in COMPILED_PATTERNS["inn_context"].finditer(text):
            s, e = match.start("inn"), match.end("inn")
            if valid_inn(text[s:e]):
                spans.append(DetectionSpan(s, e, "PII_NATIONAL_ID", prio))
    if "us_ssn" in profiles:
        for key in ("ssn_formatted", "ssn_context"):
            for match in COMPILED_PATTERNS[key].finditer(text):
                s, e = match.start("ssn"), match.end("ssn")
                if _is_boundary_end(text, e, "-") and valid_us_ssn(text[s:e]):
                    spans.append(DetectionSpan(s, e, "PII_NATIONAL_ID", prio))


def merge_and_redact(text: str, spans: list[DetectionSpan]) -> tuple[str, dict[str, int]]:
    if not spans:
        return text, {}
    ordered = sorted(spans, key=lambda sp: (sp.start, sp.priority, -(sp.end - sp.start)))
    merged: list[DetectionSpan] = []
    for sp in ordered:
        if sp.start >= sp.end:
            continue
        if merged and sp.start < merged[-1].end:
            prev = merged[-1]
            win_cat, win_prio = (sp.category, sp.priority) if sp.priority < prev.priority else (prev.category, prev.priority)
            merged[-1] = DetectionSpan(prev.start, max(prev.end, sp.end), win_cat, win_prio)
        else:
            merged.append(sp)
    parts: list[str] = []
    counts: dict[str, int] = {}
    cursor = 0
    for sp in merged:
        parts.append(text[cursor:sp.start])
        parts.append(f"[REDACTED:{sp.category}]")
        counts[sp.category] = counts.get(sp.category, 0) + 1
        cursor = sp.end
    parts.append(text[cursor:])
    return "".join(parts), counts


def clean_text_v1(
    text: str,
    config: Any,
    *,
    value_only: bool = False,
) -> tuple[str, dict[str, int]]:
    if not text:
        return text, {}
    enabled = set(config.categories)
    if value_only:
        enabled &= VALUE_ONLY_CATEGORIES
    if not enabled:
        return text, {}

    spans: list[DetectionSpan] = []
    if "SECRET_PRIVATE_KEY" in enabled:
        _collect_private_keys(text, spans)
    if "SECRET_CONN_STR" in enabled:
        _collect_conn_str(text, spans)
    if "SECRET_BEARER" in enabled:
        _collect_bearer(text, spans, value_only=value_only)
    if "SECRET_API_KEY" in enabled:
        _collect_api_keys(text, spans, value_only=value_only)
    if "CREDENTIAL_PASSWORD" in enabled and not value_only:
        custom_pat = compile_custom_key_pattern(config.customKeyNames)
        _collect_passwords(text, spans, custom_pat)
    if "CREDENTIAL_COOKIE" in enabled and not value_only:
        _collect_cookies(text, spans)

    nat_profiles = set(config.nationalIdProfiles or ())
    _collect_pii_text(text, enabled, nat_profiles, spans)

    if config.preserveHexIds and not value_only and spans:
        protected = _protected_hex_spans(text)
        if protected:
            spans = [sp for sp in spans if not _is_protected(sp, protected)]

    return merge_and_redact(text, spans)
