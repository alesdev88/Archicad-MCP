"""The kinds of refusal editability tells apart, and the lock reasons modify_elements adds.

Layer answers are the ones recorded on MCP-Test (tests/fixtures/modify_elements).
"""
import pytest
from multiconn_archicad.errors import StandardAPIError

from archicad_mcp.connection import ArchicadConnection
from archicad_mcp.core.attributes import layer_table, tapir_attributes
from archicad_mcp.core.editability import (
    ELEMENT_LOCK_REASON,
    HIDDEN,
    LOCKED,
    NOT_FOUND,
    UNRESERVED,
    classify,
    hierarchical_owners,
    lock_reasons,
    reason_text,
)
from tests.conftest import FakeCore
from tests.fixtures import api_replays
from tests.fixtures.modify_elements import layers_answer, load
from tests.test_mutate import Project


def test_classify_names_the_kind_of_each_refusal():
    project = Project(floor_plan=["A", "B", "C", "D"], hidden={"B"}, locked={"C"},
                      teamwork=True, mine={"A", "B", "C"})
    kinds, window = classify(project.connect(), ["A", "B", "C", "D", "NOPE"])
    assert kinds == {"B": HIDDEN, "C": LOCKED, "D": UNRESERVED, "NOPE": NOT_FOUND}
    assert window == "FloorPlan"


def test_classify_reads_no_window_when_nothing_is_refused():
    project = Project(floor_plan=["A"])
    assert classify(project.connect(), ["A"]) == ({}, None)


def test_reason_text_is_what_refusals_said_before():
    assert "hotlinked module" in reason_text(LOCKED, "FloorPlan")
    layout = reason_text(LOCKED, "Layout")
    assert layout.startswith("not editable from the active Layout window")
    assert "hidden layer" in reason_text(HIDDEN, None)


def _lock_conn(locked_layers=frozenset(), general_locked=frozenset(),
               property_resolves=True):
    official = dict(api_replays.OFFICIAL)

    def property_ids(params):
        return {"properties": [{"propertyId": {"guid": "pid-General_Locked"}}
                               if property_resolves else
                               {"error": {"code": 1, "message": "no such property"}}
                               for _ in params["properties"]]}

    def values(params):
        return {"propertyValuesForElements": [
            {"propertyValues": [{"propertyValue": {
                "type": "boolean", "status": "normal",
                "value": e["elementId"]["guid"] in general_locked}}]}
            for e in params["elements"]]}

    official["API.GetPropertyIds"] = property_ids
    official["API.GetPropertyValuesOfElements"] = values
    tapir = dict(api_replays.TAPIR)
    tapir["GetAttributesByType"] = load("layers_by_type.json")
    tapir["GetLayers"] = layers_answer(locked=set(locked_layers))
    core = FakeCore(official=official, tapir=tapir)
    return ArchicadConnection(19723, core=core), core


ENTRIES = {
    "H": {"type": "Door", "layerIndex": 33, "hotlinkId": {"guid": "HL-1"}},
    "L": {"type": "Slab", "layerIndex": 56},
    "E": {"type": "Object", "layerIndex": 33},
    "OK": {"type": "Mesh", "layerIndex": 33},
}


def test_lock_reasons_hotlink_then_layer_then_element_lock():
    conn, _ = _lock_conn(locked_layers={56}, general_locked={"E", "H"})
    out = lock_reasons(conn, ENTRIES, layer_table(conn))
    assert "hotlinked module" in out["H"]
    assert "'- Hidden'" in out["L"] and "locked layer" in out["L"]
    assert "Edit > Locking" in out["E"]
    assert "OK" not in out


def test_lock_reasons_reads_general_locked_once_where_nothing_else_explains():
    # A property read, the read class that has crashed Archicad: not for an
    # element a hotlink or a locked layer already explains.
    conn, core = _lock_conn(locked_layers={56})
    lock_reasons(conn, ENTRIES, layer_table(conn))
    reads = [p for name, p in core.calls if name == "API.GetPropertyValuesOfElements"]
    assert len(reads) == 1
    assert [e["elementId"]["guid"] for e in reads[0]["elements"]] == ["E", "OK"]
    assert len(reads[0]["properties"]) == 1


def test_lock_reasons_keeps_the_other_reasons_when_the_property_read_fails():
    conn, core = _lock_conn(locked_layers={56}, general_locked={"E"})

    def refuse(params):
        raise StandardAPIError(message="Invalid program status", code=4001)

    core.official_responses["API.GetPropertyValuesOfElements"] = refuse
    out = lock_reasons(conn, ENTRIES, layer_table(conn))
    assert set(out) == {"H", "L"}


def test_lock_reasons_skips_the_element_lock_when_the_property_does_not_resolve():
    conn, _ = _lock_conn(general_locked={"E"}, property_resolves=False)
    out = lock_reasons(conn, ENTRIES, layer_table(conn))
    assert set(out) == {"H"}       # the hotlink still shows; the element lock is left out


LABEL = {"label-1": {"type": "Label", "layerIndex": 1}}


def test_lock_reasons_names_the_lock_of_a_2d_element_through_tapir():
    from tests import test_property_fallback as fb
    core = fb._fake(official_rows={"label-1": fb._REFUSED_ELEMENT})
    reasons = lock_reasons(ArchicadConnection(19723, core=core), LABEL, {})
    assert reasons == {"label-1": ELEMENT_LOCK_REASON}


def test_lock_reasons_stays_silent_when_the_lock_was_not_read():
    from tests import test_property_fallback as fb
    core = fb._fake(official_rows={"label-1": fb._REFUSED_ELEMENT}, version="1.8.0")
    reasons = lock_reasons(ArchicadConnection(19723, core=core), LABEL, {})
    assert reasons == {}


def _owners_conn(available=True):
    official = dict(api_replays.OFFICIAL)
    official["API.IsAddOnCommandAvailable"] = {"available": available}
    tapir = dict(api_replays.TAPIR)
    tapir["GetHierarchicalElementOwners"] = {"owners": [
        {"ownerElementId": {"guid": "cw-1"}, "hierarchicalElementType": "ChildElement"},
        {"ownerElementId": {"guid": "CW-1"}, "hierarchicalElementType": "MainElement"},
        {"ownerElementId": {"guid": "S"}, "hierarchicalElementType": "SingleElement"},
        {"error": {"code": 1, "message": "Failed to get the owner"}}]}
    core = FakeCore(official=official, tapir=tapir)
    return ArchicadConnection(19723, core=core), core


def test_hierarchical_owners_keys_only_child_elements_by_their_root():
    conn, core = _owners_conn()
    assert hierarchical_owners(conn, ["P", "CW-1", "S", "BAD"]) == {"P": "CW-1"}
    [sent] = [p for name, p in core.calls if name == "GetHierarchicalElementOwners"]
    assert sent["ownerMode"] == "root"


@pytest.mark.parametrize("available, guids", [(False, ["P"]), (True, [])])
def test_hierarchical_owners_without_the_command_or_elements_asks_nothing(available, guids):
    conn, core = _owners_conn(available)
    assert hierarchical_owners(conn, guids) == {}
    assert "GetHierarchicalElementOwners" not in [name for name, _ in core.calls]


def test_layer_table_from_recorded_answers():
    conn, _ = _lock_conn()
    table = layer_table(conn)
    assert table[33]["name"] == "Structural - Bearing"
    assert table[3]["name"] == "Interior - Furniture "      # trailing space kept
    assert table[56]["isHidden"] is True and table[56]["isLocked"] is False
    assert table[33]["guid"] == "443DF8BE-A000-4B57-B783-02432B9BA268"


def test_tapir_attributes_lists_index_name_and_guid():
    conn, _ = _lock_conn()
    layers = tapir_attributes(conn, "Layer")
    assert layers[1] == {"index": 2, "name": "Interior - Partition",
                         "guid": "3C9CC72D-E9D8-4228-BA92-E83DDF8873A0"}
