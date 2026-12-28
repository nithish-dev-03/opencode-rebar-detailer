"""YAML engineering rule loader and validator (no silent defaults)."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from .models import ApprovalStatus, EngineeringRule, RuleSet, SUPPORTED_UNITS

SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
VALID_APPROVAL_STATUSES = frozenset(s.value for s in ApprovalStatus)
VALID_CATEGORIES = frozenset({"engineering", "drafting"})


class RuleValidationError(ValueError):
    """Raised when an engineering rule file or rule entry is invalid."""


def validate_unit(unit: str, context: str = "rule") -> str:
    u = str(unit or "").strip()
    if u not in SUPPORTED_UNITS:
        raise RuleValidationError(
            f"Unsupported unit {unit!r} in {context}. Supported units: {sorted(SUPPORTED_UNITS)}."
        )
    return u


def _validate_rule_entry(rule_id: str, raw: dict[str, Any], version: str) -> EngineeringRule:
    if not isinstance(raw, dict):
        raise RuleValidationError(f"Rule '{rule_id}' must be a mapping.")
    unit = validate_unit(raw.get("unit", ""), context=f"rule '{rule_id}'")
    approval = str(raw.get("approval_status", "")).strip()
    if approval not in VALID_APPROVAL_STATUSES:
        raise RuleValidationError(
            f"Invalid approval_status {approval!r} for rule '{rule_id}'. "
            f"Allowed: {sorted(VALID_APPROVAL_STATUSES)}."
        )
    category = str(raw.get("category", "engineering")).strip()
    if category not in VALID_CATEGORIES:
        raise RuleValidationError(
            f"Invalid category {category!r} for rule '{rule_id}'. Allowed: {sorted(VALID_CATEGORIES)}."
        )
    val = raw.get("value")
    if val is not None and (isinstance(val, bool) or not isinstance(val, (int, float))):
        raise RuleValidationError(f"Rule '{rule_id}' value must be numeric or null, got {val!r}.")

    min_v = raw.get("min_value")
    max_v = raw.get("max_value")
    if min_v is not None and max_v is not None and float(min_v) > float(max_v):
        raise RuleValidationError(f"Rule '{rule_id}' has min_value > max_value ({min_v} > {max_v}).")
    if val is not None:
        if min_v is not None and float(val) < float(min_v):
            raise RuleValidationError(f"Rule '{rule_id}' value {val} is below min_value {min_v}.")
        if max_v is not None and float(val) > float(max_v):
            raise RuleValidationError(f"Rule '{rule_id}' value {val} exceeds max_value {max_v}.")

    # Never allow input_required or not_configured rules to sneak in a hidden value
    if approval in {ApprovalStatus.INPUT_REQUIRED.value, ApprovalStatus.NOT_CONFIGURED.value} and val is not None:
        raise RuleValidationError(
            f"Rule '{rule_id}' is marked '{approval}' but specifies a non-null value ({val})."
        )

    return EngineeringRule(
        rule_id=rule_id,
        version=version,
        description=str(raw.get("description", "")).strip(),
        unit=unit,
        approval_status=approval,
        value=val,
        category=category,
        formula=raw.get("formula"),
        applicability=raw.get("applicability"),
        source=raw.get("source"),
        configurable=bool(raw.get("configurable", True)),
        min_value=float(min_v) if min_v is not None else None,
        max_value=float(max_v) if max_v is not None else None,
    )


def load_rule_set(path: str | Path) -> RuleSet:
    """Load and strictly validate a YAML engineering rule set file."""
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Engineering rule set file not found: {p}")
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("rule_set"), dict):
        raise RuleValidationError(f"Rule file {p} must contain a top-level 'rule_set' mapping.")

    rs = data["rule_set"]
    rs_id = str(rs.get("id", "")).strip()
    if not rs_id:
        raise RuleValidationError(f"Rule file {p} is missing 'rule_set.id'.")
    version = str(rs.get("version", "")).strip()
    if not SEMVER_RE.match(version):
        raise RuleValidationError(
            f"Rule set '{rs_id}' has invalid version {version!r}; expected semantic version X.Y.Z."
        )
    status = str(rs.get("status", ApprovalStatus.REQUIRES_ENGINEER_APPROVAL.value)).strip()
    if status not in VALID_APPROVAL_STATUSES:
        raise RuleValidationError(
            f"Rule set '{rs_id}' has invalid status {status!r}; allowed: {sorted(VALID_APPROVAL_STATUSES)}."
        )

    raw_rules = rs.get("rules")
    if not isinstance(raw_rules, dict) or not raw_rules:
        raise RuleValidationError(f"Rule set '{rs_id}' must define a non-empty 'rules' mapping.")

    rules: dict[str, EngineeringRule] = {}
    for rid, entry in raw_rules.items():
        rules[str(rid)] = _validate_rule_entry(str(rid), entry, version)

    return RuleSet(
        rule_set_id=rs_id,
        version=version,
        status=status,
        description=str(rs.get("description", "")).strip(),
        rules=rules,
        source_path=str(p),
    )
