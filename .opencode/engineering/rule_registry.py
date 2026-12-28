"""Rule-set registry with explicit version checks and approval gating."""
from __future__ import annotations

from pathlib import Path

from .models import RuleSet
from .rules import RuleValidationError, load_rule_set

DEFAULT_RULES_PATH = Path(__file__).resolve().parent / "default_rules.yaml"


class RuleRegistry:
    """Registry managing versioned engineering rule sets."""

    def __init__(self) -> None:
        self._rule_sets: dict[tuple[str, str], RuleSet] = {}

    def register(self, rule_set: RuleSet) -> None:
        key = (rule_set.rule_set_id, rule_set.version)
        self._rule_sets[key] = rule_set

    def register_file(self, path: str | Path) -> RuleSet:
        rs = load_rule_set(path)
        self.register(rs)
        return rs

    def get(self, rule_set_id: str, version: str | None = None) -> RuleSet:
        if version is not None:
            key = (rule_set_id, version)
            if key not in self._rule_sets:
                available = sorted(f"{rid}@{ver}" for rid, ver in self._rule_sets)
                raise RuleValidationError(
                    f"Unsupported rule set or version '{rule_set_id}@{version}'. "
                    f"Available: {available or 'none'}."
                )
            return self._rule_sets[key]
        matches = [rs for (rid, _ver), rs in self._rule_sets.items() if rid == rule_set_id]
        if not matches:
            available = sorted(f"{rid}@{ver}" for rid, ver in self._rule_sets)
            raise RuleValidationError(
                f"Unknown rule set '{rule_set_id}'. Available: {available or 'none'}."
            )
        # Return latest registered semantic version deterministically
        matches.sort(key=lambda rs: tuple(int(p) for p in rs.version.split(".")))
        return matches[-1]

    def list_rule_sets(self) -> list[dict[str, str]]:
        return [
            {"id": rs.rule_set_id, "version": rs.version, "status": rs.status}
            for rs in sorted(self._rule_sets.values(), key=lambda r: (r.rule_set_id, r.version))
        ]


def get_default_registry() -> RuleRegistry:
    registry = RuleRegistry()
    if DEFAULT_RULES_PATH.is_file():
        registry.register_file(DEFAULT_RULES_PATH)
    return registry


def resolve_rule_set(
    rule_set_path: str | Path | None = None,
    rule_set_id: str | None = None,
    version: str | None = None,
) -> RuleSet:
    """Resolve a rule set from an explicit file path or the default registry."""
    if rule_set_path is not None:
        rs = load_rule_set(rule_set_path)
        if rule_set_id and rs.rule_set_id != rule_set_id:
            raise RuleValidationError(
                f"Rule file ID mismatch: expected '{rule_set_id}', got '{rs.rule_set_id}'."
            )
        if version and rs.version != version:
            raise RuleValidationError(
                f"Unsupported rule version in {rule_set_path}: expected '{version}', got '{rs.version}'."
            )
        return rs
    registry = get_default_registry()
    return registry.get(rule_set_id or "footing_reinforcement_default", version)
