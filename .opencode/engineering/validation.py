"""Engineering validation, conflict detection, and output-mode approval gating."""
from __future__ import annotations

from .models import (
    ApprovalStatus,
    EngineeringValidationReport,
    FootingEngineeringData,
    OutputMode,
    RuleSet,
)


def _check_range(label: str, val: float | None, rule_id: str, rule_set: RuleSet, warnings: list[str], errors: list[str]) -> None:
    if val is None or rule_id not in rule_set.rules:
        return
    rule = rule_set.rules[rule_id]
    if val <= 0:
        errors.append(f"{label} must be positive (got {val}).")
        return
    if rule.min_value is not None and val < rule.min_value:
        warnings.append(f"{label} ({val:g} {rule.unit}) is below configured range minimum ({rule.min_value:g} {rule.unit}).")
    if rule.max_value is not None and val > rule.max_value:
        warnings.append(f"{label} ({val:g} {rule.unit}) exceeds configured range maximum ({rule.max_value:g} {rule.unit}).")


def validate_footing_engineering(
    eng_data: FootingEngineeringData,
    rule_set: RuleSet,
    output_mode: str = OutputMode.PRELIMINARY.value,
    conflicting_inputs: list[str] | None = None,
) -> EngineeringValidationReport:
    """Validate footing inputs, conflicts, and rule approval status for the output mode.

    - ``DETAILED`` mode strictly requires ALL inputs AND approved engineering rules.
    - ``PRELIMINARY`` / ``SCHEMATIC`` modes allow unapproved legacy rules while
      flagging ``requires_engineer_review = True``.
    """
    missing: list[str] = []
    conflicts: list[str] = list(conflicting_inputs or [])
    unapproved: list[str] = []
    warnings: list[str] = []
    errors: list[str] = []

    if output_mode not in {m.value for m in OutputMode}:
        errors.append(f"Unsupported output mode: {output_mode!r}.")

    # Geometry checks
    for label, val in (
        ("width_mm", eng_data.width_mm),
        ("length_mm", eng_data.length_mm),
        ("thickness_mm", eng_data.thickness_mm),
    ):
        if val is None:
            missing.append(label)
        elif val <= 0:
            errors.append(f"{label} must be positive (got {val}).")

    # Cover checks
    if eng_data.clear_cover_mm is None:
        missing.append("clear_cover_mm")
    else:
        _check_range("clear_cover_mm", eng_data.clear_cover_mm, "clear_cover", rule_set, warnings, errors)
        dims = [d for d in (eng_data.width_mm, eng_data.length_mm, eng_data.thickness_mm) if d is not None and d > 0]
        if dims and eng_data.clear_cover_mm >= min(dims) / 2.0:
            errors.append(
                f"clear_cover_mm ({eng_data.clear_cover_mm:g} mm) must be less than half the smallest "
                f"footing dimension ({min(dims):g} mm)."
            )

    # Bar checks
    if not eng_data.reinforcement:
        missing.append("reinforcement")
    for bar in eng_data.reinforcement:
        if bar.diameter_mm is None:
            missing.append(f"{bar.tag}.diameter_mm")
        else:
            _check_range(f"{bar.tag}.diameter_mm", bar.diameter_mm, "bar_diameter", rule_set, warnings, errors)
        if bar.spacing_mm is None:
            missing.append(f"{bar.tag}.spacing_mm")
        else:
            _check_range(f"{bar.tag}.spacing_mm", bar.spacing_mm, "bar_spacing", rule_set, warnings, errors)
        for tr in bar.traces:
            if tr.rule_id and tr.rule_id in rule_set.rules:
                r = rule_set.rules[tr.rule_id]
                if r.category == "engineering" and not r.is_approved_for_construction():
                    if tr.rule_id not in unapproved:
                        unapproved.append(tr.rule_id)

    if rule_set.status != ApprovalStatus.APPROVED.value:
        warnings.append(
            f"Rule set '{rule_set.rule_set_id}' v{rule_set.version} has status '{rule_set.status}'; "
            "output requires qualified structural engineer review."
        )

    if conflicts:
        errors.extend(f"Conflicting engineering input: {c}" for c in conflicts)

    # Strict gate for DETAILED (construction-ready) output mode
    if output_mode == OutputMode.DETAILED.value:
        if missing:
            errors.append(f"DETAILED mode blocked due to missing engineering inputs: {', '.join(missing)}.")
        if unapproved:
            errors.append(
                f"DETAILED mode blocked because unapproved engineering rule(s) would be used: "
                f"{', '.join(sorted(unapproved))}."
            )
        if rule_set.status != ApprovalStatus.APPROVED.value:
            errors.append(
                f"DETAILED mode blocked because rule set '{rule_set.rule_set_id}' v{rule_set.version} "
                f"is not approved (status='{rule_set.status}')."
            )

    valid_for_mode = (len(errors) == 0)
    requires_review = bool(unapproved or rule_set.status != ApprovalStatus.APPROVED.value or missing or conflicts or warnings)
    return EngineeringValidationReport(
        valid_for_mode=valid_for_mode,
        output_mode=output_mode,
        rule_set_id=rule_set.rule_set_id,
        rule_set_version=rule_set.version,
        rule_set_status=rule_set.status,
        missing_inputs=missing,
        conflicting_values=conflicts,
        unapproved_rules_used=sorted(unapproved),
        warnings=warnings,
        errors=errors,
        requires_engineer_review=requires_review,
    )
