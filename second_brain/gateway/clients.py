"""Offline inspection hints, restricted to standard project files. Never launch client commands."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import Any

from .client_contract import (
    ARTIFACT_MAX_BYTES,
    MAIN_CONFIG_MAX_BYTES,
    MAX_CLIENT_FILES,
    RESERVED_AGENT_NAMES,
    is_vault_root,
    render_antigravity_hook,
    valid_env_refs,
    valid_tool_list,
)
from .client_inspect import (
    aggregate_status,
    apply_duplicate_env_rule,
    inspect_claude,
    inspect_codex,
    parse_launch_entry,
    resolve_binding,
    safe_list_dir,
    safe_read_bytes,
    safe_read_file,
    sorted_warnings,
)
from .client_parsers import parse_json_strict
from .store import binding_current, profile, transaction, vault_key


def _match_antigravity_hook(
    root: Path,
    server_name: str,
    enabled_tools: Any,
    hooks_doc: dict[str, Any] | None,
) -> bool:
    if not valid_tool_list(enabled_tools) or hooks_doc is None:
        return False
    hooks_obj = hooks_doc.get("hooks")
    pre_use = hooks_obj.get("PreToolUse") if type(hooks_obj) is dict else None
    if type(pre_use) is not list:
        return False
    escaped = re.escape(server_name)
    valid_matchers = {
        f"^(?:call_mcp_tool|mcp_{escaped}_.*)$",
        f"^(?:call_mcp_tool|mcp__?{escaped}__?.*)$",
        f"^(?:call_mcp_tool|mcp_{server_name}_.*)$",
    }
    agent_name: str | None = None
    for entry in pre_use:
        if type(entry) is not dict or entry.get("matcher") not in valid_matchers:
            continue
        cmd_list = entry.get("hooks")
        if type(cmd_list) is not list:
            continue
        for cmd_item in cmd_list:
            if type(cmd_item) is not dict or cmd_item.get("type") != "command":
                continue
            cmd = cmd_item.get("command")
            if type(cmd) is not str:
                continue
            match = re.fullmatch(r"(.+?) -I \.agents/hooks/([a-z0-9][a-z0-9-]{0,62})\.py", cmd)
            if match is None:
                continue
            py_path, candidate_agent = match.group(1), match.group(2)
            try:
                if not Path(py_path).is_absolute():
                    continue
            except OSError:
                continue
            if candidate_agent.lower() in RESERVED_AGENT_NAMES:
                continue
            agent_name = candidate_agent
            break
        if agent_name is not None:
            break
    if agent_name is None:
        return False
    raw_hook, ok = safe_read_bytes(root, Path(".agents/hooks") / f"{agent_name}.py", max_bytes=ARTIFACT_MAX_BYTES)
    if not ok or raw_hook is None:
        return False
    if raw_hook != render_antigravity_hook(server_name, agent_name, list(enabled_tools)):
        return False
    subagent_text, sub_ok = safe_read_file(root, Path(".agents/subagents") / f"{agent_name}.json", max_bytes=ARTIFACT_MAX_BYTES)
    if not sub_ok:
        return False
    if subagent_text is not None:
        try:
            sub_doc = parse_json_strict(subagent_text)
        except ValueError:
            return False
        if type(sub_doc) is not dict or ("name" in sub_doc and sub_doc["name"] != agent_name):
            return False
    return True


def _has_gateway_hook_entry(hooks_doc: dict[str, Any] | None) -> bool:
    if type(hooks_doc) is not dict:
        return False
    hooks_obj = hooks_doc.get("hooks")
    pre = hooks_obj.get("PreToolUse") if type(hooks_obj) is dict else None
    if type(pre) is not list:
        return False
    if not pre:
        return True
    for entry in pre:
        if type(entry) is not dict:
            continue
        matcher = entry.get("matcher")
        if type(matcher) is str and "second-brain-gateway" in matcher:
            return True
        for item in entry.get("hooks", []) if type(entry.get("hooks")) is list else []:
            if type(item) is dict and type(item.get("command")) is str and ".agents/hooks/" in item["command"]:
                return True
    return False


def _validate_antigravity_dir_artifacts(root: Path, hooks_entries: list[Path], sub_entries: list[Path]) -> bool:
    for entry in hooks_entries:
        if entry.name == "__pycache__" and entry.is_dir() and not entry.is_symlink():
            continue
        _, ok = safe_read_bytes(root, Path(".agents/hooks") / entry.name, max_bytes=ARTIFACT_MAX_BYTES)
        if not ok:
            return False
    for entry in sub_entries:
        txt, ok = safe_read_file(root, Path(".agents/subagents") / entry.name, max_bytes=ARTIFACT_MAX_BYTES)
        if not ok or txt is None:
            return False
        try:
            if type(parse_json_strict(txt)) is not dict:
                return False
        except ValueError:
            return False
    return True


def inspect_antigravity(root: Path, *, trusted_home: Path | None, active_revision: str, legacy_local: bool) -> dict[str, Any]:
    """Inspect .agents/mcp_config.json, .agents/hooks.json, .agents/hooks/, and .agents/subagents/."""
    states: list[str] = []
    bindings: list[dict[str, Any]] = []
    enabled_tools_map: dict[str, Any] = {}
    mcp_text, mcp_ok = safe_read_file(root, Path(".agents/mcp_config.json"), max_bytes=MAIN_CONFIG_MAX_BYTES)
    hooks_text, hooks_ok = safe_read_file(root, Path(".agents/hooks.json"), max_bytes=ARTIFACT_MAX_BYTES)
    hooks_entries, hdir_ok = safe_list_dir(root, Path(".agents/hooks"))
    sub_entries, sdir_ok = safe_list_dir(root, Path(".agents/subagents"))
    file_count = (1 if mcp_text is not None else 0) + (1 if hooks_text is not None else 0) + len(hooks_entries) + len(sub_entries)
    file_defect = (not mcp_ok) or (not hooks_ok) or (not hdir_ok) or (not sdir_ok) or (file_count > MAX_CLIENT_FILES)
    if not _validate_antigravity_dir_artifacts(root, hooks_entries, sub_entries):
        file_defect = True
    hooks_doc: dict[str, Any] | None = None
    if hooks_text is not None:
        try:
            parsed_hooks = parse_json_strict(hooks_text)
            if type(parsed_hooks) is not dict:
                raise ValueError("expected_dict")
            hooks_doc = parsed_hooks
        except ValueError:
            file_defect = True
    if file_defect:
        states.append("unchecked")
    if mcp_text is not None:
        try:
            doc = parse_json_strict(mcp_text)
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
                    if "name" in binding:
                        enabled_tools_map[binding["name"]] = entry.get("enabledTools")
        except ValueError:
            file_defect = True
            states.append("unchecked")
    apply_duplicate_env_rule(bindings)
    status = aggregate_status(states, bindings)
    has_gateway, has_direct, vault = bool(bindings), ("direct" in states), is_vault_root(root)
    has_hook_setup = bool(hooks_entries) or bool(sub_entries) or _has_gateway_hook_entry(hooks_doc) or (not hooks_ok)
    hook_defect = not hooks_ok
    if has_hook_setup and has_gateway and not hook_defect:
        for binding in bindings:
            srv_name = binding.get("name")
            if not srv_name or not _match_antigravity_hook(root, srv_name, enabled_tools_map.get(srv_name), hooks_doc):
                hook_defect = True
                break
    if has_direct and (has_gateway or file_defect):
        isolation = "mixed"
    elif not has_gateway or file_defect or hook_defect:
        isolation = "none"
    elif has_hook_setup:
        isolation = "shared_workspace_subagent"
    else:
        isolation = "none" if vault else "separate_project"
    warnings: set[str] = set()
    if has_gateway or file_defect:
        warnings.add("files_only")
    if isolation == "shared_workspace_subagent":
        warnings.add("shared_parent_permissions")
        warnings.add("hook_fallback_risk")
    if hook_defect or (has_direct and has_gateway) or (has_gateway and not has_hook_setup and vault):
        warnings.add("unprotected_main_window")
    return {"status": status, "isolation": isolation, "verification": "files_only", "bindings": bindings, "warnings": sorted_warnings(warnings)}


def _found_in_user_bin() -> bool:
    candidate = Path.home() / ".local" / "bin" / "second-brain-gateway"
    try:
        return candidate.is_file() and os.access(candidate, os.X_OK)
    except OSError:
        return False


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
    except (FileNotFoundError, ValueError, OSError, PermissionError):
        pass
    clients = {
        "Codex": inspect_codex(root, trusted_home=home, active_revision=revision, legacy_local=legacy),
        "Claude Code": inspect_claude(root, trusted_home=home, active_revision=revision, legacy_local=legacy),
        "Antigravity": inspect_antigravity(root, trusted_home=home, active_revision=revision, legacy_local=legacy),
    }
    return {
        "onPath": shutil.which("second-brain-gateway") is not None,
        "foundInUserBin": _found_in_user_bin(),
        "project": {client: info["status"] for client, info in clients.items()},
        "clients": clients,
    }
