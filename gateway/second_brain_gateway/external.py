"""Reject the retired vault endpoint at configuration and MCP negotiation time."""
from __future__ import annotations

import re
from pathlib import Path

# These identify the product, independently of its tool list or any particular schema.
_PRODUCT = re.compile(
    r"second[-_ ]?brain(?:[-_. ](?:mcp|gateway(?:-[a-z0-9-]+)?|mcp_server|interfaces\.mcp\.mcp_server|__main__))?(?:\.exe|\.py)?",
    re.I,
)


def check_identity(name: str) -> None:
    if _PRODUCT.fullmatch(name.strip()):
        raise ValueError("local_source")


def check_launch(command: str, args: list[str]) -> None:
    """Catch the native launchers, python -m and explicit wrapper arguments before spawning."""
    for value in (command, *args):
        token = value.strip()
        check_identity(Path(token).name)
        if module := re.fullmatch(r"-[a-zA-Z]*m(.+)", token):
            check_identity(module[1])
        if re.search(r"(?:^|[/\\])second_brain[/\\](?:interfaces[/\\]mcp[/\\])?(?:mcp_server|__main__)\.py$", token, re.I):
            raise ValueError("local_source")


def check_route(source: str, target: str, fields: set[str]) -> None:
    check_identity(source)
    # Older profiles also published this under unrelated aliases and HTTP addresses.
    # A generic record_get on a third-party service is still a valid external operation.
    if target == "record_get" and (source == "brain" or "source_key" in fields):
        raise ValueError("local_source")
    if any(_PRODUCT.fullmatch(part) for part in target.split("__")):
        raise ValueError("local_source")
