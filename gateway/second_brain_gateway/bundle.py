"""Private, immutable snapshots. A client launch is bound to the reviewed route and tool catalog."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry

from second_brain.gateway import api

from . import wire
from .builder import PolicyError
from .external import check_route
from .policy import Profile, RuleV2, compact, digest
from .routes import Route, external_routes

Json = dict[str, Any]
MAX_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class PreparedCall:
    route: Route
    upstream_args: Json
    canonical_args: Json
    cache_key: str
    fingerprint: str
    legacy_fingerprints: tuple[str, ...]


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
        self.client_validators: dict[str, Draft202012Validator] = {}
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
                client_schema = rule.input_schema()
                upstream_schema = rule.upstream_schema()
                client_props = set(client_schema["properties"])
                upstream_props = set(upstream_schema["properties"])
                if len(client_props) > 100 or len(upstream_props) > 100:
                    raise ValueError("fields")
                check_route(source, rule.target or tool, client_props | upstream_props)
                if not set(schema.get("required", [])) <= set(upstream_schema["required"]):
                    raise ValueError("missing_required")
                if ((schema.get("additionalProperties") is False or schema.get("properties"))
                        and not upstream_props <= set(schema.get("properties", {}))):
                    raise ValueError("unknown_field")
                self.client_validators[name] = Draft202012Validator(client_schema, registry=Registry())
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

    def prepare_call(self, environment: str, name: str, args: Json) -> PreparedCall:
        route = self.route(environment, name)
        if type(args) is not dict:
            raise ValueError("arguments")
        try:
            raw_bytes = compact(args).encode("utf-8")
        except (UnicodeEncodeError, ValueError, TypeError, OverflowError):
            raise ValueError("arguments") from None
        if len(raw_bytes) > 65536:
            raise ValueError("arguments")

        route.rule.check(args)
        try:
            self.client_validators[name].validate(args)
        except Exception:
            raise ValueError("arguments") from None

        upstream_args = route.rule.compile_args(args)
        if getattr(route.rule, "queryMode", None) == "builder":
            query_field = route.rule.queryField
            expected_common = {k: v for k, v in args.items() if k not in ("service", "filters")}
            actual_common = {k: v for k, v in upstream_args.items() if k != query_field}
            if actual_common != expected_common:
                raise PolicyError("query", "query_syntax")
            compiled_query = upstream_args.get(query_field)
            if type(compiled_query) is not str or len(compiled_query) > 4096:
                raise PolicyError("query", "query_limit")
        try:
            upstream_bytes = compact(upstream_args).encode("utf-8")
        except (UnicodeEncodeError, ValueError, TypeError, OverflowError):
            raise ValueError("arguments") from None
        if len(upstream_bytes) > 65536:
            raise ValueError("arguments")

        try:
            self.validators[name].validate(upstream_args)
        except Exception:
            raise ValueError("schema") from None

        canonical_args = upstream_args
        cache_key = digest([name, canonical_args])
        fingerprint = digest([route.source, route.target, canonical_args])
        legacy_fingerprints = tuple(
            cache_key if alias == route.tool else digest([route.source + "__" + alias, upstream_args])
            for alias, operation in self.profile.sources[route.source].tools.items()
            if (operation.target or alias) == route.target
        )[:64]
        return PreparedCall(
            route=route,
            upstream_args=upstream_args,
            canonical_args=canonical_args,
            cache_key=cache_key,
            fingerprint=fingerprint,
            legacy_fingerprints=legacy_fingerprints,
        )

    def check(self, environment: str, name: str, args: Json) -> None:
        self.prepare_call(environment, name, args)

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


def _check_pin_metrics_step(rule: RuleV2) -> None:
    if rule.kind != "metrics" or rule.stepField is not None:
        return
    scope = set(rule.scopeFields)
    int_fields = [k for k, opts in rule.values.items() if k not in scope and all(type(v) is int for v in opts)]
    if rule.queryMode == "none":
        has_step_name = any("step" in k.casefold() for k in (*rule.values, *rule.tokens, *(b.field for b in rule.integers)))
        if rule.integers or has_step_name:
            raise ValueError("policy")
        return
    if rule.queryMode == "templates":
        single_bound = len(rule.integers) == 1 and not int_fields
        single_val = len(rule.integers) == 0 and len(int_fields) == 1
        if not (single_bound or single_val):
            raise ValueError("policy")


async def pin(config: Json) -> Bundle:
    config = deepcopy(config)
    profile = Profile.model_validate(config)
    for source, spec in profile.sources.items():
        wire.validate_server(spec.server)
        for rule in spec.tools.values():
            if isinstance(rule, RuleV2):
                _check_pin_metrics_step(rule)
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
