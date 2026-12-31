"""Wave 3 gateway v1/v2 deduplication and canonical category parity tests."""

from __future__ import annotations

from typing import get_args
import unittest

from second_brain.core import api as core_api
from second_brain_gateway import defaults, draft, policy, policy_v2, wire
from second_brain_gateway.redaction import CATEGORY_ORDER, json_clean


class GatewayWave3DedupTests(unittest.TestCase):
    def test_category_order_matches_text_v1_all_categories(self) -> None:
        self.assertEqual(set(CATEGORY_ORDER), set(defaults.TEXT_V1_ALL_CATEGORIES))
        self.assertEqual(CATEGORY_ORDER, defaults.TEXT_V1_CATEGORY_PRIORITY)
        self.assertEqual(get_args(policy_v2.TextCategory), defaults.TEXT_V1_CATEGORY_PRIORITY)
        self.assertEqual(
            get_args(policy_v2.NationalIdProfile),
            defaults.TEXT_V1_ALL_NATIONAL_ID_PROFILES,
        )

    def test_rule_and_spec_v1_v2_share_bases_while_staying_distinct(self) -> None:
        self.assertTrue(issubclass(policy.Rule, policy_v2.RuleBase))
        self.assertTrue(issubclass(policy_v2.RuleV2, policy_v2.RuleBase))
        self.assertFalse(issubclass(policy.Rule, policy_v2.RuleV2))
        self.assertFalse(issubclass(policy_v2.RuleV2, policy.Rule))

        self.assertTrue(issubclass(draft.Spec, draft.SpecBase))
        self.assertTrue(issubclass(draft.SpecV2, draft.SpecBase))
        self.assertTrue(issubclass(draft.Binding, draft.BindingBase))
        self.assertTrue(issubclass(draft.BindingV2, draft.BindingBase))
        self.assertTrue(issubclass(draft.Route, draft.RouteBase))
        self.assertTrue(issubclass(draft.RouteV2, draft.RouteBase))

    def test_compact_and_strict_json_match_core_api(self) -> None:
        sample = {"b": [1, "привет"], "a": {"z": True, "y": None}}
        expected = core_api.compact_json(sample)
        self.assertEqual(policy_v2.compact(sample), expected)
        self.assertEqual(json_clean.compact_json(sample), expected)
        self.assertEqual(wire._canonical(sample), expected.encode("utf-8"))
        self.assertEqual(policy_v2.digest(sample), core_api.sha256_json(sample))

        self.assertEqual(json_clean.strict_json_loads(expected), sample)
        with self.assertRaises(ValueError):
            json_clean.strict_json_loads('{"a": 1, "a": 2}')
        with self.assertRaises(ValueError):
            json_clean.strict_json_loads('{"a": NaN}')

    def test_redact_text_config_uses_canonical_defaults(self) -> None:
        cfg = policy_v2.RedactTextConfig(ruleset="text-v1", categories=["PII_NATIONAL_ID"])
        self.assertEqual(cfg.nationalIdProfiles, list(defaults.TEXT_V1_DEFAULT_NATIONAL_ID_PROFILES))
        cfg_all = policy_v2.RedactTextConfig(
            ruleset="text-v1",
            categories=list(defaults.TEXT_V1_ALL_CATEGORIES),
        )
        self.assertEqual(len(cfg_all.categories), len(defaults.TEXT_V1_ALL_CATEGORIES))


if __name__ == "__main__":
    unittest.main()
