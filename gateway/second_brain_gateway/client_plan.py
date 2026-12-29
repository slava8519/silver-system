"""Extended client plan generator for separate and subagent bindings (R3.1–R3.4)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
from typing import Any

from second_brain.gateway import api

from .bundle import Bundle, Json
from .launch import canonical_launch_args, parse_session_units, resolve_binding_names

CLAUDE_DISALLOWED_TOOLS: tuple[str, ...] = api.CLAUDE_DISALLOWED_TOOLS
render_antigravity_hook = api.render_antigravity_hook


class PolicyRefusalError(ValueError):
    """ValueError('policy') carrying structured refusal metadata for CLI stderr."""

    def __init__(self, payload: dict[str, Any]) -> None:
        super().__init__("policy")
        self.payload = payload


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _render_claude_agent_md(
    agent_name: str,
    server_name: str,
    environment: str,
    command: str,
    args: list[str],
    variables: list[str],
    tool_names: list[str],
) -> str:
    claude_tools = [f"mcp__{server_name}__{tool}" for tool in tool_names]
    desc = f"Scoped external reader for environment {environment}"
    lines = [
        "---",
        f"name: {agent_name}",
        f"description: {json.dumps(desc, ensure_ascii=False)}",
        "omitClaudeMd: true",
        f"tools: {json.dumps(claude_tools, ensure_ascii=False)}",
        f"disallowedTools: {json.dumps(list(CLAUDE_DISALLOWED_TOOLS))}",
        "mcpServers:",
        f"  - {server_name}:",
        "      type: stdio",
        f"      command: {json.dumps(command, ensure_ascii=False)}",
        f"      args: {json.dumps(args, ensure_ascii=False)}",
    ]
    if variables:
        lines.append("      env:")
        for var in variables:
            lines.append(f"        {var}: {json.dumps('${' + var + '}')}")
    lines.extend([
        "---",
        f"Only perform bounded external reads for environment {environment} using the approved MCP tools.",
    ])
    return "\n".join(lines) + "\n"


def _collect_env_vars(bundle: Bundle, environment: str, tools: list[Json]) -> list[str]:
    variables: set[str] = set()
    for entry in tools:
        route = bundle.route(environment, entry["name"])
        server = bundle.profile.sources[route.source].server
        variables.update(server.get("env", {}).values())
        if "bearerEnv" in server:
            variables.add(server["bearerEnv"])
        if "headerEnv" in server:
            variables.update(server["headerEnv"].values())
    return sorted(variables)


def resolve_effective_session_units(
    bundle: Bundle,
    environment: str,
    raw_session_units: str | int | None,
    *,
    require_finite: bool,
) -> tuple[int | None, int | None]:
    eff = bundle.profile.effective_session_units(environment)
    min_cost = bundle.profile.min_session_units(environment)
    explicit: int | None = None
    if raw_session_units is not None:
        explicit = parse_session_units(raw_session_units)
        if explicit < min_cost:
            raise ValueError("policy")
        if eff is not None and explicit > eff:
            raise ValueError("policy")
        effective: int | None = explicit
    else:
        effective = eff
        if effective is not None and effective < min_cost:
            raise ValueError("policy")
    if require_finite and effective is None:
        raise ValueError("policy")
    return effective, explicit


def _build_separate_plan(
    *,
    op: str,
    server_name: str,
    command: str,
    args: list[str],
    variables: list[str],
    tool_names: list[str],
    client: str | None,
) -> tuple[Json, Json]:
    change: Json = {"op": op, "name": server_name, "command": command, "args": args}
    if client is None:
        if variables:
            change["env_vars"] = variables
        summary: Json = {
            "server": server_name,
            "tools": len(tool_names),
            "mode": "separate",
            "isolation": "separate_project",
            "warnings": ["files_only"],
        }
        return {"changes": [change]}, summary

    if client in {"codex", "antigravity"}:
        change["tools"] = tool_names
    if client != "antigravity" and variables:
        change["env_vars"] = variables
    warnings = ["files_only"]
    plan: Json = {
        "mode": "separate",
        "client": client,
        "isolation": "separate_project",
        "warnings": warnings,
        "changes": [change],
        "files": [],
        "agentRoles": [],
    }
    summary = {
        "server": server_name,
        "tools": len(tool_names),
        "mode": "separate",
        "client": client,
        "isolation": "separate_project",
        "warnings": warnings,
    }
    return plan, summary


def _build_subagent_plan(
    *,
    op: str,
    client: str,
    environment: str,
    server_name: str,
    role_name: str,
    command: str,
    args: list[str],
    variables: list[str],
    tool_names: list[str],
) -> tuple[Json, list[str], str]:
    if client == "claude":
        md_text = _render_claude_agent_md(role_name, server_name, environment, command, args, variables, tool_names)
        warnings = ["files_only"]
        isolation = "isolated_subagent"
        plan: Json = {
            "mode": "subagent",
            "client": "claude",
            "isolation": isolation,
            "warnings": warnings,
            "changes": [],
            "files": [{
                "path": f".claude/agents/{role_name}.md",
                "op": op,
                "content": md_text,
                "sha256": _sha256_text(md_text),
            }],
            "agentRoles": [],
        }
        return plan, warnings, isolation

    change: Json = {"op": op, "name": server_name, "command": command, "args": args, "tools": tool_names}
    if variables:
        change["env_vars"] = variables
    if client == "codex":
        desc = f"Scoped external reader for environment {environment}"
        instr = f"Use only the approved MCP read tools for environment {environment}."
        role_toml = f"name = {json.dumps(role_name)}\ndescription = {json.dumps(desc)}\ndeveloper_instructions = {json.dumps(instr)}\n"
        warnings = ["shared_parent_permissions", "files_only", "unverified_client"]
        isolation = "role_subagent"
        plan = {
            "mode": "subagent",
            "client": "codex",
            "isolation": isolation,
            "warnings": warnings,
            "changes": [change],
            "agentRoles": [{
                "op": op,
                "name": role_name,
                "description": desc,
                "config_file": f"agents/{role_name}.toml",
            }],
            "files": [{
                "path": f".codex/agents/{role_name}.toml",
                "op": op,
                "content": role_toml,
                "sha256": _sha256_text(role_toml),
            }],
        }
        return plan, warnings, isolation

    hook_text = render_antigravity_hook(server_name, role_name, tool_names).decode("utf-8")
    sub_json = json.dumps(
        {"name": role_name, "server": server_name, "tools": tool_names},
        ensure_ascii=False, indent=2,
    ) + "\n"
    warnings = ["shared_parent_permissions", "hook_fallback_risk", "files_only", "unverified_client"]
    isolation = "shared_workspace_subagent"
    plan = {
        "mode": "subagent",
        "client": "antigravity",
        "isolation": isolation,
        "warnings": warnings,
        "changes": [change],
        "files": [
            {
                "path": f".agents/hooks/{role_name}.py",
                "op": op,
                "content": hook_text,
                "sha256": _sha256_text(hook_text),
            },
            {
                "path": f".agents/subagents/{role_name}.json",
                "op": op,
                "content": sub_json,
                "sha256": _sha256_text(sub_json),
            },
        ],
        "agentRoles": [],
    }
    return plan, warnings, isolation


def build_client_plan(
    home: Path,
    bundle: Bundle,
    environment: str,
    *,
    replace: bool = False,
    mode: str = "separate",
    client: str | None = None,
    name: str | None = None,
    agent_name: str | None = None,
    session_units: str | int | None = None,
    allow_unverified_subagent: bool = False,
) -> tuple[Json, Json]:
    tools = bundle.exposed(environment)
    if mode not in {"separate", "subagent"}:
        raise ValueError("policy")
    if mode == "subagent":
        if client not in {"claude", "codex", "antigravity"}:
            raise ValueError("policy")
        if client in {"codex", "antigravity"} and not allow_unverified_subagent:
            raise PolicyRefusalError({
                "error": "policy",
                "reason": "unverified_client_isolation",
                "supportedAlternative": "separate",
            })
    elif client is not None and client not in {"claude", "codex", "antigravity"}:
        raise ValueError("policy")

    _, explicit_units = resolve_effective_session_units(
        bundle, environment, session_units, require_finite=(mode == "subagent"),
    )
    server_name, role_name = resolve_binding_names(
        bundle.profile.environments, environment, mode=mode, name=name, agent_name=agent_name,
    )
    tool_names = [entry["name"] for entry in tools]
    variables = _collect_env_vars(bundle, environment, tools)
    command = str(Path(sys.executable).absolute())
    args = canonical_launch_args(home, bundle.revision, environment, session_units=explicit_units)
    op = "replace" if replace else "add"

    if mode == "separate":
        return _build_separate_plan(
            op=op, server_name=server_name, command=command, args=args,
            variables=variables, tool_names=tool_names, client=client,
        )

    assert client is not None and role_name is not None
    plan, warnings, isolation = _build_subagent_plan(
        op=op, client=client, environment=environment, server_name=server_name,
        role_name=role_name, command=command, args=args, variables=variables, tool_names=tool_names,
    )
    summary = {
        "server": server_name,
        "tools": len(tools),
        "mode": "subagent",
        "client": client,
        "agentName": role_name,
        "isolation": isolation,
        "warnings": warnings,
    }
    return plan, summary
