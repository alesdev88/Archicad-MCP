"""unique-value and value-pattern, and what they read: Tapir 2.2.0's GetPropertyValueSummary
where the rule's scope is element types only, the ordinary property read otherwise.

The summary's shape is Tapir 2.2.0's schema and its live answer of 07.12.2026 on the Element
ID: per property elementCount, notAvailableCount, blank {count, sampleElements},
distinctValueCount, values [{value as Archicad displays it, count, sampleElements}] and
valuesTruncated. GetElementsByCriteria answers count and elements; its equals compares a
text property's displayed text without case.
"""
import dataclasses
import json

import pytest
from fastmcp import Client
from multiconn_archicad.errors import TapirCommandError

import archicad_mcp.server as server_mod
from archicad_mcp.connection import ArchicadConnection
from archicad_mcp.core import value_summary
from archicad_mcp import extract
from archicad_mcp.extract import PropertyFetchTooWideError, build_snapshot
from archicad_mcp.rules.builtin.unique_value import UniqueValueRule
from archicad_mcp.rules.builtin.value_pattern import ValuePatternRule
from archicad_mcp.rules.engine import (
    data_needs,
    element_type_scope,
    property_needs,
    run_rules,
    value_queries,
)
from archicad_mcp.rules.loader import RULE_TYPES
from archicad_mcp.rules.types import (
    ElementInfo,
    ModelSnapshot,
    RuleConfigError,
    ValueQuery,
    ValueRead,
)
from archicad_mcp.server import build_server
from archicad_mcp.tapir_requirements import definitions_version
from tests.conftest import FakeCore

ID = "General_ElementID"
PID = "aaaaaaaa-0000-0000-0000-000000000001"
LAYER_PID = "aaaaaaaa-0000-0000-0000-000000000002"
OTHER = "OFFICE/Wall Type"
OTHER_PID = "aaaaaaaa-0000-0000-0000-000000000003"
SUMMARY = "GetPropertyValueSummary"
CRITERIA = "GetElementsByCriteria"
MODEL_SUMMARY = "GetModelSummary"
ELEMENT_READ = "API.GetPropertyValuesOfElements"


def unique(**extra):
    return UniqueValueRule.from_config({"id": "ids-unique", "type": "unique-value",
                                        "property": ID, "applies_to": {"element_type": "Door"},
                                        **extra})


def pattern(regex=r"D\d{2}", **extra):
    return ValuePatternRule.from_config({"id": "ids-pattern", "type": "value-pattern",
                                         "property": ID, "pattern": regex,
                                         "applies_to": {"element_type": "Door"}, **extra})


def door(guid, value, **kw):
    return ElementInfo(guid=guid, element_type="Door", properties={ID: value}, **kw)


def by_elements(rule, *elements):
    """A snapshot in which the summary was not used, so the rule reads the elements."""
    return ModelSnapshot(elements=elements,
                         value_reads={rule.value_query: "the summary was not used"})


# ---------- configuration ----------

def test_both_types_load_from_yaml_names():
    assert RULE_TYPES["unique-value"] is UniqueValueRule
    assert RULE_TYPES["value-pattern"] is ValuePatternRule


def test_a_type_scope_asks_for_the_summary_and_reads_no_property():
    rule = unique()
    assert rule.needs == frozenset({"value_summary"})
    assert rule.needed_properties == frozenset()
    assert rule.value_query == ValueQuery(ID, "Door")


def test_a_pattern_query_carries_the_pattern_and_the_blanks():
    rule = pattern(allow_blank=True)
    assert rule.value_query == ValueQuery(ID, "Door", pattern=r"D\d{2}", allow_blank=True)


@pytest.mark.parametrize("applies_to", [None, {}, {"element_type": "*"}])
def test_no_type_scope_asks_for_every_type(applies_to):
    rule = UniqueValueRule.from_config({"id": "u", "type": "unique-value", "property": ID,
                                        "applies_to": applies_to})
    assert rule.value_query == ValueQuery(ID, None)


def test_a_where_clause_reads_element_by_element():
    rule = unique(applies_to={"element_type": "Door",
                              "where": [{"property": OTHER, "operator": "has_value"}]})
    assert rule.value_query is None
    assert {"elements", "properties"} <= rule.needs
    assert rule.needed_properties == frozenset({ID, OTHER})
    assert element_type_scope([rule]) == frozenset({"Door"})


def test_the_engine_collects_the_queries():
    rules = [unique(), pattern(), unique(applies_to={"element_type": "Door", "where": [
        {"property": OTHER, "operator": "has_value"}]})]
    assert value_queries(rules) == frozenset({ValueQuery(ID, "Door"),
                                              ValueQuery(ID, "Door", pattern=r"D\d{2}")})
    assert element_type_scope(rules[:2]) is None
    assert property_needs(rules[:2]) == frozenset()


@pytest.mark.parametrize("cls, cfg", [
    (UniqueValueRule, {"id": "u", "type": "unique-value"}),
    (UniqueValueRule, {"id": "u", "type": "unique-value", "property": ""}),
    (ValuePatternRule, {"id": "p", "type": "value-pattern", "property": ID}),
    (ValuePatternRule, {"id": "p", "type": "value-pattern", "pattern": "x"}),
    (ValuePatternRule, {"id": "p", "type": "value-pattern", "property": ID, "pattern": 5}),
    (ValuePatternRule, {"id": "p", "type": "value-pattern", "property": ID, "pattern": "x",
                        "allow_blank": "yes"}),
])
def test_a_bad_definition_is_a_load_error(cls, cfg):
    with pytest.raises(RuleConfigError):
        cls.from_config(cfg)


def test_an_invalid_regex_is_a_load_error():
    with pytest.raises(RuleConfigError, match="invalid pattern"):
        pattern("D(")


# ---------- unique-value, element by element ----------

def test_it_fails_every_element_whose_value_another_shares():
    rule = unique()
    result = rule.check(by_elements(rule, door("d1", "D01"), door("d2", "D01"),
                                    door("d3", "D02"), door("d4", "D03"), door("d5", "D03"),
                                    door("d6", "D03")))
    assert result.passed is False
    assert result.failing_guids == ("d4", "d5", "d6", "d1", "d2")
    assert result.failure_count == 5
    assert result.message.startswith(f"5 element(s) share 2 repeated value(s) of '{ID}'")
    assert "'D03' (3), 'D01' (2)" in result.message


def test_blanks_are_not_duplicates():
    rule = unique()
    result = rule.check(by_elements(rule, door("d1", ""), door("d2", ""), door("d3", None),
                                    door("d4", None), door("d5", "D01")))
    assert result.passed is True and result.failing_guids == ()


def test_other_types_are_not_compared():
    rule = unique()
    wall = ElementInfo(guid="w1", element_type="Wall", properties={ID: "D01"})
    result = rule.check(by_elements(rule, door("d1", "D01"), wall))
    assert result.passed is True


def test_values_compare_exactly():
    rule = unique()
    result = rule.check(by_elements(rule, door("d1", "D01"), door("d2", "d01"),
                                    door("d3", "D01 ")))
    assert result.passed is True


def test_the_message_names_a_few_values():
    rule = unique()
    doors = [door(f"d{i}{j}", f"V{i}") for i in range(7) for j in range(2)]
    result = rule.check(by_elements(rule, *doors))
    assert "7 repeated value(s)" in result.message
    assert "'V0' (2), 'V1' (2), 'V2' (2), 'V3' (2), 'V4' (2), ..." in result.message
    assert "'V5'" not in result.message


def test_an_unread_value_does_not_count_as_passing():
    rule = unique()
    unread = door("d9", None, not_read={ID: "because"})
    result = rule.check(by_elements(rule, door("d1", "D01"), unread))
    assert result.skipped is True and result.passed is False
    assert result.skip_reason == f"'{ID}' could not be read on 1 element(s): because"


def test_a_duplicate_stands_beside_an_unread_value():
    rule = unique()
    unread = door("d9", None, not_read={ID: "because"})
    result = rule.check(by_elements(rule, door("d1", "D01"), door("d2", "D01"), unread))
    assert result.passed is False and result.failing_guids == ("d1", "d2")
    assert result.message.endswith("1 element(s) could not be read and were not checked")


def test_the_element_read_says_why_the_summary_was_not_used():
    rule = unique()
    snapshot = ModelSnapshot(elements=(door("d1", "D01"),),
                             value_reads={rule.value_query: "this Tapir has no summary"})
    assert rule.check(snapshot).via == "GetPropertyValuesOfElements: this Tapir has no summary"


def test_a_where_rule_reads_the_elements_and_says_so():
    rule = unique(applies_to={"element_type": "Door",
                              "where": [{"property": OTHER, "operator": "equal", "value": "A"}]})
    elements = (ElementInfo(guid="d1", element_type="Door", properties={ID: "X", OTHER: "A"}),
                ElementInfo(guid="d2", element_type="Door", properties={ID: "X", OTHER: "A"}),
                ElementInfo(guid="d3", element_type="Door", properties={ID: "X", OTHER: "B"}))
    result = rule.check(ModelSnapshot(elements=elements))
    assert result.failing_guids == ("d1", "d2")
    assert result.via.startswith("GetPropertyValuesOfElements: ")
    assert "where" in result.via


def test_without_an_answer_to_its_query_it_skips():
    # A vacuous pass on a snapshot that never asked would be a false pass.
    result = unique().check(ModelSnapshot(elements=(door("d1", "D01"), door("d2", "D01"))))
    assert result.skipped is True and result.passed is False


# ---------- value-pattern, element by element ----------

def test_the_pattern_must_match_the_whole_value():
    rule = pattern()
    result = rule.check(by_elements(rule, door("d1", "D01"), door("d2", "XD01"),
                                    door("d3", "D012"), door("d4", "D99")))
    # Failing elements go by value, most elements first, as the message names them.
    assert result.failing_guids == ("d3", "d2")
    assert result.message.startswith(
        f"2 element(s) whose '{ID}' does not match 'D\\d{{2}}'")
    assert "'D012' (1), 'XD01' (1)" in result.message


def test_a_blank_value_fails_unless_allowed():
    elements = (door("d1", "D01"), door("d2", ""), door("d3", None))
    strict = pattern()
    result = strict.check(by_elements(strict, *elements))
    assert result.failing_guids == ("d2", "d3")
    assert "2 of them blank" in result.message
    lenient = pattern(allow_blank=True)
    assert lenient.check(by_elements(lenient, *elements)).passed is True


def test_an_unread_value_does_not_pass_the_pattern():
    rule = pattern()
    unread = door("d9", None, not_read={ID: "because"})
    result = rule.check(by_elements(rule, door("d1", "D01"), unread))
    assert result.skipped is True


# ---------- the summary's answer ----------

def test_the_summary_answer_is_judged_the_same_way():
    rule = unique()
    read = ValueRead(values={"d1": "D01", "d2": "D01"})
    result = rule.check(ModelSnapshot(value_reads={rule.value_query: read}))
    assert result.failing_guids == ("d1", "d2")
    assert result.via == "GetPropertyValueSummary"


def test_the_pattern_query_lists_what_does_not_match_and_the_blanks():
    query = ValueQuery(ID, "Door", pattern=r"D\d{2}")
    assert query.lists("XD01") and not query.lists("D01")
    assert query.lists_blanks
    assert not ValueQuery(ID, "Door", pattern="x", allow_blank=True).lists_blanks
    assert ValueQuery(ID).lists("anything") and not ValueQuery(ID).lists_blanks


# ---------- what the verdict shows ----------

def test_verdicts_mode_leaves_the_values_out():
    rule = unique()
    verdict = run_rules([rule], by_elements(rule, door("d1", "SECRET-1"),
                                            door("d2", "SECRET-1")))
    full = json.dumps(verdict.to_dict())
    bare = json.dumps(verdict.to_dict(model_data=False))
    assert "SECRET-1" in full
    assert "SECRET-1" not in bare
    [result] = verdict.to_dict(model_data=False)["results"]
    assert result["message"] == f"2 element(s) share 1 repeated value(s) of '{ID}'"
    assert result["guids"] == ["d1", "d2"]
    assert result["via"].startswith("GetPropertyValuesOfElements")


def test_verdicts_mode_keeps_the_unread_count():
    rule = unique()
    unread = door("d9", None, not_read={ID: "because"})
    verdict = run_rules([rule], by_elements(rule, door("d1", "S"), door("d2", "S"), unread))
    [result] = verdict.to_dict(model_data=False)["results"]
    assert "'S'" not in result["message"]
    assert result["message"].endswith("1 element(s) could not be read and were not checked")


# ---------- through build_snapshot ----------

class Model:
    """A plan of doors and walls with an Element ID each: a string, '' for a blank one,
    None where the property is not available. GetPropertyValueSummary and
    GetElementsByCriteria answer from it as Tapir 2.2.0 does."""

    def __init__(self, elements, *, value_type="string", missing=(), criteria_extra=()):
        self.elements = dict(elements)
        self.value_type = value_type
        self.missing = set(missing)
        self.criteria_extra = list(criteria_extra)

    def conn(self):
        official = {
            "API.GetProductInfo": {"version": 29, "buildNumber": 5101, "languageCode": "INT"},
            "API.IsAddOnCommandAvailable": lambda p: {
                "available": p["addOnCommandId"]["commandName"] not in self.missing},
            "API.GetAllElements": self._all,
            "API.GetTypesOfElements": lambda p: {"typesOfElements": [
                {"typeOfElement": {"elementId": e["elementId"],
                                   "elementType": self.elements[e["elementId"]["guid"]][0]}}
                for e in p["elements"]]},
            "API.GetPropertyIds": lambda p: {"properties": [
                {"propertyId": {"guid": {ID: PID, OTHER: OTHER_PID}.get(
                    x.get("nonLocalizedName") or "/".join(x.get("localizedName", [])),
                    LAYER_PID)}}
                for x in p["properties"]]},
            "API.GetPropertyValuesOfElements": self._values,
            "API.GetDetailsOfProperties": lambda p: {"propertyDefinitions": [
                {"propertyDefinition": {"propertyId": x["propertyId"], "name": "Element ID",
                                        "group": {"name": "General"}, "description": "",
                                        "isEditable": True, "type": self.value_type}}
                for x in p["properties"]]},
        }
        tapir = {
            "GetAddOnVersion": {"version": definitions_version()},
            "GetAllElements": self._all,
            SUMMARY: self._summary,
            CRITERIA: self._criteria,
            MODEL_SUMMARY: lambda p: {"elementCount": len(self._scope(
                (p.get("filter") or {}).get("types")))},
        }
        self.core = FakeCore(official=official, tapir=tapir)
        return ArchicadConnection(19723, core=self.core)

    def calls(self, command):
        return [p for c, p in self.core.calls if c == command]

    @staticmethod
    def _listing(guids):
        return [{"elementId": {"guid": g}} for g in guids]

    def _all(self, p):
        return {"elements": self._listing(self.elements)}

    def _values(self, p):
        rows = []
        for e in p["elements"]:
            value = self.elements[e["elementId"]["guid"]][1]
            row = []
            for prop in p["properties"]:
                if prop["propertyId"]["guid"] != PID:
                    row.append({"propertyValue": {"type": "string", "status": "userUndefined"}})
                elif value is None:
                    row.append({"error": {"code": 1, "message": "Property not available"}})
                elif value == "":
                    row.append({"propertyValue": {"type": "string", "status": "userUndefined"}})
                else:
                    row.append({"propertyValue": {"type": "string", "status": "normal",
                                                  "value": value}})
            rows.append({"propertyValues": row})
        return {"propertyValuesForElements": rows}

    def _scope(self, types):
        return [g for g, (t, _) in self.elements.items() if not types or t in types]

    def _summary(self, p):
        scope = self._scope((p.get("filter") or {}).get("types"))
        samples = p.get("samplesPerValue", 3)
        groups: dict[str, list[str]] = {}
        for g in scope:
            value = self.elements[g][1]
            if value:
                groups.setdefault(value, []).append(g)
        listed = sorted(((v, gs) for v, gs in groups.items() if len(gs) >= p.get("minCount", 1)),
                        key=lambda item: -len(item[1]))
        limit = p.get("maxValues", 50)
        blank = [g for g in scope if self.elements[g][1] == ""]
        return {"propertyValueSummaries": [{
            "propertyId": p["properties"][0]["propertyId"],
            "elementCount": len(scope),
            "notAvailableCount": sum(1 for g in scope if self.elements[g][1] is None),
            "blank": {"count": len(blank), "sampleElements": self._listing(blank[:samples])},
            "distinctValueCount": len(groups),
            "values": [{"value": v, "count": len(gs), "sampleElements": self._listing(gs[:samples])}
                       for v, gs in listed[:limit]],
            "valuesTruncated": len(listed) > limit}]}

    def _criteria(self, p):
        [criterion] = p["propertyCriteria"]
        assert criterion["propertyId"] == {"guid": PID}
        scope = self._scope(p.get("types"))
        if criterion["operator"] == "equals":
            wanted = criterion["value"].casefold()
            found = [g for g in scope if (self.elements[g][1] or "").casefold() == wanted]
        else:
            assert criterion["operator"] == "isNotAvailable"
            found = [g for g in scope if self.elements[g][1] is None]
        found += self.criteria_extra
        return {"count": len(found), "elements": self._listing(found)}


def _install_summary_error(model):
    """Archicad refuses the summary: the transport raises a Tapir error."""
    def refuse(p):
        raise TapirCommandError(message="The property does not exist", code=1)
    model.core.tapir_responses[SUMMARY] = refuse


def snapshot_for(model, rules, conn=None):
    conn = conn or model.conn()
    return build_snapshot(conn, data_needs(rules), property_needs(rules),
                          element_types=element_type_scope(rules),
                          value_queries=value_queries(rules))


def run(model, rule):
    return rule.check(snapshot_for(model, [rule]))


def plan(**extra):
    """Doors with every kind of value, 25 of them sharing one (past the 20 samples), and
    walls that share the doors' values."""
    elements = {
        "d01": ("Door", "A"), "d02": ("Door", "A"),            # a pair
        "d03": ("Door", "B"),                                   # unique
        "d04": ("Door", ""), "d05": ("Door", ""),               # blanks
        "d06": ("Door", None),                                  # not available
        "d07": ("Door", "bad id"),
        "w01": ("Wall", "B"), "w02": ("Wall", "bad id"),        # another type
    }
    elements.update({f"m{i:02d}": ("Door", "MANY") for i in range(25)})  # past the samples
    elements.update(extra)
    return elements


def test_the_summary_answers_and_no_property_is_read():
    model = Model(plan())
    result = run(model, unique())
    assert model.calls(ELEMENT_READ) == []
    assert result.via == "GetPropertyValueSummary"
    assert set(result.failing_guids) == {"d01", "d02"} | {f"m{i:02d}" for i in range(25)}


def test_the_summary_is_asked_for_the_repeated_values_of_the_type():
    model = Model(plan())
    run(model, unique())
    [asked] = model.calls(SUMMARY)
    assert asked == {"properties": [{"propertyId": {"guid": PID}}], "filter": {"types": ["Door"]},
                     "minCount": 2, "maxValues": 1000, "samplesPerValue": 20}


def test_a_pattern_asks_for_every_value_of_every_type():
    model = Model(plan())
    rule = ValuePatternRule.from_config({"id": "p", "type": "value-pattern", "property": ID,
                                         "pattern": "x"})
    run(model, rule)
    [asked] = model.calls(SUMMARY)
    assert "filter" not in asked
    assert asked["minCount"] == 1 and asked["maxValues"] == 1000


def test_the_summary_is_held_to_the_property_read_ceiling(monkeypatch):
    # The summary reads every element of the type inside Archicad, as the element read
    # does; past the ceiling neither is sent, and the rule is refused as before.
    monkeypatch.setattr(extract, "MAX_PROPERTY_FETCH_ELEMENTS", 2)
    model = Model({"d01": ("Door", "A"), "d02": ("Door", "A"), "d03": ("Door", "B")})
    with pytest.raises(PropertyFetchTooWideError):
        run(model, unique())
    assert model.calls(SUMMARY) == [] and model.calls(ELEMENT_READ) == []


def test_the_scope_is_counted_before_the_summary():
    model = Model(plan())
    run(model, unique())
    assert model.calls(MODEL_SUMMARY) == [{"filter": {"types": ["Door"]}}]


def test_without_a_count_the_summary_is_not_used():
    model = Model({"d01": ("Door", "A"), "d02": ("Door", "A")}, missing=[MODEL_SUMMARY])
    result = run(model, unique())
    assert result.failing_guids == ("d01", "d02")
    assert model.calls(SUMMARY) == [] and "GetPropertyValuesOfElements" in result.via


def test_a_value_past_the_samples_is_listed_by_criteria():
    model = Model(plan())
    run(model, unique())
    assert model.calls(CRITERIA) == [{"types": ["Door"], "propertyCriteria": [
        {"propertyId": {"guid": PID}, "operator": "equals", "value": "MANY"}]}]


def test_unique_value_never_asks_for_blanks_or_unavailable_ones():
    model = Model({"d01": ("Door", ""), "d02": ("Door", None), "d03": ("Door", "A")})
    assert run(model, unique()).passed is True
    assert model.calls(CRITERIA) == []


def test_a_pattern_lists_the_unavailable_ones_by_criteria():
    model = Model({"d01": ("Door", None), "d02": ("Door", "D01")})
    result = run(model, pattern())
    assert result.failing_guids == ("d01",)
    assert model.calls(CRITERIA) == [{"types": ["Door"], "propertyCriteria": [
        {"propertyId": {"guid": PID}, "operator": "isNotAvailable"}]}]


def test_a_matching_value_past_the_samples_is_not_listed():
    model = Model({f"m{i:02d}": ("Door", "D01") for i in range(25)})
    assert run(model, pattern()).passed is True
    assert model.calls(CRITERIA) == []


SCENARIOS = [
    pytest.param({}, id="summary"),
    pytest.param({"missing": [SUMMARY]}, id="tapir-without-the-summary"),
    pytest.param({"value_type": "integer"}, id="not-text"),
    pytest.param({"criteria_extra": ["x99"]}, id="criteria-disagrees"),
]


@pytest.mark.parametrize("make_rule", [
    unique, pattern, lambda: pattern(allow_blank=True),
    lambda: UniqueValueRule.from_config({"id": "u", "type": "unique-value", "property": ID}),
    lambda: ValuePatternRule.from_config({"id": "p", "type": "value-pattern", "property": ID,
                                          "pattern": "[A-Z]+"}),
], ids=["unique", "pattern", "pattern-allow-blank", "unique-all-types", "pattern-all-types"])
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_the_result_is_the_same_either_way(make_rule, scenario):
    rule = make_rule()
    reference = run(Model(plan(), missing=[SUMMARY]), rule)
    result = run(Model(plan(), **scenario), rule)
    assert dataclasses.replace(result, via=None) == dataclasses.replace(reference, via=None)
    assert reference.via.startswith("GetPropertyValuesOfElements: ")
    assert (result.via == "GetPropertyValueSummary") == (scenario == {})
    assert result.failing_guids and not result.passed


@pytest.mark.parametrize("scenario, reason", [
    ({"missing": [SUMMARY]}, "this Tapir has no GetPropertyValueSummary (2.2.0 or newer)"),
    ({"value_type": "integer"}, "values are not text"),
    ({"criteria_extra": ["x99"]}, "GetElementsByCriteria"),
])
def test_the_result_says_why_the_summary_was_not_used(scenario, reason):
    model = Model(plan(), **scenario)
    result = run(model, unique())
    assert result.via.startswith("GetPropertyValuesOfElements: ")
    assert reason in result.via
    assert model.calls(ELEMENT_READ)


def test_a_refused_summary_falls_back_to_the_element_read():
    model = Model(plan())
    conn = model.conn()
    _install_summary_error(model)
    rule = unique()
    result = rule.check(snapshot_for(model, [rule], conn))
    assert "Archicad refused it (The property does not exist)" in result.via
    assert set(result.failing_guids) == {"d01", "d02"} | {f"m{i:02d}" for i in range(25)}


def test_a_truncated_list_falls_back(monkeypatch):
    monkeypatch.setattr(value_summary, "MAX_VALUES", 1)
    model = Model(plan())
    rule = pattern()
    result = run(model, rule)
    assert "only part of the values" in result.via
    assert result == dataclasses.replace(run(Model(plan(), missing=[SUMMARY]), rule),
                                         via=result.via)


def test_more_blanks_than_samples_fall_back(monkeypatch):
    monkeypatch.setattr(value_summary, "SAMPLES", 1)
    model = Model({"d01": ("Door", ""), "d02": ("Door", ""), "d03": ("Door", "D01")})
    result = run(model, pattern())
    assert "blank" in result.via
    assert result.failing_guids == ("d01", "d02")


def test_the_fallback_reads_only_the_rules_type():
    model = Model(plan(), missing=[SUMMARY])
    run(model, unique())
    read = {e["elementId"]["guid"] for p in model.calls(ELEMENT_READ) for e in p["elements"]}
    assert read == {g for g, (t, _) in plan().items() if t == "Door"}
    assert {"propertyId": {"guid": PID}} in model.calls(ELEMENT_READ)[0]["properties"]


def test_the_fallback_widens_another_rules_read():
    wall_rule = unique(applies_to={"element_type": "Wall", "where": [
        {"property": OTHER, "operator": "has_no_value"}]})
    model = Model(plan(), missing=[SUMMARY])
    snapshot = snapshot_for(model, [unique(), wall_rule])
    assert {e.element_type for e in snapshot.elements} == {"Door", "Wall"}
    assert set(unique().check(snapshot).failing_guids) == (
        {"d01", "d02"} | {f"m{i:02d}" for i in range(25)})


def test_an_all_types_fallback_reads_every_element():
    model = Model(plan(), missing=[SUMMARY])
    rule = UniqueValueRule.from_config({"id": "u", "type": "unique-value", "property": ID})
    result = run(model, rule)
    read = {e["elementId"]["guid"] for p in model.calls(ELEMENT_READ) for e in p["elements"]}
    assert read == set(plan())
    assert {"w01", "d03", "w02", "d07"} <= set(result.failing_guids)


def test_a_where_rule_never_asks_for_the_summary():
    model = Model(plan())
    rule = unique(applies_to={"element_type": "Door",
                              "where": [{"property": OTHER, "operator": "has_no_value"}]})
    result = run(model, rule)
    assert model.calls(SUMMARY) == []
    assert set(result.failing_guids) == {"d01", "d02"} | {f"m{i:02d}" for i in range(25)}


def test_two_rules_on_one_query_ask_once():
    model = Model(plan())
    first, second = unique(), unique(id="again")
    snapshot = snapshot_for(model, [first, second])
    assert len(model.calls(SUMMARY)) == 1
    assert first.check(snapshot).failing_guids == second.check(snapshot).failing_guids


# ---------- through the tools ----------

RULES = """
- id: door-ids-unique
  type: unique-value
  property: General_ElementID
  applies_to: { element_type: Door }
"""


async def _tool(monkeypatch, tmp_path, mode, tool, args):
    (tmp_path / "rules.yaml").write_text(RULES, encoding="utf-8")
    model = Model(plan())
    conn = model.conn()
    monkeypatch.setattr(server_mod, "get_connection", lambda port: conn)
    async with Client(build_server(mode=mode, rules_dir=tmp_path)) as client:
        result = await client.call_tool(tool, args)
    return json.loads(result.content[0].text)


@pytest.mark.parametrize("tool, args", [("run_rule", {"rule_id": "door-ids-unique"}),
                                        ("audit_delivery_readiness", {})])
async def test_full_mode_names_the_values_and_the_read(monkeypatch, tmp_path, tool, args):
    out = await _tool(monkeypatch, tmp_path, "full", tool, args)
    [result] = out["results"]
    assert "'MANY' (25), 'A' (2)" in result["message"]
    assert result["via"] == "GetPropertyValueSummary"
    assert result["failures"] == 27


@pytest.mark.parametrize("tool, args", [("run_rule", {"rule_id": "door-ids-unique"}),
                                        ("audit_delivery_readiness", {})])
async def test_verdicts_mode_names_no_value(monkeypatch, tmp_path, tool, args):
    out = await _tool(monkeypatch, tmp_path, "verdicts", tool, args)
    assert "MANY" not in json.dumps(out)
    [result] = out["results"]
    assert result["failures"] == 27 and len(result["guids"]) == 27
