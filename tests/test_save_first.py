"""On Archicad 29 the first element property read per project and session offers a save."""
import base64
import json

import pytest
from fastmcp import Client, FastMCP
from multiconn_archicad.errors import TapirCommandError

import archicad_mcp.gdl.tools as gdl_tools
import archicad_mcp.scripting.tools as tools_mod
from archicad_mcp import save_first
from archicad_mcp.connection import ArchicadConnection, InstanceInfo
from archicad_mcp.gateway.registry import classify_access
from archicad_mcp.save_first import CANCEL, READ_WITHOUT_SAVING, SAVE_THEN_READ
from archicad_mcp.server import build_server
from tests import test_mutate
from tests.conftest import FakeCore
from tests.element_data_fakes import OBJ, FakeModel
from tests.fixtures import api_replays
from tests.fixtures.modify_project import ModifyProject
from tests.form_fakes import Forms, pick
from tests.test_modify_elements import SLAB_B

server_mod = __import__("archicad_mcp.server", fromlist=["server"])

PORT = 19724
GUID = "00000000-0000-0000-0000-000000000001"
PID = "00000000-0000-0000-0000-0000000000AA"
READ = {"name": "API.GetPropertyValuesOfElements",
        "params": {"elements": [{"elementId": {"guid": GUID}}],
                   "properties": [{"propertyId": {"guid": PID}}]}}
VALUES = {"propertyValuesForElements": [{"propertyValues": [
    {"propertyValue": {"type": "string", "status": "normal", "value": "EI30"}}]}]}
ALL_OPTIONS = [SAVE_THEN_READ, READ_WITHOUT_SAVING, CANCEL]
NO_SAVE = [READ_WITHOUT_SAVING, CANCEL]
TEAMWORK = ("teamwork://user@example.com:eyJhbGciOiJIUzI1NiJ9.cmVmcmVzaA.s1g"
            "@bimcloud.example.com:443/Projects/MCP-Test")


def _info(name="MCP-Test", **extra):
    return {"projectName": name, "isUntitled": False, "isTeamwork": False,
            "projectLocation": f"/p/{name}.pln", "projectPath": f"/p/{name}.pln", **extra}


def _core(version=29, tapir=True, info=None, save=None):
    official = {**api_replays.OFFICIAL,
                "API.GetProductInfo": {"version": version, "buildNumber": 5100},
                "API.IsAddOnCommandAvailable": {"available": tapir},
                "API.GetPropertyValuesOfElements": VALUES}
    return FakeCore(official=official,
                    tapir={**api_replays.TAPIR,
                           "GetProjectInfo": info if info is not None else _info(),
                           "SaveProject": save if save is not None else {},
                           "DeleteElements": {"success": True}})


def _calls(core):
    return [name for name, _ in core.calls]


def _serve(monkeypatch, core):
    """Every call gets a new connection, as get_connection gives one."""
    monkeypatch.setattr(server_mod, "get_connection",
                        lambda port: ArchicadConnection(PORT, core=core))


async def _tool(client, tool, args):
    result = await client.call_tool(tool, args)
    return json.loads(result.content[0].text)


async def _reads(monkeypatch, core, forms, times=1, *, server=None):
    _serve(monkeypatch, core)
    async with Client(server or build_server(mode="full"),
                      elicitation_handler=forms) as client:
        return [await _tool(client, "execute_read_api_command", READ) for _ in range(times)]


# ---------- the prompt ----------

async def test_first_property_read_on_archicad_29_offers_a_save(monkeypatch):
    forms = Forms(pick(READ_WITHOUT_SAVING))
    (result,) = await _reads(monkeypatch, _core(), forms)
    assert result == VALUES
    assert forms.shown[0].options == ALL_OPTIONS
    message = forms.shown[0].message
    assert "MCP-Test" in message and "crashed Archicad" in message
    assert "Archicad 29" in message and "Save first?" in message


async def test_save_then_read_saves_before_reading(monkeypatch):
    core = _core()
    (result,) = await _reads(monkeypatch, core, Forms(pick(SAVE_THEN_READ)))
    assert result == VALUES
    calls = _calls(core)
    assert calls.index("SaveProject") < calls.index("API.GetPropertyValuesOfElements")


async def test_the_answer_is_remembered_for_the_session_and_project(monkeypatch):
    core, forms = _core(), Forms(pick(READ_WITHOUT_SAVING))
    results = await _reads(monkeypatch, core, forms, times=2)
    assert results == [VALUES, VALUES] and len(forms.shown) == 1
    assert _calls(core).count("API.GetPropertyValuesOfElements") == 2


async def test_a_new_session_asks_again(monkeypatch):
    core, forms = _core(), Forms(pick(READ_WITHOUT_SAVING))
    server = build_server(mode="full")
    await _reads(monkeypatch, core, forms, server=server)
    await _reads(monkeypatch, core, forms, server=server)
    assert len(forms.shown) == 2


async def test_a_different_project_on_the_same_port_asks_again(monkeypatch):
    core, forms = _core(), Forms(pick(READ_WITHOUT_SAVING))
    _serve(monkeypatch, core)
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        await _tool(client, "execute_read_api_command", READ)
        core.tapir_responses["GetProjectInfo"] = _info("Real project")
        await _tool(client, "execute_read_api_command", READ)
        core.tapir_responses["GetProjectInfo"] = _info("MCP-Test")
        await _tool(client, "execute_read_api_command", READ)
    assert len(forms.shown) == 2
    assert "Real project" in forms.shown[1].message


async def test_a_failed_save_stops_the_read(monkeypatch):
    def refuse(_):
        raise TapirCommandError(message="Failed to save the project.", code=3)
    core = _core(save=refuse)
    (result,) = await _reads(monkeypatch, core, Forms(pick(SAVE_THEN_READ)))
    assert result["error"].startswith(save_first.SAVE_FAILED)
    assert "did not save the project" in result["error"]
    assert "API.GetPropertyValuesOfElements" not in _calls(core)


async def test_a_failed_save_asks_again_next_time(monkeypatch):
    def refuse(_):
        raise TapirCommandError(message="Failed to save the project.", code=3)
    core = _core(save=refuse)
    forms = Forms(pick(SAVE_THEN_READ), pick(READ_WITHOUT_SAVING))
    first, second = await _reads(monkeypatch, core, forms, times=2)
    assert "error" in first and second == VALUES and len(forms.shown) == 2


async def test_untitled_offers_no_save(monkeypatch):
    forms = Forms(pick(READ_WITHOUT_SAVING))
    core = _core(info=_info("", isUntitled=True, projectLocation=None, projectPath=None))
    (result,) = await _reads(monkeypatch, core, forms)
    assert result == VALUES and forms.shown[0].options == NO_SAVE
    assert "never been saved" in forms.shown[0].message
    assert "File > Save As" in forms.shown[0].message


async def test_without_tapir_offers_no_save(monkeypatch):
    forms = Forms(pick(READ_WITHOUT_SAVING))
    core = _core(tapir=False)
    (result,) = await _reads(monkeypatch, core, forms)
    assert result == VALUES and forms.shown[0].options == NO_SAVE
    message = forms.shown[0].message
    assert "Tapir" in message and "File > Save in Archicad" in message
    assert f"port {PORT}" in message
    assert "GetProjectInfo" not in _calls(core)


async def test_without_tapir_the_port_is_remembered(monkeypatch):
    forms = Forms(pick(READ_WITHOUT_SAVING))
    await _reads(monkeypatch, _core(tapir=False), forms, times=2)
    assert len(forms.shown) == 1


@pytest.mark.parametrize("answer", [pick(CANCEL), "cancel", "decline"])
async def test_cancel_stops_the_read_and_asks_again_next_time(monkeypatch, answer):
    core = _core()
    forms = Forms(answer, pick(READ_WITHOUT_SAVING))
    first, second = await _reads(monkeypatch, core, forms, times=2)
    assert first == {"error": save_first.CANCELLED_READ}
    assert second == VALUES and len(forms.shown) == 2
    assert _calls(core).count("API.GetPropertyValuesOfElements") == 1


async def test_a_failed_form_reads_as_today_and_asks_again(monkeypatch):
    forms = Forms("raise", pick(READ_WITHOUT_SAVING))
    first, second = await _reads(monkeypatch, _core(), forms, times=2)
    assert first == VALUES and second == VALUES and len(forms.shown) == 2


async def test_a_failing_project_info_read_reads_as_today_and_remembers_nothing(monkeypatch):
    def fail(_):
        raise TapirCommandError(message="GetProjectInfo failed", code=1)
    core, forms = _core(info=fail), Forms(pick(READ_WITHOUT_SAVING))
    _serve(monkeypatch, core)
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        first = await _tool(client, "execute_read_api_command", READ)
        second = await _tool(client, "execute_read_api_command", READ)
        assert first == VALUES and second == VALUES and forms.shown == []
        core.tapir_responses["GetProjectInfo"] = _info()
        assert await _tool(client, "execute_read_api_command", READ) == VALUES
    assert len(forms.shown) == 1


async def test_a_save_that_left_the_file_untouched_stops_the_read(monkeypatch, tmp_path):
    plan = tmp_path / "MCP-Test.pln"
    plan.write_bytes(b"pln")  # the fake SaveProject never touches it
    core = _core(info=_info(projectLocation=str(plan), projectPath=str(plan)))
    forms = Forms(pick(SAVE_THEN_READ), pick(READ_WITHOUT_SAVING))
    first, second = await _reads(monkeypatch, core, forms, times=2)
    assert first["error"].startswith(save_first.SAVE_UNCONFIRMED)
    assert "Treat the work as unsaved" in first["error"]
    assert second == VALUES and len(forms.shown) == 2  # not remembered
    assert _calls(core).count("API.GetPropertyValuesOfElements") == 1


async def test_attribute_property_reads_never_ask(monkeypatch):
    core, forms = _core(), Forms(pick(CANCEL))
    core.tapir_responses["GetPropertyValuesOfAttributes"] = {"propertyValuesForAttributes": []}
    _serve(monkeypatch, core)
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        result = await _tool(client, "execute_read_api_command",
                             {"name": "GetPropertyValuesOfAttributes",
                              "params": {"attributeIds": [{"attributeId": {"guid": GUID}}],
                                         "properties": [{"propertyId": {"guid": PID}}]}})
    assert result == {"propertyValuesForAttributes": []} and forms.shown == []


async def test_archicad_30_never_asks(monkeypatch):
    forms = Forms(pick(READ_WITHOUT_SAVING))
    (result,) = await _reads(monkeypatch, _core(version=30), forms)
    assert result == VALUES and forms.shown == []


async def test_without_forms_reads_as_today_with_no_extra_calls(monkeypatch):
    core = _core()
    (result,) = await _reads(monkeypatch, core, None)
    assert result == VALUES
    assert _calls(core) == ["API.GetPropertyValuesOfElements"]


async def test_with_forms_off_reads_as_today_with_no_extra_calls(monkeypatch):
    core, forms = _core(), Forms(pick(CANCEL))
    (result,) = await _reads(monkeypatch, core, forms,
                             server=build_server(mode="full", forms=False))
    assert result == VALUES and forms.shown == []
    assert _calls(core) == ["API.GetPropertyValuesOfElements"]


def test_without_a_request_context_nothing_is_asked_or_read():
    core = _core()
    conn = ArchicadConnection(PORT, core=core)
    assert conn.official(READ["name"], READ["params"]) == VALUES
    assert _calls(core) == ["API.GetPropertyValuesOfElements"]
    assert conn.save_checked is False and conn.wrote is False


async def test_definition_reads_never_ask(monkeypatch):
    core, forms = _core(), Forms(pick(CANCEL))
    _serve(monkeypatch, core)
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        result = await _tool(client, "execute_read_api_command",
                             {"name": "API.GetDetailsOfProperties",
                              "params": {"properties": [{"propertyId": {"guid": PID}}]}})
    assert "error" not in result and forms.shown == []


async def test_a_tapir_property_read_asks_too(monkeypatch):
    core, forms = _core(), Forms(pick(CANCEL))
    _serve(monkeypatch, core)
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        result = await _tool(client, "execute_read_api_command",
                             {"name": "GetPropertyValuesOfElements",
                              "params": READ["params"]})
    assert result == {"error": save_first.CANCELLED_READ}
    assert forms.shown[0].options == ALL_OPTIONS
    assert "GetPropertyValuesOfElements" not in _calls(core)


async def test_teamwork_message_says_nothing_is_sent_and_has_no_location(monkeypatch):
    forms = Forms(pick(READ_WITHOUT_SAVING))
    core = _core(info=_info(isTeamwork=True, projectLocation=TEAMWORK,
                            projectPath=TEAMWORK))
    await _reads(monkeypatch, core, forms)
    message = forms.shown[0].message
    assert "nothing is sent" in message and "MCP-Test" in message
    assert forms.shown[0].options == ALL_OPTIONS
    for secret in ("eyJ", "user@example.com", "bimcloud.example.com", "Projects/"):
        assert secret not in message


# ---------- save_project counts as saved ----------

async def test_a_successful_save_project_counts_as_saved(monkeypatch):
    core, forms = _core(), Forms("accept")
    _serve(monkeypatch, core)
    async with Client(build_server(mode="full", confirm_forms=True), elicitation_handler=forms) as client:
        saved = await _tool(client, "save_project", {"confirm": True})
        result = await _tool(client, "execute_read_api_command", READ)
    assert saved["saved"] is True and result == VALUES
    assert len(forms.shown) == 1 and forms.shown[0].options is None


async def test_a_declined_save_project_does_not_count(monkeypatch):
    core, forms = _core(), Forms("decline", pick(READ_WITHOUT_SAVING))
    _serve(monkeypatch, core)
    async with Client(build_server(mode="full", confirm_forms=True), elicitation_handler=forms) as client:
        await _tool(client, "save_project", {"confirm": True})
        await _tool(client, "execute_read_api_command", READ)
    assert len(forms.shown) == 2 and forms.shown[1].options == ALL_OPTIONS


async def test_save_project_without_forms_adds_no_calls(monkeypatch):
    core = _core()
    _serve(monkeypatch, core)
    async with Client(build_server(mode="full", confirm_forms=True)) as client:
        assert (await _tool(client, "save_project", {"confirm": True}))["saved"] is True
    assert _calls(core).count("GetProjectInfo") == 1


# ---------- where the read sits in a tool ----------

async def test_save_prompt_comes_before_the_delete_form(monkeypatch):
    project = test_mutate.Project(floor_plan=["a", "b"], element_locked={"a"})
    conn = project.connect()
    monkeypatch.setattr(server_mod, "get_connection", lambda port: conn)
    forms = Forms(pick(READ_WITHOUT_SAVING), "accept")
    async with Client(build_server(mode="full", confirm_forms=True), elicitation_handler=forms) as client:
        result = await _tool(client, "delete_elements", {"guids": ["a", "b"], "confirm": True})
    assert result["deleted"] == 1 and result["confirmed_in_form"] is True
    assert forms.shown[0].options == ALL_OPTIONS
    assert forms.shown[1].options is None and "Delete 1 element" in forms.shown[1].message


async def test_with_confirmations_off_only_the_save_offer_shows_before_a_delete(monkeypatch):
    project = test_mutate.Project(floor_plan=["a", "b"], element_locked={"a"})
    conn = project.connect()
    monkeypatch.setattr(server_mod, "get_connection", lambda port: conn)
    forms = Forms(pick(READ_WITHOUT_SAVING), "decline")
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        result = await _tool(client, "delete_elements", {"guids": ["a", "b"], "confirm": True})
    assert result["deleted"] == 1 and "confirmed_in_form" not in result
    assert [s.options for s in forms.shown] == [ALL_OPTIONS]


async def test_a_cancelled_save_prompt_stops_the_delete_before_its_form(monkeypatch):
    project = test_mutate.Project(floor_plan=["a", "b"], element_locked={"a"})
    conn = project.connect()
    monkeypatch.setattr(server_mod, "get_connection", lambda port: conn)
    forms = Forms(pick(CANCEL), "accept")
    async with Client(build_server(mode="full", confirm_forms=True), elicitation_handler=forms) as client:
        result = await _tool(client, "delete_elements", {"guids": ["a", "b"], "confirm": True})
    assert result == {"error": save_first.CANCELLED_READ}
    assert len(forms.shown) == 1 and "DeleteElements" not in _calls(project.core)


async def test_save_prompt_comes_before_the_move_form(monkeypatch):
    project = test_mutate.Project(floor_plan=["a", "b"], element_locked={"a"})
    conn = project.connect()
    monkeypatch.setattr(server_mod, "get_connection", lambda port: conn)
    forms = Forms(pick(READ_WITHOUT_SAVING), "accept")
    async with Client(build_server(mode="full", confirm_forms=True), elicitation_handler=forms) as client:
        result = await _tool(client, "move_elements", {"guids": ["a", "b"], "confirm": True,
                                                        "vector": test_mutate.VECTOR})
    assert result["moved"] == 1
    assert forms.shown[0].options == ALL_OPTIONS
    assert "Move 1 element" in forms.shown[1].message


async def test_set_element_data_asks_at_its_plan_read(monkeypatch):
    model = FakeModel()
    monkeypatch.setattr(server_mod, "get_connection", lambda port: model.conn())
    forms = Forms(pick(CANCEL))
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        result = await _tool(client, "set_element_data", {
            "changes": [{"guid": OBJ, "property": "Office/Status", "value": "new"}],
            "dry_run": False})
    assert result == {"error": save_first.CANCELLED_READ}
    assert forms.shown[0].options[0] == SAVE_THEN_READ
    assert "API.SetPropertyValuesOfElements" not in _calls(model.core)


async def test_modify_elements_dry_run_asks_at_its_lock_read(monkeypatch):
    project = ModifyProject()
    monkeypatch.setattr(server_mod, "get_connection", lambda port: project.connect())
    forms = Forms(pick(READ_WITHOUT_SAVING))
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        result = await _tool(client, "modify_elements",
                             {"changes": [{"guid": SLAB_B, "thickness": 0.25}]})
    assert result["planned_count"] == 1
    assert forms.shown[0].options == ALL_OPTIONS


async def test_create_elements_asks_before_writing(monkeypatch):
    core, forms = _core(), Forms("cancel")
    _serve(monkeypatch, core)
    items = [{"begCoordinate": {"x": 0, "y": 0}, "endCoordinate": {"x": 1, "y": 0}}]
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        result = await _tool(client, "create_elements",
                             {"element_type": "wall", "items": items, "dry_run": False})
    assert result == {"error": save_first.CANCELLED_READ}
    assert forms.shown[0].options == ALL_OPTIONS
    assert not [c for c in _calls(core) if c.startswith("Create")]


async def test_a_create_schema_request_never_asks(monkeypatch):
    core, forms = _core(), Forms(pick(CANCEL))
    _serve(monkeypatch, core)
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        schema = await _tool(client, "create_elements",
                             {"element_type": "wall", "items": [], "dry_run": False})
    assert "item_schema" in schema and forms.shown == []


async def test_no_prompt_after_a_write_on_the_same_connection():
    core, forms = _core(), Forms(pick(CANCEL))
    mcp = FastMCP("t")
    mcp.archicad_forms = True

    @mcp.tool
    def write_then_read() -> dict:
        conn = ArchicadConnection(PORT, core=core)
        conn.tapir("DeleteElements", {"elements": []})
        return conn.official(READ["name"], READ["params"])

    async with Client(mcp, elicitation_handler=forms) as client:
        result = await _tool(client, "write_then_read", {})
    assert result == VALUES and forms.shown == []


def test_property_reads_and_writes_are_classified():
    assert classify_access("API.GetPropertyValuesOfElements") == "read"
    assert classify_access("GetProjectInfo") == "read"
    assert classify_access("API.GetProductInfo") == "read"
    assert classify_access("API.IsAddOnCommandAvailable") == "read"
    assert classify_access("GetAddOnVersion") == "read"
    assert classify_access("FilterElements") == "read"
    assert classify_access("DeleteElements") == "write"
    assert classify_access("SaveProject") == "write"


def test_the_hook_flags_writes_and_not_reads():
    conn = ArchicadConnection(PORT, core=_core())
    conn.official("API.GetProductInfo")
    conn.tapir("GetProjectInfo")
    assert conn.wrote is False
    conn.tapir("SaveProject")
    assert conn.wrote is True


def test_a_failed_write_still_counts_as_written():
    core = _core()
    conn = ArchicadConnection(PORT, core=core)
    with pytest.raises(TapirCommandError):
        conn.tapir("MoveElements", {})
    assert conn.wrote is True


# ---------- scripts ----------

INFO = InstanceInfo(port=PORT, version=29, build=5100, project_name="MCP-Test",
                    tapir_available=True, tapir_version="2.2.0")


def _scripts(monkeypatch, core, reply=None):
    """run_script against `core`; returns the codes the child was started with."""
    started = []
    monkeypatch.setattr(tools_mod, "get_connection",
                        lambda port: ArchicadConnection(PORT, core=core))
    monkeypatch.setattr(tools_mod, "probe_port", lambda port: INFO)
    monkeypatch.setattr(tools_mod, "open_connection",
                        lambda port: ArchicadConnection(port, core=core))

    def run(code, port, timeout_s):
        started.append(code)
        return reply or {"result": 1, "stdout": "", "error": None, "traceback": None,
                         "operations": [], "skipped": []}
    monkeypatch.setattr(tools_mod.child, "run_child", run)
    return started


async def test_run_script_asks_before_the_child_starts(monkeypatch):
    started = _scripts(monkeypatch, _core())
    forms = Forms("cancel")
    async with Client(build_server(mode="full", enable_scripts=True),
                      elicitation_handler=forms) as client:
        result = await _tool(client, "run_script", {"code": "x"})
    assert result == {"error": save_first.CANCELLED_READ} and started == []
    assert forms.shown[0].options == ALL_OPTIONS


async def test_run_script_on_archicad_30_starts_without_a_form(monkeypatch):
    started = _scripts(monkeypatch, _core(version=30))
    forms = Forms("cancel")
    async with Client(build_server(mode="full", enable_scripts=True),
                      elicitation_handler=forms) as client:
        result = await _tool(client, "run_script", {"code": "x"})
    assert result["result"] == 1 and started == ["x"] and forms.shown == []


async def test_apply_changeset_asks_before_writing(monkeypatch):
    written = []
    core = _core()
    core.official_responses["API.SetPropertyValuesOfElements"] = lambda p: (
        written.extend(p["elementPropertyValues"])
        or {"executionResults": [{"success": True}] * len(p["elementPropertyValues"])})
    write = {"guid": GUID, "property": "OFFICE/Fire Rating", "current": None, "new": "EI30",
             "payload": {"elementId": {"guid": GUID}}}
    _scripts(monkeypatch, core, {"result": None, "stdout": "", "error": None,
                                 "traceback": None, "skipped": [],
                                 "operations": [{"kind": "props", "writes": [write]}]})
    server = build_server(mode="full", enable_scripts=True, confirm_forms=True)
    async with Client(server) as client:  # planned where no form can be shown
        cs_id = (await _tool(client, "run_script", {"code": "x"}))["changeset"]["id"]
    forms = Forms("cancel", pick(READ_WITHOUT_SAVING), "accept")
    async with Client(server, elicitation_handler=forms) as client:
        args = {"changeset_id": cs_id, "confirm": True}
        cancelled = await _tool(client, "apply_changeset", args)
        assert cancelled == {"error": save_first.CANCELLED_READ} and written == []
        done = await _tool(client, "apply_changeset", args)
    assert done["applied"] == 1 and done["confirmed_in_form"] is True
    assert [s.options for s in forms.shown] == [ALL_OPTIONS, ALL_OPTIONS, None]


# ---------- deploy_gdl_object ----------

def _deploy_core():
    core = _core()
    core.tapir_responses.update({
        "ReloadLibraries": {}, "InterpretGDLScript3D": {"elementCount": 1},
        "CreateObjects": {"elements": [{"elementId": {"guid": GUID}}]},
        "GetElementPreviewImage": {"previewImage": base64.b64encode(b"png").decode()},
        "FilterElements": lambda p: {"elements": p["elements"]},
        "GetDetailsOfElements": lambda p: {"detailsOfElements": [
            {"error": {"code": -2130313112, "message": "not found"}}
            for _ in p["elements"]]}})
    return core


async def _deploy(monkeypatch, tmp_path, core, forms, keep):
    (tmp_path / "Chair.gsm").write_bytes(b"gsm")
    monkeypatch.setattr(gdl_tools, "get_connection",
                        lambda port: ArchicadConnection(PORT, core=core))
    server = build_server(mode="full", gdl_workspace=tmp_path)
    async with Client(server, elicitation_handler=forms) as client:
        result = await client.call_tool("deploy_gdl_object", {"name": "Chair", "keep": keep})
    return json.loads(result.content[0].text)


async def test_deploy_asks_before_placing_the_probe_it_deletes(monkeypatch, tmp_path):
    core, forms = _deploy_core(), Forms("cancel")
    result = await _deploy(monkeypatch, tmp_path, core, forms, keep=False)
    assert result == {"error": save_first.CANCELLED_READ}
    assert forms.shown[0].options == ALL_OPTIONS
    assert not {"ReloadLibraries", "CreateObjects"} & set(_calls(core))


async def test_a_kept_deploy_deletes_nothing_and_never_asks(monkeypatch, tmp_path):
    core, forms = _deploy_core(), Forms("cancel")
    result = await _deploy(monkeypatch, tmp_path, core, forms, keep=True)
    assert result["kept"] is True and forms.shown == []
    assert "CreateObjects" in _calls(core) and "DeleteElements" not in _calls(core)
