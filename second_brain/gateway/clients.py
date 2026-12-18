"""Offline inspection hints, restricted to standard project files. Never launch client commands."""

from __future__ import annotations

import importlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

from .store import binding_current, profile, transaction, vault_key

_BARE_KEY_RE = re.compile(r"[A-Za-z0-9_-]+")
_INT_RE = re.compile(r"^[+-]?(?:0|[1-9](?:_?[0-9])*)$")
_RADIX_INT_RE = re.compile(r"^0(?:x[0-9A-Fa-f](?:_?[0-9A-Fa-f])*|o[0-7](?:_?[0-7])*|b[01](?:_?[01])*)$")
_FLOAT_RE = re.compile(
    r"^[+-]?(?:0|[1-9](?:_?[0-9])*)(?:\.[0-9](?:_?[0-9])*(?:[eE][+-]?[0-9](?:_?[0-9])*)?|[eE][+-]?[0-9](?:_?[0-9])*)$"
)
_DATE_RE = re.compile(r"^(?:\d{4}-\d{2}-\d{2}(?:[Tt ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})?)?|\d{2}:\d{2}:\d{2}(?:\.\d+)?)$")
_ESCAPES = {"b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r", '"': '"', "\\": "\\"}


class _TomlParser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0
        self.length = len(text)

    def _skip_horiz(self) -> None:
        while self.pos < self.length and self.text[self.pos] in " \t":
            self.pos += 1

    def _skip_ws_and_comments(self, *, newlines: bool) -> None:
        while self.pos < self.length:
            ch = self.text[self.pos]
            if ch in " \t":
                self.pos += 1
            elif newlines and ch in "\r\n":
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
            if self.text.startswith("\r\n", self.pos):
                self.pos += 2
            elif self.text.startswith("\n", self.pos):
                self.pos += 1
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
            if self.text.startswith("\r\n", self.pos):
                self.pos += 2
            elif self.text.startswith("\n", self.pos):
                self.pos += 1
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
        if ch == '"':
            if self.text.startswith('"""', self.pos):
                raise ValueError("Multiline string cannot be a TOML key")
            return self._read_basic_string(multiline=False)
        if ch == "'":
            if self.text.startswith("'''", self.pos):
                raise ValueError("Multiline string cannot be a TOML key")
            return self._read_literal_string(multiline=False)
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
            return table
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
                return table
            else:
                raise ValueError("Expected ',' or '}' in TOML inline table")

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
        if token == "true":
            return True
        if token == "false":
            return False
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

    @staticmethod
    def _set_key(target: dict[str, Any], path: list[str], value: Any) -> None:
        node = target
        for part in path[:-1]:
            child = node.get(part)
            if child is None:
                child = {}
                node[part] = child
            elif not isinstance(child, dict):
                raise ValueError("TOML key conflict")
            node = child
        if path[-1] in node:
            raise ValueError("Duplicate TOML key")
        node[path[-1]] = value

    def parse(self) -> dict[str, Any]:
        root: dict[str, Any] = {}
        current: dict[str, Any] = root
        defined: set[tuple[str, ...]] = set()
        arrays: set[tuple[str, ...]] = set()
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
                current = self._open_table(root, path, array=True, defined=defined, arrays=arrays)
            elif self.text[self.pos] == "[":
                self.pos += 1
                path = self._read_key_path()
                self._skip_horiz()
                if self.pos >= self.length or self.text[self.pos] != "]":
                    raise ValueError("Expected ']' in TOML table header")
                self.pos += 1
                self._expect_line_end()
                current = self._open_table(root, path, array=False, defined=defined, arrays=arrays)
            else:
                key_path = self._read_key_path()
                self._skip_horiz()
                if self.pos >= self.length or self.text[self.pos] != "=":
                    raise ValueError("Expected '=' in TOML assignment")
                self.pos += 1
                value = self._read_value()
                self._expect_line_end()
                self._set_key(current, key_path, value)

    @staticmethod
    def _open_table(
        root: dict[str, Any],
        path: list[str],
        *,
        array: bool,
        defined: set[tuple[str, ...]],
        arrays: set[tuple[str, ...]],
    ) -> dict[str, Any]:
        node = root
        for part in path[:-1]:
            child = node.get(part)
            if child is None:
                child = {}
                node[part] = child
            elif isinstance(child, list) and child:
                child = child[-1]
            if not isinstance(child, dict):
                raise ValueError("Invalid TOML table path")
            node = child
        key = tuple(path)
        leaf = path[-1]
        if array:
            if key in defined:
                raise ValueError("TOML table conflict")
            items = node.get(leaf)
            if items is None:
                items = []
                node[leaf] = items
                arrays.add(key)
            elif not isinstance(items, list) or key not in arrays:
                raise ValueError("TOML array table conflict")
            entry: dict[str, Any] = {}
            items.append(entry)
            return entry
        if key in defined or key in arrays:
            raise ValueError("Duplicate TOML table")
        defined.add(key)
        existing = node.get(leaf)
        if existing is None:
            table: dict[str, Any] = {}
            node[leaf] = table
            return table
        if not isinstance(existing, dict):
            raise ValueError("TOML table conflict")
        return existing


def _load_toml(raw: str) -> dict[str, Any]:
    try:
        tomllib = importlib.import_module("tomllib")
    except ImportError:
        return _TomlParser(raw).parse()
    loaded = tomllib.loads(raw)
    if not isinstance(loaded, dict):
        raise ValueError("Invalid TOML configuration")
    return loaded

_PROJECT = {
    "Codex": ".codex/config.toml",
    "Claude Code": ".mcp.json",
    "Antigravity": ".agents/mcp_config.json",
}


def _entry(name: str, data: dict[str, Any], revision: str, legacy: bool) -> str:
    if data.get("disabled") is True or data.get("enabled") is False:
        return ""
    args = data.get("args", [])
    command = data.get("command", "")
    if type(args) is not list or type(command) is not str or any(type(arg) is not str for arg in args):
        return "unchecked"
    binary = Path(command).name.removesuffix(".exe")
    launcher = (binary == "uv" and (args[:1] == ["run"] or args[:2] == ["tool", "run"]))
    if (name == "second-brain" or binary == "second-brain-mcp" or "second_brain.mcp_server" in args
            or (launcher and ("second-brain-mcp" in args or ("second-brain" in args and "mcp" in args)))
            or ((binary == "second-brain" or "second_brain" in args) and "mcp" in args)):
        return "direct"
    if (name == "second-brain-gateway" or binary == "second-brain-gateway" or "second_brain_gateway" in args
            or (launcher and "second-brain-gateway" in args)):
        if any(arg == "--vault" or arg.startswith("--vault=") for arg in args):
            return "legacy"
        versions = [value for flag, value in zip(args, args[1:]) if flag == "--revision"]
        versions.extend(arg.partition("=")[2] for arg in args if arg.startswith("--revision="))
        if not revision or len(versions) != 1 or args[-1:] == ["--revision"]:
            return "unchecked"
        if versions != [revision]:
            return "stale"
        return "legacy" if legacy else "gateway"
    return ""


def _project_status(path: Path, revision: str, legacy: bool) -> str:
    try:
        if path.parent.is_symlink() or path.is_symlink():
            return "unchecked"
        if not path.exists():
            return "absent"
        if not path.is_file() or path.stat().st_nlink != 1 or path.stat().st_size > 1024 * 1024:
            return "unchecked"
        raw = path.read_text(encoding="utf-8")
        if path.suffix == ".toml":
            config = _load_toml(raw)
            entries = config.get("mcp_servers", {})
        else:
            entries = json.loads(raw).get("mcpServers", {})
        states = [_entry(name, item, revision, legacy) for name, item in entries.items()]
    except (ImportError, ValueError, TypeError, RecursionError, AttributeError, OSError):
        return "unchecked"
    if "direct" in states:
        return "direct"
    if "legacy" in states:
        return "legacy"
    if "stale" in states:
        return "stale"
    if "unchecked" in states or states.count("gateway") > 1:
        return "unchecked"
    return "gateway" if "gateway" in states else "absent"


def project_checks(home: Path, root: Path) -> dict[str, Any]:
    """Report only a fixed set of labels. Client trust, plugins and personal overrides remain unknown."""
    revision = ""
    legacy = False
    try:
        with transaction(home, read_only=True) as db:
            vault, _, manifest = profile(db)
            if vault == vault_key(root) and binding_current(db, vault):
                revision = manifest["revision"]
                legacy = "local" in manifest
    except (FileNotFoundError, ValueError):
        pass
    return {
        "onPath": shutil.which("second-brain-gateway") is not None,
        "project": {client: _project_status(root / relative, revision, legacy) for client, relative in _PROJECT.items()},
    }
