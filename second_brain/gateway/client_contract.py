"""Pure-stdlib shared client contract, YAML frontmatter parser, and artifact validators."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

ENV_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
GATEWAY_NAME_RE = re.compile(r"^second-brain-gateway(?:-[a-z0-9][a-z0-9-]{0,42})?$")
SERVER_NAME_RE = GATEWAY_NAME_RE
AGENT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
VARIABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
TOOL_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")

CLAUDE_AGENT_RE = re.compile(r"^\.claude/agents/([a-z0-9][a-z0-9-]{0,62})\.md$")
CODEX_AGENT_RE = re.compile(r"^\.codex/agents/([a-z0-9][a-z0-9-]{0,62})\.toml$")
AG_HOOK_RE = re.compile(r"^\.agents/hooks/([a-z0-9][a-z0-9-]{0,62})\.py$")
AG_SUBAGENT_RE = re.compile(r"^\.agents/subagents/([a-z0-9][a-z0-9-]{0,62})\.json$")

RESERVED_AGENT_NAMES: frozenset[str] = frozenset({
    "default", "worker", "explorer", "self", "explore", "plan", "general-purpose",
})
CLAUDE_DISALLOWED_TOOLS: tuple[str, ...] = (
    "Bash", "Edit", "Write", "MultiEdit", "Read", "Glob", "Grep",
    "WebFetch", "WebSearch", "NotebookEdit", "Agent", "Task",
)
_CLAUDE_DISALLOWED_SET: frozenset[str] = frozenset(CLAUDE_DISALLOWED_TOOLS)
CLAUDE_ALLOWED_KEYS: frozenset[str] = frozenset({
    "name", "description", "omitClaudeMd", "tools", "disallowedTools", "mcpServers",
})
CODEX_REQUIRED_KEYS: frozenset[str] = frozenset({
    "name", "description", "developer_instructions",
})
CODEX_ALLOWED_KEYS: frozenset[str] = frozenset({
    "name", "description", "developer_instructions", "sandbox_mode", "approval_policy",
})

SERVE_PREFIX: tuple[str, ...] = ("-I", "-m", "second_brain_gateway", "serve")
MAIN_CONFIG_MAX_BYTES = 1024 * 1024
ARTIFACT_MAX_BYTES = 256 * 1024
MAX_CLIENT_FILES = 64

_YAML_INT_RE = re.compile(r"^-?(?:0|[1-9][0-9]*)$")
_FORBIDDEN_YAML_PREFIXES = ("!", "&", "*", "@", "`", "%", "|", ">", "?")


def parse_session_units(value: str) -> int | None:
    """Validate strict positive decimal integer 1..10**9 without signs, underscores, or whitespace."""
    if not isinstance(value, str) or not value or not value.isascii() or not value.isdigit():
        return None
    parsed = int(value)
    return parsed if 1 <= parsed <= 10**9 else None


def parse_canonical_serve_options(option_tokens: list[str]) -> tuple[bool, dict[str, str], str | None, str]:
    """Parse canonical gateway serve options. Returns (ok, seen, valid_env, reason)."""
    if type(option_tokens) is not list:
        return False, {}, None, "policy"
    seen: dict[str, str] = {}
    i = 0
    valid_syntax = True
    while i < len(option_tokens):
        tok = option_tokens[i]
        if type(tok) is not str or not tok.startswith("--") or "\x00" in tok:
            valid_syntax = False
            break
        if "=" in tok:
            flag, _, val = tok.partition("=")
            if flag != "--environment" or flag in seen or not val:
                valid_syntax = False
                break
            seen[flag] = val
            i += 1
        else:
            if tok not in ("--home", "--revision", "--environment", "--session-units") or tok in seen:
                valid_syntax = False
                break
            if i + 1 >= len(option_tokens):
                valid_syntax = False
                break
            val = option_tokens[i + 1]
            if type(val) is not str or not val or val.startswith("-") or "\x00" in val:
                valid_syntax = False
                break
            seen[tok] = val
            i += 2
    env_candidate = seen.get("--environment")
    valid_env = env_candidate if (type(env_candidate) is str and ENV_ID_RE.fullmatch(env_candidate)) else None
    if not valid_syntax or not ({"--home", "--revision", "--environment"} <= set(seen)):
        return False, seen, valid_env, "policy"
    if valid_env is None or not DIGEST_RE.fullmatch(seen["--revision"]):
        return False, seen, valid_env, "policy"
    try:
        if not Path(seen["--home"]).is_absolute():
            return False, seen, valid_env, "unsafe_home"
    except (OSError, ValueError):
        return False, seen, valid_env, "unsafe_home"
    if "--session-units" in seen and parse_session_units(seen["--session-units"]) is None:
        return False, seen, valid_env, "policy"
    return True, seen, valid_env, ""


def is_vault_root(root: Path) -> bool:
    """Detect whether root looks like a Second Brain vault directory (fail-closed on symlinks)."""
    try:
        home_md = root / "Home.md"
        settings_dir = root / "Settings"
        manifest = root / ".agents" / "second-brain-manifest.json"
        has_home = (home_md.is_file() or home_md.is_symlink()) and (
            settings_dir.is_dir() or settings_dir.is_symlink()
        )
        has_manifest = manifest.is_file() or manifest.is_symlink()
        return has_home or has_manifest
    except OSError:
        return False


def valid_env_refs(env: Any) -> bool:
    """Verify env dict maps valid variable names solely to ${VAR} references."""
    if type(env) is not dict:
        return False
    return all(
        type(k) is str and VARIABLE_RE.fullmatch(k) and type(v) is str and v == "${" + k + "}"
        for k, v in env.items()
    )


def valid_tool_list(tools: Any) -> bool:
    """Verify non-empty closed tool list without wildcards."""
    return (
        type(tools) is list
        and bool(tools)
        and all(type(t) is str and "*" not in t and TOOL_RE.fullmatch(t) for t in tools)
    )


def render_antigravity_hook(server_name: str, agent_name: str, allowed_tools: list[str]) -> bytes:
    """Render the deterministic fail-closed Antigravity PreToolUse Python hook template."""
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
        '    for key in ("agent_name", "agentName", "subagent", "subagent_name", "subagentName"):\n'
        "        if key in payload and payload[key] != AGENT_NAME:\n"
        "            _deny()\n"
        '    tool_name = payload.get("tool_name")\n'
        "    if tool_name is None:\n"
        '        tool_name = payload.get("toolName")\n'
        "    if not isinstance(tool_name, str) or not tool_name:\n"
        "        _deny()\n"
        '    if tool_name == "call_mcp_tool":\n'
        '        tool_input = payload.get("tool_input")\n'
        "        if tool_input is None:\n"
        '            tool_input = payload.get("toolInput")\n'
        "        if not isinstance(tool_input, dict):\n"
        "            _deny()\n"
        '        server = next((tool_input[k] for k in ("ServerName", "serverName", "server") if k in tool_input), None)\n'
        '        tool = next((tool_input[k] for k in ("ToolName", "toolName", "tool") if k in tool_input), None)\n'
        "        if server != SERVER_NAME or not isinstance(tool, str) or tool not in ALLOWED_TOOLS:\n"
        "            _deny()\n"
        "        return 0\n"
        '    prefix_single = f"mcp_{SERVER_NAME}_"\n'
        '    prefix_double = f"mcp__{SERVER_NAME}__"\n'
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


def _read_yaml_value(
    tokens: list[tuple[int, str]],
    idx: int,
    indent: int,
    rest: str,
    *,
    allow_same_list: bool,
) -> tuple[Any, int]:
    if rest:
        return _parse_yaml_inline_value(rest), idx
    if idx < len(tokens):
        nxt_indent, nxt_content = tokens[idx]
        if nxt_indent > indent or (
            allow_same_list and nxt_indent == indent and (nxt_content == "-" or nxt_content.startswith("- "))
        ):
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
        while (
            idx < len(tokens)
            and tokens[idx][0] == item_indent
            and not (tokens[idx][1] == "-" or tokens[idx][1].startswith("- "))
        ):
            sib_pair = _split_yaml_key_value(tokens[idx][1])
            if sib_pair is None or sib_pair[0] == "<<":
                raise ValueError("invalid_yaml_key")
            if sib_pair[0] in item_map:
                raise ValueError("duplicate_yaml_key")
            item_map[sib_pair[0]], idx = _read_yaml_value(
                tokens, idx + 1, item_indent, sib_pair[1], allow_same_list=False,
            )
        items.append(item_map)
    return items, idx


def parse_yaml_frontmatter_with_body(raw: str) -> tuple[dict[str, Any], str]:
    """Parse strict limited YAML frontmatter and return (frontmatter_dict, stripped_body)."""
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
        body_part = stripped.lstrip(" ")
        if body_part:
            if body_part == "..." or body_part.startswith("%"):
                raise ValueError("forbidden_yaml_syntax")
            tokens.append((len(stripped) - len(body_part), body_part))
    if not tokens:
        raise ValueError("empty_yaml_frontmatter")
    if tokens[0][0] != 0:
        raise ValueError("indented_yaml_frontmatter")
    result, consumed = _parse_yaml_block(tokens, 0, 0)
    if consumed != len(tokens) or not isinstance(result, dict):
        raise ValueError("invalid_yaml_frontmatter")
    return result, "\n".join(lines[end_idx + 1:]).strip()


def parse_yaml_frontmatter(raw: str) -> dict[str, Any]:
    """Parse strict limited YAML frontmatter without tags, anchors, aliases, merge, or duplicate keys."""
    fm, _ = parse_yaml_frontmatter_with_body(raw)
    return fm


def validate_codex_agent_doc(agent_name: str, doc: Any) -> dict[str, Any]:
    """Validate a parsed .codex/agents/<agent_name>.toml document strictly."""
    if type(agent_name) is not str or not AGENT_NAME_RE.fullmatch(agent_name) or agent_name.lower() in RESERVED_AGENT_NAMES:
        raise ValueError("invalid_agent_name")
    if type(doc) is not dict:
        raise ValueError("invalid_codex_agent")
    keys = set(doc.keys())
    if not (CODEX_REQUIRED_KEYS <= keys <= CODEX_ALLOWED_KEYS):
        raise ValueError("invalid_codex_agent")
    name = doc.get("name")
    desc = doc.get("description")
    instr = doc.get("developer_instructions")
    if (
        type(name) is not str or name != agent_name
        or type(desc) is not str or not desc.strip()
        or type(instr) is not str or not instr.strip()
    ):
        raise ValueError("invalid_codex_agent")
    sandbox = doc.get("sandbox_mode", "read-only")
    approval = doc.get("approval_policy", "never")
    if type(sandbox) is not str or sandbox != "read-only":
        raise ValueError("invalid_codex_agent")
    if type(approval) is not str or approval != "never":
        raise ValueError("invalid_codex_agent")
    return doc


def validate_claude_agent_frontmatter(
    agent_name: str,
    fm: Any,
    body: str,
) -> tuple[str, dict[str, Any], list[str]]:
    """Validate strict .claude/agents/<agent_name>.md frontmatter and body.

    Returns (server_name, server_cfg, stripped_tool_names).
    """
    if type(agent_name) is not str or not AGENT_NAME_RE.fullmatch(agent_name) or agent_name.lower() in RESERVED_AGENT_NAMES:
        raise ValueError("invalid_agent_name")
    if type(fm) is not dict or set(fm.keys()) != CLAUDE_ALLOWED_KEYS:
        raise ValueError("invalid_claude_frontmatter")
    desc = fm.get("description")
    if (
        type(fm.get("name")) is not str or fm["name"] != agent_name
        or type(desc) is not str or not desc.strip()
        or fm.get("omitClaudeMd") is not True
        or type(body) is not str or not body.strip()
    ):
        raise ValueError("invalid_claude_frontmatter")
    disallowed = fm.get("disallowedTools")
    if (
        type(disallowed) is not list
        or not all(type(x) is str for x in disallowed)
        or not (_CLAUDE_DISALLOWED_SET <= set(disallowed))
    ):
        raise ValueError("invalid_claude_disallowed_tools")
    servers = fm.get("mcpServers")
    if type(servers) is not list or len(servers) != 1 or type(servers[0]) is not dict or len(servers[0]) != 1:
        raise ValueError("invalid_claude_mcp_servers")
    server_name, server_cfg = next(iter(servers[0].items()))
    if (
        type(server_name) is not str
        or not GATEWAY_NAME_RE.fullmatch(server_name)
        or type(server_cfg) is not dict
        or not (set(server_cfg.keys()) <= {"type", "command", "args", "env"})
        or server_cfg.get("type") != "stdio"
    ):
        raise ValueError("invalid_claude_mcp_servers")
    if "env" in server_cfg and not valid_env_refs(server_cfg["env"]):
        raise ValueError("invalid_claude_mcp_servers")
    tools = fm.get("tools")
    prefix = f"mcp__{server_name}__"
    if (
        type(tools) is not list
        or not tools
        or not all(type(t) is str for t in tools)
        or len(set(tools)) != len(tools)
        or not all(t.startswith(prefix) and TOOL_RE.fullmatch(t[len(prefix):]) for t in tools)
    ):
        raise ValueError("invalid_claude_tools")
    return server_name, server_cfg, [t[len(prefix):] for t in tools]
