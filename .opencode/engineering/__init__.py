"""Centralized, versioned, traceable engineering rule management package."""
from .footing_rules import FootingDraftingConventions, get_drafting_conventions, get_secondary_layer_offset_mm
from .models import (
    ApprovalStatus,
    CalculationStatus,
    EngineeringRule,
    EngineeringValidationReport,
    FootingEngineeringData,
    OutputMode,
    ProvenanceStatus,
    ReinforcementBar,
    RuleSet,
    TraceableValue,
)
from .reinforcement_calculations import calculate_footing_bar, calculate_footing_reinforcement
from .rule_registry import DEFAULT_RULES_PATH, RuleRegistry, get_default_registry, resolve_rule_set
from .rules import RuleValidationError, load_rule_set, validate_unit
from .validation import validate_footing_engineering

__all__ = [
    "ApprovalStatus",
    "CalculationStatus",
    "DEFAULT_RULES_PATH",
    "EngineeringRule",
    "EngineeringValidationReport",
    "FootingDraftingConventions",
    "FootingEngineeringData",
    "OutputMode",
    "ProvenanceStatus",
    "ReinforcementBar",
    "RuleRegistry",
    "RuleSet",
    "RuleValidationError",
    "TraceableValue",
    "calculate_footing_bar",
    "calculate_footing_reinforcement",
    "get_default_registry",
    "get_drafting_conventions",
    "get_secondary_layer_offset_mm",
    "load_rule_set",
    "resolve_rule_set",
    "validate_footing_engineering",
    "validate_unit",
]
