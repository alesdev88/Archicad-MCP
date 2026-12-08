"""find_elements: what gets read, in which order, and what gets skipped.

The fixture project (tests/fixtures/api_replays.py) has two walls and one
zone; w-1 has a Fire Rating and is classified Wall, w-2 is unclassified, and
the zone is classified Zone. The user properties are available (by
classification) on Wall only, which is the live availability shape.
"""
import pytest
from multiconn_archicad.errors import TapirCommandError

from archicad_mcp import extract
from archicad_mcp.connection import ArchicadConnection
from archicad_mcp.core.query import find_elements
from tests.conftest import FakeCore
from tests.fixtures import api_replays
from tests.test_property_fallback import (
    _OFFICIAL_ROWS, _REFUSED_DEFINITION, _fake, _tapir_answer,
)


def make_conn(tapir=True, **official_overrides):
    official = dict(api_replays.OFFICIAL)
    official.update(official_overrides)
    if not tapir:
        official["API.IsAddOnCommandAvailable"] = {"available": False}
    return ArchicadConnection(19723, core=FakeCore(
        official=official, tapir=api_replays.TAPIR if tapir else {}))


def calls(conn, name):
    return [p for c, p in conn._core.calls if c == name]


def prop(property, operator, value=None):
    d = {"property": property, "operator": operator}
    if value is not None:
        d["value"] = value
    return d


# ---------- shapes ----------

def test_result_shape_and_type_counts():
    payload = find_elements(make_conn(), [{"element_types": ["Wall", "Zone"]}])
    assert payload["count"] == 3
    assert payload["by_type"] == {"Wall": 2, "Zone": 1}
    assert payload["candidates"] == 3
    assert payload["property_reads"] == 0
    assert payload["coverage"] == "whole-plan"


def test_groups_union_and_element_types_is_not():
    payload = find_elements(make_conn(), [
        {"element_types": ["Zone"]},
        {"element_types": ["Zone"], "element_types_operator": "is_not",
         "comparisons": [prop("OFFICE/Fire Rating", "has_value")]},
    ])
    assert set(payload["guids"]) == {"z-1", "w-1"}


# ---------- property comparisons ----------

def test_property_equal_and_has_no_value():
    conn = make_conn()
    payload = find_elements(conn, [{"element_types": ["Wall"], "comparisons": [
        prop("OFFICE/Fire Rating", "equal", "ei60")]}])
    assert payload["guids"] == ["w-1"]
    payload = find_elements(conn, [{"element_types": ["Wall"], "comparisons": [
        prop("OFFICE/Fire Rating", "has_no_value")]}])
    assert payload["guids"] == ["w-2"]


def test_or_group():
    payload = find_elements(make_conn(), [{"element_types": ["Wall"], "logical_operator": "or",
                                           "comparisons": [
        prop("OFFICE/Fire Rating", "equal", "EI60"),
        prop("ModelView_LayerName", "equal", "Sketch")]}])
    assert set(payload["guids"]) == {"w-1", "w-2"}


def test_property_reads_are_scoped_to_the_group_candidates():
    conn = make_conn()
    find_elements(conn, [{"element_types": ["Wall"], "comparisons": [
        prop("ModelView_LayerName", "has_value")]}])
    reads = calls(conn, "API.GetPropertyValuesOfElements")
    assert len(reads) == 1
    assert {e["elementId"]["guid"] for e in reads[0]["elements"]} == {"w-1", "w-2"}


# ---------- availability pre-check ----------

def test_unavailable_pairs_are_answered_without_a_read():
    """OFFICE/Fire Rating is available on Wall-classified elements only. The
    unclassified wall and the zone must never be sent to
    GetPropertyValuesOfElements for it; only w-1 is read."""
    conn = make_conn()
    payload = find_elements(conn, [{"element_types": ["Wall", "Zone"], "comparisons": [
        prop("OFFICE/Fire Rating", "not_available")]}])
    assert set(payload["guids"]) == {"w-2", "z-1"}
    assert payload["skipped_not_available"] == 2
    reads = calls(conn, "API.GetPropertyValuesOfElements")
    assert [[e["elementId"]["guid"] for e in r["elements"]] for r in reads] == [["w-1"]]
    assert payload["property_reads"] == 1


def test_builtins_have_no_availability_pre_check_and_are_read():
    conn = make_conn()
    payload = find_elements(conn, [{"element_types": ["Wall", "Zone"], "comparisons": [
        prop("ModelView_LayerName", "has_value")]}])
    assert payload["count"] == 3
    assert "skipped_not_available" not in payload


def test_partial_availability_splits_the_read_by_property_set():
    """An element that can take some of the requested properties but not all
    is read for the ones it can take, in its own request."""
    conn = make_conn()
    find_elements(conn, [{"element_types": ["Wall", "Zone"], "logical_operator": "or",
                          "comparisons": [prop("OFFICE/Fire Rating", "has_value"),
                                          prop("ModelView_LayerName", "equal", "A-ZONE")]}])
    reads = calls(conn, "API.GetPropertyValuesOfElements")
    requested = {(tuple(e["elementId"]["guid"] for e in r["elements"]),
                  len(r["properties"])) for r in reads}
    assert (("w-1",), 2) in requested          # classified wall: both
    assert (("w-2", "z-1"), 1) in requested    # the rest: layer only


# ---------- cheap comparisons narrow before the read ----------

def test_story_narrows_an_and_group_before_the_property_read():
    conn = make_conn()
    payload = find_elements(conn, [{"element_types": ["Wall"], "comparisons": [
        prop("story", "equal", 1), prop("ModelView_LayerName", "has_value")]}])
    assert payload["guids"] == ["w-2"]
    reads = calls(conn, "API.GetPropertyValuesOfElements")
    assert [e["elementId"]["guid"] for e in reads[0]["elements"]] == ["w-2"]


def test_story_ordering():
    payload = find_elements(make_conn(), [{"element_types": ["Wall", "Zone"], "comparisons": [
        prop("story", "greater_or_equal", 1)]}])
    assert payload["guids"] == ["w-2"]


def _filtering_conn():
    """Tapir 1.7.3: FilterElements takes floorIndices (#917)."""
    floors = {"w-1": 0, "w-2": 1, "z-1": 0}
    tapir = dict(api_replays.TAPIR)
    tapir["GetAddOnVersion"] = {"version": "1.7.3"}
    tapir["GetStories"] = {"stories": [{"index": 0, "level": 0.0}, {"index": 1, "level": 3.0}]}
    tapir["FilterElements"] = lambda p: {"elements": [
        {"elementId": {"guid": e["elementId"]["guid"].upper()}} for e in p["elements"]
        if floors[e["elementId"]["guid"]] in p["floorIndices"]]}
    return ArchicadConnection(19723, core=FakeCore(official=dict(api_replays.OFFICIAL),
                                                   tapir=tapir))


def test_story_on_tapir_1_7_3_filters_per_story_without_reading_details():
    conn = _filtering_conn()
    payload = find_elements(conn, [{"element_types": ["Wall", "Zone"], "comparisons": [
        prop("story", "greater_or_equal", 1)]}])
    assert payload["guids"] == ["w-2"]
    assert calls(conn, "GetDetailsOfElements") == []
    assert [p["floorIndices"] for p in calls(conn, "FilterElements")] == [[0], [1]]


def test_story_on_tapir_1_7_3_is_not_held_to_the_property_read_limit(monkeypatch):
    monkeypatch.setattr(extract, "MAX_PROPERTY_FETCH_ELEMENTS", 1)
    payload = find_elements(_filtering_conn(), [{"element_types": ["Wall"], "comparisons": [
        prop("story", "equal", 0)]}])
    assert payload["guids"] == ["w-1"]


def test_story_without_tapir_matches_nothing_and_says_why():
    payload = find_elements(make_conn(tapir=False), [{"element_types": ["Wall"], "comparisons": [
        prop("story", "equal", 0)]}])
    assert payload["count"] == 0
    assert any("Tapir" in n for n in payload["notes"])


def test_classification_branch_tests_use_the_tree():
    conn = make_conn()
    system = "classification:ARCHICAD Classification"
    in_building = find_elements(conn, [{"element_types": ["Wall", "Zone"], "comparisons": [
        prop(system, "is_in_branch_of", "Building")]}])
    assert in_building["guids"] == ["w-1"]
    direct = find_elements(conn, [{"element_types": ["Wall", "Zone"], "comparisons": [
        prop(system, "is_direct_child_of", "c-building")]}])
    assert direct["guids"] == ["w-1"]
    unclassified = find_elements(conn, [{"element_types": ["Wall", "Zone"], "comparisons": [
        prop(system, "has_no_value")]}])
    assert unclassified["guids"] == ["w-2"]
    equal = find_elements(conn, [{"element_types": ["Wall", "Zone"], "comparisons": [
        prop(system, "equal", "zone")]}])
    assert equal["guids"] == ["z-1"]
    assert calls(conn, "API.GetPropertyValuesOfElements") == []


def test_unknown_classification_system_is_reported():
    payload = find_elements(make_conn(), [{"element_types": ["Wall"], "comparisons": [
        prop("classification:Uniclass", "has_value")]}])
    assert payload["count"] == 0
    assert any("Uniclass" in n for n in payload["notes"])


# ---------- addresses ----------

def test_unresolved_property_is_reported_and_treated_as_not_available():
    conn = make_conn(**{"API.GetPropertyIds": lambda p: {"properties": [
        {"error": {"code": 1, "message": "not found"}} for _ in p["properties"]]}})
    payload = find_elements(conn, [{"element_types": ["Wall"], "comparisons": [
        prop("NoSuch/Property", "not_available")]}])
    assert payload["count"] == 2
    assert any("did not resolve" in n for n in payload["notes"])
    assert calls(conn, "API.GetPropertyValuesOfElements") == []


def test_a_property_guid_is_accepted_as_an_address():
    conn = make_conn()
    find_elements(conn, [{"element_types": ["Wall"], "comparisons": [
        prop("11111111-1111-1111-1111-111111111111", "has_value")]}])
    assert calls(conn, "API.GetPropertyIds") == []   # no lookup needed
    read = calls(conn, "API.GetPropertyValuesOfElements")[0]
    assert read["properties"] == [{"propertyId": {"guid": "11111111-1111-1111-1111-111111111111"}}]


# ---------- blast radius ----------

def test_the_element_ceiling_still_refuses_an_oversized_read(monkeypatch):
    monkeypatch.setattr(extract, "MAX_PROPERTY_FETCH_ELEMENTS", 0)
    with pytest.raises(extract.PropertyFetchTooWideError, match="find_elements"):
        find_elements(make_conn(), [{"element_types": ["Wall"], "comparisons": [
            prop("OFFICE/Fire Rating", "has_value")]}])


def test_malformed_groups_return_an_error_before_any_call():
    conn = make_conn()
    assert "error" in find_elements(conn, [])
    assert "error" in find_elements(conn, [{"comparisons": [prop("x", "equal")]}])
    assert conn._core.calls == []


# ---------- the Tapir fallback and not_read ----------

def _fallback_conn(elements, official_rows, version="2.0.0", values=_tapir_answer):
    """A project where the official read refuses what `official_rows` says and
    Tapir `version` lists `elements` ({type: [guid]}) and answers `values`."""
    core = _fake(official_rows=official_rows, version=version, values=values)
    core.official_responses["API.GetPropertyDefinitionAvailability"] = {
        "propertyDefinitionAvailabilityList": [
            {"propertyDefinitionAvailability": {"availableClassifications": []}}
            for _ in range(2)]}
    core.tapir_responses["GetElementsByType"] = lambda p: {"elements": [
        {"elementId": {"guid": g}} for g in elements.get(p["elementType"], [])]}
    return ArchicadConnection(19723, core=core)


def _locked(operator, value=None):
    return prop("General_Locked", operator, value)


def test_a_property_of_a_2d_element_is_read_through_tapir():
    conn = _fallback_conn({"Label": ["label-1"]}, {"label-1": _OFFICIAL_ROWS["label-1"]},
                          values=lambda p: {
                              "propertyValuesForElements": [{"propertyValues": [
                                  {"propertyValue": {"value": "False"}, "isAvailable": True}]}]})
    result = find_elements(conn, [{"element_types": ["Label"], "comparisons": [
        _locked("equal", False)]}])
    assert result["count"] == 1 and "not_read" not in result
    assert result["property_reads"] == 2  # one official, one through Tapir


def test_without_tapir_2_the_gap_is_reported_and_matches_nothing():
    conn = _fallback_conn({"Label": ["label-1"]}, {"label-1": _OFFICIAL_ROWS["label-1"]},
                          version="1.8.0")
    result = find_elements(conn, [{"element_types": ["Label"], "comparisons": [
        _locked("equal", False)]}])
    assert result["count"] == 0
    assert result["not_read"] == [{"reason": extract.NOT_READ_ELEMENT,
                                   "properties": ["General_Locked"], "cells": 1}]
    assert result["property_reads"] == 1


def test_not_available_does_not_match_a_cell_that_was_not_read():
    rows = {"w-1": {"propertyValues": [_REFUSED_DEFINITION]}}
    conn = _fallback_conn({"Wall": ["w-1"]}, rows, version="1.8.0")
    result = find_elements(conn, [{"element_types": ["Wall"], "comparisons": [
        _locked("not_available")]}])
    assert result["count"] == 0
    assert result["not_read"][0]["reason"] == extract.NOT_READ_DEFINITION


def test_an_or_group_is_still_decided_by_its_other_comparison():
    answered = {"propertyValue": {"type": "string", "status": "normal", "value": "A-WALL"}}
    rows = {"w-1": {"propertyValues": [_REFUSED_DEFINITION, answered]}}
    conn = _fallback_conn({"Wall": ["w-1"]}, rows, version="1.8.0")
    result = find_elements(conn, [{"element_types": ["Wall"], "logical_operator": "or",
                                   "comparisons": [_locked("not_available"),
                                                   prop("X/Layer", "equal", "A-WALL")]}])
    assert result["count"] == 1
    assert result["not_read"][0]["cells"] == 1


# ---------- Tapir 2.2.0's GetElementTable for the Element ID and the layer ----------

ELEMENT_ID = "General_ElementID"
LAYER = "ModelView_LayerName"
# The same values both ways: w-2 has an empty Element ID.
_IDS = {"w-1": "W-01", "w-2": "", "z-1": "Z-01"}
_TABLE = {g: {"ElementID": _IDS[g], "Layer": layer}
          for g, layer in (("w-1", "A-WALL"), ("w-2", "Sketch"), ("z-1", "A-ZONE"))}


def _element_table(values=_TABLE, page=None):
    """GetElementTable as Tapir 2.2.0 answers it: one row of strings per given
    element it knows, GUID upper case first, then the columns in the order
    asked; at most `limit` rows (and at most `page`, to force paging) from
    `offset`, and nextOffset only when more rows follow."""
    def answer(params):
        fields = [c["field"] for c in params["columns"]]
        rows = [[g.upper(), *(values[g][f] for f in fields)]
                for g in (e["elementId"]["guid"] for e in params["elements"]) if g in values]
        offset = params.get("offset", 0)
        limit = min(params.get("limit", 500), page or 5000)
        out = {"columns": ["guid", *fields], "rows": rows[offset:offset + limit],
               "totalRowCount": len(rows)}
        if offset + limit < len(rows):
            out["nextOffset"] = offset + limit
        return out
    return answer


def _official_values(params):
    """The fixture's official read, with the Element ID of _IDS as the
    official API answers a built-in string: normal, empty included."""
    response = api_replays.get_property_values(params)
    for el, row in zip(params["elements"], response["propertyValuesForElements"]):
        for i, p in enumerate(params["properties"]):
            if p["propertyId"]["guid"] == f"pid-{ELEMENT_ID}":
                row["propertyValues"][i] = {"propertyValue": {
                    "type": "string", "status": "normal",
                    "value": _IDS[el["elementId"]["guid"]]}}
    return response


def _table_conn(table=True, answer=None):
    """The fixture project; with `table`, Tapir has GetElementTable answering
    `answer` (the _TABLE values by default)."""
    official = dict(api_replays.OFFICIAL)
    official["API.GetPropertyValuesOfElements"] = _official_values
    official["API.IsAddOnCommandAvailable"] = lambda p: {
        "available": table or p["addOnCommandId"]["commandName"] != "GetElementTable"}
    tapir = dict(api_replays.TAPIR)
    if table:
        tapir["GetElementTable"] = answer or _element_table()
    return ArchicadConnection(19723, core=FakeCore(official=official, tapir=tapir))


def _property_read_names(conn):
    return [[p["propertyId"]["guid"] for p in r["properties"]]
            for r in calls(conn, "API.GetPropertyValuesOfElements")]


def test_element_id_and_layer_are_read_from_the_element_table():
    conn = _table_conn()
    result = find_elements(conn, [{"element_types": ["Wall", "Zone"], "comparisons": [
        prop(ELEMENT_ID, "ends_with", "01"), prop(LAYER, "starts_with", "a-")]}])
    assert result["guids"] == ["w-1", "z-1"]
    assert calls(conn, "API.GetPropertyValuesOfElements") == []
    assert calls(conn, "GetElementTable") == [{
        "columns": [{"field": "ElementID"}, {"field": "Layer"}],
        "elements": [{"elementId": {"guid": g}} for g in ("w-1", "w-2", "z-1")],
        "offset": 0, "limit": 3}]
    assert result["table_reads"] == 3
    assert result["property_reads"] == 0


_COMPARISONS = [
    (ELEMENT_ID, "equal", "w-01"), (ELEMENT_ID, "not_equal", "W-01"),
    (ELEMENT_ID, "equal", ""), (ELEMENT_ID, "not_equal", ""), (ELEMENT_ID, "equal", 1),
    (ELEMENT_ID, "contains", "-0"), (ELEMENT_ID, "does_not_contain", "W"),
    (ELEMENT_ID, "starts_with", "z"), (ELEMENT_ID, "ends_with", "1"),
    (ELEMENT_ID, "less", "X"), (ELEMENT_ID, "greater", "A"),
    (ELEMENT_ID, "less_or_equal", "W-01"), (ELEMENT_ID, "greater_or_equal", "W-01"),
    (ELEMENT_ID, "has_value", None), (ELEMENT_ID, "has_no_value", None),
    (LAYER, "equal", "sketch"), (LAYER, "not_equal", "A-WALL"),
    (LAYER, "starts_with", "A-"), (LAYER, "has_value", None), (LAYER, "has_no_value", None),
]
_STATUS = [(name, op, None) for name in (ELEMENT_ID, LAYER)
           for op in ("is_user_undefined", "is_not_user_undefined", "available", "not_available")]


@pytest.mark.parametrize("name,operator,value", _COMPARISONS + _STATUS)
def test_the_table_matches_what_the_property_read_matches(name, operator, value):
    """Every operator gives the same elements through the table as through
    the official read. The table's empty string cannot tell an empty value from
    a property that is not available, so the operators that test statuses keep
    the property read."""
    query = [{"element_types": ["Wall", "Zone"], "comparisons": [prop(name, operator, value)]}]
    with_table, without = _table_conn(), _table_conn(table=False)
    assert find_elements(with_table, query)["guids"] == find_elements(without, query)["guids"]
    status = (name, operator, value) in _STATUS
    assert bool(calls(with_table, "GetElementTable")) is not status
    assert _property_read_names(with_table) == ([[f"pid-{name}"]] if status else [])


def test_a_status_operator_keeps_only_its_own_property_on_the_property_read():
    conn = _table_conn()
    result = find_elements(conn, [{"element_types": ["Wall"], "comparisons": [
        prop(LAYER, "available"), prop(ELEMENT_ID, "equal", "W-01")]}])
    assert result["guids"] == ["w-1"]
    assert [c["columns"] for c in calls(conn, "GetElementTable")] == [[{"field": "ElementID"}]]
    assert _property_read_names(conn) == [[f"pid-{LAYER}"]]


def test_other_properties_stay_on_the_property_read():
    """The table reads only its field columns, never a propertyId column; the
    rest of the request goes to the property read as before, availability
    pre-check included."""
    conn = _table_conn()
    result = find_elements(conn, [{"element_types": ["Wall", "Zone"], "logical_operator": "or",
                                   "comparisons": [prop("OFFICE/Fire Rating", "equal", "EI60"),
                                                   prop(ELEMENT_ID, "equal", "Z-01")]}])
    assert set(result["guids"]) == {"w-1", "z-1"}
    table = calls(conn, "GetElementTable")
    assert all("field" in c for t in table for c in t["columns"])
    assert _property_read_names(conn) == [["pid-OFFICE/Fire Rating"]]
    assert [[e["elementId"]["guid"] for e in r["elements"]]
            for r in calls(conn, "API.GetPropertyValuesOfElements")] == [["w-1"]]
    assert result["skipped_not_available"] == 2
    assert result["property_reads"] == 1
    assert result["table_reads"] == 3


def test_the_table_is_read_in_property_chunks_and_paged(monkeypatch):
    monkeypatch.setattr(extract, "PROPERTY_FETCH_CHUNK", 2)
    conn = _table_conn(answer=_element_table(page=1))
    result = find_elements(conn, [{"element_types": ["Wall", "Zone"], "comparisons": [
        prop(LAYER, "has_value")]}])
    assert result["count"] == 3
    assert [([e["elementId"]["guid"] for e in c["elements"]], c["offset"], c["limit"])
            for c in calls(conn, "GetElementTable")] == [
        (["w-1", "w-2"], 0, 2), (["w-1", "w-2"], 1, 2), (["z-1"], 0, 1)]
    assert calls(conn, "API.GetPropertyValuesOfElements") == []
    assert result["table_reads"] == 3


def test_a_failed_table_call_falls_back_to_the_property_read():
    def refuse(params):
        raise TapirCommandError(message="Invalid parameters", code=-2130313112)
    conn = _table_conn(answer=refuse)
    result = find_elements(conn, [{"element_types": ["Wall"], "comparisons": [
        prop(LAYER, "equal", "Sketch")]}])
    assert result["guids"] == ["w-2"]
    assert _property_read_names(conn) == [[f"pid-{LAYER}"]]
    assert result["property_reads"] == 2
    assert result["table_reads"] == 2


@pytest.mark.parametrize("answer", [
    lambda p: {"columns": ["guid", "ElementID"], "rows": [["W-1", "W-01"]]},  # w-2 left out
    lambda p: {"columns": ["guid", "ElementID"], "rows": [["W-1", "W-01"], ["W-2"]]},  # short row
    lambda p: {"columns": ["guid", "ElementID"], "rows": [["W-1", "W-01"], ["W-2", None]]},
    lambda p: {"columns": ["guid", "ElementID"], "rows": [["W-1", "W-01"], ["W-9", "X"]]},
])
def test_an_element_the_table_does_not_answer_is_read_as_a_property(answer):
    conn = _table_conn(answer=answer)
    result = find_elements(conn, [{"element_types": ["Wall"], "comparisons": [
        prop(ELEMENT_ID, "has_no_value")]}])
    assert result["guids"] == ["w-2"]
    assert [[e["elementId"]["guid"] for e in r["elements"]]
            for r in calls(conn, "API.GetPropertyValuesOfElements")] == [["w-2"]]


@pytest.mark.parametrize("answer", [
    lambda p: {"columns": ["guid", "Layer"], "rows": [["W-1", "A-WALL"], ["W-2", "Sketch"]]},
    lambda p: {"rows": "not a table"},
    lambda p: ["not", "a", "dict"],
])
def test_an_answer_that_is_not_the_asked_table_is_not_used(answer):
    conn = _table_conn(answer=answer)
    result = find_elements(conn, [{"element_types": ["Wall"], "comparisons": [
        prop(ELEMENT_ID, "equal", "W-01")]}])
    assert result["guids"] == ["w-1"]
    assert _property_read_names(conn) == [[f"pid-{ELEMENT_ID}"]]


def test_without_the_command_the_property_read_is_unchanged():
    conn = _table_conn(table=False)
    result = find_elements(conn, [{"element_types": ["Wall"], "comparisons": [
        prop(LAYER, "equal", "Sketch")]}])
    assert result["guids"] == ["w-2"]
    assert calls(conn, "GetElementTable") == []
    assert _property_read_names(conn) == [[f"pid-{LAYER}"]]
    assert "table_reads" not in result


def test_a_query_without_those_properties_does_not_ask_for_the_command():
    conn = _table_conn()
    find_elements(conn, [{"element_types": ["Wall"], "comparisons": [
        prop("OFFICE/Fire Rating", "has_value")]}])
    assert not any(p["addOnCommandId"]["commandName"] == "GetElementTable"
                   for p in calls(conn, "API.IsAddOnCommandAvailable"))


def test_a_property_guid_address_stays_on_the_property_read():
    conn = _table_conn()
    find_elements(conn, [{"element_types": ["Wall"], "comparisons": [
        prop("11111111-1111-1111-1111-111111111111", "has_value")]}])
    assert calls(conn, "GetElementTable") == []


def test_the_table_read_is_held_to_the_element_ceiling(monkeypatch):
    monkeypatch.setattr(extract, "MAX_PROPERTY_FETCH_ELEMENTS", 1)
    conn = _table_conn()
    with pytest.raises(extract.PropertyFetchTooWideError, match="find_elements"):
        find_elements(conn, [{"element_types": ["Wall"], "comparisons": [
            prop(LAYER, "has_value")]}])
    assert calls(conn, "GetElementTable") == []


def test_the_reads_left_after_the_table_are_not_merged_past_the_ceiling(monkeypatch):
    # Before the table the walls (Element ID and height) and the zone (height) were two
    # reads, each under the ceiling. What the table leaves of the walls' read must not
    # join the zone's into one read the ceiling refuses.
    monkeypatch.setattr(extract, "MAX_PROPERTY_FETCH_ELEMENTS", 2)
    conn = _table_conn()
    find_elements(conn, [
        {"element_types": ["Wall"], "comparisons": [
            prop(ELEMENT_ID, "has_value"), prop("General_Height", "has_value")]},
        {"element_types": ["Zone"], "comparisons": [prop("General_Height", "has_value")]}])
    reads = calls(conn, "API.GetPropertyValuesOfElements")
    assert sorted(len(r["elements"]) for r in reads) == [1, 2]
    assert len(calls(conn, "GetElementTable")) == 1
