from __future__ import annotations

from dataclasses import dataclass

from archicad_mcp.rules.builtin.base import AppliesTo, common_fields
from archicad_mcp.rules.builtin.values import (
    grouped,
    named,
    property_field,
    read_values,
    value_needs,
    value_properties,
    value_query,
    value_result,
)
from archicad_mcp.rules.types import ModelSnapshot, RuleResult, Severity, ValueQuery

TYPE_NAME = "unique-value"


@dataclass(frozen=True)
class UniqueValueRule:
    """Fails every element in scope whose non-blank value of a property another element in
    scope shares. Values compare exactly, as text. Blanks, and elements the property is not
    available for, are no duplicates."""
    rule_id: str
    severity: Severity
    tags: frozenset[str]
    applies_to: AppliesTo
    property_name: str

    @property
    def value_query(self) -> ValueQuery | None:
        return value_query(self.applies_to, self.property_name)

    @property
    def needs(self) -> frozenset[str]:
        return value_needs(self)

    @property
    def needed_properties(self) -> frozenset[str]:
        return value_properties(self)

    @classmethod
    def from_config(cls, cfg: dict) -> "UniqueValueRule":
        rule_id, severity, tags, applies_to = common_fields(cfg)
        return cls(rule_id, severity, tags, applies_to, property_field(cfg, rule_id))

    def check(self, snapshot: ModelSnapshot) -> RuleResult:
        values = read_values(self, snapshot)
        if isinstance(values, RuleResult):
            return values
        repeated = [(text, guids) for text, guids in grouped(values.pairs, lambda _: True)
                    if len(guids) > 1]
        failing = tuple(g for _, guids in repeated for g in guids)
        return value_result(
            self, values, failing,
            f"{len(failing)} element(s) share {len(repeated)} repeated value(s) of "
            f"'{self.property_name}'",
            named(repeated))
