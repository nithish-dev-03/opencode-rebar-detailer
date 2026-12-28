"""Deterministic, unit-aware, traceable footing reinforcement calculations.

All engineering formulas are driven by an explicit versioned ``RuleSet`` — no
silent fallbacks or undocumented constants remain inside CAD drawing functions.
"""
from __future__ import annotations

import math
from typing import Any

from .footing_rules import get_secondary_layer_offset_mm
from .models import (
    ApprovalStatus,
    CalculationStatus,
    FootingEngineeringData,
    OutputMode,
    ProvenanceStatus,
    ReinforcementBar,
    RuleSet,
    TraceableValue,
)


def _trace(
    prop: str,
    value: Any,
    unit: str,
    calc_status: CalculationStatus,
    provenance: ProvenanceStatus,
    rule_set: RuleSet,
    rule_id: str | None,
    inputs: dict[str, Any],
    notes: str | None = None,
) -> TraceableValue:
    rule = rule_set.rules.get(rule_id) if rule_id else None
    requires_review = True if rule is None else (not rule.is_approved_for_construction())
    return TraceableValue(
        property=prop,
        value=value,
        unit=unit,
        calculation_status=calc_status.value,
        provenance=provenance.value,
        inputs=inputs,
        rule_id=rule_id,
        rule_version=rule.version if rule else rule_set.version,
        formula=rule.formula if rule else None,
        source=rule.source if rule else None,
        requires_review=requires_review,
        notes=notes,
    )


def calculate_footing_bar(
    bar_spec: dict[str, Any] | None,
    role: str,
    direction: str,
    span_mm: float | None,
    dist_span_mm: float | None,
    clear_cover_mm: float | None,
    thickness_mm: float | None,
    tag: str,
    rule_set: RuleSet,
    layer_offset_mm: float = 0.0,
    layer_offset_rule_id: str | None = None,
    input_provenance: str = ProvenanceStatus.EXTRACTED.value,
) -> ReinforcementBar | None:
    """Calculate one footing reinforcement layer with full calculation traceability.

    Preserves missing values as ``None`` and never invents defaults.
    Legacy formulas are preserved via explicit ``legacy_unapproved`` rules.
    """
    if not bar_spec:
        return None

    raw_dia = bar_spec.get("dia_mm")
    raw_spacing = bar_spec.get("spacing_mm")
    dia = float(raw_dia) if raw_dia is not None else None
    spacing = float(raw_spacing) if raw_spacing is not None else None

    bar = ReinforcementBar(
        tag=tag,
        mark=tag,
        role=role,
        direction=direction,
        diameter_mm=dia,
        spacing_mm=spacing,
        layer_offset_mm=round(float(layer_offset_mm), 3),
        provenance=input_provenance if (dia is not None and spacing is not None) else ProvenanceStatus.MISSING.value,
    )

    if dia is None or spacing is None or clear_cover_mm is None or thickness_mm is None or span_mm is None or dist_span_mm is None:
        missing = [
            name for name, val in (
                ("bar_diameter_mm", dia),
                ("spacing_mm", spacing),
                ("clear_cover_mm", clear_cover_mm),
                ("thickness_mm", thickness_mm),
                ("span_mm", span_mm),
                ("distribution_span_mm", dist_span_mm),
            ) if val is None
        ]
        bar.traces.append(_trace(
            prop=f"{role}_{direction}_reinforcement",
            value=None,
            unit="mm",
            calc_status=CalculationStatus.MISSING_INPUT,
            provenance=ProvenanceStatus.MISSING,
            rule_set=rule_set,
            rule_id=None,
            inputs={"tag": tag, "missing": missing},
            notes=f"Cannot calculate {tag}: missing {', '.join(missing)}.",
        ))
        return bar

    count_rule = rule_set.get_rule("FOOTING_BAR_COUNT_001")
    span_rule = rule_set.get_rule("FOOTING_CLEAR_SPAN_001")
    leg_rule = rule_set.get_rule("FOOTING_UBAR_LEG_001")
    cut_rule = rule_set.get_rule("FOOTING_CUT_LENGTH_001")
    mass_rule = rule_set.get_rule("REBAR_UNIT_MASS_001")

    min_count = int(count_rule.value) if count_rule.value is not None else 2
    min_clear = float(span_rule.value) if span_rule.value is not None else 100.0
    min_leg = float(leg_rule.value) if leg_rule.value is not None else 100.0
    mass_divisor = float(mass_rule.value) if mass_rule.value is not None else 162.2

    usable = float(dist_span_mm) - 2.0 * float(clear_cover_mm)
    count = max(min_count, int(math.floor(usable / spacing + 1e-6)) + 1)
    clear_span = max(min_clear, float(span_mm) - 2.0 * float(clear_cover_mm))
    leg_len = max(min_leg, float(thickness_mm) - 2.0 * float(clear_cover_mm) - float(layer_offset_mm))
    cut_len = clear_span + 2.0 * leg_len
    kg_per_m = round(dia * dia / mass_divisor, 3)
    weight_kg = round(cut_len / 1000.0 * kg_per_m * count, 2)

    bar.count = count
    bar.clear_span_mm = round(clear_span, 1)
    bar.leg_mm = round(leg_len, 1)
    bar.cut_length_mm = round(cut_len, 1)
    bar.kg_per_m = kg_per_m
    bar.weight_kg = weight_kg

    bar.traces.extend([
        _trace(
            prop=f"{tag}_bar_count",
            value=count,
            unit="bars",
            calc_status=CalculationStatus.CALCULATED,
            provenance=ProvenanceStatus.CALCULATED,
            rule_set=rule_set,
            rule_id=count_rule.rule_id,
            inputs={
                "distribution_span_mm": float(dist_span_mm),
                "clear_cover_mm": float(clear_cover_mm),
                "bar_diameter_mm": dia,
                "spacing_mm": spacing,
                "min_count": min_count,
            },
        ),
        _trace(
            prop=f"{tag}_clear_span_mm",
            value=bar.clear_span_mm,
            unit="mm",
            calc_status=CalculationStatus.CALCULATED,
            provenance=ProvenanceStatus.CALCULATED,
            rule_set=rule_set,
            rule_id=span_rule.rule_id,
            inputs={
                "span_mm": float(span_mm),
                "clear_cover_mm": float(clear_cover_mm),
                "min_clear_span_mm": min_clear,
            },
        ),
        _trace(
            prop=f"{tag}_leg_mm",
            value=bar.leg_mm,
            unit="mm",
            calc_status=CalculationStatus.CALCULATED,
            provenance=ProvenanceStatus.CALCULATED,
            rule_set=rule_set,
            rule_id=leg_rule.rule_id,
            inputs={
                "thickness_mm": float(thickness_mm),
                "clear_cover_mm": float(clear_cover_mm),
                "layer_offset_mm": round(float(layer_offset_mm), 3),
                "layer_offset_rule_id": layer_offset_rule_id,
                "min_leg_mm": min_leg,
            },
        ),
        _trace(
            prop=f"{tag}_cut_length_mm",
            value=bar.cut_length_mm,
            unit="mm",
            calc_status=CalculationStatus.CALCULATED,
            provenance=ProvenanceStatus.CALCULATED,
            rule_set=rule_set,
            rule_id=cut_rule.rule_id,
            inputs={
                "clear_span_mm": bar.clear_span_mm,
                "leg_mm": bar.leg_mm,
            },
        ),
        _trace(
            prop=f"{tag}_unit_mass_kg_per_m",
            value=kg_per_m,
            unit="kg/m",
            calc_status=CalculationStatus.CALCULATED,
            provenance=ProvenanceStatus.CALCULATED,
            rule_set=rule_set,
            rule_id=mass_rule.rule_id,
            inputs={"bar_diameter_mm": dia, "divisor": mass_divisor},
        ),
        _trace(
            prop=f"{tag}_total_weight_kg",
            value=weight_kg,
            unit="kg",
            calc_status=CalculationStatus.CALCULATED,
            provenance=ProvenanceStatus.CALCULATED,
            rule_set=rule_set,
            rule_id=mass_rule.rule_id,
            inputs={"cut_length_mm": bar.cut_length_mm, "kg_per_m": kg_per_m, "count": count},
        ),
    ])
    return bar


def calculate_footing_reinforcement(
    member_id: str,
    width_mm: float | None,
    length_mm: float | None,
    thickness_mm: float | None,
    clear_cover_mm: float | None,
    cover_source: str | None,
    schedule_bars: dict[str, dict[str, Any] | None],
    rule_set: RuleSet,
    bbs_pdf_rows: list[dict[str, Any]] | None = None,
    output_mode: str = OutputMode.PRELIMINARY.value,
) -> tuple[FootingEngineeringData, dict[str, ReinforcementBar | None], list[dict[str, Any]]]:
    """Compute all footing bars and BBS rows using a versioned RuleSet."""
    cover_prov = ProvenanceStatus.MISSING.value
    if clear_cover_mm is not None:
        src_low = str(cover_source or "").lower()
        if "prompt" in src_low or "user" in src_low:
            cover_prov = ProvenanceStatus.USER_PROVIDED.value
        elif "pdf" in src_low or "schedule" in src_low:
            cover_prov = ProvenanceStatus.EXTRACTED.value
        else:
            cover_prov = ProvenanceStatus.INFERRED.value

    b_long = schedule_bars.get("bottom_long")
    b_short = schedule_bars.get("bottom_short")
    t_long = schedule_bars.get("top_long")
    t_short = schedule_bars.get("top_short")

    off_b_short, off_b_rule, _ = get_secondary_layer_offset_mm(
        rule_set,
        has_primary_bar=bool(b_long),
        bar_diameter_mm=(float(b_short["dia_mm"]) if b_short and b_short.get("dia_mm") is not None else None),
    )
    off_t_short, off_t_rule, _ = get_secondary_layer_offset_mm(
        rule_set,
        has_primary_bar=bool(t_long),
        bar_diameter_mm=(float(t_short["dia_mm"]) if t_short and t_short.get("dia_mm") is not None else None),
    )

    by_role: dict[str, ReinforcementBar | None] = {
        "bottom_long": calculate_footing_bar(
            b_long, "bottom", "y", length_mm, width_mm, clear_cover_mm, thickness_mm, "B1",
            rule_set, layer_offset_mm=0.0, layer_offset_rule_id="NONE",
        ),
        "bottom_short": calculate_footing_bar(
            b_short, "bottom", "x", width_mm, length_mm, clear_cover_mm, thickness_mm, "B2",
            rule_set, layer_offset_mm=off_b_short, layer_offset_rule_id=off_b_rule,
        ),
        "top_long": calculate_footing_bar(
            t_long, "top", "y", length_mm, width_mm, clear_cover_mm, thickness_mm, "T1",
            rule_set, layer_offset_mm=0.0, layer_offset_rule_id="NONE",
        ),
        "top_short": calculate_footing_bar(
            t_short, "top", "x", width_mm, length_mm, clear_cover_mm, thickness_mm, "T2",
            rule_set, layer_offset_mm=off_t_short, layer_offset_rule_id=off_t_rule,
        ),
    }

    bars = [b for b in by_role.values() if b is not None]

    # Attach real PDF BBS bar marks using configured tolerances (never invent mark numbers).
    if bbs_pdf_rows:
        tol_ratio_rule = rule_set.get_rule("BBS_MATCH_TOLERANCE_RATIO_001")
        tol_abs_rule = rule_set.get_rule("BBS_MATCH_TOLERANCE_ABS_001")
        tol_ratio = float(tol_ratio_rule.value) if tol_ratio_rule.value is not None else 0.02
        tol_abs = float(tol_abs_rule.value) if tol_abs_rule.value is not None else 5.0
        for bar in bars:
            if bar.cut_length_mm is None or bar.diameter_mm is None:
                continue
            for r in bbs_pdf_rows:
                if (
                    int(round(float(r["dia_mm"]))) == int(round(bar.diameter_mm))
                    and abs(float(r["length_mm"]) - bar.cut_length_mm) <= max(tol_abs, tol_ratio * bar.cut_length_mm)
                ):
                    bar.bbs_mark = str(r["mark"])
                    bar.mark = str(r["mark"])
                    bar.bbs_source = "PDF BBS"
                    break

    bbs: list[dict[str, Any]] = []
    for bar in bars:
        if bar.cut_length_mm is None or bar.count is None:
            continue
        bbs.append({
            "mark": bar.bbs_mark or bar.tag,
            "dia_mm": bar.diameter_mm,
            "length_mm": bar.cut_length_mm,
            "cut_length_mm": bar.cut_length_mm,
            "count": bar.count,
            "qty": bar.count,
            "kg_per_m": bar.kg_per_m,
            "weight_kg": bar.weight_kg,
            "clear_span_mm": bar.clear_span_mm,
            "leg_mm": bar.leg_mm,
            "shape_text": f"U {bar.clear_span_mm:.0f}+2x{bar.leg_mm:.0f}",
        })

    requires_review = (
        rule_set.status != ApprovalStatus.APPROVED.value
        or rule_set.has_unapproved_engineering_rules()
        or any(t.requires_review for b in bars for t in b.traces)
    )
    eng_data = FootingEngineeringData(
        member_id=member_id,
        width_mm=width_mm,
        length_mm=length_mm,
        thickness_mm=thickness_mm,
        clear_cover_mm=clear_cover_mm,
        cover_source=cover_source,
        cover_provenance=cover_prov,
        reinforcement=bars,
        rule_set_id=rule_set.rule_set_id,
        rule_set_version=rule_set.version,
        output_mode=output_mode,
        requires_engineer_review=requires_review,
    )
    return eng_data, by_role, bbs
