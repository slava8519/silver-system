"""Strict pure-Python JSON, TOML, and limited YAML frontmatter parsers."""

from __future__ import annotations

import importlib
import json
import re
from typing import Any

_BARE_KEY_RE = re.compile(r"[A-Za-z0-9_-]+")
_INT_RE = re.compile(r"^[+-]?(?:0|[1-9](?:_?[0-9])*)$")
_RADIX_INT_RE = re.compile(r"^0(?:x[0-9A-Fa-f](?:_?[0-9A-Fa-f])*|o[0-7](?:_?[0-7])*|b[01](?:_?[01])*)$")
_FLOAT_RE = re.compile(
    r"^[+-]?(?:0|[1-9](?:_?[0-9])*)(?:\.[0-9](?:_?[0-9])*(?:[eE][+-]?[0-9](?:_?[0-9])*)?|[eE][+-]?[0-9](?:_?[0-9])*)$"
)
_DATE_RE = re.compile(
    r"^(?:\d{4}-\d{2}-\d{2}(?:[Tt ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})?)?|\d{2}:\d{2}:\d{2}(?:\.\d+)?)$"
)
_ESCAPES = {"b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r", '"': '"', "\\": "\\"}
_YAML_INT_RE = re.compile(r"^-?(?:0|[1-9][0-9]*)$")
_FORBIDDEN_YAML_PREFIXES = ("!", "&", "*", "@", "`", "%", "|", ">", "?")


class TomlParser:
    """Minimal Python 3.9 fallback TOML parser rejecting duplicate keys and conflicts."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0
        self.length = len(text)
        self._header_tables: set[int] = set()
        self._dotted_tables: set[int] = set()
        self._frozen_tables: set[int] = set()
        self._aot_lists: set[int] = set()

    def _skip_horiz(self) -> None:
        while self.pos < self.length and self.text[self.pos] in " \t":
            self.pos += 1

    def _skip_ws_and_comments(self, *, newlines: bool) -> None:
        while self.pos < self.length:
            ch = self.text[self.pos]
            if ch in " \t" or (newlines and ch in "\r\n"):
                self.pos += 1
            elif ch == "#":
                while self.pos < self.length and self.text[self.pos] not in "\r\n":
                    self.pos += 1
                if not newlines:
                    break
            else:
                break

    def _expect_line_end(self) -> None:
        self._skip_ws_and_comments(newlines=False)
        if self.pos < self.length:
            if self.text[self.pos] == "\r":
                self.pos += 1
            if self.pos < self.length and self.text[self.pos] == "\n":
                self.pos += 1
                return
            if self.pos < self.length:
                raise ValueError("Unexpected trailing TOML content")

    def _read_basic_string(self, *, multiline: bool) -> str:
        delim = '"""' if multiline else '"'
        self.pos += len(delim)
        if multiline:
            self.pos += 2 if self.text.startswith("\r\n", self.pos) else (1 if self.text.startswith("\n", self.pos) else 0)
        chars: list[str] = []
        while self.pos < self.length:
            if multiline and self.text.startswith('"""', self.pos):
                self.pos += 3
                extra = 0
                while extra < 2 and self.pos < self.length and self.text[self.pos] == '"':
                    chars.append('"')
                    self.pos += 1
                    extra += 1
                return "".join(chars)
            ch = self.text[self.pos]
            if not multiline and ch == '"':
                self.pos += 1
                return "".join(chars)
            if not multiline and ch in "\r\n":
                raise ValueError("Unterminated TOML string")
            if ch == "\\":
                self.pos += 1
                if self.pos >= self.length:
                    raise ValueError("Unterminated TOML escape")
                esc = self.text[self.pos]
                if esc in _ESCAPES:
                    chars.append(_ESCAPES[esc])
                    self.pos += 1
                elif esc in ("u", "U"):
                    width = 4 if esc == "u" else 8
                    self.pos += 1
                    hex_part = self.text[self.pos:self.pos + width]
                    if len(hex_part) != width or not all(c in "0123456789abcdefABCDEF" for c in hex_part):
                        raise ValueError("Invalid TOML unicode escape")
                    chars.append(chr(int(hex_part, 16)))
                    self.pos += width
                elif multiline and esc in " \t\r\n":
                    while self.pos < self.length and self.text[self.pos] in " \t":
                        self.pos += 1
                    if self.text.startswith("\r\n", self.pos):
                        self.pos += 2
                    elif self.text.startswith("\n", self.pos):
                        self.pos += 1
                    else:
                        raise ValueError("Invalid TOML line-ending backslash")
                    while self.pos < self.length and self.text[self.pos] in " \t\r\n":
                        self.pos += 1
                else:
                    raise ValueError("Invalid TOML escape")
            else:
                chars.append(ch)
                self.pos += 1
        raise ValueError("Unterminated TOML string")

    def _read_literal_string(self, *, multiline: bool) -> str:
        delim = "'''" if multiline else "'"
        self.pos += len(delim)
        if multiline:
            self.pos += 2 if self.text.startswith("\r\n", self.pos) else (1 if self.text.startswith("\n", self.pos) else 0)
        chars: list[str] = []
        while self.pos < self.length:
            if multiline and self.text.startswith("'''", self.pos):
                self.pos += 3
                extra = 0
                while extra < 2 and self.pos < self.length and self.text[self.pos] == "'":
                    chars.append("'")
                    self.pos += 1
                    extra += 1
                return "".join(chars)
            ch = self.text[self.pos]
            if not multiline and ch == "'":
                self.pos += 1
                return "".join(chars)
            if not multiline and ch in "\r\n":
                raise ValueError("Unterminated TOML literal string")
            chars.append(ch)
            self.pos += 1
        raise ValueError("Unterminated TOML literal string")

    def _read_key_part(self) -> str:
        self._skip_horiz()
        if self.pos >= self.length:
            raise ValueError("Expected TOML key")
        ch = self.text[self.pos]
        if ch in ('"', "'"):
            if self.text.startswith(ch * 3, self.pos):
                raise ValueError("Multiline string cannot be a TOML key")
            return self._read_basic_string(multiline=False) if ch == '"' else self._read_literal_string(multiline=False)
        match = _BARE_KEY_RE.match(self.text, self.pos)
        if match is None:
            raise ValueError("Invalid TOML key")
        self.pos = match.end()
        return match.group(0)

    def _read_key_path(self) -> list[str]:
        parts = [self._read_key_part()]
        while True:
            self._skip_horiz()
            if self.pos < self.length and self.text[self.pos] == ".":
                self.pos += 1
                parts.append(self._read_key_part())
            else:
                return parts

    def _read_array(self) -> list[Any]:
        self.pos += 1
        items: list[Any] = []
        while True:
            self._skip_ws_and_comments(newlines=True)
            if self.pos >= self.length:
                raise ValueError("Unterminated TOML array")
            if self.text[self.pos] == "]":
                self.pos += 1
                return items
            items.append(self._read_value())
            self._skip_ws_and_comments(newlines=True)
            if self.pos >= self.length:
                raise ValueError("Unterminated TOML array")
            if self.text[self.pos] == ",":
                self.pos += 1
            elif self.text[self.pos] == "]":
                self.pos += 1
                return items
            else:
                raise ValueError("Expected ',' or ']' in TOML array")

    def _read_inline_table(self) -> dict[str, Any]:
        self.pos += 1
        table: dict[str, Any] = {}
        self._skip_horiz()
        if self.pos < self.length and self.text[self.pos] == "}":
            self.pos += 1
        else:
            while True:
                key_path = self._read_key_path()
                self._skip_horiz()
                if self.pos >= self.length or self.text[self.pos] != "=":
                    raise ValueError("Expected '=' in TOML inline table")
                self.pos += 1
                self._set_key(table, key_path, self._read_value())
                self._skip_horiz()
                if self.pos >= self.length:
                    raise ValueError("Unterminated TOML inline table")
                if self.text[self.pos] == ",":
                    self.pos += 1
                    self._skip_horiz()
                elif self.text[self.pos] == "}":
                    self.pos += 1
                    break
                else:
                    raise ValueError("Expected ',' or '}' in TOML inline table")
        self._frozen_tables.add(id(table))
        return table

    def _read_value(self) -> Any:
        self._skip_horiz()
        if self.pos >= self.length:
            raise ValueError("Expected TOML value")
        ch = self.text[self.pos]
        if ch == '"':
            return self._read_basic_string(multiline=self.text.startswith('"""', self.pos))
        if ch == "'":
            return self._read_literal_string(multiline=self.text.startswith("'''", self.pos))
        if ch == "[":
            return self._read_array()
        if ch == "{":
            return self._read_inline_table()
        start = self.pos
        while self.pos < self.length and self.text[self.pos] not in " \t\r\n#,]}":
            self.pos += 1
        token = self.text[start:self.pos]
        if not token:
            raise ValueError("Expected TOML value")
        if token in ("true", "false"):
            return token == "true"
        if token in {"inf", "+inf", "-inf", "nan", "+nan", "-nan"}:
            return float(token)
        if _RADIX_INT_RE.match(token):
            return int(token.replace("_", ""), 0)
        if _INT_RE.match(token):
            return int(token.replace("_", ""))
        if _FLOAT_RE.match(token):
            return float(token.replace("_", ""))
        if _DATE_RE.match(token):
            return token
        raise ValueError("Unsupported TOML value")

    def _set_key(self, target: dict[str, Any], path: list[str], value: Any) -> None:
        node = target
        for part in path[:-1]:
            child = node.get(part)
            if child is None:
                child = {}
                node[part] = child
            elif not isinstance(child, dict):
                raise ValueError("TOML key conflict")
            elif id(child) in self._header_tables or id(child) in self._frozen_tables:
                raise ValueError("Cannot reopen TOML table with dotted key")
            self._dotted_tables.add(id(child))
            node = child
        if path[-1] in node:
            raise ValueError("Duplicate TOML key")
        node[path[-1]] = value

    def parse(self) -> dict[str, Any]:
        root: dict[str, Any] = {}
        current: dict[str, Any] = root
        for state in (self._header_tables, self._dotted_tables, self._frozen_tables, self._aot_lists):
            state.clear()
        while True:
            self._skip_ws_and_comments(newlines=True)
            if self.pos >= self.length:
                return root
            if self.text.startswith("[[", self.pos):
                self.pos += 2
                path = self._read_key_path()
                self._skip_horiz()
                if not self.text.startswith("]]", self.pos):
                    raise ValueError("Expected ']]' in TOML array table header")
                self.pos += 2
                self._expect_line_end()
                current = self._open_table(root, path, array=True)
            elif self.text[self.pos] == "[":
                self.pos += 1
                path = self._read_key_path()
                self._skip_horiz()
                if self.pos >= self.length or self.text[self.pos] != "]":
                    raise ValueError("Expected ']' in TOML table header")
                self.pos += 1
                self._expect_line_end()
                current = self._open_table(root, path, array=False)
            else:
                key_path = self._read_key_path()
                self._skip_horiz()
                if self.pos >= self.length or self.text[self.pos] != "=":
                    raise ValueError("Expected '=' in TOML assignment")
                self.pos += 1
                value = self._read_value()
                self._expect_line_end()
                self._set_key(current, key_path, value)

    def _open_table(self, root: dict[str, Any], path: list[str], *, array: bool) -> dict[str, Any]:
        node = root
        for part in path[:-1]:
            child = node.get(part)
            if child is None:
                child = {}
                node[part] = child
            elif isinstance(child, list) and child and id(child) in self._aot_lists:
                child = child[-1]
            if not isinstance(child, dict):
                raise ValueError("Invalid TOML table path")
            if id(child) in self._frozen_tables:
                raise ValueError("Cannot extend inline TOML table")
            node = child
        leaf = path[-1]
        if array:
            items = node.get(leaf)
            if items is None:
                items = []
                node[leaf] = items
                self._aot_lists.add(id(items))
            elif not isinstance(items, list) or id(items) not in self._aot_lists:
                raise ValueError("TOML array table conflict")
            entry: dict[str, Any] = {}
            items.append(entry)
            return entry
        existing = node.get(leaf)
        if existing is None:
            table: dict[str, Any] = {}
            node[leaf] = table
            self._header_tables.add(id(table))
            return table
        if not isinstance(existing, dict):
            raise ValueError("TOML table conflict")
        if id(existing) in self._header_tables or id(existing) in self._dotted_tables or id(existing) in self._frozen_tables:
            raise ValueError("Duplicate TOML table")
        self._header_tables.add(id(existing))
        return existing


def _unique_json_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"invalid_json_constant:{token}")


def parse_json_strict(raw: str) -> Any:
    """Parse JSON while rejecting duplicate keys and NaN/Infinity constants."""
    return json.loads(raw, object_pairs_hook=_unique_json_pairs, parse_constant=_reject_json_constant)


def parse_toml_strict(raw: str) -> dict[str, Any]:
    """Parse TOML with tomllib (3.11+) or pure-Python fallback (3.9+), rejecting duplicates."""
    try:
        tomllib = importlib.import_module("tomllib")
    except ImportError:
        return TomlParser(raw).parse()
    loaded = tomllib.loads(raw)
    if not isinstance(loaded, dict):
        raise ValueError("Invalid TOML configuration")
    return loaded


def _strip_yaml_comment(text: str) -> str:
    quote = ""
    i = 0
    while i < len(text):
        ch = text[i]
        if quote == '"':
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                quote = ""
        elif quote == "'":
            if ch == "'" and i + 1 < len(text) and text[i + 1] == "'":
                i += 2
                continue
            if ch == "'":
                quote = ""
        elif ch in ('"', "'"):
            quote = ch
        elif ch == "#" and (i == 0 or text[i - 1] in " \t"):
            return text[:i].rstrip()
        i += 1
    if quote:
        raise ValueError("unterminated_yaml_quote")
    return text.rstrip()


def _parse_yaml_quoted(text: str, quote: str) -> tuple[str, int]:
    if quote == '"':
        try:
            val, end = json.JSONDecoder().raw_decode(text)
        except ValueError:
            raise ValueError("invalid_yaml_quote") from None
        if not isinstance(val, str):
            raise ValueError("invalid_yaml_quote")
        return val, end
    chars: list[str] = []
    i = 1
    while i < len(text):
        ch = text[i]
        if ch == "'":
            if i + 1 < len(text) and text[i + 1] == "'":
                chars.append("'")
                i += 2
                continue
            return "".join(chars), i + 1
        chars.append(ch)
        i += 1
    raise ValueError("unterminated_yaml_quote")


def _parse_yaml_flow(text: str) -> tuple[Any, int]:
    s = text.lstrip()
    offset = len(text) - len(s)
    if not s or s[0] in _FORBIDDEN_YAML_PREFIXES:
        raise ValueError("forbidden_yaml_syntax")
    if s[0] in ('"', "'"):
        val, consumed = _parse_yaml_quoted(s, s[0])
        return val, offset + consumed
    if s[0] in ("[", "{"):
        is_list = s[0] == "["
        closing = "]" if is_list else "}"
        items: list[Any] = []
        mapping: dict[str, Any] = {}
        pos = 1
        while True:
            while pos < len(s) and s[pos] in " \t":
                pos += 1
            if pos >= len(s):
                raise ValueError("unterminated_yaml_flow")
            if s[pos] == closing:
                return (items if is_list else mapping), offset + pos + 1
            if is_list:
                item, consumed = _parse_yaml_flow(s[pos:])
                items.append(item)
                pos += consumed
            else:
                key, consumed = _parse_yaml_flow_key(s[pos:])
                if key == "<<":
                    raise ValueError("forbidden_yaml_key")
                if key in mapping:
                    raise ValueError("duplicate_yaml_key")
                pos += consumed
                while pos < len(s) and s[pos] in " \t":
                    pos += 1
                if pos >= len(s) or s[pos] != ":":
                    raise ValueError("expected_yaml_colon")
                pos += 1
                val, val_consumed = _parse_yaml_flow(s[pos:])
                mapping[key] = val
                pos += val_consumed
            while pos < len(s) and s[pos] in " \t":
                pos += 1
            if pos < len(s) and s[pos] == ",":
                pos += 1
            elif pos < len(s) and s[pos] == closing:
                return (items if is_list else mapping), offset + pos + 1
            else:
                raise ValueError("expected_yaml_flow_comma")
    end = 0
    while end < len(s) and s[end] not in ",]}":
        end += 1
    return _coerce_yaml_scalar(s[:end].strip()), offset + end


def _parse_yaml_flow_key(text: str) -> tuple[str, int]:
    s = text.lstrip()
    offset = len(text) - len(s)
    if not s or s[0] in _FORBIDDEN_YAML_PREFIXES:
        raise ValueError("forbidden_yaml_key")
    if s[0] in ('"', "'"):
        key, consumed = _parse_yaml_quoted(s, s[0])
        return key, offset + consumed
    idx = 0
    while idx < len(s) and s[idx] != ":":
        if s[idx] in ",{}[]":
            raise ValueError("invalid_yaml_key")
        idx += 1
    key = s[:idx].strip()
    if not key:
        raise ValueError("empty_yaml_key")
    return key, offset + idx


def _coerce_yaml_scalar(token: str) -> Any:
    if not token or token in ("null", "Null", "NULL", "~"):
        return None
    if token[0] in _FORBIDDEN_YAML_PREFIXES or token == "<<" or " &" in token or " *" in token or " !" in token:
        raise ValueError("forbidden_yaml_scalar")
    if token in ("true", "True", "TRUE"):
        return True
    if token in ("false", "False", "FALSE"):
        return False
    if _YAML_INT_RE.fullmatch(token):
        return int(token)
    return token


def _parse_yaml_inline_value(text: str) -> Any:
    s = text.strip()
    if not s:
        return None
    if s[0] in _FORBIDDEN_YAML_PREFIXES:
        raise ValueError("forbidden_yaml_syntax")
    if s[0] in ('"', "'", "[", "{"):
        val, consumed = _parse_yaml_quoted(s, s[0]) if s[0] in ('"', "'") else _parse_yaml_flow(s)
        if s[consumed:].strip():
            raise ValueError("trailing_yaml_content")
        return val
    return _coerce_yaml_scalar(s)


def _split_yaml_key_value(content: str) -> tuple[str, str] | None:
    if content.startswith(('"', "'")):
        key, consumed = _parse_yaml_quoted(content, content[0])
        rest = content[consumed:].lstrip()
        if not rest.startswith(":") or (len(rest) > 1 and rest[1] not in " \t"):
            return None
        return key, rest[1:].strip()
    quote = ""
    i = 0
    while i < len(content):
        ch = content[i]
        if quote == '"' and ch == "\\":
            i += 2
            continue
        if ch in ('"', "'"):
            quote = ch if not quote else ("" if quote == ch else quote)
        elif not quote and ch == ":" and (i + 1 == len(content) or content[i + 1] in " \t"):
            key = content[:i].strip()
            if not key or key[0] in _FORBIDDEN_YAML_PREFIXES or key == "<<":
                raise ValueError("forbidden_yaml_key")
            return key, content[i + 1:].strip()
        i += 1
    return None


def _read_yaml_value(tokens: list[tuple[int, str]], idx: int, indent: int, rest: str, *, allow_same_list: bool) -> tuple[Any, int]:
    if rest:
        return _parse_yaml_inline_value(rest), idx
    if idx < len(tokens):
        nxt_indent, nxt_content = tokens[idx]
        if nxt_indent > indent or (allow_same_list and nxt_indent == indent and (nxt_content == "-" or nxt_content.startswith("- "))):
            return _parse_yaml_block(tokens, idx, indent + 1 if nxt_indent > indent else indent)
    return None, idx


def _parse_yaml_block(tokens: list[tuple[int, str]], idx: int, min_indent: int) -> tuple[Any, int]:
    if idx >= len(tokens) or tokens[idx][0] < min_indent:
        return {}, idx
    indent, content = tokens[idx]
    if content == "-" or content.startswith("- "):
        return _parse_yaml_list(tokens, idx, indent)
    return _parse_yaml_map(tokens, idx, indent)


def _parse_yaml_map(tokens: list[tuple[int, str]], idx: int, indent: int) -> tuple[dict[str, Any], int]:
    mapping: dict[str, Any] = {}
    while idx < len(tokens):
        cur_indent, content = tokens[idx]
        if cur_indent < indent or content == "-" or content.startswith("- "):
            break
        if cur_indent > indent:
            raise ValueError("unexpected_yaml_indent")
        pair = _split_yaml_key_value(content)
        if pair is None or pair[0] == "<<":
            raise ValueError("invalid_yaml_key")
        if pair[0] in mapping:
            raise ValueError("duplicate_yaml_key")
        val, idx = _read_yaml_value(tokens, idx + 1, indent, pair[1], allow_same_list=True)
        mapping[pair[0]] = val
    return mapping, idx


def _parse_yaml_list(tokens: list[tuple[int, str]], idx: int, indent: int) -> tuple[list[Any], int]:
    items: list[Any] = []
    while idx < len(tokens):
        cur_indent, content = tokens[idx]
        if cur_indent < indent or cur_indent > indent or not (content == "-" or content.startswith("- ")):
            break
        rest = content[1:].lstrip(" ") if len(content) > 1 else ""
        idx += 1
        if not rest:
            val, idx = _read_yaml_value(tokens, idx, indent, "", allow_same_list=False)
            items.append(val)
            continue
        pair = _split_yaml_key_value(rest)
        if pair is None:
            items.append(_parse_yaml_inline_value(rest))
            continue
        item_indent = indent + (len(content) - len(rest))
        item_map: dict[str, Any] = {}
        item_map[pair[0]], idx = _read_yaml_value(tokens, idx, item_indent, pair[1], allow_same_list=False)
        while idx < len(tokens) and tokens[idx][0] == item_indent and not (tokens[idx][1] == "-" or tokens[idx][1].startswith("- ")):
            sib_pair = _split_yaml_key_value(tokens[idx][1])
            if sib_pair is None or sib_pair[0] == "<<":
                raise ValueError("invalid_yaml_key")
            if sib_pair[0] in item_map:
                raise ValueError("duplicate_yaml_key")
            item_map[sib_pair[0]], idx = _read_yaml_value(tokens, idx + 1, item_indent, sib_pair[1], allow_same_list=False)
        items.append(item_map)
    return items, idx


def parse_yaml_frontmatter(raw: str) -> dict[str, Any]:
    """Parse strict limited YAML frontmatter without tags, anchors, aliases, merge, or duplicate keys."""
    lines = raw.splitlines()
    if not lines or lines[0].rstrip() != "---":
        raise ValueError("missing_yaml_frontmatter")
    end_idx = next((i for i in range(1, len(lines)) if lines[i].rstrip() == "---"), -1)
    if end_idx < 0:
        raise ValueError("unterminated_yaml_frontmatter")
    tokens: list[tuple[int, str]] = []
    for line in lines[1:end_idx]:
        if "\t" in line:
            raise ValueError("yaml_tab_indent")
        stripped = _strip_yaml_comment(line)
        body = stripped.lstrip(" ")
        if body:
            if body == "..." or body.startswith("%"):
                raise ValueError("forbidden_yaml_syntax")
            tokens.append((len(stripped) - len(body), body))
    if not tokens:
        raise ValueError("empty_yaml_frontmatter")
    result, consumed = _parse_yaml_block(tokens, 0, 0)
    if consumed != len(tokens) or not isinstance(result, dict):
        raise ValueError("invalid_yaml_frontmatter")
    return result
