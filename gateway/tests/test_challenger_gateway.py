"""Regression tests from Gate 2 Gateway challenge probes."""
from __future__ import annotations

import unittest

from second_brain_gateway.defaults import TEXT_V1_DEFAULT_CATEGORIES, VERSION_V2
from second_brain_gateway.policy import Profile


def _redact_text() -> dict:
    return {
        "ruleset": "text-v1",
        "categories": list(TEXT_V1_DEFAULT_CATEGORIES),
        "customKeyNames": [],
        "nationalIdProfiles": ["ru_snils", "ru_inn"],
        "preserveHexIds": True,
        "maxDepth": 32,
        "maxDecodedBytes": 524288,
    }


class SharedTargetBaselineWindowRegressionTests(unittest.TestCase):
    def test_shared_target_none_cannot_widen_or_weaken_builder_baseline_window(self) -> None:
        builder_rule = {
            "kind": "logs",
            "queryMode": "builder",
            "target": "shared_ops",
            "description": "Strict builder rule",
            "cost": 5,
            "responseFormat": "json",
            "redactText": _redact_text(),
            "values": {"ds": ["loki"]},
            "window": {"start": "from", "end": "to", "seconds": 300},
            "baselineWindow": {"start": "pfrom", "end": "pto", "seconds": 300},
            "rows": {"field": "limit", "maximum": 25},
            "queryField": "logql",
            "queryBuilder": {
                "engine": "logql",
                "version": "logql-builder-v1",
                "format": "json",
                "fixedLabels": {"environment": "shop-lab"},
                "allowedServices": ["api"],
            },
        }
        none_widened_optional = {
            "kind": "records",
            "queryMode": "none",
            "target": "shared_ops",
            "description": "Widened optional none alias on same target",
            "cost": 2,
            "responseFormat": "json",
            "redactText": _redact_text(),
            "scopeFields": ["team"],
            "values": {"team": ["demo"]},
            "window": {"start": "from", "end": "to", "seconds": 1800},
            "baselineWindow": {"start": "pfrom", "end": "pto", "seconds": 1800},
            "optional": ["pfrom", "pto"],
        }
        config = {
            "policyVersion": VERSION_V2,
            "profile": "shared-bw-regression",
            "groups": {"obs": {"concurrency": 2, "perMinute": 30, "unitsPerMinute": 90}},
            "sources": {
                "src": {
                    "group": "obs",
                    "server": {"url": "https://api.example.test/mcp"},
                    "tools": {"builder_tool": builder_rule, "none_alias": none_widened_optional},
                },
            },
            "environments": {"dev": ["src__builder_tool", "src__none_alias"]},
        }
        with self.assertRaisesRegex(ValueError, "policy"):
            Profile.model_validate(config)


if __name__ == "__main__":
    unittest.main()
