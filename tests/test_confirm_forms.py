"""delete, move, save, reserve, release and write commands ask in a form before they commit."""
import json

import pytest
from fastmcp import Client

from archicad_mcp import ask
from archicad_mcp.connection import ArchicadConnection
from archicad_mcp.core import mutate
from archicad_mcp.gateway.registry import build_registry
from archicad_mcp.server import build_server
from tests import test_mutate, test_save_project, test_teamwork, test_teamwork_object_sets
from tests.conftest import FakeCore
from tests.fixtures import api_replays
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


# ---------- save, reserve, release, write command ----------

GUID = "00000000-0000-0000-0000-000000000001"
HIGHLIGHT = {"name": "HighlightElements",
             "params": {"elements": [{"elementId": {"guid": GUID}}],
                        "highlightedColors": [[255, 0, 0, 255]]},
             "confirm": True}


def _named(core, **extra):
    core.tapir_responses["GetProjectInfo"] = {
        **core.tapir_responses["GetProjectInfo"], "projectName": "MCP-Test", **extra}
    return core


def _save_conn(tmp_path, teamwork=False):
    plan = tmp_path / "House.pln"
    plan.write_bytes(b"pln")
    info = {"isUntitled": False, "isTeamwork": teamwork, "projectName": "MCP-Test",
            "projectLocation": str(plan), "projectPath": str(plan)}
    return ArchicadConnection(19723, core=test_save_project._core(info))


def _reserve_conn(mine=()):
    conn, _ = test_teamwork.make(mine=mine)
    _named(conn._core)
    return conn


def _write_conn():
    tapir = dict(api_replays.TAPIR)
    tapir["HighlightElements"] = {}
    core = FakeCore(official=dict(api_replays.OFFICIAL), tapir=tapir)
    return ArchicadConnection(19723, core=_named(core))


async def _run(monkeypatch, conn, tool, args, forms=None, *, forms_on=True):
    monkeypatch.setattr(server_mod, "get_connection", lambda port: conn)
    server = build_server(mode="full", forms=forms_on)
    async with Client(server, elicitation_handler=forms) as client:
        result = await client.call_tool(tool, args)
    return json.loads(result.content[0].text)


def _sent(conn):
    return [name for name, _ in conn._core.calls]


async def test_save_accepted_in_the_form_saves(monkeypatch, tmp_path):
    conn, forms = _save_conn(tmp_path), Forms("accept")
    result = await _run(monkeypatch, conn, "save_project", {"confirm": True}, forms)
    assert result["saved"] is True and result["confirmed_in_form"] is True
    message = forms.shown[0].message
    assert "Save MCP-Test" in message and "File > Save" in message
    assert "nothing is sent" not in message


async def test_save_declined_saves_nothing(monkeypatch, tmp_path):
    conn = _save_conn(tmp_path)
    result = await _run(monkeypatch, conn, "save_project", {"confirm": True}, Forms("decline"))
    assert result == {"declined": True, "note": ask.DECLINED_NOTE}
    assert "SaveProject" not in _sent(conn)


async def test_save_teamwork_form_says_nothing_is_sent(monkeypatch, tmp_path):
    conn, forms = _save_conn(tmp_path, teamwork=True), Forms("accept")
    await _run(monkeypatch, conn, "save_project", {"confirm": True}, forms)
    assert "nothing is sent" in forms.shown[0].message


async def test_save_of_an_untitled_project_never_asks(monkeypatch):
    core = test_save_project._core({"isUntitled": True, "isTeamwork": False})
    forms = Forms("accept")
    result = await _run(monkeypatch, ArchicadConnection(19723, core=core), "save_project",
                        {"confirm": True}, forms)
    assert "File > Save As" in result["error"] and forms.shown == []


async def test_reserve_accepted_reserves(monkeypatch):
    conn, forms = _reserve_conn(), Forms("accept")
    result = await _run(monkeypatch, conn, "reserve_elements",
                        {"guids": ["w-1", "z-1"], "confirm": True}, forms)
    assert result["reserved"] == ["w-1", "z-1"] and result["confirmed_in_form"] is True
    message = forms.shown[0].message
    assert "Reserve 2 element(s)" in message and "MCP-Test" in message


async def test_reserve_declined_reserves_nothing(monkeypatch):
    conn = _reserve_conn()
    result = await _run(monkeypatch, conn, "reserve_elements",
                        {"guids": ["w-1"], "confirm": True}, Forms("decline"))
    assert result == {"declined": True, "note": ask.DECLINED_NOTE}
    assert "ReserveElements" not in _sent(conn)


async def test_reserve_elements_and_sets_ask_once(monkeypatch):
    conn, server = test_teamwork_object_sets.make()
    _named(conn._core)
    forms = Forms("accept")
    result = await _run(monkeypatch, conn, "reserve_elements",
                        {"guids": ["w-1"], "object_sets": ["layers"], "confirm": True}, forms)
    assert len(forms.shown) == 1
    assert "LayerSettingsDialog" in forms.shown[0].message
    assert result["object_sets"][0]["outcome"] == "reserved"
    assert "ReserveElements" in _sent(conn) or "ReserveLockableObjectSet" in _sent(conn)
    assert server.sets["LayerSettingsDialog"][0] == "Editable"


async def test_reserve_form_names_who_holds_what(monkeypatch):
    conn = _reserve_conn()
    conn._core.tapir_responses["GetAddOnVersion"] = {"version": "1.8.1"}
    conn._core.tapir_responses["GetReservationStatusOfElements"] = test_teamwork._statuses
    forms = Forms("accept")
    await _run(monkeypatch, conn, "reserve_elements",
               {"guids": ["w-1", "w-2"], "confirm": True}, forms)
    assert "Reserve 1 element(s)" in forms.shown[0].message
    assert "1 are held by others" in forms.shown[0].message


async def test_release_accepted_releases(monkeypatch):
    conn, forms = _reserve_conn(mine=["w-1"]), Forms("accept")
    result = await _run(monkeypatch, conn, "release_elements",
                        {"guids": ["w-1"], "confirm": True}, forms)
    assert result["released"] == ["w-1"] and result["confirmed_in_form"] is True
    assert "Release 1 element(s)" in forms.shown[0].message


async def test_release_elements_and_sets_ask_once(monkeypatch):
    conn, server = test_teamwork_object_sets.make(
        test_teamwork_object_sets.Server({"LayerSettingsDialog": ("Editable", [])}))
    _named(conn._core)
    forms = Forms("accept")
    await _run(monkeypatch, conn, "release_elements",
               {"object_sets": ["layers"], "confirm": True}, forms)
    assert len(forms.shown) == 1
    assert "LayerSettingsDialog" in forms.shown[0].message
    assert "sends its changes" in forms.shown[0].message
    assert server.sets["LayerSettingsDialog"][0] == "Free"


async def test_reserve_with_nothing_to_reserve_never_asks(monkeypatch):
    conn, forms = _reserve_conn(mine=["w-1"]), Forms("accept")
    result = await _run(monkeypatch, conn, "reserve_elements",
                        {"guids": ["w-1"], "confirm": True}, forms)
    assert result["reserved"] == [] and forms.shown == []


async def test_release_with_nothing_to_release_never_asks(monkeypatch):
    conn, forms = _reserve_conn(), Forms("accept")
    await _run(monkeypatch, conn, "release_elements",
               {"guids": ["w-1"], "confirm": True}, forms)
    assert forms.shown == []


async def test_reserve_outside_teamwork_returns_the_error_and_never_asks(monkeypatch):
    conn, _ = test_teamwork.make(teamwork=False)
    forms = Forms("accept")
    result = await _run(monkeypatch, conn, "reserve_elements",
                        {"guids": ["w-1"], "confirm": True}, forms)
    assert "not a Teamwork project" in result["error"] and forms.shown == []


async def test_write_command_accepted_runs(monkeypatch):
    conn, forms = _write_conn(), Forms("accept")
    result = await _run(monkeypatch, conn, "execute_write_api_command", HIGHLIGHT, forms)
    assert result["confirmed_in_form"] is True and "HighlightElements" in _sent(conn)
    message = forms.shown[0].message
    assert "HighlightElements" in message and "MCP-Test" in message
    assert json.dumps(HIGHLIGHT["params"], separators=(",", ":")) in message


async def test_write_command_declined_does_not_run(monkeypatch):
    conn = _write_conn()
    result = await _run(monkeypatch, conn, "execute_write_api_command", HIGHLIGHT,
                        Forms("decline"))
    assert result == {"declined": True, "note": ask.DECLINED_NOTE}
    assert "HighlightElements" not in _sent(conn)


async def test_write_command_form_names_the_group(monkeypatch):
    conn, forms = _write_conn(), Forms("accept")
    await _run(monkeypatch, conn, "execute_write_api_command", HIGHLIGHT, forms)
    group = build_registry()["HighlightElements"].group
    assert f"({group})" in forms.shown[0].message


async def test_write_command_form_cuts_long_parameters(monkeypatch):
    args = {**HIGHLIGHT, "params": {"elements": [{"elementId": {"guid": GUID}}] * 20,
                                    "highlightedColors": [[255, 0, 0, 255]] * 20}}
    conn, forms = _write_conn(), Forms("accept")
    await _run(monkeypatch, conn, "execute_write_api_command", args, forms)
    shown = forms.shown[0].message.split("Parameters: ", 1)[1]
    assert len(shown) <= 300 and shown.endswith("\u2026")


async def test_write_command_with_a_schema_error_never_asks(monkeypatch):
    conn, forms = _write_conn(), Forms("accept")
    result = await _run(monkeypatch, conn, "execute_write_api_command",
                        {"name": "HighlightElements", "params": {"nope": 1},
                         "confirm": True}, forms)
    assert "failed validation" in result["error"] and forms.shown == []


# ---------- the same four outcomes for each tool ----------

def _scenario(tool, tmp_path):
    """(conn, tool name, args, the Archicad command that commits)."""
    if tool == "save":
        return _save_conn(tmp_path), "save_project", {"confirm": True}, "SaveProject"
    if tool == "reserve":
        return (_reserve_conn(), "reserve_elements",
                {"guids": ["w-1"], "confirm": True}, "ReserveElements")
    if tool == "release":
        return (_reserve_conn(mine=["w-1"]), "release_elements",
                {"guids": ["w-1"], "confirm": True}, "ReleaseElements")
    return _write_conn(), "execute_write_api_command", HIGHLIGHT, "HighlightElements"


TOOLS = ["save", "reserve", "release", "write"]


@pytest.mark.parametrize("tool", TOOLS)
async def test_without_forms_each_commits_as_today(monkeypatch, tmp_path, tool):
    conn, name, args, commit = _scenario(tool, tmp_path)
    result = await _run(monkeypatch, conn, name, args)
    assert commit in _sent(conn) and "confirmed_in_form" not in result
    today, name, args, _ = _scenario(tool, tmp_path)
    await _run(monkeypatch, today, name, args, forms_on=False)
    assert _sent(conn) == _sent(today)


@pytest.mark.parametrize("tool", TOOLS)
async def test_with_forms_off_each_commits_without_asking(monkeypatch, tmp_path, tool):
    conn, name, args, commit = _scenario(tool, tmp_path)
    forms = Forms("decline")
    result = await _run(monkeypatch, conn, name, args, forms, forms_on=False)
    assert commit in _sent(conn) and forms.shown == []
    assert "confirmed_in_form" not in result and "declined" not in result


@pytest.mark.parametrize("tool", TOOLS)
async def test_a_failed_form_commits_nothing(monkeypatch, tmp_path, tool):
    conn, name, args, commit = _scenario(tool, tmp_path)
    result = await _run(monkeypatch, conn, name, args, Forms("raise"))
    assert result == {"declined": True, "note": ask.FAILED_NOTE}
    assert commit not in _sent(conn)


@pytest.mark.parametrize("tool", TOOLS)
async def test_a_cancelled_form_commits_nothing(monkeypatch, tmp_path, tool):
    conn, name, args, commit = _scenario(tool, tmp_path)
    result = await _run(monkeypatch, conn, name, args, Forms("cancel"))
    assert result == {"declined": True, "note": ask.DECLINED_NOTE}
    assert commit not in _sent(conn)
