"""Shared named-binding, slug, and canonical launch vector helpers (R3.1)."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
from typing import Any

from second_brain.gateway import api

ENV_ID_RE = api.ENV_ID_RE
SERVER_NAME_RE = api.SERVER_NAME_RE
AGENT_NAME_RE = api.AGENT_NAME_RE
DIGEST_RE = api.DIGEST_RE
RESERVED_AGENT_NAMES = api.RESERVED_AGENT_NAMES


def slug_for_environment(environment: str) -> str:
    if not ENV_ID_RE.fullmatch(environment):
        raise ValueError("scope")
    s = re.sub(r"[-_]+", "-", environment.lower()).strip("-")
    if not s:
        raise ValueError("policy")
    if len(s) > 43:
        prefix = s[:34].rstrip("-")
        if not prefix:
            raise ValueError("policy")
        s = f"{prefix}-{hashlib.sha256(environment.encode('utf-8')).hexdigest()[:8]}"
    return s


def resolve_binding_names(
    environments: dict[str, list[str]],
    environment: str,
    *,
    mode: str,
    name: str | None = None,
    agent_name: str | None = None,
) -> tuple[str, str | None]:
    if environment not in environments or not ENV_ID_RE.fullmatch(environment):
        raise ValueError("scope")
    if mode not in {"separate", "subagent"}:
        raise ValueError("policy")
    if mode == "separate":
        if agent_name is not None:
            raise ValueError("policy")
        server_name = "second-brain-gateway" if name is None else name
        if not SERVER_NAME_RE.fullmatch(server_name):
            raise ValueError("policy")
        return server_name, None

    auto_slug: str | None = None
    if name is None or agent_name is None:
        auto_slug = slug_for_environment(environment)
    server_name = name if name is not None else f"second-brain-gateway-{auto_slug}"
    role_name = agent_name if agent_name is not None else f"gateway-{auto_slug}"
    if not SERVER_NAME_RE.fullmatch(server_name):
        raise ValueError("policy")
    if not AGENT_NAME_RE.fullmatch(role_name) or role_name.lower() in RESERVED_AGENT_NAMES:
        raise ValueError("policy")

    for other_env in environments:
        if other_env == environment:
            continue
        try:
            other_slug = slug_for_environment(other_env)
        except ValueError:
            continue
        if server_name.lower() == f"second-brain-gateway-{other_slug}":
            raise ValueError("policy")
        if role_name.lower() == f"gateway-{other_slug}":
            raise ValueError("policy")
    return server_name, role_name


def parse_session_units(raw: str | int) -> int:
    if isinstance(raw, bool):
        raise ValueError("policy")
    if isinstance(raw, int):
        if not (1 <= raw <= 10**9):
            raise ValueError("policy")
        return raw
    if isinstance(raw, str):
        parsed = api.parse_session_units(raw)
        if parsed is not None:
            return parsed
    raise ValueError("policy")


def canonical_launch_args(
    home: Path,
    revision: str,
    environment: str,
    *,
    session_units: int | None = None,
) -> list[str]:
    if not home.is_absolute():
        raise ValueError("unsafe_home")
    if not DIGEST_RE.fullmatch(revision):
        raise ValueError("policy")
    if not ENV_ID_RE.fullmatch(environment):
        raise ValueError("scope")
    env_tokens = [f"--environment={environment}"] if environment.startswith("-") else ["--environment", environment]
    units_tokens: list[str] = []
    if session_units is not None:
        units = parse_session_units(session_units)
        units_tokens = ["--session-units", str(units)]
    return [
        "-I", "-m", "second_brain_gateway", "serve",
        "--home", str(home.absolute()),
        "--revision", revision,
        *env_tokens,
        *units_tokens,
    ]


def validate_serve_argv(tokens: list[str]) -> dict[str, Any]:
    ok, seen, valid_env, reason = api.parse_canonical_serve_options(tokens)
    if not ok or valid_env is None:
        raise ValueError("unsafe_home" if reason == "unsafe_home" else "policy")
    units = parse_session_units(seen["--session-units"]) if "--session-units" in seen else None
    return {
        "home": Path(seen["--home"]),
        "revision": seen["--revision"],
        "environment": valid_env,
        "session_units": units,
    }
