"""What unique-value and value-pattern share: where their values come from, and how a
result names them.

A rule whose scope is element types only asks Tapir's GetPropertyValueSummary through a
ValueQuery, which build_snapshot answers (a ValueRead) before any property is read. Where
the summary cannot answer, build_snapshot reads the property element by element instead,
and the rule judges snapshot.elements. A rule with a `where` clause always reads element
by element: the summary filters by type, story and layer only. Both reads end as
(guid, text) pairs, judged by the same code, so the result is the same either way.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from archicad_mcp.criteria import MEP_TYPES, UNTYPED, Cell
from archicad_mcp.rules.builtin.base import AppliesTo, ReadSplit, checked_result, split_unread
from archicad_mcp.rules.types import (
    ModelSnapshot,
    RuleConfigError,
    RuleResult,
    ValueQuery,
    ValueRead,
)

SUMMARY = "GetPropertyValueSummary"
ELEMENT_READ = "GetPropertyValuesOfElements"
WHERE_REASON = "the scope has a where clause, which the summary cannot filter by"
# How many values a message names.
FEW = 5
# Tapir's separator of list items, as its text read gives them.
_LIST_SEPARATOR = "; "


def property_field(cfg: dict, rule_id: str) -> str:
    prop = cfg.get("property")
    if not prop or not isinstance(prop, str):
        raise RuleConfigError(f"rule {rule_id!r}: 'property' (string) is required")
    return prop


def value_query(applies_to: AppliesTo, prop: str, pattern: str | None = None,
                allow_blank: bool = False) -> ValueQuery | None:
    """The rule's question to the summary, or None when its scope has a where clause or a
    type Tapir cannot filter by (native MEP elements)."""
    element_type = applies_to.element_type
    if applies_to.where or element_type == UNTYPED or element_type in MEP_TYPES:
        return None
    return ValueQuery(prop, None if element_type in (None, "*") else element_type,
                      pattern, allow_blank)


def value_needs(rule) -> frozenset[str]:
    if rule.value_query is not None:
        return frozenset({"value_summary"})
    return frozenset({"elements", "properties"}) | rule.applies_to.needs


def value_properties(rule) -> frozenset[str]:
    """What the element read must fetch. Nothing for a rule the summary answers: if it
    cannot, build_snapshot adds the property itself."""
    if rule.value_query is not None:
        return frozenset()
    return frozenset({rule.property_name}) | rule.applies_to.needed_properties


def value_text(value: object) -> str:
    """A value of the element read as text, '' when it is missing (has_no_value). A value
    that is not text is written as Python writes it, in SI units; the summary is used only
    for text properties, so the two reads never disagree on one."""
    cell = Cell.from_value(value)
    if not cell.usable:
        return ""
    if isinstance(cell.value, list):
        return _LIST_SEPARATOR.join(str(v) for v in cell.value)
    return str(cell.value)


@dataclass(frozen=True)
class Values:
    """The (guid, text) pairs a rule judges: every element in its scope, or, from the
    summary, the ones its query lists. `split` is the element read's, and empty for the
    summary, which reads every element."""
    pairs: tuple[tuple[str, str], ...]
    split: ReadSplit
    via: str


def read_values(rule, snapshot: ModelSnapshot) -> Values | RuleResult:
    """The rule's values, or the skipped result when its query has no answer."""
    query = rule.value_query
    if query is None:
        reason = WHERE_REASON
    else:
        read = (snapshot.value_reads or {}).get(query)
        if read is None:
            return RuleResult(
                rule_id=rule.rule_id, passed=False, severity=rule.severity,
                message=f"Values of '{rule.property_name}' not read", skipped=True,
                skip_reason="The snapshot holds no answer to the rule's value query")
        if isinstance(read, ValueRead):
            return Values(tuple(read.values.items()), ReadSplit((), (), frozenset()), SUMMARY)
        reason = read
    split = split_unread(rule, snapshot,
                        {rule.property_name} | rule.applies_to.needed_properties)
    pairs = tuple((e.guid, value_text(e.properties.get(rule.property_name)))
                  for e in split.readable if rule.applies_to.matches(e))
    return Values(pairs, split, f"{ELEMENT_READ}: {reason}")


def grouped(pairs, keep) -> list[tuple[str, list[str]]]:
    """The non-blank values `keep` accepts, with their elements: most elements first, then
    by value, each value's elements in GUID order."""
    groups: dict[str, list[str]] = {}
    for guid, text in pairs:
        if text and keep(text):
            groups.setdefault(text, []).append(guid)
    out = [(text, sorted(guids, key=str.upper)) for text, guids in groups.items()]
    return sorted(out, key=lambda item: (-len(item[1]), item[0]))


def named(groups: list[tuple[str, list[str]]]) -> str:
    """': 'A' (3), 'B' (2)' for the first FEW values, '' for none."""
    if not groups:
        return ""
    text = ", ".join(f"'{value}' ({len(guids)})" for value, guids in groups[:FEW])
    return ": " + text + (", ..." if len(groups) > FEW else "")


def value_result(rule, values: Values, failing: tuple[str, ...], message: str,
                 values_named: str) -> RuleResult:
    """checked_result, with `values_named` after the message. Those are model values, so
    the result also carries the message without them, which verdicts mode shows."""
    result = checked_result(rule, values.split, failing, message + values_named)
    if values_named:
        bare = checked_result(rule, values.split, failing, message)
        result = replace(result, redacted_message=bare.message)
    return replace(result, via=values.via)
