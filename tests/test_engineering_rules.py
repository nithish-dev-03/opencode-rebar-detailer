"""Unit tests for centralized engineering rule management and traceable calculations."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / ".opencode"))

from engineering import (  # noqa: E402
    CalculationStatus,
    DEFAULT_RULES_PATH,
    OutputMode,
    ProvenanceStatus,
    RuleRegistry,
    RuleValidationError,
    calculate_footing_reinforcement,
    load_rule_set,
    resolve_rule_set,
    validate_footing_engineering,
)


class TestEngineeringRules(unittest.TestCase):
    def test_default_rule_set_loads_and_requires_review(self):
        rs = resolve_rule_set()
        self.assertEqual(rs.rule_set_id, "footing_reinforcement_default")
        self.assertEqual(rs.version, "1.0.0")
        self.assertEqual(rs.status, "requires_engineer_approval")
        self.assertTrue(rs.has_unapproved_engineering_rules())
        self.assertIsNone(rs.get_rule("clear_cover").value)
        self.assertIsNone(rs.get_rule("bar_spacing").value)

    def test_invalid_unit_rejected(self):
        bad_yaml = """
rule_set:
  id: bad_units
  version: "1.0.0"
  status: requires_engineer_approval
  rules:
    r1:
      value: 10
      unit: furlongs
      approval_status: legacy_unapproved
"""
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.yaml"
            p.write_text(bad_yaml, encoding="utf-8")
            with self.assertRaises(RuleValidationError):
                load_rule_set(p)

    def test_non_null_input_required_rejected(self):
        bad_yaml = """
rule_set:
  id: sneak_default
  version: "1.0.0"
  status: requires_engineer_approval
  rules:
    clear_cover:
      value: 75
      unit: mm
      approval_status: input_required
"""
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "sneak.yaml"
            p.write_text(bad_yaml, encoding="utf-8")
            with self.assertRaises(RuleValidationError):
                load_rule_set(p)

    def test_unsupported_rule_version_rejected(self):
        reg = RuleRegistry()
        reg.register_file(DEFAULT_RULES_PATH)
        with self.assertRaises(RuleValidationError):
            reg.get("footing_reinforcement_default", version="9.9.9")

    def test_legacy_regression_calculations_and_traceability(self):
        """Expectations derived directly from documented legacy formulas:
        F1 = 1500 x 1500 x 400 mm, cover = 75 mm, B1 = T12@150, B2 = T12@150
        usable = 1500 - 2*75 = 1350 -> count = floor(1350/150) + 1 = 10
        clear = 1500 - 2*75 = 1350
        B1 leg = 400 - 2*75 = 250 -> cut = 1350 + 2*250 = 1850
        B2 offset = 1.25*12 = 15 -> leg = 235 -> cut = 1350 + 2*235 = 1820
        kg/m = round(144 / 162.2, 3) = 0.888
        """
        rs = resolve_rule_set()
        eng_data, by_role, bbs = calculate_footing_reinforcement(
            member_id="F1",
            width_mm=1500.0,
            length_mm=1500.0,
            thickness_mm=400.0,
            clear_cover_mm=75.0,
            cover_source="user prompt",
            schedule_bars={
                "bottom_long": {"dia_mm": 12.0, "spacing_mm": 150.0},
                "bottom_short": {"dia_mm": 12.0, "spacing_mm": 150.0},
                "top_long": None,
                "top_short": None,
            },
            rule_set=rs,
            output_mode=OutputMode.PRELIMINARY.value,
        )
        b1, b2 = by_role["bottom_long"], by_role["bottom_short"]
        self.assertEqual(b1.count, 10)
        self.assertEqual(b1.clear_span_mm, 1350.0)
        self.assertEqual(b1.leg_mm, 250.0)
        self.assertEqual(b1.cut_length_mm, 1850.0)
        self.assertEqual(b1.kg_per_m, 0.888)
        self.assertEqual(b1.weight_kg, round(1.85 * 0.888 * 10, 2))
        self.assertEqual(b2.leg_mm, 235.0)
        self.assertEqual(b2.cut_length_mm, 1820.0)
        self.assertEqual(len(bbs), 2)
        self.assertEqual(eng_data.cover_provenance, ProvenanceStatus.USER_PROVIDED.value)
        self.assertTrue(eng_data.requires_engineer_review)

        # Verify traceability
        count_trace = next(t for t in b1.traces if t.property == "B1_bar_count")
        self.assertEqual(count_trace.rule_id, "FOOTING_BAR_COUNT_001")
        self.assertEqual(count_trace.rule_version, "1.0.0")
        self.assertEqual(count_trace.calculation_status, CalculationStatus.CALCULATED.value)
        self.assertTrue(count_trace.requires_review)

    def test_missing_cover_never_defaulted(self):
        rs = resolve_rule_set()
        eng_data, by_role, bbs = calculate_footing_reinforcement(
            member_id="F1",
            width_mm=1500.0,
            length_mm=1500.0,
            thickness_mm=400.0,
            clear_cover_mm=None,
            cover_source="not found",
            schedule_bars={"bottom_long": {"dia_mm": 12.0, "spacing_mm": 150.0}},
            rule_set=rs,
        )
        b1 = by_role["bottom_long"]
        self.assertIsNone(b1.count)
        self.assertIsNone(b1.cut_length_mm)
        self.assertEqual(bbs, [])
        self.assertEqual(b1.traces[0].calculation_status, CalculationStatus.MISSING_INPUT.value)

    def test_detailed_mode_blocks_unapproved_rules_and_conflicts(self):
        rs = resolve_rule_set()
        eng_data, _, _ = calculate_footing_reinforcement(
            member_id="F1",
            width_mm=1500.0,
            length_mm=1500.0,
            thickness_mm=400.0,
            clear_cover_mm=75.0,
            cover_source="user prompt",
            schedule_bars={
                "bottom_long": {"dia_mm": 12.0, "spacing_mm": 150.0},
                "bottom_short": {"dia_mm": 12.0, "spacing_mm": 150.0},
            },
            rule_set=rs,
            output_mode=OutputMode.DETAILED.value,
        )
        # PRELIMINARY allowed (with review required)
        val_pre = validate_footing_engineering(eng_data, rs, output_mode=OutputMode.PRELIMINARY.value)
        self.assertTrue(val_pre.valid_for_mode)
        self.assertTrue(val_pre.requires_engineer_review)

        # DETAILED strictly blocked on unapproved legacy rules
        val_det = validate_footing_engineering(eng_data, rs, output_mode=OutputMode.DETAILED.value)
        self.assertFalse(val_det.valid_for_mode)
        self.assertTrue(any("unapproved" in e.lower() for e in val_det.errors))

        # Conflicting input fails even in PRELIMINARY mode
        val_conf = validate_footing_engineering(
            eng_data, rs, output_mode=OutputMode.PRELIMINARY.value,
            conflicting_inputs=["Prompt cover conflicts with PDF cover"],
        )
        self.assertFalse(val_conf.valid_for_mode)


if __name__ == "__main__":
    unittest.main()
