"""Offline launch parsing, Antigravity hook rendering, and Codex/Claude inspection."""

from __future__ import annotations

import json
import re
import stat
from pathlib import Path, PurePosixPath
from typing import Any

from .client_parsers import (
    parse_json_strict,
    parse_toml_strict,
    parse_yaml_frontmatter,
)

ENV_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
SERVER_NAME_RE = re.compile(r"^second-brain-gateway(?:-[a-z0-9][a-z0-9-]{0,42})?$")
AGENT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
VARIABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
CLAUDE_TOOL_SUFFIX_RE = re.compile(r"^[A-Za-z0-9_.-]{1,96}$")

RESERVED_AGENT_NAMES = frozenset({
    "default", "worker", "explorer", "self", "explore", "plan", "general-purpose",
})
CLAUDE_DISALLOWED_TOOLS: tuple[str, ...] = (
    "Bash", "Edit", "Write", "MultiEdit", "Read", "Glob", "Grep",
    "WebFetch", "WebSearch", "NotebookEdit", "Agent", "Task",
)
_CLAUDE_DISALLOWED_SET = frozenset(CLAUDE_DISALLOWED_TOOLS)
CLAUDE_ALLOWED_KEYS = frozenset({
    "name", "description", "omitClaudeMd", "tools", "disallowedTools", "mcpServers",
})

MAIN_CONFIG_MAX_BYTES = 1024 * 1024
ARTIFACT_MAX_BYTES = 256 * 1024
MAX_CLIENT_FILES = 64

_PRIORITY = ("direct", "legacy", "stale", "unchecked", "gateway")
_WARNING_ORDER = ("files_only", "shared_parent_permissions", "hook_fallback_risk", "unprotected_main_window")


def parse_session_units(value: str) -> int | None:
    """Validate strict positive decimal integer 1..10**9 without signs, underscores, or whitespace."""
    if not isinstance(value, str) or not value or not value.isascii() or not value.isdigit():
        return None
    parsed = int(value)
    return parsed if 1 <= parsed <= 10**9 else None


def parse_canonical_serve_options(option_tokens: list[str]) -> tuple[bool, dict[str, str], str | None, str]:
    """Parse canonical gateway serve options. Returns (ok, seen, valid_env, reason)."""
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
    valid_env = env_candidate if (isinstance(env_candidate, str) and ENV_ID_RE.fullmatch(env_candidate)) else None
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


def _extract_legacy_env(args: list[str]) -> str | None:
    envs: list[str] = []
    for i, arg in enumerate(args):
        if arg.startswith("--environment="):
            envs.append(arg.partition("=")[2])
        elif arg == "--environment" and i + 1 < len(args) and not args[i + 1].startswith("-"):
            envs.append(args[i + 1])
    return envs[0] if len(envs) == 1 and ENV_ID_RE.fullmatch(envs[0]) else None


def parse_launch_entry(name: str, data: Any) -> dict[str, Any] | None:
    """Classify an MCP server entry as direct, legacy, canonical gateway, unchecked, or unrelated (None)."""
    if isinstance(data, dict) and (data.get("disabled") is True or data.get("enabled") is False):
        return None
    valid_server_name = name if isinstance(name, str) and SERVER_NAME_RE.fullmatch(name) else None
    gateway_named = isinstance(name, str) and name.startswith("second-brain-gateway")
    if type(data) is not dict:
        return {"kind": "unchecked", "name": valid_server_name, "environment": None} if (gateway_named or name == "second-brain") else None
    args = data.get("args", [])
    command = data.get("command", "")
    if type(args) is not list or type(command) is not str or any(type(arg) is not str for arg in args):
        return {"kind": "unchecked", "name": valid_server_name, "environment": None} if (gateway_named or name == "second-brain") else None
    binary = Path(command).name.removesuffix(".exe") if command else ""
    launcher = binary == "uv" and (args[:1] == ["run"] or args[:2] == ["tool", "run"])
    if (
        name == "second-brain"
        or binary == "second-brain-mcp"
        or "second_brain.mcp_server" in args
        or (launcher and ("second-brain-mcp" in args or ("second-brain" in args and "mcp" in args)))
        or ((binary == "second-brain" or "second_brain" in args) and "mcp" in args)
    ):
        return {"kind": "direct"}
    gateway_exec = (
        binary == "second-brain-gateway"
        or "second_brain_gateway" in args
        or "second-brain-gateway" in args
        or (launcher and "second-brain-gateway" in args)
    )
    if not (gateway_named or gateway_exec):
        return None
    if any(arg == "--vault" or arg.startswith("--vault=") for arg in args):
        return {"kind": "legacy", "name": valid_server_name, "environment": _extract_legacy_env(args)}
    if "url" in data or "serverUrl" in data:
        return {"kind": "unchecked", "name": valid_server_name, "environment": None}
    if not command or "\x00" in command or not Path(command).is_absolute():
        return {"kind": "unchecked", "name": valid_server_name, "environment": _extract_legacy_env(args)}
    if binary == "second-brain-gateway" and args[:1] == ["serve"]:
        option_tokens = args[1:]
    elif binary != "second-brain-gateway" and args[:4] == ["-I", "-m", "second_brain_gateway", "serve"]:
        option_tokens = args[4:]
    else:
        return {"kind": "unchecked", "name": valid_server_name, "environment": _extract_legacy_env(args)}
    ok, seen, valid_env, _ = parse_canonical_serve_options(option_tokens)
    if not ok or valid_server_name is None:
        return {"kind": "unchecked", "name": valid_server_name, "environment": valid_env}
    return {
        "kind": "canonical",
        "name": valid_server_name,
        "environment": valid_env,
        "home": seen["--home"],
        "revision": seen["--revision"],
    }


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


def is_vault_root(root: Path) -> bool:
    """Detect whether root looks like a Second Brain vault directory."""
    try:
        return (
            ((root / "Home.md").is_file() and (root / "Settings").is_dir())
            or (root / ".agents" / "second-brain-manifest.json").is_file()
        )
    except OSError:
        return False


def _has_symlink_component(root: Path, rel: Path) -> bool:
    cur = root
    for part in rel.parts:
        cur = cur / part
        try:
            if cur.is_symlink():
                return True
        except OSError:
            return True
    return False


def safe_read_bytes(root: Path, rel: Path, *, max_bytes: int) -> tuple[bytes | None, bool]:
    """Read raw bytes of a regular, unlinked, non-symlinked file within max_bytes."""
    if _has_symlink_component(root, rel):
        return None, False
    target = root / rel
    try:
        info = target.lstat()
    except FileNotFoundError:
        return None, True
    except OSError:
        return None, False
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > max_bytes:
        return None, False
    try:
        raw = target.read_bytes()
        return (raw, True) if len(raw) <= max_bytes else (None, False)
    except OSError:
        return None, False


def safe_read_file(root: Path, rel: Path, *, max_bytes: int) -> tuple[str | None, bool]:
    """Read a regular, unlinked, non-symlinked UTF-8 file within max_bytes. Returns (text, ok)."""
    raw, ok = safe_read_bytes(root, rel, max_bytes=max_bytes)
    if not ok or raw is None:
        return None, ok
    try:
        return raw.decode("utf-8", errors="strict"), True
    except UnicodeDecodeError:
        return None, False


def safe_list_dir(root: Path, rel: Path) -> tuple[list[Path], bool]:
    """List immediate entries of a non-symlinked directory inside root."""
    if _has_symlink_component(root, rel):
        return [], False
    target = root / rel
    try:
        if not target.exists():
            return [], True
        if not target.is_dir():
            return [], False
        return sorted(target.iterdir(), key=lambda p: p.name), True
    except OSError:
        return [], False


def _home_matches(parsed_home: str, trusted_home: Path | None) -> bool:
    if trusted_home is None:
        return False
    try:
        candidate = Path(parsed_home)
        return candidate.exists() and candidate.is_dir() and candidate.resolve() == trusted_home.resolve()
    except (OSError, RuntimeError, ValueError):
        return False


def resolve_binding(
    parsed: dict[str, Any],
    *,
    scope: str,
    trusted_home: Path | None,
    active_revision: str,
    legacy_local: bool,
) -> tuple[str, dict[str, Any] | None]:
    """Resolve parsed launch info into (state, redacted_binding_or_none)."""
    kind = parsed["kind"]
    if kind == "direct":
        return "direct", None
    if kind in ("legacy", "unchecked"):
        binding: dict[str, Any] = {"revisionState": "unknown", "state": kind, "scope": scope}
        if parsed.get("name"):
            binding["name"] = parsed["name"]
        if parsed.get("environment"):
            binding["environment"] = parsed["environment"]
        return kind, binding
    name, env = parsed["name"], parsed["environment"]
    if not _home_matches(parsed["home"], trusted_home) or not active_revision:
        return "unchecked", {"name": name, "environment": env, "revisionState": "unknown", "state": "unchecked", "scope": scope}
    if parsed["revision"] != active_revision:
        return "stale", {"name": name, "environment": env, "revisionState": "stale", "state": "stale", "scope": scope}
    state = "legacy" if legacy_local else "gateway"
    return state, {"name": name, "environment": env, "revisionState": "match", "state": state, "scope": scope}


def apply_duplicate_env_rule(bindings: list[dict[str, Any]]) -> None:
    """Downgrade active gateway bindings sharing the same environment ID to unchecked."""
    counts: dict[str, int] = {}
    for binding in bindings:
        env = binding.get("environment")
        if isinstance(env, str):
            counts[env] = counts.get(env, 0) + 1
    for binding in bindings:
        env = binding.get("environment")
        if isinstance(env, str) and counts.get(env, 0) > 1 and binding["state"] == "gateway":
            binding["state"] = "unchecked"


def aggregate_status(states: list[str], bindings: list[dict[str, Any]]) -> str:
    """Aggregate client status according to direct -> legacy -> stale -> unchecked -> gateway -> absent."""
    all_states = list(states) + [b["state"] for b in bindings]
    for candidate in _PRIORITY:
        if candidate in all_states:
            return candidate
    return "absent"


def sorted_warnings(warnings: set[str]) -> list[str]:
    """Return canonical ordered warning list."""
    ordered = [w for w in _WARNING_ORDER if w in warnings]
    for extra in sorted(warnings):
        if extra not in ordered:
            ordered.append(extra)
    return ordered


def valid_env_refs(env: Any) -> bool:
    """Verify env dict maps valid variable names solely to ${VAR} references."""
    if type(env) is not dict:
        return False
    return all(type(k) is str and VARIABLE_RE.fullmatch(k) and type(v) is str and v == "${" + k + "}" for k, v in env.items())


def valid_tool_list(tools: Any) -> bool:
    """Verify non-empty closed tool list without wildcards."""
    return type(tools) is list and bool(tools) and all(type(t) is str and "*" not in t and TOOL_NAME_RE.fullmatch(t) for t in tools)


def _validate_codex_role(root: Path, role_name: str, inline: Any, disk_files: dict[str, Path]) -> bool:
    if not AGENT_NAME_RE.fullmatch(role_name) or role_name.lower() in RESERVED_AGENT_NAMES or type(inline) is not dict:
        return False
    if "config_file" in inline:
        cf = inline["config_file"]
        if type(cf) is not str or "\x00" in cf or "\\" in cf:
            return False
        parts = PurePosixPath(cf).parts
        if parts != ("agents", f"{role_name}.toml"):
            return False
        text, ok = safe_read_file(root, Path(".codex") / parts[0] / parts[1], max_bytes=ARTIFACT_MAX_BYTES)
        if not ok or text is None:
            return False
        try:
            role_doc = parse_toml_strict(text)
        except ValueError:
            return False
        if ("name" in role_doc and role_doc["name"] != role_name) or type(role_doc.get("description")) is not str or type(role_doc.get("developer_instructions")) is not str:
            return False
        return all(inline[k] == role_doc[k] for k in ("description", "developer_instructions") if k in inline)
    if type(inline.get("description")) is not str or type(inline.get("developer_instructions")) is not str:
        return False
    return f"{role_name}.toml" not in disk_files


def _inspect_codex_roles(root: Path, config: dict[str, Any], agent_entries: list[Path]) -> tuple[bool, bool]:
    agents_table = config.get("agents")
    if agents_table is not None and type(agents_table) is not dict:
        return False, True
    disk_files: dict[str, Path] = {}
    for entry in agent_entries:
        if not entry.name.endswith(".toml"):
            return bool(agents_table), True
        disk_files[entry.name] = entry
        text, ok = safe_read_file(root, Path(".codex/agents") / entry.name, max_bytes=ARTIFACT_MAX_BYTES)
        if not ok or text is None:
            return True, True
        try:
            doc = parse_toml_strict(text)
        except ValueError:
            return True, True
        stem = entry.stem
        if not AGENT_NAME_RE.fullmatch(stem) or stem.lower() in RESERVED_AGENT_NAMES:
            return True, True
        if ("name" in doc and doc["name"] != stem) or type(doc.get("description")) is not str or type(doc.get("developer_instructions")) is not str:
            return True, True
    has_role = bool(agents_table) or bool(disk_files)
    if agents_table:
        for role_name, inline in agents_table.items():
            if not _validate_codex_role(root, role_name, inline, disk_files):
                return True, True
    return has_role, False


def inspect_codex(root: Path, *, trusted_home: Path | None, active_revision: str, legacy_local: bool) -> dict[str, Any]:
    """Inspect .codex/config.toml and .codex/agents/*.toml."""
    states: list[str] = []
    bindings: list[dict[str, Any]] = []
    text, cfg_ok = safe_read_file(root, Path(".codex/config.toml"), max_bytes=MAIN_CONFIG_MAX_BYTES)
    agent_entries, dir_ok = safe_list_dir(root, Path(".codex/agents"))
    file_defect = (not cfg_ok) or (not dir_ok) or (((1 if text is not None else 0) + len(agent_entries)) > MAX_CLIENT_FILES)
    if file_defect:
        states.append("unchecked")
    config: dict[str, Any] = {}
    if text is not None:
        try:
            config = parse_toml_strict(text)
        except ValueError:
            file_defect = True
            states.append("unchecked")
    mcp_servers = config.get("mcp_servers", {})
    if type(mcp_servers) is not dict:
        file_defect = True
        states.append("unchecked")
        mcp_servers = {}
    for name, entry in mcp_servers.items():
        parsed = parse_launch_entry(name, entry)
        if parsed is None:
            continue
        if parsed["kind"] == "canonical":
            if ("enabled_tools" in entry and not valid_tool_list(entry["enabled_tools"])) or (
                "env_vars" in entry and not (type(entry["env_vars"]) is list and all(type(v) is str and VARIABLE_RE.fullmatch(v) for v in entry["env_vars"]))
            ):
                parsed = {"kind": "unchecked", "name": parsed["name"], "environment": parsed["environment"]}
        state, binding = resolve_binding(parsed, scope="project", trusted_home=trusted_home, active_revision=active_revision, legacy_local=legacy_local)
        states.append(state)
        if binding is not None:
            bindings.append(binding)
    has_role, role_defect = _inspect_codex_roles(root, config, agent_entries)
    if role_defect:
        states.append("unchecked")
    apply_duplicate_env_rule(bindings)
    status = aggregate_status(states, bindings)
    has_gateway, has_direct, vault = bool(bindings), ("direct" in states), is_vault_root(root)
    if has_direct and (has_gateway or file_defect or role_defect):
        isolation = "mixed"
    elif not has_gateway or file_defect or role_defect:
        isolation = "none"
    elif has_role:
        isolation = "role_subagent"
    else:
        isolation = "none" if vault else "separate_project"
    warnings: set[str] = set()
    if has_gateway or file_defect or role_defect:
        warnings.add("files_only")
    if has_gateway and has_role and not role_defect:
        warnings.add("shared_parent_permissions")
    if (has_direct and has_gateway) or (has_gateway and not has_role and vault) or (has_gateway and (role_defect or file_defect)):
        warnings.add("unprotected_main_window")
    return {"status": status, "isolation": isolation, "verification": "files_only", "bindings": bindings, "warnings": sorted_warnings(warnings)}


def _inspect_claude_agent_file(
    entry: Path, text: str, *, trusted_home: Path | None, active_revision: str, legacy_local: bool,
) -> tuple[bool, str | None, dict[str, Any] | None]:
    try:
        fm = parse_yaml_frontmatter(text)
    except ValueError:
        return True, "unchecked", {"revisionState": "unknown", "state": "unchecked", "scope": "agent"}
    mcp_servers, tools = fm.get("mcpServers"), fm.get("tools")
    mentions_direct = False
    mentions_gateway = entry.stem.startswith("gateway-") or (type(tools) is list and any(type(t) is str and "second-brain-gateway" in t for t in tools))
    srv_name: str | None = None
    srv_cfg: Any = None
    parsed: dict[str, Any] | None = None
    if type(mcp_servers) is list and len(mcp_servers) == 1 and type(mcp_servers[0]) is dict and len(mcp_servers[0]) == 1:
        srv_name, srv_cfg = next(iter(mcp_servers[0].items()))
        parsed = parse_launch_entry(srv_name, srv_cfg)
        if parsed is not None:
            mentions_direct = parsed["kind"] == "direct"
            mentions_gateway = mentions_gateway or (parsed["kind"] != "direct")
    elif mcp_servers is not None:
        raw_text = str(mcp_servers)
        mentions_direct = "second_brain.mcp_server" in raw_text or "second-brain-mcp" in raw_text
        mentions_gateway = mentions_gateway or "second-brain-gateway" in raw_text or "second_brain_gateway" in raw_text
    if mentions_direct and not mentions_gateway:
        return True, "direct", None
    if not mentions_gateway:
        return False, None, None
    valid_srv_name = srv_name if (type(srv_name) is str and SERVER_NAME_RE.fullmatch(srv_name)) else None
    valid_env = parsed.get("environment") if parsed is not None else None
    name_val = fm.get("name")
    disallowed = fm.get("disallowedTools")
    defect = (
        set(fm.keys()) != CLAUDE_ALLOWED_KEYS
        or type(name_val) is not str or not AGENT_NAME_RE.fullmatch(name_val) or name_val.lower() in RESERVED_AGENT_NAMES or name_val != entry.stem
        or type(fm.get("description")) is not str or not fm["description"].strip()
        or fm.get("omitClaudeMd") is not True
        or type(disallowed) is not list or not all(type(t) is str for t in disallowed) or not (_CLAUDE_DISALLOWED_SET <= set(disallowed))
        or parsed is None or parsed["kind"] == "direct" or type(srv_cfg) is not dict
        or not (set(srv_cfg.keys()) <= {"type", "command", "args", "env"}) or srv_cfg.get("type") != "stdio"
        or ("env" in srv_cfg and not valid_env_refs(srv_cfg["env"]))
        or type(tools) is not list or not tools or not all(type(t) is str for t in tools)
        or valid_srv_name is None
        or not all(t.startswith(f"mcp__{valid_srv_name}__") and CLAUDE_TOOL_SUFFIX_RE.fullmatch(t[len(f"mcp__{valid_srv_name}__"):]) for t in tools)
    )
    if defect or parsed is None:
        binding: dict[str, Any] = {"revisionState": "unknown", "state": "unchecked", "scope": "agent"}
        if valid_srv_name:
            binding["name"] = valid_srv_name
        if valid_env:
            binding["environment"] = valid_env
        return True, "unchecked", binding
    state, resolved = resolve_binding(parsed, scope="agent", trusted_home=trusted_home, active_revision=active_revision, legacy_local=legacy_local)
    return True, state, resolved


def inspect_claude(root: Path, *, trusted_home: Path | None, active_revision: str, legacy_local: bool) -> dict[str, Any]:
    """Inspect .mcp.json and .claude/agents/*.md."""
    states: list[str] = []
    bindings: list[dict[str, Any]] = []
    text, cfg_ok = safe_read_file(root, Path(".mcp.json"), max_bytes=MAIN_CONFIG_MAX_BYTES)
    agent_entries, dir_ok = safe_list_dir(root, Path(".claude/agents"))
    file_defect = (not cfg_ok) or (not dir_ok) or (((1 if text is not None else 0) + len(agent_entries)) > MAX_CLIENT_FILES)
    if file_defect:
        states.append("unchecked")
    if text is not None:
        try:
            doc = parse_json_strict(text)
            if type(doc) is not dict or type(doc.get("mcpServers", {})) is not dict:
                raise ValueError("expected_mcpServers_dict")
            for name, entry in doc.get("mcpServers", {}).items():
                parsed = parse_launch_entry(name, entry)
                if parsed is None:
                    continue
                if parsed["kind"] == "canonical" and "env" in entry and not valid_env_refs(entry["env"]):
                    parsed = {"kind": "unchecked", "name": parsed["name"], "environment": parsed["environment"]}
                state, binding = resolve_binding(parsed, scope="project", trusted_home=trusted_home, active_revision=active_revision, legacy_local=legacy_local)
                states.append(state)
                if binding is not None:
                    bindings.append(binding)
        except ValueError:
            file_defect = True
            states.append("unchecked")
    subagent_defect = False
    for entry in agent_entries:
        if not entry.name.endswith(".md"):
            continue
        md_text, md_ok = safe_read_file(root, Path(".claude/agents") / entry.name, max_bytes=ARTIFACT_MAX_BYTES)
        if not md_ok or md_text is None:
            subagent_defect = True
            states.append("unchecked")
            continue
        related, st, b = _inspect_claude_agent_file(entry, md_text, trusted_home=trusted_home, active_revision=active_revision, legacy_local=legacy_local)
        if related:
            if st == "unchecked":
                subagent_defect = True
            if st is not None:
                states.append(st)
            if b is not None:
                bindings.append(b)
    apply_duplicate_env_rule(bindings)
    status = aggregate_status(states, bindings)
    has_gateway, has_direct = bool(bindings), ("direct" in states)
    has_agent_gw, has_root_gw = any(b["scope"] == "agent" for b in bindings), any(b["scope"] == "project" for b in bindings)
    vault = is_vault_root(root)
    if (has_direct and (has_gateway or file_defect or subagent_defect)) or (has_agent_gw and has_root_gw):
        isolation = "mixed"
    elif subagent_defect or file_defect:
        isolation = "mixed" if (has_root_gw or has_direct) else "none"
    elif not has_gateway:
        isolation = "none"
    elif has_agent_gw:
        isolation = "isolated_subagent"
    else:
        isolation = "none" if vault else "separate_project"
    warnings: set[str] = set()
    if has_gateway or subagent_defect or file_defect:
        warnings.add("files_only")
    if subagent_defect or (has_agent_gw and (has_root_gw or has_direct)) or (has_root_gw and has_direct) or (has_root_gw and vault):
        warnings.add("unprotected_main_window")
    return {"status": status, "isolation": isolation, "verification": "files_only", "bindings": bindings, "warnings": sorted_warnings(warnings)}
