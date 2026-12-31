"""Client adapters, artifact validators, and pure-Python limited YAML frontmatter parser."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import client_config


class Refused(ValueError):
    """Fixed diagnostic only. Never include a path, payload or a parser exception."""


ENV_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
GATEWAY_NAME_RE = re.compile(r"^second-brain-gateway(?:-[a-z0-9][a-z0-9-]{0,42})?$")
AGENT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
FORBIDDEN_AGENTS = frozenset({"default", "worker", "explorer", "self", "explore", "plan", "general-purpose"})
VARIABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
TOOL_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
SERVE = ["-I", "-m", "second_brain_gateway", "serve"]
REQUIRED_CLAUDE_DISALLOWED = (
    "Bash", "Edit", "Write", "MultiEdit", "Read", "Glob", "Grep",
    "WebFetch", "WebSearch", "NotebookEdit", "Agent", "Task",
)
CLAUDE_ALLOWED_KEYS = frozenset({"name", "description", "omitClaudeMd", "tools", "disallowedTools", "mcpServers"})
CODEX_REQUIRED_KEYS = frozenset({"name", "description", "developer_instructions"})
CODEX_ALLOWED_KEYS = frozenset({"name", "description", "developer_instructions", "sandbox_mode", "approval_policy"})
VALID_ISOLATIONS = frozenset({"separate_project", "isolated_subagent", "role_subagent", "shared_workspace_subagent"})
VALID_WARNINGS = frozenset({"shared_parent_permissions", "unprotected_main_window", "files_only", "hook_fallback_risk", "unverified_client"})
MAX_MAIN_CONFIG_BYTES = 1024 * 1024
MAX_ARTIFACT_BYTES = 256 * 1024
MAX_ARTIFACTS = 64
CLAUDE_AGENT_RE = re.compile(r"^\.claude/agents/([a-z0-9][a-z0-9-]{0,62})\.md$")
CODEX_AGENT_RE = re.compile(r"^\.codex/agents/([a-z0-9][a-z0-9-]{0,62})\.toml$")
AG_HOOK_RE = re.compile(r"^\.agents/hooks/([a-z0-9][a-z0-9-]{0,62})\.py$")
AG_SUBAGENT_RE = re.compile(r"^\.agents/subagents/([a-z0-9][a-z0-9-]{0,62})\.json$")


def require(ok: Any, reason: str) -> None:
    if not ok:
        raise Refused(reason)


def digest(*values: Any) -> str:
    data = json.dumps(values, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def snapshot(data: bytes | None) -> str:
    return "absent" if data is None else hashlib.sha256(data).hexdigest()


def unique_pairs(rows: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(rows)
    require(len(obj) == len(rows), "duplicate_json_key")
    return obj


def is_vault_root(root: Path) -> bool:
    try:
        home_md, settings_dir, manifest = root / "Home.md", root / "Settings", root / ".agents" / "second-brain-manifest.json"
        has_home = (home_md.is_file() or home_md.is_symlink()) and (settings_dir.is_dir() or settings_dir.is_symlink())
        return has_home or manifest.is_file() or manifest.is_symlink()
    except OSError:
        return False


def safe_rel_path(rel: Any) -> PurePosixPath:
    require(isinstance(rel, str) and bool(rel) and "\x00" not in rel and "\\" not in rel and not rel.startswith("/"),
            "unsafe_artifact_path")
    posix = PurePosixPath(rel)
    require(posix.as_posix() == rel and not any(p in ("", ".", "..") for p in posix.parts), "unsafe_artifact_path")
    return posix


def read_checked_bytes(path: Path, *, max_bytes: int | None = None, root: Path | None = None) -> bytes | None:
    if root is not None:
        require(root.is_dir() and not root.is_symlink(), "unsafe_path")
        rel = path.relative_to(root)
        cur = root
        for part in rel.parts[:-1]:
            cur = cur / part
            if cur.exists() or cur.is_symlink():
                require(not cur.is_symlink() and cur.is_dir(), "unsafe_path")
        target = root / rel
    else:
        require(path.resolve() == path, "unsafe_path")
        target = path
    require(not target.is_symlink(), "unsafe_path")
    try:
        info = target.lstat()
    except FileNotFoundError:
        return None
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "expected_regular_unlinked_file")
    if max_bytes is not None:
        require(info.st_size <= max_bytes, "file_too_large")
    return target.read_bytes()


def is_gateway_token(arg: Any) -> bool:
    if not isinstance(arg, str):
        return False
    base = Path(arg).name.removesuffix(".exe")
    return bool(GATEWAY_NAME_RE.fullmatch(base) or base == "second_brain_gateway")


def parse_serve_options(tokens: list[str]) -> dict[str, Any]:
    require(type(tokens) is list, "expected_external_gateway_profile")
    seen: dict[str, str] = {}
    idx = 0
    allowed = {"--home", "--revision", "--environment", "--session-units"}
    while idx < len(tokens):
        tok = tokens[idx]
        require(type(tok) is str and tok.startswith("--") and "\x00" not in tok, "expected_external_gateway_profile")
        if "=" in tok:
            flag, _, val = tok.partition("=")
            require(flag == "--environment" and flag not in seen and bool(val), "expected_external_gateway_profile")
            seen[flag] = val
            idx += 1
        else:
            require(tok in allowed and tok not in seen and idx + 1 < len(tokens), "expected_external_gateway_profile")
            val = tokens[idx + 1]
            require(type(val) is str and bool(val) and not val.startswith("-") and "\x00" not in val,
                    "expected_external_gateway_profile")
            seen[tok] = val
            idx += 2
    require({"--home", "--revision", "--environment"} <= seen.keys(), "expected_external_gateway_profile")
    require(HEX64_RE.fullmatch(seen["--revision"]) and ENV_ID_RE.fullmatch(seen["--environment"]),
            "expected_external_gateway_profile")
    try:
        is_abs = Path(seen["--home"]).is_absolute()
    except (OSError, ValueError):
        is_abs = False
    require(is_abs, "expected_private_gateway_home")
    units: int | None = None
    if "--session-units" in seen:
        raw_units = seen["--session-units"]
        require(raw_units.isascii() and raw_units.isdigit(), "expected_external_gateway_profile")
        units = int(raw_units)
        require(1 <= units <= 10**9, "expected_external_gateway_profile")
    return {"home": seen["--home"], "revision": seen["--revision"],
            "environment": seen["--environment"], "sessionUnits": units}


def gateway_details(name: str, entry: dict[str, Any], *, allow_native: bool = False) -> dict[str, Any]:
    command, argv = entry.get("command"), entry.get("args", [])
    if not GATEWAY_NAME_RE.fullmatch(name):
        tokens = [command, *argv] if isinstance(argv, list) else [command]
        require(not any(is_gateway_token(tok) for tok in tokens), "expected_gateway_name")
        return {}
    require(isinstance(command, str) and Path(command).is_absolute()
            and isinstance(argv, list) and all(isinstance(s, str) for s in argv), "expected_gateway_command")
    assert isinstance(command, str) and isinstance(argv, list)
    if argv[:4] == SERVE:
        tail = argv[4:]
    elif allow_native and Path(command).name.removesuffix(".exe") == "second-brain-gateway" and argv[:1] == ["serve"]:
        tail = argv[1:]
    else:
        raise Refused("expected_gateway_command")
    require(Path(command).is_file() and os.access(command, os.X_OK), "gateway_python_unavailable")
    opts = parse_serve_options(tail)
    resolved = Path(opts["home"]).resolve()
    identity = resolved.stat() if resolved.exists() else None
    if identity:
        require(stat.S_ISDIR(identity.st_mode), "expected_private_gateway_home")
    return {"profile": opts["environment"], "lockRevision": opts["revision"],
            "homeRevision": digest(str(resolved), (identity.st_dev, identity.st_ino) if identity else None)}


_YAML_INT_RE = re.compile(r"^-?(?:0|[1-9][0-9]*)$")
_FORBIDDEN_YAML_PREFIXES = ("!", "&", "*", "@", "`", "%", "|", ">", "?")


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
    require(not quote, "invalid_yaml")
    return text.rstrip()


def _parse_yaml_quoted(text: str, quote: str) -> tuple[str, int]:
    if quote == '"':
        try:
            val, end = json.JSONDecoder().raw_decode(text)
        except ValueError:
            raise Refused("invalid_yaml") from None
        require(isinstance(val, str), "invalid_yaml")
        return str(val), end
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
    raise Refused("invalid_yaml")


def _parse_yaml_flow(text: str) -> tuple[Any, int]:
    s = text.lstrip()
    offset = len(text) - len(s)
    require(bool(s) and s[0] not in _FORBIDDEN_YAML_PREFIXES, "invalid_yaml")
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
            require(pos < len(s), "invalid_yaml")
            if s[pos] == closing:
                return (items if is_list else mapping), offset + pos + 1
            if is_list:
                item, consumed = _parse_yaml_flow(s[pos:])
                items.append(item)
                pos += consumed
            else:
                key, consumed = _parse_yaml_flow_key(s[pos:])
                require(key != "<<", "invalid_yaml")
                require(key not in mapping, "duplicate_yaml_key")
                pos += consumed
                while pos < len(s) and s[pos] in " \t":
                    pos += 1
                require(pos < len(s) and s[pos] == ":", "invalid_yaml")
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
                raise Refused("invalid_yaml")
    end = 0
    while end < len(s) and s[end] not in ",]}":
        end += 1
    return _coerce_yaml_scalar(s[:end].strip()), offset + end


def _parse_yaml_flow_key(text: str) -> tuple[str, int]:
    s = text.lstrip()
    offset = len(text) - len(s)
    require(bool(s) and s[0] not in _FORBIDDEN_YAML_PREFIXES, "invalid_yaml")
    if s[0] in ('"', "'"):
        key, consumed = _parse_yaml_quoted(s, s[0])
        return key, offset + consumed
    idx = 0
    while idx < len(s) and s[idx] != ":":
        require(s[idx] not in ",{}[]", "invalid_yaml")
        idx += 1
    key = s[:idx].strip()
    require(bool(key), "invalid_yaml")
    return key, offset + idx


def _coerce_yaml_scalar(token: str) -> Any:
    if not token or token in ("null", "Null", "NULL", "~"):
        return None
    require(token[0] not in _FORBIDDEN_YAML_PREFIXES and token != "<<"
            and " &" not in token and " *" not in token and " !" not in token, "invalid_yaml")
    if token in ("true", "True", "TRUE", "false", "False", "FALSE"):
        return token[0] in ("t", "T")
    return int(token) if _YAML_INT_RE.fullmatch(token) else token


def _parse_yaml_inline_value(text: str) -> Any:
    s = text.strip()
    if not s:
        return None
    require(s[0] not in _FORBIDDEN_YAML_PREFIXES, "invalid_yaml")
    if s[0] not in ('"', "'", "[", "{"):
        return _coerce_yaml_scalar(s)
    val, consumed = _parse_yaml_quoted(s, s[0]) if s[0] in ('"', "'") else _parse_yaml_flow(s)
    require(not s[consumed:].strip(), "invalid_yaml")
    return val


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
            require(bool(key) and key[0] not in _FORBIDDEN_YAML_PREFIXES and key != "<<", "invalid_yaml")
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
    return (_parse_yaml_list if content == "-" or content.startswith("- ") else _parse_yaml_map)(tokens, idx, indent)


def _parse_yaml_map(tokens: list[tuple[int, str]], idx: int, indent: int) -> tuple[dict[str, Any], int]:
    mapping: dict[str, Any] = {}
    while idx < len(tokens):
        cur_indent, content = tokens[idx]
        if cur_indent < indent or content == "-" or content.startswith("- "):
            break
        require(cur_indent == indent, "invalid_yaml")
        pair = _split_yaml_key_value(content)
        require(pair is not None and pair[0] != "<<", "invalid_yaml")
        assert pair is not None
        require(pair[0] not in mapping, "duplicate_yaml_key")
        mapping[pair[0]], idx = _read_yaml_value(tokens, idx + 1, indent, pair[1], allow_same_list=True)
    return mapping, idx


def _parse_yaml_list(tokens: list[tuple[int, str]], idx: int, indent: int) -> tuple[list[Any], int]:
    items: list[Any] = []
    while idx < len(tokens):
        cur_indent, content = tokens[idx]
        if cur_indent != indent or not (content == "-" or content.startswith("- ")):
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
            require(sib_pair is not None and sib_pair[0] != "<<", "invalid_yaml")
            assert sib_pair is not None
            require(sib_pair[0] not in item_map, "duplicate_yaml_key")
            item_map[sib_pair[0]], idx = _read_yaml_value(tokens, idx + 1, item_indent, sib_pair[1], allow_same_list=False)
        items.append(item_map)
    return items, idx


def parse_limited_yaml_frontmatter(raw_bytes: bytes) -> tuple[dict[str, Any], str]:
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused("invalid_yaml") from None
    lines = text.splitlines()
    require(bool(lines) and lines[0].rstrip() == "---", "invalid_yaml")
    end_idx = next((i for i in range(1, len(lines)) if lines[i].rstrip() == "---"), -1)
    require(end_idx >= 0, "invalid_yaml")
    tokens: list[tuple[int, str]] = []
    for raw_line in lines[1:end_idx]:
        require("\t" not in raw_line, "invalid_yaml")
        stripped = _strip_yaml_comment(raw_line)
        body = stripped.lstrip(" ")
        if body:
            require(body != "..." and not body.startswith("%"), "invalid_yaml")
            tokens.append((len(stripped) - len(body), body))
    require(bool(tokens) and tokens[0][0] == 0, "invalid_yaml")
    obj, next_idx = _parse_yaml_block(tokens, 0, 0)
    require(next_idx == len(tokens) and isinstance(obj, dict), "invalid_yaml")
    return obj, "\n".join(lines[end_idx + 1:]).strip()


def validate_claude_agent_md(rel_path: str, raw_bytes: bytes) -> dict[str, Any]:
    match = CLAUDE_AGENT_RE.fullmatch(rel_path)
    require(match is not None, "unsafe_artifact_path")
    assert match is not None
    expected_agent = match.group(1)
    require(AGENT_NAME_RE.fullmatch(expected_agent) and expected_agent.lower() not in FORBIDDEN_AGENTS, "invalid_agent_name")
    require(len(raw_bytes) <= MAX_ARTIFACT_BYTES, "file_too_large")
    fm, body = parse_limited_yaml_frontmatter(raw_bytes)
    require(set(fm.keys()) == CLAUDE_ALLOWED_KEYS and type(fm["description"]) is str and bool(fm["description"].strip())
            and type(fm["name"]) is str and fm["name"] == expected_agent and fm["omitClaudeMd"] is True and bool(body),
            "invalid_claude_frontmatter")
    disallowed = fm["disallowedTools"]
    require(type(disallowed) is list and all(type(x) is str for x in disallowed)
            and set(REQUIRED_CLAUDE_DISALLOWED) <= set(disallowed), "invalid_claude_disallowed_tools")
    servers = fm["mcpServers"]
    require(type(servers) is list and len(servers) == 1 and type(servers[0]) is dict and len(servers[0]) == 1,
            "invalid_claude_mcp_servers")
    server_name, server_cfg = next(iter(servers[0].items()))
    require(type(server_name) is str and GATEWAY_NAME_RE.fullmatch(server_name) and type(server_cfg) is dict
            and server_cfg.keys() <= {"type", "command", "args", "env"} and server_cfg.get("type") == "stdio",
            "invalid_claude_mcp_servers")
    if "env" in server_cfg:
        env = server_cfg["env"]
        require(type(env) is dict and all(
            type(k) is str and VARIABLE_RE.fullmatch(k) and type(v) is str and v == "${" + k + "}" for k, v in env.items()
        ), "invalid_claude_mcp_servers")
    gw = gateway_details(server_name, server_cfg)
    tools = fm["tools"]
    prefix = f"mcp__{server_name}__"
    require(type(tools) is list and bool(tools) and len(set(tools)) == len(tools)
            and all(type(t) is str and t.startswith(prefix) and TOOL_RE.fullmatch(t[len(prefix):]) for t in tools),
            "invalid_claude_tools")
    return {"agent": expected_agent, "server": server_name, "environment": gw["profile"],
            "gateway": gw, "tools": [t[len(prefix):] for t in tools]}


def render_antigravity_hook(server_name: str, agent_name: str, allowed_tools: list[str]) -> bytes:
    tools = sorted(set(allowed_tools))
    script = (
        "#!/usr/bin/env python3\n"
        "from __future__ import annotations\n\n"
        "import json\n"
        "import sys\n\n"
        f"AGENT_NAME = {json.dumps(agent_name)}\n"
        f"SERVER_NAME = {json.dumps(server_name)}\n"
        f"ALLOWED_TOOLS = frozenset({json.dumps(tools)})\n\n"
        "def _deny() -> None:\n"
        '    msg = \'{"decision":"deny","reason":"gateway_hook_denied"}\\n\'\n'
        "    sys.stderr.write(msg)\n"
        "    sys.stdout.write(msg)\n"
        "    raise SystemExit(2)\n\n"
        "def main() -> int:\n"
        "    try:\n"
        "        payload = json.loads(sys.stdin.read())\n"
        "    except Exception:\n"
        "        _deny()\n"
        "    if not isinstance(payload, dict):\n"
        "        _deny()\n"
        "    for key in (\"agent_name\", \"agentName\", \"subagent\", \"subagent_name\", \"subagentName\"):\n"
        "        if key in payload and payload[key] != AGENT_NAME:\n"
        "            _deny()\n"
        "    tool_name = payload.get(\"tool_name\")\n"
        "    if tool_name is None:\n"
        "        tool_name = payload.get(\"toolName\")\n"
        "    if not isinstance(tool_name, str) or not tool_name:\n"
        "        _deny()\n"
        "    if tool_name == \"call_mcp_tool\":\n"
        "        tool_input = payload.get(\"tool_input\")\n"
        "        if tool_input is None:\n"
        "            tool_input = payload.get(\"toolInput\")\n"
        "        if not isinstance(tool_input, dict):\n"
        "            _deny()\n"
        "        server = next((tool_input[k] for k in (\"ServerName\", \"serverName\", \"server\") if k in tool_input), None)\n"
        "        tool = next((tool_input[k] for k in (\"ToolName\", \"toolName\", \"tool\") if k in tool_input), None)\n"
        "        if server != SERVER_NAME or not isinstance(tool, str) or tool not in ALLOWED_TOOLS:\n"
        "            _deny()\n"
        "        return 0\n"
        "    prefix_single = f\"mcp_{SERVER_NAME}_\"\n"
        "    prefix_double = f\"mcp__{SERVER_NAME}__\"\n"
        "    if tool_name.startswith(prefix_double):\n"
        "        if tool_name[len(prefix_double):] in ALLOWED_TOOLS:\n"
        "            return 0\n"
        "        _deny()\n"
        "    if tool_name.startswith(prefix_single):\n"
        "        if tool_name[len(prefix_single):] in ALLOWED_TOOLS:\n"
        "            return 0\n"
        "        _deny()\n"
        "    _deny()\n"
        "    return 2\n\n"
        'if __name__ == "__main__":\n'
        "    raise SystemExit(main())\n"
    )
    return script.encode("utf-8")


def _hook_targets_agent(entry: Any, agent_name: str) -> bool:
    hooks = entry.get("hooks") if isinstance(entry, dict) else None
    if not isinstance(hooks, list):
        return False
    needle = f".agents/hooks/{agent_name}.py"
    return any(isinstance(item, dict) and isinstance(cmd := item.get("command"), str)
               and (cmd == needle or cmd.endswith(" " + needle) or f" {needle} " in cmd) for item in hooks)


def edit_antigravity_hooks_json(raw: bytes | None, *, agent_name: str, server_name: str | None,
                                python_cmd: str | None, remove: bool) -> bytes | None:
    if raw is None:
        if remove:
            return None
        doc: dict[str, Any] = {"hooks": {"PreToolUse": []}}
    else:
        require(len(raw) <= MAX_ARTIFACT_BYTES, "file_too_large")
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs)
        require(isinstance(doc, dict), "invalid_hooks_config")
    hooks = doc.setdefault("hooks", {})
    require(isinstance(hooks, dict), "invalid_hooks_config")
    pre = hooks.setdefault("PreToolUse", [])
    require(isinstance(pre, list), "invalid_hooks_config")
    matches = [idx for idx, item in enumerate(pre) if _hook_targets_agent(item, agent_name)]
    require(len(matches) <= 1, "invalid_hooks_config")
    if remove:
        if not matches:
            return raw
        pre.pop(matches[0])
        if not pre:
            del hooks["PreToolUse"]
        if not hooks:
            del doc["hooks"]
        return None if not doc else (json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    require(server_name and python_cmd, "invalid_hooks_config")
    new_entry = {
        "matcher": f"^(?:call_mcp_tool|mcp_{re.escape(str(server_name))}_.*)$",
        "hooks": [{"type": "command", "command": f"{python_cmd} -I .agents/hooks/{agent_name}.py", "timeout": 5}],
    }
    if matches:
        pre[matches[0]] = new_entry
    else:
        pre.append(new_entry)
    encoded = (json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    return raw if raw == encoded else encoded


def validate_codex_agent_doc(expected_agent: str, parsed: Any) -> dict[str, Any]:
    require(type(expected_agent) is str and AGENT_NAME_RE.fullmatch(expected_agent)
            and expected_agent.lower() not in FORBIDDEN_AGENTS, "invalid_agent_name")
    require(type(parsed) is dict and CODEX_REQUIRED_KEYS <= parsed.keys() <= CODEX_ALLOWED_KEYS, "invalid_codex_agent")
    require(type(parsed["name"]) is str and parsed["name"] == expected_agent
            and type(parsed["description"]) is str and bool(parsed["description"].strip())
            and type(parsed["developer_instructions"]) is str and bool(parsed["developer_instructions"].strip()),
            "invalid_codex_agent")
    sandbox, approval = parsed.get("sandbox_mode", "read-only"), parsed.get("approval_policy", "never")
    require(type(sandbox) is str and sandbox == "read-only" and type(approval) is str and approval == "never",
            "invalid_codex_agent")
    result: dict[str, Any] = parsed
    return result


def validate_codex_agent_toml(rel_path: str, raw_bytes: bytes) -> dict[str, Any]:
    match = CODEX_AGENT_RE.fullmatch(rel_path)
    require(match is not None, "unsafe_artifact_path")
    assert match is not None
    expected_agent = match.group(1)
    require(AGENT_NAME_RE.fullmatch(expected_agent) and expected_agent.lower() not in FORBIDDEN_AGENTS, "invalid_agent_name")
    require(len(raw_bytes) <= MAX_ARTIFACT_BYTES, "file_too_large")
    try:
        parsed = client_config.load_toml_strict(raw_bytes)
    except ValueError:
        raise Refused("invalid_codex_agent") from None
    return validate_codex_agent_doc(expected_agent, parsed)


def validate_plan_spec(client: str, project_root: Path | None, spec: dict[str, Any]) -> dict[str, Any]:
    allowed_top = {"changes", "files", "agentRoles", "mode", "client", "isolation", "warnings"}
    require(isinstance(spec, dict) and "changes" in spec and spec.keys() <= allowed_top, "expected_changes")
    is_legacy = set(spec) == {"changes"}
    if not is_legacy:
        require(spec.get("client", client) == client, "client_mismatch")
        require(spec.get("mode") in (None, "separate", "subagent"), "invalid_mode")
        require(spec.get("isolation") in (None, *VALID_ISOLATIONS), "invalid_isolation")
        warnings = spec.get("warnings", [])
        require(isinstance(warnings, list) and len(set(warnings)) == len(warnings)
                and all(isinstance(w, str) and w in VALID_WARNINGS for w in warnings), "invalid_warnings")
    changes_list, files_list, roles_list = spec.get("changes"), spec.get("files", []), spec.get("agentRoles", [])
    require(isinstance(changes_list, list) and isinstance(files_list, list) and isinstance(roles_list, list), "expected_changes")
    assert isinstance(changes_list, list) and isinstance(files_list, list) and isinstance(roles_list, list)
    require(bool(changes_list or files_list or roles_list), "expected_changes")
    require(len(files_list) <= MAX_ARTIFACTS, "too_many_artifacts")
    mode, isolation = spec.get("mode", "separate"), spec.get("isolation")
    if mode == "subagent" or files_list or roles_list:
        require(project_root is not None, "subagent_requires_project")
    if mode == "separate":
        require(not files_list and not roles_list and bool(changes_list), "invalid_separate_plan")
        require(isolation in (None, "separate_project"), "invalid_isolation")
    else:
        expected_iso = {"claude": "isolated_subagent", "codex": "role_subagent", "antigravity": "shared_workspace_subagent"}[client]
        require(isolation in (None, expected_iso), "invalid_isolation")
        opening = any(isinstance(c, dict) and c.get("op") in ("add", "replace", "enable") for c in changes_list)
        if client == "antigravity":
            hooks = [f for f in files_list if isinstance(f, dict) and isinstance(f.get("path"), str) and AG_HOOK_RE.fullmatch(f["path"])]
            require(bool(files_list) and bool(hooks), "antigravity_subagent_requires_hook")
            if opening:
                require(any(f.get("op") in ("add", "replace") for f in hooks), "antigravity_subagent_requires_hook")
        elif client == "codex":
            tomls = [f for f in files_list if isinstance(f, dict) and isinstance(f.get("path"), str) and CODEX_AGENT_RE.fullmatch(f["path"])]
            require(bool(roles_list) or bool(tomls), "codex_subagent_requires_role")
            if opening:
                require(any(isinstance(r, dict) and r.get("op") in ("add", "replace") for r in roles_list)
                        or any(f.get("op") in ("add", "replace") for f in tomls), "codex_subagent_requires_role")
    if client == "claude" and mode == "subagent":
        require(not changes_list and not roles_list and bool(files_list), "invalid_claude_subagent_plan")
    if client != "codex":
        require(not roles_list, "agent_roles_only_for_codex")
    return {"is_legacy": is_legacy, "mode": mode, "isolation": isolation,
            "allow_antigravity_env": bool(project_root and client == "antigravity" and isolation == "shared_workspace_subagent")}
