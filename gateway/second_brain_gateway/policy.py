"""Finite argument languages. Never try to recognise arbitrary query text with a denylist."""
from __future__ import annotations

from collections import defaultdict
from typing import Annotated, Any, Literal, Self

from pydantic import Field, model_validator

from .builder import LogQLBuilder, PolicyError, template_matches_builder
from .external import check_route
from .policy_v2 import (
    PATTERNS,
    TIMESTAMP,
    Bound,
    FieldName,
    FieldPath,
    Group,
    Key,
    Kind,
    Lines,
    Query,
    RedactTextConfig,
    RuleV2,
    Scalar,
    Strict,
    Tool,
    Units,
    Window,
    build_input_schema,
    check_rule_args,
    check_rule_fields,
    compact,
    digest,
)

__all__ = [
    "Bound",
    "EnvId",
    "FieldName",
    "FieldPath",
    "Group",
    "Key",
    "Kind",
    "Lines",
    "LogQLBuilder",
    "PATTERNS",
    "PolicyError",
    "Profile",
    "Query",
    "RedactTextConfig",
    "Rule",
    "RuleV2",
    "Scalar",
    "Source",
    "Strict",
    "TIMESTAMP",
    "Tool",
    "Units",
    "Window",
    "compact",
    "digest",
]


class Rule(Strict):
    target: Tool | None = None
    description: str = Field(min_length=1, max_length=512)
    cost: Units
    timeout: int = Field(default=15, ge=1, le=120)
    cacheSeconds: int = Field(default=0, ge=0, le=300)
    maxBytes: int = Field(default=131072, ge=128, le=2097152)
    values: dict[FieldName, Annotated[list[Scalar], Field(min_length=1, max_length=100)]] = {}
    tokens: dict[FieldName, Kind] = {}
    integers: list[Bound] = []
    optional: list[FieldName] = []
    window: Window | None = None
    rows: Bound | None = None
    lines: Lines | None = None
    query: Query | None = None
    redact: list[FieldName] = []
    noArguments: bool = False

    @model_validator(mode="after")
    def consistent(self) -> Self:
        check_rule_fields(self)
        return self

    def input_schema(self) -> dict[str, Any]:
        return build_input_schema(self)

    def upstream_schema(self) -> dict[str, Any]:
        return self.input_schema()

    def check(self, args: dict[str, Any]) -> None:
        check_rule_args(self, args)

    def compile_args(self, args: dict[str, Any]) -> dict[str, Any]:
        return dict(args)


class Source(Strict):
    group: Key
    server: dict[str, Any]
    tools: dict[Tool, Rule | RuleV2] = Field(min_length=1, max_length=64)


def _baseline_window_compatible(strict_rule: RuleV2, alias_rule: RuleV2) -> bool:
    if alias_rule.baselineWindow is None:
        return True
    if strict_rule.baselineWindow is None:
        return False
    return (
        alias_rule.baselineWindow.seconds <= strict_rule.baselineWindow.seconds
        and alias_rule.baselineWindow.format == strict_rule.baselineWindow.format
        and not (
            strict_rule.baselineWindow.start not in strict_rule.optional
            and alias_rule.baselineWindow.start in alias_rule.optional
        )
    )


def _validate_shared_v2_targets(rules_by_target: dict[str, list[RuleV2]]) -> None:
    for target_rules in rules_by_target.values():
        if any(r.kind == "metadata" for r in target_rules) and any(r.queryMode != "none" for r in target_rules):
            raise ValueError("policy")
        non_builders = [r for r in target_rules if r.queryMode != "builder"]
        with_bw = [r for r in non_builders if r.baselineWindow is not None]
        if len(with_bw) > 1:
            if (
                len({r.baselineWindow.seconds for r in with_bw if r.baselineWindow is not None}) > 1
                or len({r.baselineWindow.format for r in with_bw if r.baselineWindow is not None}) > 1
                or len({r.baselineWindow.start in r.optional for r in with_bw if r.baselineWindow is not None}) > 1
            ):
                raise ValueError("policy")
        builders = [r for r in target_rules if r.queryMode == "builder"]
        if not builders:
            continue
        for none_rule in (r for r in target_rules if r.queryMode == "none"):
            if none_rule.baselineWindow is not None and not any(
                _baseline_window_compatible(b_rule, none_rule) for b_rule in builders
            ):
                raise ValueError("policy")
        templated = [r for r in target_rules if r.queryMode == "templates"]
        for tmpl_rule in templated:
            if tmpl_rule.kind != "logs" or tmpl_rule.query is None or tmpl_rule.window is None or tmpl_rule.rows is None:
                raise ValueError("template")
            compatible = False
            for b_rule in builders:
                if (
                    b_rule.queryBuilder is not None
                    and b_rule.queryField == tmpl_rule.query.field
                    and b_rule.window is not None
                    and b_rule.rows is not None
                    and tmpl_rule.window.seconds <= b_rule.window.seconds
                    and tmpl_rule.rows.maximum <= b_rule.rows.maximum
                    and _baseline_window_compatible(b_rule, tmpl_rule)
                    and all(template_matches_builder(pat, b_rule.queryBuilder) for pat in tmpl_rule.query.templates)
                ):
                    compatible = True
                    break
            if not compatible:
                raise ValueError("template")


EnvId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,80}$")]


class Profile(Strict):
    policyVersion: Literal["bounded-read-v2"] | None = None
    profile: Key
    sessionUnits: Units | None = None
    environmentSessionUnits: dict[EnvId, Units] = {}
    groups: dict[Key, Group] = Field(min_length=1, max_length=64)
    sources: dict[Key, Source] = Field(min_length=1, max_length=64)
    environments: dict[EnvId, list[str]] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_profile(self) -> Self:
        expected_rule = RuleV2 if self.policyVersion == "bounded-read-v2" else Rule
        names = set()
        tool_costs: dict[str, int] = {}
        for source, spec in self.sources.items():
            if spec.group not in self.groups:
                raise ValueError("group")
            v2_by_target: dict[str, list[RuleV2]] = defaultdict(list)
            for tool, rule in spec.tools.items():
                if type(rule) is not expected_rule:
                    raise ValueError("policy")
                all_fields = set(rule.input_schema()["properties"]) | set(rule.upstream_schema()["properties"])
                check_route(source, rule.target or tool, all_fields)
                name = source + "__" + tool
                if (len(name) > 64 or rule.cost > self.groups[spec.group].unitsPerMinute
                        or (self.sessionUnits is not None and rule.cost > self.sessionUnits)):
                    raise ValueError("tool")
                names.add(name)
                tool_costs[name] = rule.cost
                if isinstance(rule, RuleV2):
                    v2_by_target[rule.target or tool].append(rule)
            if v2_by_target:
                _validate_shared_v2_targets(v2_by_target)
        if len(names) > 128:
            raise ValueError("tools")
        for scope in self.environments.values():
            if not scope or not set(scope) <= names or len(set(scope)) != len(scope):
                raise ValueError("scope")
        if not set(self.environmentSessionUnits) <= set(self.environments):
            raise ValueError("scope")
        for env, units in self.environmentSessionUnits.items():
            if type(units) is not int or not (1 <= units <= 10**9):
                raise ValueError("policy")
            if self.sessionUnits is not None and units > self.sessionUnits:
                raise ValueError("policy")
        for env, scope in self.environments.items():
            eff = self.environmentSessionUnits.get(env, self.sessionUnits)
            if eff is not None and eff < max(tool_costs[t] for t in scope):
                raise ValueError("tool")
        return self

    def effective_session_units(self, environment: str) -> int | None:
        if environment not in self.environments:
            raise ValueError("scope")
        return self.environmentSessionUnits.get(environment, self.sessionUnits)

    def min_session_units(self, environment: str) -> int:
        if environment not in self.environments:
            raise ValueError("scope")
        return max(self.rule(name).cost for name in self.environments[environment])

    def resolve(self, name: str) -> tuple[str, str, Rule | RuleV2]:
        for source, spec in self.sources.items():
            for tool, rule in spec.tools.items():
                if name == source + "__" + tool:
                    return source, tool, rule
        raise ValueError("scope")

    def rule(self, name: str) -> Rule | RuleV2:
        return self.resolve(name)[2]

    def manifest(self, revision: str) -> dict[str, Any]:
        sources = []
        for source, spec in self.sources.items():
            rules = [{"name": name, "cost": rule.cost, "timeout": rule.timeout,
                      "maxWindow": max(
                          rule.window.seconds if rule.window else 0,
                          rule.baselineWindow.seconds if getattr(rule, "baselineWindow", None) else 0,
                      ),
                      "maxRows": rule.rows.maximum if rule.rows else rule.lines.count if rule.lines else 0}
                     for name, rule in spec.tools.items()]
            sources.append({"id": source, "group": spec.group, "tools": rules})
        return {"profile": self.profile, "revision": revision, "sources": sources,
                "groups": [{"id": name, **group.model_dump()} for name, group in self.groups.items()]}
