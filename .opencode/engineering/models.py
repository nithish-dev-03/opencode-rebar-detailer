"""Typed domain models for engineering rules, provenance, and traceable calculations."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class ProvenanceStatus(str, Enum):
    EXTRACTED = "EXTRACTED"
    USER_PROVIDED = "USER_PROVIDED"
    CALCULATED = "CALCULATED"
    INFERRED = "INFERRED"
    MISSING = "MISSING"
    CONFLICTING = "CONFLICTING"


class ApprovalStatus(str, Enum):
    APPROVED = "approved"
    LEGACY_UNAPPROVED = "legacy_unapproved"
    REQUIRES_ENGINEER_APPROVAL = "requires_engineer_approval"
    INPUT_REQUIRED = "input_required"
    NOT_CONFIGURED = "not_configured"
    DRAFTING_CONVENTION = "drafting_convention"


class CalculationStatus(str, Enum):
    CALCULATED = "CALCULATED"
    MISSING_INPUT = "MISSING_INPUT"
    UNAPPROVED_RULE = "UNAPPROVED_RULE"
    INVALID_UNIT = "INVALID_UNIT"
    CONFLICTING_INPUT = "CONFLICTING_INPUT"
    CONFIRMED_NONE = "CONFIRMED_NONE"


class OutputMode(str, Enum):
    SCHEMATIC = "SCHEMATIC"
    DETAILED = "DETAILED"
    PRELIMINARY = "PRELIMINARY"


SUPPORTED_UNITS = frozenset({
    "mm",
    "m",
    "bars",
    "kg",
    "kg/m",
    "ratio",
    "mm^2*m/kg",
    "deg",
})


@dataclass
class EngineeringRule:
    rule_id: str
    version: str
    description: str
    unit: str
    approval_status: str
    value: float | int | None = None
    category: str = "engineering"
    formula: str | None = None
    applicability: str | None = None
    source: str | None = None
    configurable: bool = True
    min_value: float | None = None
    max_value: float | None = None

    def is_approved_for_construction(self) -> bool:
        return self.approval_status == ApprovalStatus.APPROVED.value

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RuleSet:
    rule_set_id: str
    version: str
    status: str
    description: str
    rules: dict[str, EngineeringRule] = field(default_factory=dict)
    source_path: str | None = None

    def get_rule(self, rule_id: str) -> EngineeringRule:
        if rule_id not in self.rules:
            raise KeyError(
                f"Rule '{rule_id}' is not defined in rule set '{self.rule_set_id}' v{self.version}."
            )
        return self.rules[rule_id]

    def has_unapproved_engineering_rules(self) -> bool:
        return any(
            r.category == "engineering"
            and r.approval_status in {
                ApprovalStatus.LEGACY_UNAPPROVED.value,
                ApprovalStatus.REQUIRES_ENGINEER_APPROVAL.value,
                ApprovalStatus.NOT_CONFIGURED.value,
            }
            for r in self.rules.values()
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_set_id": self.rule_set_id,
            "version": self.version,
            "status": self.status,
            "description": self.description,
            "source_path": self.source_path,
            "rules": {k: v.to_dict() for k, v in self.rules.items()},
        }


@dataclass
class TraceableValue:
    property: str
    value: Any
    unit: str
    calculation_status: str
    provenance: str
    inputs: dict[str, Any] = field(default_factory=dict)
    rule_id: str | None = None
    rule_version: str | None = None
    formula: str | None = None
    source: str | None = None
    requires_review: bool = True
    notes: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ReinforcementBar:
    tag: str
    mark: str
    role: str
    direction: str
    diameter_mm: float | None = None
    spacing_mm: float | None = None
    count: int | None = None
    clear_span_mm: float | None = None
    leg_mm: float | None = None
    cut_length_mm: float | None = None
    kg_per_m: float | None = None
    weight_kg: float | None = None
    layer_offset_mm: float = 0.0
    bbs_mark: str | None = None
    bbs_source: str | None = None
    provenance: str = ProvenanceStatus.MISSING.value
    traces: list[TraceableValue] = field(default_factory=list)

    def to_legacy_dict(self) -> dict[str, Any]:
        """Convert to dict shape expected by existing detail_readiness & CAD rendering."""
        d: dict[str, Any] = {
            "mark": self.mark,
            "tag": self.tag,
            "role": self.role,
            "direction": self.direction,
            "dia_mm": self.diameter_mm,
            "spacing_mm": self.spacing_mm,
            "count": self.count,
            "clear_span_mm": self.clear_span_mm,
            "leg_mm": self.leg_mm,
            "cut_length_mm": self.cut_length_mm,
            "weight_kg": self.weight_kg,
            "kg_per_m": self.kg_per_m,
            "provenance": self.provenance,
            "traces": [t.to_dict() for t in self.traces],
        }
        if self.bbs_mark is not None:
            d["bbs_mark"] = self.bbs_mark
        if self.bbs_source is not None:
            d["bbs_source"] = self.bbs_source
        return d

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["traces"] = [t.to_dict() for t in self.traces]
        return data


@dataclass
class FootingEngineeringData:
    member_id: str
    width_mm: float | None
    length_mm: float | None
    thickness_mm: float | None
    clear_cover_mm: float | None = None
    cover_source: str | None = None
    cover_provenance: str = ProvenanceStatus.MISSING.value
    reinforcement: list[ReinforcementBar] = field(default_factory=list)
    rule_set_id: str | None = None
    rule_set_version: str | None = None
    output_mode: str = OutputMode.PRELIMINARY.value
    requires_engineer_review: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "member_id": self.member_id,
            "width_mm": self.width_mm,
            "length_mm": self.length_mm,
            "thickness_mm": self.thickness_mm,
            "clear_cover_mm": self.clear_cover_mm,
            "cover_source": self.cover_source,
            "cover_provenance": self.cover_provenance,
            "reinforcement": [b.to_dict() for b in self.reinforcement],
            "rule_set_id": self.rule_set_id,
            "rule_set_version": self.rule_set_version,
            "output_mode": self.output_mode,
            "requires_engineer_review": self.requires_engineer_review,
        }


@dataclass
class EngineeringValidationReport:
    valid_for_mode: bool
    output_mode: str
    rule_set_id: str
    rule_set_version: str
    rule_set_status: str
    missing_inputs: list[str] = field(default_factory=list)
    conflicting_values: list[str] = field(default_factory=list)
    unapproved_rules_used: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    requires_engineer_review: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
