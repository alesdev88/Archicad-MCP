"""delete_elements and move_elements ask in a form before they commit."""
import json

import pytest
from fastmcp import Client

from archicad_mcp import ask
from archicad_mcp.core import mutate
from archicad_mcp.server import build_server
from tests import test_mutate
from tests.form_fakes import Forms
from tests.test_mutate import VECTOR, Project

server_mod = __import__("archicad_mcp.server", fromlist=["server"])


def _connect(project: Project):
    conn = project.connect()
    info = {**test_mutate.api_replays.TAPIR["GetProjectInfo"], "projectName": "MCP-Test"}
    project.core.tapir_responses["GetProjectInfo"] = info
    return conn


async def _call(monkeypatch, project, tool, args, forms=None, *, build=None):
    conn = _connect(project)
    monkeypatch.setattr(server_mod, "get_connection", lambda port: conn)
    server = build or build_server(mode="full")
    async with Client(server, elicitation_handler=forms) as client:
        result = await client.call_tool(tool, args)
    return json.loads(result.content[0].text)


def _calls(project):
    return [name for name, _ in project.core.calls]


# ---------- delete ----------

async def test_delete_accepted_in_the_form_deletes_and_says_so(monkeypatch):
    project, forms = Project(floor_plan=["a"]), Forms("accept")
    result = await _call(monkeypatch, project, "delete_elements",
                         {"guids": ["a"], "confirm": True}, forms)
    assert result["deleted"] == 1 and result["confirmed_in_form"] is True
    assert "Delete 1 element" in forms.shown[0].message
    assert "MCP-Test" in forms.shown[0].message


async def test_delete_declined_in_the_form_deletes_nothing(monkeypatch):
    project = Project(floor_plan=["a"])
    result = await _call(monkeypatch, project, "delete_elements",
                         {"guids": ["a"], "confirm": True}, Forms("decline"))
    assert result == {"declined": True, "note": ask.DECLINED_NOTE}
    assert "DeleteElements" not in _calls(project)


async def test_delete_cancelled_in_the_form_deletes_nothing(monkeypatch):
    project = Project(floor_plan=["a"])
    result = await _call(monkeypatch, project, "delete_elements",
                         {"guids": ["a"], "confirm": True}, Forms("cancel"))
    assert result == {"declined": True, "note": ask.DECLINED_NOTE}
    assert "DeleteElements" not in _calls(project)


async def test_delete_when_the_form_fails_deletes_nothing(monkeypatch):
    project = Project(floor_plan=["a"])
    result = await _call(monkeypatch, project, "delete_elements",
                         {"guids": ["a"], "confirm": True}, Forms("raise"))
    assert result == {"declined": True, "note": ask.FAILED_NOTE}
    assert "DeleteElements" not in _calls(project)


async def test_delete_without_forms_deletes_as_today(monkeypatch):
    project = Project(floor_plan=["a"])
    result = await _call(monkeypatch, project, "delete_elements",
                         {"guids": ["a"], "confirm": True})
    assert result["deleted"] == 1 and "confirmed_in_form" not in result
    # The same tool with forms off is today's behaviour: the same Archicad calls.
    today = Project(floor_plan=["a"])
    await _call(monkeypatch, today, "delete_elements", {"guids": ["a"], "confirm": True},
                build=build_server(mode="full", forms=False))
    assert project.core.calls == today.core.calls
    assert "GetProjectInfo" not in _calls(project)


async def test_delete_with_forms_off_never_asks(monkeypatch):
    project, forms = Project(floor_plan=["a"]), Forms("decline")
    result = await _call(monkeypatch, project, "delete_elements",
                         {"guids": ["a"], "confirm": True}, forms,
                         build=build_server(mode="full", forms=False))
    assert result["deleted"] == 1 and forms.shown == []


async def test_delete_without_confirm_never_asks(monkeypatch):
    project, forms = Project(floor_plan=["a"]), Forms("accept")
    result = await _call(monkeypatch, project, "delete_elements",
                         {"guids": ["a"]}, forms)
    assert "without confirm=true" in result["error"] and forms.shown == []


async def test_delete_with_nothing_to_send_never_asks(monkeypatch):
    project, forms = Project(floor_plan=["a"]), Forms("accept")
    result = await _call(monkeypatch, project, "delete_elements",
                         {"guids": ["nope"], "confirm": True}, forms)
    assert result["deleted"] == 0 and "not_deleted" in result and forms.shown == []


async def test_delete_form_names_what_is_skipped_and_what_goes_along(monkeypatch):
    project, forms = Project(floor_plan=["a", "b"], hidden={"b"}, teamwork=True), Forms("accept")
    await _call(monkeypatch, project, "delete_elements",
                {"guids": ["a", "b"], "confirm": True}, forms)
    message = forms.shown[0].message
    assert "1 skipped" in message and "hidden layer" in message
    assert "doors, windows and openings" in message


# ---------- move ----------

async def test_move_accepted_in_the_form_moves(monkeypatch):
    project, forms = Project(floor_plan=["a"]), Forms("accept")
    result = await _call(monkeypatch, project, "move_elements",
                         {"guids": ["a"], "vector": {**VECTOR, "x": 1.5}, "confirm": True},
                         forms)
    assert result["moved"] == 1 and result["confirmed_in_form"] is True
    message = forms.shown[0].message
    assert "Move 1 element" in message and "x 1.5" in message and "MCP-Test" in message


async def test_move_declined_in_the_form_moves_nothing(monkeypatch):
    project = Project(floor_plan=["a"])
    result = await _call(monkeypatch, project, "move_elements",
                         {"guids": ["a"], "vector": VECTOR, "confirm": True},
                         Forms("decline"))
    assert result == {"declined": True, "note": ask.DECLINED_NOTE}
    assert "MoveElements" not in _calls(project)


def test_core_delete_without_an_ask_step_never_asks(monkeypatch):
    def boom(message):
        raise AssertionError("asked")
    monkeypatch.setattr(ask, "confirm", boom)
    project = Project(floor_plan=["a"])
    assert mutate.delete_elements(project.connect(), ["a"], confirm=True)["deleted"] == 1
