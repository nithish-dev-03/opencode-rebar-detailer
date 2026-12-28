"""Footing-specific rule bindings separating engineering rules from drafting conventions."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .models import RuleSet


@dataclass(frozen=True)
class FootingDraftingConventions:
    """Display-only drafting conventions read from a validated RuleSet."""
    plan_bottom_long_pos_ratio: float
    plan_bottom_short_pos_ratio: float
    plan_top_long_pos_ratio: float
    plan_top_short_pos_ratio: float
    hook_display_min_mm: float
    section_col_stub_ratio: float
    plan_dot_radius_min_mm: float
    detail_scale_denom: int
    rule_set_id: str
    rule_set_version: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_bottom_long_pos_ratio": self.plan_bottom_long_pos_ratio,
            "plan_bottom_short_pos_ratio": self.plan_bottom_short_pos_ratio,
            "plan_top_long_pos_ratio": self.plan_top_long_pos_ratio,
            "plan_top_short_pos_ratio": self.plan_top_short_pos_ratio,
            "hook_display_min_mm": self.hook_display_min_mm,
            "section_col_stub_ratio": self.section_col_stub_ratio,
            "plan_dot_radius_min_mm": self.plan_dot_radius_min_mm,
            "detail_scale_denom": self.detail_scale_denom,
            "rule_set_id": self.rule_set_id,
            "rule_set_version": self.rule_set_version,
        }


def get_drafting_conventions(rule_set: RuleSet) -> FootingDraftingConventions:
    """Extract display-only drafting conventions from a validated RuleSet."""
    def _num(rule_id: str) -> float:
        r = rule_set.get_rule(rule_id)
        if r.value is None:
            raise ValueError(f"Drafting rule '{rule_id}' has no configured value.")
        return float(r.value)

    return FootingDraftingConventions(
        plan_bottom_long_pos_ratio=_num("DRAFTING_PLAN_BOTTOM_LONG_POS_001"),
        plan_bottom_short_pos_ratio=_num("DRAFTING_PLAN_BOTTOM_SHORT_POS_001"),
        plan_top_long_pos_ratio=_num("DRAFTING_PLAN_TOP_LONG_POS_001"),
        plan_top_short_pos_ratio=_num("DRAFTING_PLAN_TOP_SHORT_POS_001"),
        hook_display_min_mm=_num("DRAFTING_HOOK_DISPLAY_MIN_001"),
        section_col_stub_ratio=_num("DRAFTING_SECTION_COL_STUB_RATIO_001"),
        plan_dot_radius_min_mm=_num("DRAFTING_PLAN_DOT_RADIUS_MIN_001"),
        detail_scale_denom=int(round(_num("DRAFTING_DETAIL_SCALE_LABEL_001"))),
        rule_set_id=rule_set.rule_set_id,
        rule_set_version=rule_set.version,
    )


def get_secondary_layer_offset_mm(
    rule_set: RuleSet,
    has_primary_bar: bool,
    bar_diameter_mm: float | None,
) -> tuple[float, str, str]:
    """Return ``(offset_mm, rule_id, explanation)`` for secondary perpendicular mats."""
    if not has_primary_bar or bar_diameter_mm is None:
        return 0.0, "NONE", "Primary mat or bar diameter not present; offset = 0 mm."

    custom = rule_set.rules.get("secondary_bar_offset_custom")
    if custom is not None and custom.value is not None:
        return (
            float(custom.value),
            custom.rule_id,
            f"Configured fixed secondary bar offset = {float(custom.value):.2f} mm.",
        )

    factor_rule = rule_set.get_rule("FOOTING_SECONDARY_OFFSET_FACTOR_001")
    if factor_rule.value is None:
        raise ValueError(
            "Neither 'secondary_bar_offset_custom' nor 'FOOTING_SECONDARY_OFFSET_FACTOR_001' is configured."
        )
    offset = float(factor_rule.value) * float(bar_diameter_mm)
    return (
        offset,
        factor_rule.rule_id,
        f"{float(factor_rule.value):g} x {float(bar_diameter_mm):g} mm = {offset:.2f} mm",
    )
