"""One reviewed environment maps public aliases to external read operations."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .policy import Profile, Rule, RuleV2

Json = dict[str, Any]


@dataclass(frozen=True)
class Route:
    source: str
    tool: str
    rule: Rule | RuleV2

    @property
    def target(self) -> str:
        return self.rule.target or self.tool

    def definition(self) -> Json:
        return {"name": self.source + "__" + self.tool, "description": self.rule.description,
                "inputSchema": self.rule.input_schema()}


def external_routes(profile: Profile, scope: str) -> dict[str, Route]:
    return {name: Route(*profile.resolve(name)) for name in profile.environments[scope]}
