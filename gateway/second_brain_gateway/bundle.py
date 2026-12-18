"""Private, immutable snapshots. A client launch is bound to the reviewed route and tool catalog."""
from __future__ import annotations

import asyncio
import json
import os
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry

from second_brain.gateway import api

from . import wire
from .policy import Profile, compact, digest
from .routes import Route, external_routes

Json = dict[str, Any]
MAX_BYTES = 16 * 1024 * 1024


def _unique(items: list[tuple[str, Any]]) -> Json:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate_key")
    return result


def read(path: Path) -> Json:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError("invalid_file")
    data = json.loads(path.read_bytes(), object_pairs_hook=_unique)
    if not isinstance(data, dict):
        raise ValueError("invalid_object")
    compact(data)  # Reject non-finite numbers, including values overflowing a float.
    return data


def write_new(path: Path, data: Json) -> None:
    raw = (compact(data) + "\n").encode()
    if len(raw) > MAX_BYTES:
        raise ValueError("too_large")
    with open(path, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)) as handle:
        if os.name == "posix":
            os.fchmod(handle.fileno(), 0o600)
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())


def _local_schema(schema: Any) -> None:
    if isinstance(schema, list):
        for entry in schema:
            _local_schema(entry)
    if isinstance(schema, dict):
        for key, value in schema.items():
            if key in ("$ref", "$dynamicRef", "$recursiveRef") and not str(value).startswith("#"):
                raise ValueError("schema")
            _local_schema(value)


def validator(expected: Json) -> Draft202012Validator:
    schema = expected["inputSchema"]
    _local_schema(schema)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, registry=Registry())


def read_only_conflict(entry: Json) -> bool:
    """Explicit contradictions veto a read route. Missing hints never grant one."""
    hints = entry.get("annotations", {})
    return (not isinstance(hints, dict) or hints.get("readOnlyHint", True) is not True
            or hints.get("destructiveHint", False) is not False)


class Bundle:
    def __init__(self, data: Json) -> None:
        self.revision = digest(data)
        self.validators: dict[str, Draft202012Validator] = {}
        # Do not silently downgrade a mixed or local snapshot, even for an external scope.
        if set(data) != {"config", "catalog"} or type(data["catalog"]) is not dict:
            raise ValueError("bundle")
        self.data = data
        self.profile = Profile.model_validate(data["config"])
        self.catalog = dict(data["catalog"])
        for source, spec in self.profile.sources.items():
            wire.validate_server(spec.server)
            if "command" in spec.server and "cwd" not in spec.server:
                raise ValueError("server")
            for tool, rule in spec.tools.items():
                name = source + "__" + tool
                expected = self.catalog.get(name)
                if not isinstance(expected, dict) or expected.get("name") != (rule.target or tool):
                    raise ValueError("schema")
                if read_only_conflict(expected):
                    raise ValueError("read_only_conflict")
                schema = expected["inputSchema"]
                fields = rule.input_schema()
                if not set(schema.get("required", [])) <= set(fields["required"]):
                    raise ValueError("missing_required")
                if ((schema.get("additionalProperties") is False or schema.get("properties"))
                        and not set(fields["properties"]) <= set(schema.get("properties", {}))):
                    raise ValueError("unknown_field")
                self.validators[name] = validator(expected)
        if set(self.catalog) != set(self.validators):
            raise ValueError("bundle")

        self.routes = {scope: external_routes(self.profile, scope) for scope in self.profile.environments}

    def exposed(self, environment: str) -> list[Json]:
        if environment not in self.routes:
            raise ValueError("scope")
        return [r.definition() for r in self.routes[environment].values()]

    def route(self, environment: str, name: str) -> Route:
        if name not in self.routes.get(environment, {}):
            raise ValueError("scope")
        return self.routes[environment][name]

    def check(self, environment: str, name: str, args: Json) -> None:
        self.route(environment, name).rule.check(args)
        try:
            self.validators[name].validate(args)
        except Exception:
            raise ValueError("schema") from None

    def manifest(self) -> Json:
        return self.profile.manifest(self.revision)

    def install(self, home: Path, root: Path, previous: str, *, previous_device: int | None = None) -> None:
        if previous_device is not None and not previous:
            raise ValueError("stale_profile")
        if not home.is_absolute() or home.is_symlink() or home.resolve().is_relative_to(root.resolve(strict=True)):
            raise ValueError("unsafe_home")
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "posix" and (home.stat().st_mode & 0o077 or home.stat().st_uid != os.getuid()):
            raise ValueError("unsafe_home")
        path = home / (self.revision + ".json")

        def snapshot() -> None:
            if not path.exists():
                write_new(path, self.data)
            if digest(read(path)) != self.revision:
                raise ValueError("bundle")

        api.publish(home, root, self.manifest(), expected=previous, prepare=snapshot, previous_device=previous_device)


def installed(home: Path, revision: str) -> Bundle:
    if not re.fullmatch("[0-9a-f]{64}", revision) or api.active_revision(home) != revision:
        raise ValueError("stale_profile")
    data = read(home / (revision + ".json"))
    if digest(data) != revision:
        raise ValueError("bundle")
    return Bundle(data)


async def pin(config: Json) -> Bundle:
    config = deepcopy(config)
    profile = Profile.model_validate(config)
    for source, spec in profile.sources.items():
        wire.validate_server(spec.server)
        if "command" in spec.server and "cwd" not in spec.server:
            config["sources"][source]["server"]["cwd"] = str(Path.cwd().resolve())
    profile = Profile.model_validate(config)
    selected = {}
    for source, spec in profile.sources.items():
        async with asyncio.timeout(30):
            catalog = {tool["name"]: tool for tool in await wire.discover(spec.server)}
        for name, rule in spec.tools.items():
            target = rule.target or name
            if target not in catalog:
                raise ValueError("unknown_tool")
            selected[source + "__" + name] = catalog[target]
    return Bundle({"config": config, "catalog": selected})
