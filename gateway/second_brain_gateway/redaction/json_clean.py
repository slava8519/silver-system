"""Strict JSON parsing, DecodeBudget tracking, and v2 structural redaction."""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
from typing import Any

from .detectors import DIAGNOSTIC_HEX_LENGTHS, SENSITIVE_KEY_CATEGORIES
from .text_clean import clean_text_v1


@dataclass
class DecodeBudget:
    remaining: int

    def consume(self, byte_count: int, *, error: str = "redaction") -> None:
        if byte_count > self.remaining:
            raise ValueError(error)
        self.remaining -= byte_count


def json_text_strip(value: str) -> str:
    return value.lstrip().removeprefix("\ufeff").lstrip()


def compact_json(data: Any) -> str:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def validate_raw_tree(root: Any) -> None:
    stack: list[Any] = [root]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if "\x00" in item:
                raise ValueError("redaction")
            try:
                item.encode("utf-8")
            except UnicodeEncodeError:
                raise ValueError("redaction") from None
        elif isinstance(item, float):
            if not math.isfinite(item):
                raise ValueError("redaction")
        elif isinstance(item, dict):
            for key, child in item.items():
                if not isinstance(key, str) or "\x00" in key:
                    raise ValueError("redaction")
                try:
                    key.encode("utf-8")
                except UnicodeEncodeError:
                    raise ValueError("redaction") from None
                stack.append(child)
        elif isinstance(item, list):
            stack.extend(item)


def _strict_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("redaction")
    for key in result:
        if "\x00" in key:
            raise ValueError("redaction")
        try:
            key.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("redaction") from None
    return result


def _reject_constant(_value: str) -> Any:
    raise ValueError("redaction")


def strict_json_loads(text: str) -> Any:
    if "\x00" in text:
        raise ValueError("redaction")
    try:
        text.encode("utf-8")
        parsed = json.loads(text, object_pairs_hook=_strict_pairs, parse_constant=_reject_constant)
    except (ValueError, TypeError, RecursionError, OverflowError, UnicodeEncodeError):
        raise ValueError("redaction") from None
    validate_raw_tree(parsed)
    return parsed


def _merge_counts(target: dict[str, int], added: dict[str, int]) -> None:
    for key, val in added.items():
        if val > 0:
            target[key] = target.get(key, 0) + val


def _is_preserved_hex_id(key_folded: str, value: Any) -> bool:
    expected_len = DIAGNOSTIC_HEX_LENGTHS.get(key_folded)
    if expected_len is None or not isinstance(value, str) or len(value) != expected_len:
        return False
    return all(ch in "0123456789abcdefABCDEF" for ch in value)


def _clean_string_leaf(
    value: str,
    rule: Any,
    budget: DecodeBudget,
    depth: int,
    path: tuple[str, ...],
    counts: dict[str, int],
    ctx: tuple[set[str], set[str], set[str], set[str]],
) -> str:
    _, _, text_fields, _ = ctx
    stripped = json_text_strip(value)
    path_str = ".".join(path)
    if path_str in text_fields:
        if stripped.startswith(("{", "[")) and depth + 1 <= rule.redactText.maxDepth:
            try:
                raw_len = len(value.encode("utf-8"))
            except UnicodeEncodeError:
                raise ValueError("redaction") from None
            if raw_len <= budget.remaining:
                try:
                    parsed = strict_json_loads(stripped)
                except ValueError:
                    parsed = None
                if isinstance(parsed, (dict, list)):
                    budget.consume(raw_len)
                    cleaned = _clean_node(parsed, rule, budget, depth + 1, path, counts, ctx)
                    return compact_json(cleaned)
        cleaned_text, str_counts = clean_text_v1(value, rule.redactText)
        _merge_counts(counts, str_counts)
        return cleaned_text

    if stripped.startswith(("{", "[", '"')):
        if depth + 1 > rule.redactText.maxDepth:
            raise ValueError("redaction")
        try:
            raw_len = len(value.encode("utf-8"))
        except UnicodeEncodeError:
            raise ValueError("redaction") from None
        budget.consume(raw_len, error="redaction")
        parsed = strict_json_loads(stripped)
        cleaned = _clean_node(parsed, rule, budget, depth + 1, path, counts, ctx)
        return compact_json(cleaned)

    cleaned_text, str_counts = clean_text_v1(value, rule.redactText)
    _merge_counts(counts, str_counts)
    return cleaned_text


def _clean_dict(
    node: dict[str, Any],
    rule: Any,
    budget: DecodeBudget,
    depth: int,
    path: tuple[str, ...],
    counts: dict[str, int],
    ctx: tuple[set[str], set[str], set[str], set[str]],
) -> dict[str, Any]:
    redact_keys, custom_keys, _, enabled_categories = ctx
    cleaned: dict[str, Any] = {}
    seen_keys: set[str] = set()
    for key, child in node.items():
        kf = key.casefold()
        if kf in redact_keys:
            counts["FIELD_REMOVED"] = counts.get("FIELD_REMOVED", 0) + 1
            continue
        new_key, key_counts = clean_text_v1(key, rule.redactText, value_only=True)
        _merge_counts(counts, key_counts)
        if new_key in seen_keys:
            raise ValueError("redaction")
        seen_keys.add(new_key)

        sensitive_cat: str | None = None
        if kf in SENSITIVE_KEY_CATEGORIES:
            cand = SENSITIVE_KEY_CATEGORIES[kf]
            if cand in enabled_categories:
                sensitive_cat = cand
        elif kf in custom_keys and "CREDENTIAL_PASSWORD" in enabled_categories:
            sensitive_cat = "CREDENTIAL_PASSWORD"

        if sensitive_cat is not None:
            if child is not None and child != "":
                cleaned[new_key] = f"[REDACTED:{sensitive_cat}]"
                counts[sensitive_cat] = counts.get(sensitive_cat, 0) + 1
            else:
                cleaned[new_key] = child
            continue

        if rule.redactText.preserveHexIds and _is_preserved_hex_id(kf, child):
            cleaned[new_key] = child
            continue

        cleaned[new_key] = _clean_node(child, rule, budget, depth + 1, (*path, key), counts, ctx)
    return cleaned


def _clean_node(
    value: Any,
    rule: Any,
    budget: DecodeBudget,
    depth: int,
    path: tuple[str, ...],
    counts: dict[str, int],
    ctx: tuple[set[str], set[str], set[str], set[str]],
) -> Any:
    if depth > rule.redactText.maxDepth:
        raise ValueError("redaction")
    if isinstance(value, dict):
        return _clean_dict(value, rule, budget, depth, path, counts, ctx)
    if isinstance(value, list):
        elem_path = ("[]",) if not path else (*path[:-1], f"{path[-1]}[]")
        return [_clean_node(item, rule, budget, depth + 1, elem_path, counts, ctx) for item in value]
    if isinstance(value, str):
        return _clean_string_leaf(value, rule, budget, depth, path, counts, ctx)
    return value


def clean_json_v2(
    value: Any,
    rule: Any,
    budget: DecodeBudget,
    *,
    depth: int = 0,
) -> tuple[Any, dict[str, int]]:
    counts: dict[str, int] = {}
    ctx = (
        {k.casefold() for k in rule.redact},
        {k.casefold() for k in rule.redactText.customKeyNames},
        set(rule.textFields),
        set(rule.redactText.categories),
    )
    cleaned = _clean_node(value, rule, budget, depth, (), counts, ctx)
    return cleaned, counts
