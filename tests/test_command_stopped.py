"""A Tapir command the person stopped in Archicad (Tapir 3.0.0).

From 3.0.0 the long reads and writes keep the Tapir Palette's progress indicator
turning, and Esc or its Stop button stops them (archicad-addon/Sources/
CommandCancel.hpp at the 3.0.0 tag). A stopped read answers what it had read with
"cancelled": true, its lists shorter than the input; a stopped change is rolled back
and answers an error that names the stop. Either way the tool must stop too, and
never conclude anything from the part it got.
"""
import json

import pytest
from fastmcp import Client
from multiconn_archicad.errors import TapirCommandError

import archicad_mcp.server as server_mod
from archicad_mcp.connection import ArchicadConnection, CommandStopped
from archicad_mcp.gateway.registry import stoppable_reads
from archicad_mcp.server import build_server
from tests.conftest import FakeCore

TAPIR_ON = {"API.GetProductInfo": {"version": 29, "buildNumber": 5101},
            "API.IsAddOnCommandAvailable": {"available": True}}
GUIDS = [{"elementId": {"guid": f"00000000-0000-0000-0000-00000000000{i}"}} for i in (1, 2)]
STOPPED_WRITE = "The command was stopped with Esc before it finished; nothing was changed."


def _conn(**tapir) -> ArchicadConnection:
    return ArchicadConnection(19723, core=FakeCore(official=TAPIR_ON, tapir=tapir))


def test_the_stoppable_reads_are_the_ones_whose_answer_carries_the_flag():
    # The element listings refer to it through #/ElementsWithExecutionResultsOrError.
    assert stoppable_reads() == {
        "FilterElements", "GetDetailsOfElements", "Get3DBoundingBoxes",
        "Get2DBoundingBoxes", "GetGDLParametersOfElements",
        "GetPropertyValuesOfElements", "GetClassificationsOfElements",
        "GetAllElements", "GetElementsByType", "GetElementsInCreationOrder",
        "GetElementsInDrawOrder"}


def test_a_stopped_element_listing_raises_instead_of_counting_short():
    conn = _conn(GetElementsByType={"elements": GUIDS[:1], "cancelled": True})
    with pytest.raises(CommandStopped):
        conn.tapir("GetElementsByType", {"elementType": "Wall"})


def test_a_stopped_read_raises_instead_of_answering_part_of_the_list():
    conn = _conn(GetDetailsOfElements={"detailsOfElements": [{"type": "Wall"}],
                                       "cancelled": True})
    conn.save_checked = True
    with pytest.raises(CommandStopped) as raised:
        conn.tapir("GetDetailsOfElements", {"elements": GUIDS})
    assert "GetDetailsOfElements" in str(raised.value)
    assert "Stop button" in str(raised.value)


def test_a_read_that_finished_is_answered_as_it_came():
    answer = {"detailsOfElements": [{"type": "Wall"}, {"type": "Slab"}]}
    assert _conn(GetDetailsOfElements=answer).tapir("GetDetailsOfElements",
                                                    {"elements": GUIDS}) == answer


def test_a_picker_cancelled_by_the_person_is_an_answer_not_a_stop():
    answer = {"cancelled": True}
    assert _conn(GetElementFromUser=answer).tapir("GetElementFromUser", {}) == answer


def test_a_stopped_change_stays_the_api_error_commits_record():
    # Tapir rolls the command back and answers an error; every commit records it under
    # `stopped` with what landed before it.
    def stopped(params):
        raise TapirCommandError(message=STOPPED_WRITE, code=-2130313213)

    with pytest.raises(TapirCommandError) as raised:
        _conn(SetPropertyValuesOfElements=stopped).tapir(
            "SetPropertyValuesOfElements", {"elementPropertyValues": []})
    assert "nothing was changed" in raised.value.message


def test_a_stop_is_not_an_api_error_that_a_lock_check_would_swallow():
    from multiconn_archicad.errors import APIErrorBase

    from archicad_mcp.connection import ArchicadUnavailableError
    assert not issubclass(CommandStopped, (APIErrorBase, ArchicadUnavailableError))


async def test_a_tool_whose_read_was_stopped_answers_an_error(monkeypatch):
    core = FakeCore(official=TAPIR_ON, tapir={
        "GetDetailsOfElements": {"detailsOfElements": [], "cancelled": True}})
    monkeypatch.setattr(server_mod, "get_connection",
                        lambda port: ArchicadConnection(19723, core=core))
    async with Client(build_server(mode="full")) as client:
        result = await client.call_tool("execute_read_api_command", {
            "name": "GetDetailsOfElements", "params": {"elements": GUIDS}})
    payload = json.loads(result.content[0].text)
    assert "stopped" in payload["error"] and "GetDetailsOfElements" in payload["error"]
