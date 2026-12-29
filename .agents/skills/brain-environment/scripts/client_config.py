"""Pure MCP configuration edits. Never log client data, access files or run commands."""
from __future__ import annotations

from importlib import import_module
from io import StringIO
import json
import re
from types import ModuleType
from typing import Any, Iterator

tomllib: ModuleType | None
try:
    tomllib = import_module("tomllib")
except ImportError:  # Python 3.9/3.10 still support the JSON clients.
    tomllib = None


def _key(client: str) -> str:
    if client == "codex":
        if tomllib is None:
            raise ValueError("Codex TOML requires Python 3.11+ with tomllib")
        return "mcp_servers"
    if client in ("claude", "antigravity"):
        return "mcpServers"
    raise ValueError("Unsupported MCP client")


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON member")
    return result


def _load(raw: bytes, key: str) -> dict[str, Any]:
    if not raw:
        return {}
    text = raw.decode("utf-8")
    if key in ("mcp_servers", "agents"):
        if tomllib is None:
            raise ValueError("Codex TOML requires Python 3.11+ with tomllib")
        root = tomllib.loads(text)
    else:
        root = json.loads(text, object_pairs_hook=_unique)
        # Reject non-finite numbers, including a decimal overflowing to infinity.
        json.dumps(root, allow_nan=False)
    if not isinstance(root, dict) or not isinstance(root.get(key, {}), dict):
        raise ValueError("Invalid MCP configuration")
    if not all(name and isinstance(value, dict) for name, value in root.get(key, {}).items()):
        raise ValueError("Invalid MCP server entry")
    return root


def load_toml_strict(raw: bytes) -> dict[str, Any]:
    """Parse TOML bytes with tomllib on Python 3.11+."""
    if tomllib is None:
        raise ValueError("Codex TOML requires Python 3.11+ with tomllib")
    if not raw:
        return {}
    loaded = tomllib.loads(raw.decode("utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError("Invalid TOML configuration")
    return loaded


def section_entries(client: str, raw: bytes, section: str) -> dict[str, dict]:
    """Return entries under one TOML table section (e.g. mcp_servers or agents)."""
    if client != "codex" or section not in ("mcp_servers", "agents"):
        raise ValueError("Unsupported section")
    try:
        records: dict[str, dict] = _load(raw, section).get(section, {})
        return records
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError("Malformed or ambiguous TOML configuration") from None


def servers(client: str, raw: bytes) -> dict[str, dict]:
    """Return native entries. They may contain credentials, so keep them private."""
    key = _key(client)
    try:
        records: dict[str, dict] = _load(raw, key).get(key, {})
        return records
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError("Malformed or ambiguous MCP configuration") from None


def _members(text: str, start: int) -> Iterator[tuple[str, int, int, int]]:
    """Locate members of one already parsed JSON object without rewriting its siblings."""
    decoder = json.JSONDecoder()

    def skip(index: int) -> int:
        while text[index] in " \t\r\n":
            index += 1
        return index

    pos = skip(start + 1)
    while text[pos] != "}":
        name, end = decoder.raw_decode(text, pos)
        value = skip(skip(end) + 1)
        _, end = decoder.raw_decode(text, value)
        yield name, pos, value, end
        pos = skip(end)
        if text[pos] == ",":
            pos = skip(pos + 1)


def _json_edit(text: str, name: str, entry: dict | None) -> str:
    if not text:
        return json.dumps({"mcpServers": {name: entry}}, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    start = text.index("{")
    for field, _, value, _ in _members(text, start):
        if field == "mcpServers":
            start = value
            break
    else:
        name, entry = "mcpServers", {name: entry}

    members = list(_members(text, start))
    encoded = json.dumps(entry, ensure_ascii=False, allow_nan=False)
    for index, (field, pos, value, end) in enumerate(members):
        if field != name:
            continue
        if entry is not None:
            return text[:value] + encoded + text[end:]
        if index:
            pos = members[index - 1][3]  # remove the preceding comma
        elif len(members) > 1:
            end = members[1][1]  # remove the following comma
        return text[:pos] + text[end:]
    at = members[-1][3] if members else start + 1
    separator = "," + text[start + 1:members[0][1]] if members else ""
    return text[:at] + separator + json.dumps(name, ensure_ascii=False) + ": " + encoded + text[at:]


def _toml_key(name: str) -> str:
    if re.fullmatch(r"[a-zA-Z0-9_-]+", name):
        return name
    return json.dumps(name, ensure_ascii=False).replace("\x7f", "\\u007f")


def _toml_value(value: Any) -> str:
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{_toml_key(k)} = {_toml_value(v)}" for k, v in value.items()) + "}"
    if type(value) not in (str, bool, int, float):
        raise ValueError("Unsupported TOML value")
    return json.dumps(value, ensure_ascii=False, allow_nan=False).replace("\x7f", "\\u007f")


def _toml_lines(text: str) -> Iterator[tuple[str, bool, str]]:
    """Locate headers and comments in valid TOML, including multiline strings and arrays."""
    quote, depth = "", 0
    for line in StringIO(text):
        header = not quote and not depth and line.lstrip(" \t").startswith("[")
        comment = line if not line.strip() else ""
        pos = 0
        while pos < len(line):
            char = line[pos]
            if quote:
                if quote[0] == '"' and char == "\\":
                    pos += 2
                    continue
                if line.startswith(quote, pos):
                    pos += len(quote)
                    if len(quote) == 3:
                        while pos < len(line) and line[pos] == quote[0]:
                            pos += 1
                    quote = ""
                    continue
            elif char in ("'", '"'):
                quote = char * 3 if line.startswith(char * 3, pos) else char
                pos += len(quote)
                continue
            elif char == "#":
                comment = line if not line[:pos].strip() else line[pos:]
                break
            elif char in "[{":
                depth += 1
            elif char in "]}":
                depth -= 1
            pos += 1
        yield line, header, comment


def _toml_edit(text: str, name: str, entry: dict | None, exists: bool, *, section: str = "mcp_servers") -> str:
    if tomllib is None:
        raise ValueError("Codex TOML requires Python 3.11+ with tomllib")
    newline = "\r\n" if "\r\n" in text else "\n"
    block = ""
    if entry is not None:
        rows = [f"[{section}.{_toml_key(name)}]"]
        rows.extend(f"{_toml_key(k)} = {_toml_value(v)}" for k, v in entry.items())
        block = newline.join(rows) + newline
    if not exists:
        return text + (newline if text and not text.endswith("\n") else "") + block

    output = []
    matched = selected = False
    for line, header, comment in _toml_lines(text):
        if header:
            table = tomllib.loads(line).get(section)
            selected = isinstance(table, dict) and name in table
            if selected and not matched:
                output.append(block)
                matched = True
        # Keep comments from the replaced table, including trailing comments.
        output.append(comment if selected else line)
    if not matched:
        raise ValueError("Unsupported inline or dotted server definition")
    return "".join(output)


def _equal(left: Any, right: Any) -> bool:
    """Do not treat integer 1 and boolean true as the same setting."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_equal(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_equal(x, y) for x, y in zip(left, right))
    return bool(left == right)


def replace_section(client: str, raw: bytes, section: str, name: str, entry: dict | None) -> bytes:
    """Replace or remove one TOML table under a specific section, preserving all other settings."""
    if client != "codex" or section not in ("mcp_servers", "agents"):
        raise ValueError("Unsupported section")
    if not isinstance(name, str) or not name.strip() or (entry is not None and not isinstance(entry, dict)):
        raise ValueError("Expected an entry name and a complete entry or None")
    try:
        expected = load_toml_strict(raw)
        if not isinstance(expected.get(section, {}), dict):
            raise ValueError("Invalid TOML section")
        records = expected.setdefault(section, {})
        if _equal(records.get(name), entry):
            return raw
        text = raw.decode("utf-8")
        result = _toml_edit(text, name, entry, name in records, section=section)
        encoded = result.encode("utf-8")
        checked = load_toml_strict(encoded)
        if entry is None:
            del records[name]
            if not records and section not in checked:
                del expected[section]
        else:
            records[name] = entry
        if not _equal(expected, checked):
            raise ValueError("Unrelated settings changed")
        return encoded
    except (ValueError, TypeError, RecursionError, OverflowError, IndexError, KeyError):
        raise ValueError("Cannot safely edit this TOML configuration or entry") from None


def replace(client: str, raw: bytes, name: str, entry: dict | None) -> bytes:
    """Replace one complete native server entry, or remove it with None. No-op edits retain every byte."""
    key = _key(client)
    if not isinstance(name, str) or not name.strip() or (entry is not None and not isinstance(entry, dict)):
        raise ValueError("Expected an MCP server name and a complete entry or None")
    try:
        expected = _load(raw, key)
        records = expected.setdefault(key, {})
        if _equal(records.get(name), entry):
            return raw
        text = raw.decode("utf-8")
        if client == "codex":
            result = _toml_edit(text, name, entry, name in records, section="mcp_servers")
        else:
            result = _json_edit(text, name, entry)
        encoded = result.encode("utf-8")
        checked = _load(encoded, key)
        if entry is None:
            del records[name]
            if not records and key not in checked:
                del expected[key]  # last implicit TOML parent disappeared with its child
        else:
            records[name] = entry
        if not _equal(expected, checked):
            raise ValueError("Unrelated settings changed")
        return encoded
    except (ValueError, TypeError, RecursionError, OverflowError, IndexError, KeyError):
        raise ValueError("Cannot safely edit this MCP configuration or entry") from None
