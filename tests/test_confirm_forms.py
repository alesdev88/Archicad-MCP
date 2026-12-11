"""delete, move, save, reserve, release and write commands ask in a form before they commit."""
import json
from pathlib import Path

import pytest
from fastmcp import Client

import archicad_mcp.tapir_install.run as tapir_run_mod
from archicad_mcp import ask, extension_update
from archicad_mcp.ask import Answer, Outcome
from archicad_mcp.connection import ArchicadConnection
from archicad_mcp.core import mutate
from archicad_mcp.gateway.registry import build_registry
from archicad_mcp.server import build_server
from archicad_mcp.tapir_install.detect import Installation
from archicad_mcp.tapir_install.plan import Row
from archicad_mcp.tapir_install.release import load_pinned
from archicad_mcp.tapir_install.run import Report
from tests import test_extension_update as ext
from tests import (
    test_mutate,
    test_save_project,
    test_teamwork,
    test_teamwork_object_sets,
)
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
    server = build or build_server(mode="full", confirm_forms=True)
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
                build=build_server(mode="full", forms=False, confirm_forms=True))
    assert project.core.calls == today.core.calls
    assert "GetProjectInfo" not in _calls(project)


async def test_delete_with_confirmations_off_never_asks_and_commits_as_today(monkeypatch):
    # The default: forms on, a client that shows them, confirmations off.
    project, forms = Project(floor_plan=["a"]), Forms("decline")
    result = await _call(monkeypatch, project, "delete_elements",
                         {"guids": ["a"], "confirm": True}, forms,
                         build=build_server(mode="full"))
    assert result["deleted"] == 1 and "confirmed_in_form" not in result
    assert forms.shown == []
    today = Project(floor_plan=["a"])
    await _call(monkeypatch, today, "delete_elements", {"guids": ["a"], "confirm": True},
                build=build_server(mode="full", forms=False))
    assert project.core.calls == today.core.calls
    assert "GetProjectInfo" not in _calls(project)


async def test_delete_with_forms_off_never_asks(monkeypatch):
    project, forms = Project(floor_plan=["a"]), Forms("decline")
    result = await _call(monkeypatch, project, "delete_elements",
                         {"guids": ["a"], "confirm": True}, forms,
                         build=build_server(mode="full", forms=False, confirm_forms=True))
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


async def test_move_form_shows_a_vector_value_that_is_not_a_number(monkeypatch):
    project, forms = Project(floor_plan=["a"]), Forms("decline")
    result = await _call(monkeypatch, project, "move_elements",
                         {"guids": ["a"], "vector": {**VECTOR, "x": "1.5"}, "confirm": True},
                         forms)
    assert result == {"declined": True, "note": ask.DECLINED_NOTE}
    assert "x 1.5, y 0, z 0" in forms.shown[0].message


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
    server = build_server(mode="full", forms=forms_on, confirm_forms=True)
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
    # The element fake, so w-1 is not already mine, plus a set server.
    conn, server = _reserve_conn(), test_teamwork_object_sets.Server()
    conn._core.tapir_responses.update({"GetAddOnVersion": {"version": "1.7.1"},
                                       "GetLockableObjectSetStatus": server.status,
                                       "ReserveLockableObjectSet": server.reserve})
    forms = Forms("accept")
    result = await _run(monkeypatch, conn, "reserve_elements",
                        {"guids": ["w-1"], "object_sets": ["layers"], "confirm": True}, forms)
    assert len(forms.shown) == 1
    assert "LayerSettingsDialog" in forms.shown[0].message
    assert result["object_sets"][0]["outcome"] == "reserved"
    assert "ReserveElements" in _sent(conn)
    assert "ReserveLockableObjectSet" in _sent(conn)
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


async def test_reserve_asks_when_every_element_is_held_by_others(monkeypatch):
    # The commit still sends ReserveElements for them, so it is asked first.
    conn = _reserve_conn()
    conn._core.tapir_responses["GetAddOnVersion"] = {"version": "1.8.1"}
    conn._core.tapir_responses["GetReservationStatusOfElements"] = test_teamwork._statuses
    forms = Forms("decline")
    result = await _run(monkeypatch, conn, "reserve_elements",
                        {"guids": ["w-2"], "confirm": True}, forms)
    assert result == {"declined": True, "note": ask.DECLINED_NOTE}
    assert "ReserveElements" not in _sent(conn)
    message = forms.shown[0].message
    assert "1 element(s)" in message and "MCP-Test" in message
    assert "held by others (Someone Else)" in message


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


async def test_write_command_form_scrubs_parameters_before_cutting_them(monkeypatch):
    token = ("teamwork://user@example.com:eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2ln"
             "@bimcloud.example.com/Projects/MCP-Test")

    def params(pad):
        return {"navigatorItemId": {"guid": GUID}, "newName": "a" * pad + token}
    unpadded = json.dumps(params(0), separators=(",", ":"))
    pad = 290 - unpadded.index(".", unpadded.index("eyJ"))
    text = json.dumps(params(pad), separators=(",", ":"))
    first = text.index(".", text.index("eyJ"))
    assert first < 299 < text.index(".", first + 1)  # the cut falls between the dots
    conn, forms = _write_conn(), Forms("decline")
    await _run(monkeypatch, conn, "execute_write_api_command",
               {"name": "API.RenameNavigatorItem", "params": params(pad), "confirm": True},
               forms)
    message = forms.shown[0].message
    for secret in ("eyJ", "user@example.com"):
        assert secret not in message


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
async def test_with_confirmations_off_each_commits_as_today_without_asking(
        monkeypatch, tmp_path, tool):
    conn, name, args, commit = _scenario(tool, tmp_path)
    forms = Forms("decline")
    server = build_server(mode="full")  # forms on, confirmations off
    monkeypatch.setattr(server_mod, "get_connection", lambda port: conn)
    async with Client(server, elicitation_handler=forms) as client:
        result = json.loads((await client.call_tool(name, args)).content[0].text)
    assert commit in _sent(conn) and forms.shown == []
    assert "confirmed_in_form" not in result and "declined" not in result
    today, name, args, _ = _scenario(tool, tmp_path)
    await _run(monkeypatch, today, name, args, forms_on=False)
    # A saved project is remembered by the save offer, which costs one identity read.
    assert _sent(conn) == _sent(today) + (["GetProjectInfo"] if tool == "save" else [])


async def test_reserve_with_confirmations_off_makes_no_preview_pass(monkeypatch):
    conn, forms = _reserve_conn(), Forms("decline")
    monkeypatch.setattr(server_mod, "get_connection", lambda port: conn)
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        result = json.loads((await client.call_tool(
            "reserve_elements", {"guids": ["w-1", "z-1"], "confirm": True})).content[0].text)
    assert result["reserved"] == ["w-1", "z-1"] and forms.shown == []
    today = _reserve_conn()
    await _run(monkeypatch, today, "reserve_elements",
               {"guids": ["w-1", "z-1"], "confirm": True}, forms_on=False)
    assert _sent(conn) == _sent(today)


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


# ---------- install_tapir and update_extension ----------

def _stub_confirm(monkeypatch, outcome):
    """Replace ask.confirm; returns the messages it was shown (resolved)."""
    shown = []

    def stub(message):
        shown.append(message() if callable(message) else message)
        return Answer(outcome)
    monkeypatch.setattr(ask, "confirm", stub)
    return shown


def _row(version, action):
    return Row(Installation(version, Path("/x"), Path(f"/x/AC{version}/Add-Ons")), None, [], {},
               "state", action, True)


def _fake_tapir_run(monkeypatch, rows):
    """A run that offers rows to confirm_rows and records what it gets back."""
    got = {}

    def fake_run(**kw):
        got.update(kw)
        callback = kw.get("confirm_rows")
        # The real run only asks when some row has something to do.
        if callback is not None and any(r.action in ("install", "replace") for r in rows):
            got["picked"] = callback(rows)
        return Report(load_pinned(), rows, [], kw["dry_run"])
    monkeypatch.setattr(tapir_run_mod, "run", fake_run)
    return got


async def _tool(tool, args):
    async with Client(build_server(mode="full", confirm_forms=True)) as client:
        result = await client.call_tool(tool, args)
    return json.loads(result.content[0].text)


async def test_install_tapir_form_lists_each_install(monkeypatch):
    rows = [_row(28, "install"), _row(29, "replace"), _row(27, "skip")]
    got = _fake_tapir_run(monkeypatch, rows)
    shown = _stub_confirm(monkeypatch, Outcome.ACCEPTED)
    result = await _tool("install_tapir", {"confirm": True})
    message = shown[0]
    assert load_pinned().version in message
    assert "Archicad 28" in message and "Archicad 29" in message
    assert "Archicad 27" not in message
    assert "replaces" in message and "restart" in message
    assert got["picked"] == rows and result["confirmed_in_form"] is True


async def test_install_tapir_declined_installs_nothing(monkeypatch):
    got = _fake_tapir_run(monkeypatch, [_row(28, "install")])
    _stub_confirm(monkeypatch, Outcome.DECLINED)
    result = await _tool("install_tapir", {"confirm": True})
    assert got["picked"] == []
    assert result == {"declined": True, "note": ask.DECLINED_NOTE}


async def test_install_tapir_dry_run_never_asks(monkeypatch):
    got = _fake_tapir_run(monkeypatch, [_row(28, "install")])
    shown = _stub_confirm(monkeypatch, Outcome.DECLINED)
    result = await _tool("install_tapir", {})
    assert shown == [] and got["confirm_rows"] is None and result["dry_run"] is True


async def test_install_tapir_with_nothing_to_install_never_asks(monkeypatch):
    _fake_tapir_run(monkeypatch, [_row(28, "skip")])
    shown = _stub_confirm(monkeypatch, Outcome.DECLINED)
    result = await _tool("install_tapir", {"confirm": True})
    assert shown == [] and "declined" not in result


async def test_install_tapir_unavailable_acts_as_today(monkeypatch):
    rows = [_row(28, "install")]
    got = _fake_tapir_run(monkeypatch, rows)
    _stub_confirm(monkeypatch, Outcome.UNAVAILABLE)
    result = await _tool("install_tapir", {"confirm": True})
    assert got["picked"] == rows and "declined" not in result
    assert "confirmed_in_form" not in result


async def test_install_tapir_failed_form_installs_nothing(monkeypatch):
    got = _fake_tapir_run(monkeypatch, [_row(28, "install")])
    _stub_confirm(monkeypatch, Outcome.FAILED)
    result = await _tool("install_tapir", {"confirm": True})
    assert got["picked"] == []
    assert result == {"declined": True, "note": ask.FAILED_NOTE}


def _ext_tool(monkeypatch, tmp_path, client):
    real = extension_update.run

    def run(**kw):
        return real(prefix=ext._runtime(tmp_path), client=client, platform="darwin",
                    folder=tmp_path / "update", **kw)
    monkeypatch.setattr(extension_update, "run", run)


def _downloaded(requests):
    return [h for h in requests if h != "api.github.com"]


async def test_update_extension_asks_before_downloading(monkeypatch, tmp_path):
    client, requests = ext._github()
    opened = []
    monkeypatch.setattr(extension_update, "open_bundle", lambda p, pl: opened.append(p))
    _ext_tool(monkeypatch, tmp_path, client)
    _stub_confirm(monkeypatch, Outcome.DECLINED)
    result = await _tool("update_extension", {"confirm": True})
    assert result == {"declined": True, "note": ask.DECLINED_NOTE}
    assert _downloaded(requests) == [] and opened == []


async def test_update_extension_accepted_downloads_and_opens(monkeypatch, tmp_path):
    client, _ = ext._github()
    opened = []
    monkeypatch.setattr(extension_update, "open_bundle", lambda p, pl: opened.append(p))
    _ext_tool(monkeypatch, tmp_path, client)
    shown = _stub_confirm(monkeypatch, Outcome.ACCEPTED)
    result = await _tool("update_extension", {"confirm": True})
    assert "0.13.1" in shown[0] and "0.14.0" in shown[0] and "install dialog" in shown[0]
    assert result["confirmed_in_form"] is True and result["opened"] is True
    assert len(opened) == 1


async def test_update_extension_with_nothing_to_update_never_asks(monkeypatch, tmp_path):
    client, _ = ext._github()
    monkeypatch.setattr(extension_update, "open_bundle", lambda p, pl: None)
    real = extension_update.run
    monkeypatch.setattr(extension_update, "run", lambda **kw: real(
        prefix=ext._runtime(tmp_path, "0.14.0"), client=client, platform="darwin",
        folder=tmp_path / "update", **kw))
    shown = _stub_confirm(monkeypatch, Outcome.DECLINED)
    result = await _tool("update_extension", {"confirm": True})
    assert shown == [] and result["next_step"] == "Nothing to update."


async def test_update_extension_dry_run_never_asks(monkeypatch, tmp_path):
    client, _ = ext._github()
    _ext_tool(monkeypatch, tmp_path, client)
    shown = _stub_confirm(monkeypatch, Outcome.DECLINED)
    result = await _tool("update_extension", {})
    assert shown == [] and result["dry_run"] is True


async def test_update_extension_unavailable_acts_as_today(monkeypatch, tmp_path):
    client, _ = ext._github()
    opened = []
    monkeypatch.setattr(extension_update, "open_bundle", lambda p, pl: opened.append(p))
    _ext_tool(monkeypatch, tmp_path, client)
    _stub_confirm(monkeypatch, Outcome.UNAVAILABLE)
    result = await _tool("update_extension", {"confirm": True})
    assert result["opened"] is True and "confirmed_in_form" not in result and len(opened) == 1


async def test_update_extension_failed_form_downloads_nothing(monkeypatch, tmp_path):
    client, requests = ext._github()
    _ext_tool(monkeypatch, tmp_path, client)
    _stub_confirm(monkeypatch, Outcome.FAILED)
    result = await _tool("update_extension", {"confirm": True})
    assert result == {"declined": True, "note": ask.FAILED_NOTE}
    assert _downloaded(requests) == []
