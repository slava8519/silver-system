"""Inspect one MCP client scope. Preview a change before applying or undoing it."""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
from urllib.parse import urlsplit

# Isolated Python (-I) does not include the installed skill directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import catalog
import client_adapters
from client_adapters import (
    GATEWAY_NAME_RE,
    HEX64_RE,
    MAX_MAIN_CONFIG_BYTES,
    Refused,
    TOOL_RE,
    VARIABLE_RE,
    digest,
    gateway_details,
    read_checked_bytes,
    require,
    snapshot,
    unique_pairs,
)
import client_config
import recovery
from recovery import locked, write_new

PROJECT = {"codex": ".codex/config.toml", "claude": ".mcp.json", "antigravity": ".agents/mcp_config.json"}
IDENTIFIER = TOOL_RE
VARIABLE = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
TOOL = TOOL_RE
HEX = HEX64_RE
GATEWAY = "second-brain-gateway"
SERVE = client_adapters.SERVE
unique = unique_pairs


def read_bytes(path: Path) -> bytes | None:
    return read_checked_bytes(path, max_bytes=MAX_MAIN_CONFIG_BYTES)


def document(path: Path) -> dict[str, Any]:
    data = read_bytes(path.parent.resolve() / path.name)
    if not data:
        raise Refused("empty_input")
    obj = json.loads(data, object_pairs_hook=unique_pairs)
    if not isinstance(obj, dict):
        raise Refused("expected_json_object")
    return obj


def target(args: argparse.Namespace) -> Path:
    home = Path.home().resolve()
    codex = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    if args.project is not None:
        root = Path(args.project).expanduser().absolute()
        require(root.is_dir() and not root.is_symlink(), "expected_project_directory")
        path = root.resolve() / PROJECT[args.client]
        if args.client == "codex":
            require(path.parent.resolve() not in (codex.resolve(), (home / ".codex").resolve()),
                    "project_would_change_user_config")
        return path
    if args.client == "codex":
        require(codex.is_absolute() and not codex.is_symlink(), "expected_absolute_codex_home")
        return codex.resolve() / "config.toml"
    if args.client == "claude":
        require(not os.environ.get("CLAUDE_CONFIG_DIR"), "use_native_claude_for_custom_home")
        return home / ".claude.json"
    default = home / ".gemini/config/mcp_config.json"
    alternative = home / ".gemini/antigravity/mcp_config.json"
    if alternative.exists() or alternative.is_symlink():
        require(not (default.exists() or default.is_symlink()), "ambiguous_antigravity_config")
        return alternative
    return default


def state_dir(args: argparse.Namespace) -> Path:
    path = Path.home().resolve() / ".local/state/second-brain/environment"
    if args.project is not None:
        require(not path.is_relative_to(args.project.expanduser().resolve()), "backup_inside_project")
    require(path.resolve() == path, "unsafe_backup_directory")
    return path


def strings(value: Any, pattern: re.Pattern[str]) -> list[str]:
    if (not isinstance(value, list) or not value or not all(isinstance(s, str) and pattern.fullmatch(s) for s in value)
            or len(set(value)) != len(value)):
        raise Refused("invalid_or_empty_name_list")
    return value


def endpoint(value: Any) -> str:
    if (not isinstance(value, str) or not value.isascii() or not all(32 < ord(c) < 127 for c in value)
            or any(c in value for c in r"\?#$@")):
        raise Refused("expected_url_without_credentials_or_query")
    url = urlsplit(value)
    if not url.hostname or url.username is not None or url.port == 0:
        raise Refused("invalid_server_url")
    if url.scheme != "https":
        require(url.scheme == "http" and (url.hostname == "localhost" or ipaddress.ip_address(url.hostname).is_loopback),
                "https_required_except_loopback")
    return value


def working_directory(client: str, value: Any) -> str:
    if (client == "claude" or not isinstance(value, str) or not Path(value).is_absolute()
            or not Path(value).is_dir() or Path(value).resolve() != Path(value)):
        raise Refused("unsupported_or_invalid_cwd")
    return value


def build_entry(client: str, op: dict[str, Any], project: bool, allow_antigravity_env: bool = False) -> dict[str, Any]:
    """Translate a complete, non-secret connection. Reject unsupported policy conversions."""
    entry: dict[str, Any] = {}
    common = {"name", "op", "tools"}
    if "url" in op:
        require(op.keys() <= common | {"url", "token_env"}, "invalid_http_fields")
        entry["serverUrl" if client == "antigravity" else "url"] = endpoint(op["url"])
        if client == "claude":
            entry["type"] = "http"
        if "token_env" in op:
            variable = op["token_env"]
            require(isinstance(variable, str) and VARIABLE.fullmatch(variable), "expected_variable_name")
            if client == "codex":
                entry["bearer_token_env_var"] = variable
            elif client == "claude" and project:
                entry["headers"] = {"Authorization": "Bearer ${" + variable + "}"}
            else:
                raise Refused("use_client_authentication_for_this_scope")
    else:
        require(op.keys() <= common | {"command", "args", "env_vars", "cwd"}, "invalid_stdio_fields")
        cmd, args = op.get("command"), op.get("args", [])
        require(isinstance(cmd, str) and cmd.strip() and isinstance(args, list)
                and all(isinstance(s, str) and s.isprintable() and "${" not in s for s in [cmd, *args]),
                "expected_literal_stdio_command_and_args")
        require(not any(re.search(r"(?i)(?:^--?(?:api[-_]?key|token|password|secret|authorization)(?:=|$)"
                                  r"|^bearer\s|^authorization:|^.+://[^/]*@)", arg) for arg in args),
                "use_environment_references_for_credentials")
        entry.update(command=cmd, args=args)
        if "cwd" in op:
            entry["cwd"] = working_directory(client, op["cwd"])
        if client == "claude":
            entry["type"] = "stdio"
        if "env_vars" in op:
            names = strings(op["env_vars"], VARIABLE)
            if client == "codex":
                entry["env_vars"] = names
            elif client == "claude" and project:
                entry["env"] = {name: "${" + name + "}" for name in names}
            elif client == "antigravity" and project and allow_antigravity_env:
                entry["env"] = {name: "${" + name + "}" for name in names}
            else:
                raise Refused("use_client_authentication_for_this_scope")
    if "tools" in op:
        require(client != "claude", "claude_requires_native_tool_permissions")
        entry["enabled_tools" if client == "codex" else "enabledTools"] = strings(op["tools"], TOOL)
    return entry


def enabled(entry: dict) -> bool:
    return entry.get("enabled", True) is True and entry.get("disabled", False) is False


def server_summary(client: str, path: Path, name: str, entry: dict) -> dict[str, Any]:
    transport = "stdio" if "command" in entry else "http" if "url" in entry or "serverUrl" in entry else "other"
    return dict(name=name, transport=transport, enabledInFile=enabled(entry),
                revision=digest(client, str(path), name, entry))


def edit(client: str, old: dict | None, item: dict[str, Any], project: bool,
         allow_antigravity_env: bool = False) -> dict | None:
    op = item["op"]
    require(op in ("add", "replace", "enable", "disable", "remove"), "unknown_action")
    if op in ("add", "replace"):
        entry = build_entry(client, item, project, allow_antigravity_env=allow_antigravity_env)
        if op == "add":
            require(old is None or old == entry, "server_exists_use_replace")
        else:
            if old is None:
                raise Refused("unknown_server")
            managed = {"url", "serverUrl", "type", "command", "args", "env_vars", "bearer_token_env_var", "cwd",
                       "enabled_tools", "enabledTools", "enabled", "disabled"}
            if client == "claude" and project:
                if isinstance(old.get("headers"), dict) and list(old["headers"]) == ["Authorization"] and re.fullmatch(
                        r"Bearer \$\{[A-Za-z_][A-Za-z_0-9]*\}", old["headers"]["Authorization"]):
                    managed.add("headers")
                if isinstance(old.get("env"), dict) and all(VARIABLE_RE.fullmatch(k) and v == "${" + k + "}"
                                                          for k, v in old["env"].items()):
                    managed.add("env")
            elif client == "antigravity" and project:
                if isinstance(old.get("env"), dict) and all(VARIABLE_RE.fullmatch(k) and v == "${" + k + "}"
                                                          for k, v in old["env"].items()):
                    managed.add("env")
            require(old.keys() <= managed, "unmanaged_settings_use_native_client")
            for key in ("enabled", "disabled", "enabled_tools", "enabledTools"):
                if key in old and key not in entry:
                    entry[key] = old[key]
        return entry
    require(item.keys() == {"op", "name"}, "unexpected_action_fields")
    if op == "remove":
        return None
    if old is None:
        raise Refused("unknown_server")
    require(client != "claude", "use_claude_mcp_toggle_per_project")
    return dict(old, enabled=op == "enable") if client == "codex" else dict(old, disabled=op == "disable")


def changes(args: argparse.Namespace, path: Path, raw: bytes | None) -> dict[str, Any]:
    state = state_dir(args)
    project_root = args.project.expanduser().resolve() if args.project is not None else None
    recovered: dict[str, Any] | None = None
    if args.plan is not None and state.exists():
        with locked(state, path):
            recovered = recovery.recover_scope(state, args.client, str(path), root=project_root)
            if recovered is not None:
                raw = read_bytes(path)
                require(raw != b"" or args.client == "codex", "existing_json_file_is_empty")
    elif args.plan is None and state.exists():
        recovery.check_incomplete_journal_conflict(state, args.client, str(path), root=project_root)

    if args.action == "rollback":
        if recovered is not None and recovered.get("direction") == "rollback":
            mutations, rows = recovery.recovered_rollback_preview(
                args.client, str(path), state, args.receipt, path, project_root, recovered,
            )
            plan = recovery.plan_digest(args.client, str(path), state, mutations, rows, {"rollback": args.receipt})
            require(args.plan == plan, "stale_or_wrong_plan")
            return dict(changes=rows, plan=plan, changed=False, applied=True, recovered=True,
                        receipt=args.receipt, reloadRequired=True)
        mutations, rows, _ = recovery.rollback_preview(
            args.client, str(path), state, args.receipt, path, raw, project_root,
        )
        plan = recovery.plan_digest(args.client, str(path), state, mutations, rows, {"rollback": args.receipt})
        changed = any(m.before != m.after for m in mutations)
        response: dict[str, Any] = dict(changes=rows, plan=plan, changed=changed, applied=False)
        if args.plan is not None:
            require(args.plan == plan, "stale_or_wrong_plan")
            if changed:
                receipt = recovery.commit_mutations(
                    args.client, str(path), mutations, state, root=project_root, is_rollback=True,
                )
                response.update(applied=True, receipt=receipt, reloadRequired=True)
        return response

    spec = document(args.spec)
    mutations, rows, plan_meta = recovery.build_extended_mutations(
        args.client, project_root, path, raw, spec, edit,
    )
    plan = recovery.plan_digest(args.client, str(path), state, mutations, rows, plan_meta)
    changed = any(m.before != m.after for m in mutations)
    response = dict(changes=rows, plan=plan, changed=changed, applied=False)
    if set(spec) != {"changes"}:
        if plan_meta.get("mode"):
            response["mode"] = plan_meta["mode"]
        if plan_meta.get("isolation"):
            response["isolation"] = plan_meta["isolation"]
        if plan_meta.get("warnings"):
            response["warnings"] = plan_meta["warnings"]
    if args.plan is not None:
        require(args.plan == plan, "stale_or_wrong_plan")
        if changed:
            closing = recovery.is_closing_operation(rows)
            receipt = recovery.commit_mutations(
                args.client, str(path), mutations, state, root=project_root, closing=closing,
            )
            response.update(applied=True, receipt=receipt, reloadRequired=True)
    return response


def tool_allowed(client: str, server: dict, tool: str) -> bool:
    allow = server.get("enabled_tools" if client == "codex" else "enabledTools")
    deny = server.get("disabled_tools" if client == "codex" else "disabledTools", [])
    return ((allow is None or isinstance(allow, list) and tool in allow)
            and isinstance(deny, list) and tool not in deny)


def check_profile(args: argparse.Namespace, path: Path, servers: dict) -> dict[str, Any]:
    """Cross-check a private profile against this exact scope and redacted catalog."""
    profile = document(args.profile)
    exported = document(args.catalog)
    checked = catalog.check(profile, exported, args.environment)
    if "reason" in checked:
        return checked
    bindings = profile.get("bindings", {})
    require(isinstance(bindings, dict), "invalid_bindings")
    for key, status in checked["operations"].items():
        spec = profile["operations"][key]
        page = exported.get(spec["source"])
        revision = page.get("serverRevision") if isinstance(page, dict) else None
        status["catalogOrigin"] = "bound" if revision is not None else "external"
        binding = bindings.get(spec["source"], {})
        require(isinstance(binding, dict), "invalid_binding")
        name = binding.get("server")
        server = servers.get(name)
        if not name or not binding.get("revision"):
            reason = "unbound_source"
        elif not server:
            reason = "missing_server"
        else:
            summary = server_summary(args.client, path, name, server)
            if not summary["enabledInFile"]:
                reason = "disabled_server"
            elif not tool_allowed(args.client, server, spec["tool"]):
                reason = "tool_blocked"
            elif summary["revision"] != binding["revision"]:
                reason = "changed_server"
            elif revision is not None and revision != summary["revision"]:
                reason = "stale_catalog"
            else:
                reason = "matched"
        status["binding"] = reason
        if reason != "matched":
            checked["complete"] = False
    return checked


def discover(args: argparse.Namespace, path: Path, servers: dict) -> dict[str, Any]:
    """Explicit local opt-in only. Never invoke a tool or replay arbitrary client options."""
    entry = servers.get(args.server)
    if not entry or not TOOL.fullmatch(args.source):
        raise Refused("unknown_server_or_invalid_source")
    summary = server_summary(args.client, path, args.server, entry)
    require(args.revision == summary["revision"] and summary["enabledInFile"], "disabled_or_changed_server")
    require(summary["transport"] == "stdio" and entry.get("type", "stdio") == "stdio",
            "use_client_catalog_for_this_transport")
    require(entry.keys() <= {"command", "args", "type", "enabled", "disabled", "env", "env_vars", "cwd",
                             "enabled_tools", "disabled_tools", "enabledTools", "disabledTools"},
            "use_client_catalog_for_custom_settings")
    output = args.output.parent.resolve() / args.output.name
    require(output.parent.is_dir() and not output.exists() and not output.is_symlink()
            and (args.project is None or not output.is_relative_to(args.project.expanduser().resolve())),
            "new_private_catalog_outside_project_required")
    names = entry.get("env_vars", [])
    if "env" in entry:
        env = entry["env"]
        require(args.client in ("claude", "antigravity") and args.project and isinstance(env, dict)
                and all(VARIABLE_RE.fullmatch(k) and v == "${" + k + "}" for k, v in env.items()),
                "use_client_catalog_for_custom_environment")
        names = list(env)
    if names:
        names = strings(names, VARIABLE)
    require(all(os.environ.get(k) for k in names), "missing_stdio_environment")
    cmd, argv = entry["command"], entry.get("args", [])
    require(isinstance(cmd, str) and Path(cmd).is_absolute() and isinstance(argv, list)
            and all(isinstance(s, str) and "${" not in s for s in [cmd, *argv]), "use_absolute_literal_stdio_command")
    require("cwd" in entry or args.project is not None, "use_client_catalog_for_unknown_working_directory")
    cwd = (working_directory(args.client, entry["cwd"]) if "cwd" in entry
           else str(args.project.expanduser().resolve()))
    gateway_details(args.server, entry)
    page = catalog.discover_stdio(cmd, argv, {k: os.environ[k] for k in names}, cwd=cwd)
    page["tools"] = [t for t in page["tools"] if tool_allowed(args.client, entry, t["name"])]
    page["serverRevision"] = summary["revision"]
    require(client_config.servers(args.client, read_bytes(path) or b"").get(args.server) == entry, "server_changed")
    data = {args.source: page}
    write_new(output, (json.dumps(data, ensure_ascii=False, allow_nan=False) + "\n").encode())
    return dict(toolCount=len(page["tools"]), revision=summary["revision"], source=args.source)


def _list_claude_agents(project_root: Path, bindings: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int, int]:
    agents_dir = project_root / ".claude" / "agents"
    if not agents_dir.exists() and not agents_dir.is_symlink():
        return bindings, 0, 0
    if agents_dir.is_symlink() or not agents_dir.is_dir():
        return bindings + [{"revisionState": "unknown", "state": "unchecked", "scope": "agent"}], 0, 1
    files = sorted(agents_dir.iterdir(), key=lambda p: p.name)
    if len(files) > client_adapters.MAX_ARTIFACTS:
        return bindings + [{"revisionState": "unknown", "state": "unchecked", "scope": "agent"}], 0, 1
    valid = bad = 0
    out = list(bindings)
    for item in files:
        if not item.name.endswith(".md"):
            continue
        try:
            raw = read_checked_bytes(item, max_bytes=client_adapters.MAX_ARTIFACT_BYTES, root=project_root)
            require(raw is not None, "unsafe_path")
            assert raw is not None
            info = client_adapters.validate_claude_agent_md(f".claude/agents/{item.name}", raw)
            out.append({"name": info["server"], "environment": info["environment"],
                        "revisionState": "unknown", "state": "gateway", "scope": "agent"})
            valid += 1
        except Refused:
            out.append({"revisionState": "unknown", "state": "unchecked", "scope": "agent"})
            bad += 1
    return out, valid, bad


def _codex_roles_ok(project_root: Path, agents: dict[str, dict[str, Any]]) -> bool:
    agents_dir = project_root / ".codex" / "agents"
    if agents_dir.is_symlink() or (agents_dir.exists() and not agents_dir.is_dir()):
        return False
    seen_files = sorted(p for p in agents_dir.iterdir() if p.name.endswith(".toml")) if agents_dir.is_dir() else []
    if len(seen_files) > client_adapters.MAX_ARTIFACTS:
        return False
    for name, cfg in agents.items():
        if not client_adapters.AGENT_NAME_RE.fullmatch(name) or name.lower() in client_adapters.FORBIDDEN_AGENTS or not isinstance(cfg, dict):
            return False
        ref = cfg.get("config_file")
        if ref is not None:
            if not isinstance(ref, str) or ref != f"agents/{name}.toml":
                return False
            try:
                raw = read_checked_bytes(project_root / ".codex" / ref, max_bytes=client_adapters.MAX_ARTIFACT_BYTES, root=project_root)
                require(raw is not None, "unsafe_path")
                assert raw is not None
                client_adapters.validate_codex_agent_toml(f".codex/{ref}", raw)
            except Refused:
                return False
        elif not isinstance(cfg.get("developer_instructions"), str):
            return False
    for item in seen_files:
        try:
            raw = read_checked_bytes(item, max_bytes=client_adapters.MAX_ARTIFACT_BYTES, root=project_root)
            require(raw is not None, "unsafe_path")
            assert raw is not None
            client_adapters.validate_codex_agent_toml(f".codex/agents/{item.name}", raw)
        except Refused:
            return False
    return bool(agents or seen_files)


def _antigravity_hooks_ok(project_root: Path, servers: dict[str, dict[str, Any]], bindings: list[dict[str, Any]]) -> bool:
    try:
        raw_hooks = read_checked_bytes(project_root / ".agents" / "hooks.json",
                                       max_bytes=client_adapters.MAX_ARTIFACT_BYTES, root=project_root)
        doc = json.loads(raw_hooks.decode("utf-8"), object_pairs_hook=unique_pairs) if raw_hooks else None
        pre = doc.get("hooks", {}).get("PreToolUse", []) if isinstance(doc, dict) else None
        if not isinstance(pre, list) or not bindings:
            return False
    except (Refused, ValueError, UnicodeDecodeError):
        return False
    for b in bindings:
        srv = b.get("name")
        if not isinstance(srv, str) or srv not in servers:
            return False
        tools = servers[srv].get("enabledTools")
        if not isinstance(tools, list) or not tools or not all(isinstance(t, str) and TOOL.fullmatch(t) for t in tools):
            return False
        escaped = re.escape(srv)
        valid_matchers = {
            f"^(?:call_mcp_tool|mcp_{escaped}_.*)$",
            f"^(?:call_mcp_tool|mcp__?{escaped}__?.*)$",
            f"^(?:call_mcp_tool|mcp_{srv}_.*)$",
        }
        matched = False
        for entry in pre:
            if type(entry) is not dict or entry.get("matcher") not in valid_matchers or type(entry.get("hooks")) is not list:
                continue
            for h in entry["hooks"]:
                cmd = h.get("command") if type(h) is dict and h.get("type") == "command" else None
                m = re.fullmatch(r"(.+?) -I \.agents/hooks/([a-z0-9][a-z0-9-]{0,62})\.py", cmd) if type(cmd) is str else None
                if not m or not Path(m.group(1)).is_absolute() or m.group(2).lower() in client_adapters.FORBIDDEN_AGENTS:
                    continue
                try:
                    raw_py = read_checked_bytes(project_root / ".agents/hooks" / f"{m.group(2)}.py",
                                                max_bytes=client_adapters.MAX_ARTIFACT_BYTES, root=project_root)
                except Refused:
                    return False
                if raw_py == client_adapters.render_antigravity_hook(srv, m.group(2), tools):
                    matched = True
                    break
            if matched:
                break
        if not matched:
            return False
    return True


def _is_direct_entry(name: str, entry: dict[str, Any]) -> bool:
    args, command = entry.get("args", []), entry.get("command", "")
    if type(args) is not list or type(command) is not str or any(type(a) is not str for a in args):
        return False
    binary = Path(command).name.removesuffix(".exe")
    launcher = binary == "uv" and (args[:1] == ["run"] or args[:2] == ["tool", "run"])
    return bool(name == "second-brain" or binary == "second-brain-mcp" or "second_brain.mcp_server" in args
                or (launcher and ("second-brain-mcp" in args or ("second-brain" in args and "mcp" in args)))
                or ((binary == "second-brain" or "second_brain" in args) and "mcp" in args))


def _safe_binding(name: str, entry: dict[str, Any], scope_label: str) -> dict[str, Any] | None:
    if not enabled(entry):
        return None
    command, argv = entry.get("command"), entry.get("args", [])
    tokens = [command, *argv] if isinstance(argv, list) else [command]
    valid_name = bool(GATEWAY_NAME_RE.fullmatch(name))
    if not valid_name and not any(client_adapters.is_gateway_token(t) for t in tokens):
        return None
    if isinstance(argv, list) and any(isinstance(a, str) and (a == "--vault" or a.startswith("--vault=")) for a in argv):
        row: dict[str, Any] = {"revisionState": "unknown", "state": "legacy", "scope": scope_label}
        return dict(row, name=name) if valid_name else row
    try:
        details = gateway_details(name, entry, allow_native=True)
        return {"name": name, "environment": details["profile"], "revisionState": "unknown",
                "state": "gateway", "scope": scope_label}
    except Refused:
        row = {"revisionState": "unknown", "state": "unchecked", "scope": scope_label}
        return dict(row, name=name) if valid_name else row


def inspect_client_list(client: str, project_root: Path | None, main_raw: bytes | None,
                        servers: dict[str, dict[str, Any]]) -> dict[str, Any]:
    scope_label = "project" if project_root is not None else "user"
    bindings: list[dict[str, Any]] = []
    has_direct = False
    for name in sorted(servers):
        entry = servers[name]
        if _is_direct_entry(name, entry) and enabled(entry):
            has_direct = True
        b = _safe_binding(name, entry, scope_label)
        if b is not None:
            bindings.append(b)
    env_counts: dict[str, int] = {}
    for b in bindings:
        if "environment" in b and b["state"] == "gateway":
            env_counts[b["environment"]] = env_counts.get(b["environment"], 0) + 1
    for b in bindings:
        if b.get("environment") and env_counts.get(b["environment"], 0) > 1:
            b["state"] = "unchecked"
    if project_root is None:
        return {"isolation": "none", "bindings": bindings, "warnings": ["files_only"] if bindings else []}
    vault = client_adapters.is_vault_root(project_root)
    warnings_set: set[str] = set()
    if client == "claude":
        bindings, valid, bad = _list_claude_agents(project_root, bindings)
        if not bindings:
            return {"isolation": "none", "bindings": [], "warnings": []}
        warnings_set.add("files_only")
        has_root = any(b["scope"] == "project" for b in bindings)
        has_valid_root = any(b["scope"] == "project" and b["state"] == "gateway" for b in bindings)
        if has_direct or (valid and has_root):
            isolation = "mixed"
            warnings_set.add("unprotected_main_window")
        elif bad or (not valid and (vault or not has_valid_root)):
            isolation = "none"
            warnings_set.add("unprotected_main_window")
        else:
            isolation = "isolated_subagent" if valid else "separate_project"
        return {"isolation": isolation, "bindings": bindings, "warnings": sorted(warnings_set)}
    if not bindings:
        return {"isolation": "none", "bindings": [], "warnings": []}
    warnings_set.add("files_only")
    if has_direct:
        warnings_set.add("unprotected_main_window")
        return {"isolation": "mixed", "bindings": bindings, "warnings": sorted(warnings_set)}
    all_gateway = all(b["state"] == "gateway" for b in bindings)
    if client == "codex":
        agents = client_config.section_entries("codex", main_raw or b"", "agents")
        has_files = (project_root / ".codex" / "agents").exists() or (project_root / ".codex" / "agents").is_symlink()
        if not agents and not has_files:
            ok = all_gateway and not vault
            isolation = "separate_project" if ok else "none"
            if not ok:
                warnings_set.add("unprotected_main_window")
        else:
            warnings_set.add("shared_parent_permissions")
            ok = _codex_roles_ok(project_root, agents) and not vault and all_gateway
            isolation = "role_subagent" if ok else "none"
            if not ok:
                warnings_set.add("unprotected_main_window")
        return {"isolation": isolation, "bindings": bindings, "warnings": sorted(warnings_set)}
    ag = project_root / ".agents"
    has_sub = any(p.exists() or p.is_symlink() for p in (ag / "hooks.json", ag / "hooks", ag / "subagents"))
    if not has_sub:
        ok = all_gateway and not vault
        isolation = "separate_project" if ok else "none"
        if not ok:
            warnings_set.add("unprotected_main_window")
    else:
        ok = _antigravity_hooks_ok(project_root, servers, bindings) and not vault and all_gateway
        isolation = "shared_workspace_subagent" if ok else "none"
        warnings_set.update(("shared_parent_permissions", "hook_fallback_risk") if ok else ("unprotected_main_window",))
    return {"isolation": isolation, "bindings": bindings, "warnings": sorted(warnings_set)}


def execute(args: argparse.Namespace) -> dict[str, Any]:
    path = target(args)
    if args.client == "codex" and sys.version_info < (3, 11):
        raise Refused("codex_requires_python_3_11_or_later")
    raw = read_bytes(path)
    require(raw != b"" or args.client == "codex", "existing_json_file_is_empty")
    servers = client_config.servers(args.client, raw or b"")
    project_root = args.project.expanduser().resolve() if args.project is not None else None
    if args.action == "list":
        diag = inspect_client_list(args.client, project_root, raw, servers)
        details: dict[str, Any] = dict(
            servers=[server_summary(args.client, path, key, servers[key]) for key in sorted(servers)],
            **diag,
        )
    elif args.action == "check":
        details = check_profile(args, path, servers)
    elif args.action == "discover":
        details = discover(args, path, servers)
    else:
        details = changes(args, path, raw)
    return dict(client=args.client, scope="project" if args.project else "user", config=str(path), **details)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--client", choices=sorted(PROJECT), required=True)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--project", type=Path)
    scope.add_argument("--user", action="store_true")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("list", allow_abbrev=False)
    for name in ("plan", "apply"):
        edit_cmd = commands.add_parser(name, allow_abbrev=False)
        edit_cmd.add_argument("spec", type=Path)
        edit_cmd.set_defaults(plan=None)
        if name == "apply":
            edit_cmd.add_argument("--plan", required=True)
    rollback = commands.add_parser("rollback", allow_abbrev=False)
    rollback.add_argument("receipt")
    rollback.add_argument("--plan", help="Without the preview digest only show the rollback plan")
    check = commands.add_parser("check", allow_abbrev=False)
    check.add_argument("profile", type=Path)
    check.add_argument("catalog", type=Path)
    check.add_argument("--environment", required=True)
    live = commands.add_parser("discover", allow_abbrev=False)
    live.add_argument("--server", required=True)
    live.add_argument("--revision", required=True)
    live.add_argument("--source", required=True)
    live.add_argument("--output", type=Path, required=True)
    live.add_argument("--allow-stdio", action="store_true", required=True,
                      help="Start this trusted executable to request its catalog")
    args = parser.parse_args()
    try:
        result = execute(args)
    except Refused as exc:
        print(json.dumps(dict(error=str(exc))), file=sys.stderr)
        return 2
    except (OSError, RuntimeError, TypeError, ValueError, KeyError, OverflowError, RecursionError):
        print('{"error":"invalid_input_unsupported_config_or_io_failure"}', file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("complete", True) else 1


if __name__ == "__main__":
    sys.exit(main())
