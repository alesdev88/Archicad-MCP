from __future__ import annotations

import re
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
from archicad_mcp.rules.types import (
    ModelSnapshot,
    RuleConfigError,
    RuleResult,
    Severity,
    ValueQuery,
)

TYPE_NAME = "value-pattern"


@dataclass(frozen=True)
class ValuePatternRule:
    """Fails every element in scope whose value of a property the pattern does not match in
    full (re.fullmatch). A blank value, or one the property is not available for, fails
    unless allow_blank."""
    rule_id: str
    severity: Severity
    tags: frozenset[str]
    applies_to: AppliesTo
    property_name: str
    pattern: str
    allow_blank: bool = False

    @property
    def value_query(self) -> ValueQuery | None:
        return value_query(self.applies_to, self.property_name, self.pattern, self.allow_blank)

    @property
    def needs(self) -> frozenset[str]:
        return value_needs(self)

    @property
    def needed_properties(self) -> frozenset[str]:
        return value_properties(self)

    @classmethod
    def from_config(cls, cfg: dict) -> "ValuePatternRule":
        rule_id, severity, tags, applies_to = common_fields(cfg)
        prop = property_field(cfg, rule_id)
        pattern = cfg.get("pattern")
        if not pattern or not isinstance(pattern, str):
            raise RuleConfigError(f"rule {rule_id!r}: 'pattern' (a regex) is required")
        try:
            re.compile(pattern)
        except re.error as exc:
            raise RuleConfigError(f"rule {rule_id!r}: invalid pattern: {exc}") from exc
        allow_blank = cfg.get("allow_blank", False)
        if not isinstance(allow_blank, bool):
            raise RuleConfigError(f"rule {rule_id!r}: 'allow_blank' must be true or false")
        return cls(rule_id, severity, tags, applies_to, prop, pattern, allow_blank)

    def check(self, snapshot: ModelSnapshot) -> RuleResult:
        values = read_values(self, snapshot)
        if isinstance(values, RuleResult):
            return values
        # The summary lists by the same test, so both reads fail the same elements.
        query = ValueQuery(self.property_name, pattern=self.pattern,
                           allow_blank=self.allow_blank)
        wrong = grouped(values.pairs, query.lists)
        blank = sorted((g for g, text in values.pairs if not text), key=str.upper) \
            if query.lists_blanks else []
        failing = tuple(g for _, guids in wrong for g in guids) + tuple(blank)
        message = (f"{len(failing)} element(s) whose '{self.property_name}' does not match "
                   f"'{self.pattern}'")
        if blank:
            message += f", {len(blank)} of them blank"
        return value_result(self, values, failing, message, named(wrong))
