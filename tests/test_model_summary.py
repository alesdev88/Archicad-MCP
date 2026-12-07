"""get_model_summary through Tapir's GetModelSummary (Tapir 2.2.0), and the
element-by-element count it falls back to without it."""

import json

import pytest
from fastmcp import Client
from multiconn_archicad.errors import TapirCommandError

import archicad_mcp.server as server_mod
from archicad_mcp.connection import ArchicadConnection
from archicad_mcp.core.model_summary import (
    COUNTED_BY_TAPIR,
    OWNED_OBJECTS_QUERY,
    model_summary,
)
from archicad_mcp.extract import SUB_ELEMENT_TYPES
from archicad_mcp.gateway.registry import build_registry
from archicad_mcp.server import build_server
from tests.conftest import FakeCore
from tests.fixtures import api_replays

LAYER_GUID = "6B9D8C1E-2F3A-4B5C-8D7E-9F0A1B2C3D4E"

# GetModelSummary with {} on MCP-Test, 07.12.2026 (Archicad 29, Tapir 2.2.0).
LIVE = {"elementCount": 8,
        "byType": [{"elementType": "Wall", "count": 3},
                   {"elementType": "Beam", "count": 1},
                   {"elementType": "BeamSegment", "count": 1},
                   {"elementType": "Column", "count": 1},
                   {"elementType": "ColumnSegment", "count": 1},
                   {"elementType": "Window", "count": 1}],
        "byStory": [{"floorIndex": 0, "count": 8, "storyName": "Ground Floor"}],
        "byLayer": [{"attributeId": {"guid": LAYER_GUID}, "name": "Structural - Bearing",
                     "count": 8}],
        "byRenovationStatus": [{"renovationStatus": "Existing", "count": 8}]}


def _objects(count):
    """What the owned-objects query answers: the Objects, owned ones included."""
    return {"elementCount": count,
            "byType": [{"elementType": "Object", "count": count}] if count else [],
            "byStory": [], "byLayer": [], "byRenovationStatus": []}


def summary_core(answer=LIVE, objects=None, available=True):
    """A Tapir that answers GetModelSummary with `answer` for {} and with
    `objects` (or the same Objects as `answer`) for the owned-objects query."""
    def summary(p):
        if p == {}:
            return answer
        if p == OWNED_OBJECTS_QUERY:
            if isinstance(objects, Exception):
                raise objects
            placed = next((t["count"] for t in answer["byType"]
                           if t["elementType"] == "Object"), 0)
            return _objects(placed if objects is None else objects)
        raise AssertionError(f"unexpected GetModelSummary parameters {p}")

    official = dict(api_replays.OFFICIAL)
    official["API.IsAddOnCommandAvailable"] = lambda p: {
        "available": available or p["addOnCommandId"]["commandName"] != "GetModelSummary"}
    tapir = dict(api_replays.TAPIR)
    tapir["GetModelSummary"] = summary
    return FakeCore(official=official, tapir=tapir)


def conn_of(core):
    return ArchicadConnection(19723, core=core)


def sent(core, command):
    return [p for c, p in core.calls if c == command]


# ---------- with GetModelSummary ----------

def test_one_call_counts_elements_and_their_parts_apart():
    core = summary_core()
    result = model_summary(conn_of(core))
    assert result["element_count"] == 8
    assert result["by_type"] == {"Wall": 3, "Beam": 1, "Column": 1, "Window": 1}
    assert result["parts"] == {"BeamSegment": 1, "ColumnSegment": 1}
    assert result["coverage"] == "whole-plan"
    assert result["counted_by"] == COUNTED_BY_TAPIR == "Tapir GetModelSummary"
    assert "2D" in result["note"] and "parts" in result["note"]
    assert sent(core, "GetModelSummary")[0] == {}
    # Nothing is listed, typed or read element by element.
    for command in ("GetAllElements", "API.GetAllElements", "API.GetTypesOfElements",
                    "GetDetailsOfElements", "API.GetPropertyValuesOfElements"):
        assert not sent(core, command), command


def test_without_the_flag_the_keys_stay_as_today():
    result = model_summary(conn_of(summary_core()))
    assert not {"by_layer", "by_story", "by_renovation_status"} & set(result)
    assert "owned_parts" not in result


def test_no_parts_key_without_sub_elements():
    answer = {**LIVE, "elementCount": 3, "byType": [{"elementType": "Wall", "count": 3}]}
    result = model_summary(conn_of(summary_core(answer)))
    assert result["by_type"] == {"Wall": 3}
    assert "parts" not in result


def test_layer_story_and_renovation_cost_no_property_read():
    core = summary_core()
    result = model_summary(conn_of(core), include_layer_story=True)
    assert result["by_layer"] == {"Structural - Bearing": 8}
    # The key the element-by-element count gives: the floor index as text.
    assert result["by_story"] == {"0": 8}
    assert result["by_renovation_status"] == {"Existing": 8}
    for command in ("API.GetPropertyValuesOfElements", "GetPropertyValuesOfElements",
                    "GetDetailsOfElements", "FilterElements", "GetStories"):
        assert not sent(core, command), command


def test_story_and_layer_entries_without_a_name_or_index_are_left_out():
    answer = {**LIVE,
              "byStory": [{"floorIndex": 0, "count": 5, "storyName": "Ground Floor"},
                          {"floorIndex": 1, "count": 2, "storyName": "Story 1"},
                          {"count": 1}],
              "byLayer": [{"attributeId": {"guid": LAYER_GUID}, "name": "A-WALL", "count": 7},
                          {"attributeId": {"guid": LAYER_GUID}, "name": "", "count": 1}]}
    result = model_summary(conn_of(summary_core(answer)), include_layer_story=True)
    assert result["by_story"] == {"0": 5, "1": 2}
    assert result["by_layer"] == {"A-WALL": 7}


def test_sub_element_types_are_tapir_element_types():
    schema = build_registry()["GetModelSummary"].input_schema
    known = set(schema["properties"]["filter"]["properties"]["types"]["items"]["enum"])
    assert SUB_ELEMENT_TYPES <= known
    assert {"BeamSegment", "ColumnSegment", "CurtainWallPanel", "CurtainWallFrame",
            "Tread", "Riser", "StairStructure", "RailingPost", "RailingBaluster",
            "RailingPanel", "RailingSegment", "RailingNode"} <= SUB_ELEMENT_TYPES
    assert not {"Wall", "Beam", "Column", "CurtainWall", "Stair", "Railing", "Object",
                "Opening", "Unknown"} & SUB_ELEMENT_TYPES


# ---------- GDL Objects owned by another element ----------

def _with_objects(placed):
    return {**LIVE, "elementCount": LIVE["elementCount"] + placed,
            "byType": LIVE["byType"] + [{"elementType": "Object", "count": placed}]}


def test_objects_owned_by_a_stair_are_counted_apart():
    """Tapir's listing leaves a stair's GDL parts out unless IncludeSubElemObjects is
    given (Tapir 1.7.3, #1471), so by_type's Object is what was placed as one and the
    owned ones are the difference."""
    core = summary_core(_with_objects(2), objects=5)
    result = model_summary(conn_of(core))
    assert result["by_type"]["Object"] == 2
    assert result["owned_parts"] == {"Object": 3}
    assert result["element_count"] == 10
    assert sent(core, "GetModelSummary") == [{}, OWNED_OBJECTS_QUERY]
    assert OWNED_OBJECTS_QUERY == {"filters": ["IncludeSubElemObjects"],
                                   "filter": {"types": ["Object"]}}


def test_owned_objects_are_found_with_no_placed_object():
    result = model_summary(conn_of(summary_core(objects=4)))
    assert "Object" not in result["by_type"]
    assert result["owned_parts"] == {"Object": 4}


def test_no_owned_parts_key_when_none_are_owned():
    result = model_summary(conn_of(summary_core(_with_objects(2))))
    assert result["by_type"]["Object"] == 2
    assert "owned_parts" not in result


def test_a_refused_owned_objects_query_leaves_the_summary_whole():
    refused = TapirCommandError(message="Invalid filter", code=-2130313112)
    core = summary_core(_with_objects(2), objects=refused)
    result = model_summary(conn_of(core))
    assert result["counted_by"] == COUNTED_BY_TAPIR
    assert result["by_type"]["Object"] == 2
    assert "owned_parts" not in result


# ---------- without GetModelSummary ----------

def test_without_the_command_it_counts_as_before():
    core = summary_core(available=False)
    result = model_summary(conn_of(core))
    assert result == {"element_count": 3, "by_type": {"Wall": 2, "Zone": 1},
                      "coverage": "whole-plan"}
    assert not sent(core, "GetModelSummary")


def test_without_the_command_layer_and_story_come_as_before():
    result = model_summary(conn_of(summary_core(available=False)), include_layer_story=True)
    assert result == {"element_count": 3, "by_type": {"Wall": 2, "Zone": 1},
                      "coverage": "whole-plan",
                      "by_layer": {"A-WALL": 1, "Sketch": 1, "A-ZONE": 1},
                      "by_story": {"0": 2, "1": 1}}


def test_without_tapir_it_counts_as_before():
    official = dict(api_replays.OFFICIAL)
    official["API.IsAddOnCommandAvailable"] = {"available": False}
    core = FakeCore(official=official, tapir={})
    result = model_summary(conn_of(core))
    assert result["by_type"] == {"Wall": 2, "Zone": 1}
    assert result["coverage"] == "model-elements-only"
    assert "counted_by" not in result and "parts" not in result


@pytest.mark.parametrize("failure", [
    TapirCommandError(message="Something went wrong", code=-2130313112),
    {"elementCount": 8},                                   # no byType
    {"elementCount": 8, "byType": [{"elementType": "Wall"}]},  # no count
    {"elementCount": 8, "byType": "Wall"},
    ["not", "an", "object"],
])
def test_a_failed_summary_falls_back_to_counting_element_by_element(failure):
    core = summary_core()

    def summary(p):
        if isinstance(failure, Exception):
            raise failure
        return failure

    core.tapir_responses["GetModelSummary"] = summary
    result = model_summary(conn_of(core))
    assert result["by_type"] == {"Wall": 2, "Zone": 1}
    assert result["element_count"] == 3
    assert "counted_by" not in result and "parts" not in result
    assert "GetModelSummary" in result["note"]
    assert sent(core, "GetAllElements")


def test_a_summary_missing_the_layer_breakdown_falls_back():
    answer = {k: v for k, v in LIVE.items() if k != "byLayer"}
    core = summary_core(answer)
    result = model_summary(conn_of(core), include_layer_story=True)
    assert "counted_by" not in result
    assert result["by_layer"] == {"A-WALL": 1, "Sketch": 1, "A-ZONE": 1}


# ---------- the tool ----------

async def test_the_tool_counts_through_tapir(monkeypatch, tmp_path):
    core = summary_core()
    monkeypatch.setattr(server_mod, "get_connection", lambda port: conn_of(core))
    async with Client(build_server(mode="verdicts", rules_dir=tmp_path)) as client:
        result = await client.call_tool("get_model_summary", {"include_layer_story": True})
    payload = json.loads(result.content[0].text)
    assert payload["counted_by"] == COUNTED_BY_TAPIR
    assert payload["parts"] == {"BeamSegment": 1, "ColumnSegment": 1}
    assert payload["by_renovation_status"] == {"Existing": 8}


async def test_the_tool_description_names_the_tapir_count(tmp_path):
    async with Client(build_server(mode="verdicts", rules_dir=tmp_path)) as client:
        tools = {t.name: t for t in await client.list_tools()}
    text = tools["get_model_summary"].description
    assert "GetModelSummary" in text and "'parts'" in text
    assert "by_renovation_status" in text
