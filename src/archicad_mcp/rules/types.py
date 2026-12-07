from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

Severity = Literal["error", "warning"]

# The key under which ElementInfo.not_read names the layer, which is held in
# ElementInfo.layer rather than in properties.
LAYER_KEY = "layer"


class RuleConfigError(Exception):
    """A rule definition (YAML or plugin) is invalid."""


@dataclass(frozen=True)
class ElementInfo:
    guid: str
    element_type: str = ""
    layer: str | None = None
    story: int | None = None
    classifications: dict[str, str | None] = field(default_factory=dict)
    properties: dict[str, object] = field(default_factory=dict)
    # property name (LAYER_KEY for the layer) -> why no API could read it on this element
    not_read: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ZoneInfo:
    guid: str
    number: str | None = None
    name: str | None = None


@dataclass(frozen=True)
class MissingParts:
    """What the library-parts-loaded rule reads."""
    checked: int
    guids: tuple[str, ...]       # the elements whose part no loaded library has
    unread: int = 0              # elements whose part name could not be read


@dataclass(frozen=True)
class IfcStructure:
    """What the ifc-spatial-structure rule reads."""
    reported: frozenset[str]     # which of IfcProject, IfcSite and IfcBuilding Archicad reports
    # guid -> (element type, IFC story, home story), for the types a rule compares;
    # either story is None where it could not be read.
    stories: dict[str, tuple[str, int | None, int | None]] = field(default_factory=dict)


@dataclass(frozen=True)
class ValueQuery:
    """What a unique-value or value-pattern rule asks of Tapir's GetPropertyValueSummary:
    the values of `property` over the elements of `element_type` (None for every type),
    and the elements of the values the rule fails on. Without a pattern those are the
    values two or more elements share; with one, the values it does not match in full,
    and the blank ones unless `allow_blank`."""
    property: str
    element_type: str | None = None
    pattern: str | None = None
    allow_blank: bool = False

    @property
    def lists_blanks(self) -> bool:
        return self.pattern is not None and not self.allow_blank

    def lists(self, text: str) -> bool:
        """Whether the elements with this non-blank value are among those the query lists."""
        return self.pattern is None or re.fullmatch(self.pattern, text) is None


@dataclass(frozen=True)
class ValueRead:
    """GetPropertyValueSummary's answer to a ValueQuery: guid -> the value as Archicad
    displays it, '' for a blank one or where the property is not available, for the
    elements the query lists and no others."""
    values: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ModelSnapshot:
    elements: tuple[ElementInfo, ...] = ()
    layers: tuple[str, ...] = ()
    zones: tuple[ZoneInfo, ...] = ()
    ifc_properties: dict[str, dict[str, object]] | None = None
    # core.collisions.CollisionQuery -> tuple of core.collisions.Collision (or the
    # text of why Archicad refused that query), for the queries of the
    # no-collisions rules being run; None when Tapir cannot detect collisions.
    # Typed loosely so this module imports nothing from core.
    collisions: dict | None = None
    # None when not asked for or this Tapir has no such command; text says why the read
    # failed.
    missing_parts: MissingParts | str | None = None
    ifc_structure: IfcStructure | str | None = None
    # ValueQuery -> ValueRead, or the text of why the summary was not used, in which case
    # the rule reads `elements`; None when no rule asked.
    value_reads: dict | None = None


@dataclass(frozen=True)
class RuleResult:
    rule_id: str
    passed: bool
    severity: Severity
    message: str
    failure_count: int = 0
    failing_guids: tuple[str, ...] = ()
    skipped: bool = False
    skip_reason: str | None = None
    # Which read the rule judged, where a rule can read its values in more than one way.
    via: str | None = None
    # The message without the model values it names (a unique-value rule names a few of
    # the repeated values); None when it names none. Verdicts mode shows this one.
    redacted_message: str | None = None

    def to_dict(self, model_data: bool = True) -> dict:
        message = self.message
        if not model_data and self.redacted_message is not None:
            message = self.redacted_message
        d = {"rule": self.rule_id, "pass": self.passed, "severity": self.severity,
             "message": message, "failures": self.failure_count,
             "guids": list(self.failing_guids)}
        if self.skipped:
            d["skipped"] = True
            d["skip_reason"] = self.skip_reason
        if self.via is not None:
            d["via"] = self.via
        return d


@dataclass(frozen=True)
class Verdict:
    score: int
    passed: bool
    results: tuple[RuleResult, ...]

    def to_dict(self, model_data: bool = True) -> dict:
        """model_data=False (verdicts mode) leaves out the model values a message names."""
        return {"score": self.score, "pass": self.passed,
                "results": [r.to_dict(model_data) for r in self.results]}
