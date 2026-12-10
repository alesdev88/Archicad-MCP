"""With several projects open and no port, the person picks one in a form."""
import json

from fastmcp import Client

from archicad_mcp import connection, picker
from archicad_mcp.connection import InstanceInfo
from archicad_mcp.server import build_server
from tests.conftest import FakeCore
from tests.form_fakes import Forms, pick

server_mod = __import__("archicad_mcp.server", fromlist=["server"])

REAL, TEST = 19723, 19724
REAL_LABEL = "Real (Archicad 29, port 19723)"
TEST_LABEL = "MCP-Test (Archicad 29, port 19724)"


def _info(port, name, **kw):
    return InstanceInfo(port=port, version=29, build=5100, project_name=name,
                        tapir_available=kw.pop("tapir_available", True),
                        tapir_version="2.2.0", **kw)


def _core(name):
    return FakeCore(
        official={"API.GetProductInfo": {"version": 29, "buildNumber": 5100},
                  "API.IsAddOnCommandAvailable": {"available": True}},
        tapir={"GetProjectInfo": lambda _: {"projectName": name, "isTeamwork": False,
                                            "projectPath": f"/p/{name}.pln"},
               "GetStories": {"stories": []}, "GetHotlinks": {"hotlinks": []},
               "GetGeoLocation": {}})


class World:
    def __init__(self, monkeypatch, **names):
        self.instances = [_info(REAL, "Real"), _info(TEST, "MCP-Test")]
        self.cores = {REAL: _core("Real"), TEST: _core("MCP-Test")}
        for key, value in names.items():
            self.cores[int(key[1:])] = _core(value)
        def listing(diagnose=True):
            return list(self.instances)
        monkeypatch.setattr(connection, "discover_instances", listing)
        monkeypatch.setattr(server_mod, "discover_instances", listing)
        monkeypatch.setattr(connection, "probe_port",
                            lambda port, **kw: next(
                                (i for i in self.instances if i.port == port), None))
        monkeypatch.setattr(connection, "CoreCommands", lambda port: self.cores[int(port)])

    def only(self, *ports):
        self.instances = [i for i in self.instances if i.port in ports]


async def _call(client, tool="get_project_info", args=None):
    result = await client.call_tool(tool, args or {})
    return json.loads(result.content[0].text)


def _name(result):
    return result["project"]["projectName"]


async def test_several_projects_ask_and_the_choice_is_used(monkeypatch):
    World(monkeypatch)
    forms = Forms(pick("MCP-Test"))
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        assert _name(await _call(client)) == "MCP-Test"
    assert forms.shown[0].options == [REAL_LABEL, TEST_LABEL]


async def test_the_pick_is_remembered_for_the_session(monkeypatch):
    World(monkeypatch)
    forms = Forms(pick("MCP-Test"))
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        await _call(client)
        assert _name(await _call(client)) == "MCP-Test"
    assert len(forms.shown) == 1


async def test_a_new_session_asks_again(monkeypatch):
    World(monkeypatch)
    forms = Forms(pick("MCP-Test"))
    server = build_server(mode="full")
    async with Client(server, elicitation_handler=forms) as client:
        await _call(client)
    async with Client(server, elicitation_handler=forms) as client:
        await _call(client)
    assert len(forms.shown) == 2


async def test_an_explicit_port_wins_and_keeps_the_pick(monkeypatch):
    World(monkeypatch)
    forms = Forms(pick("MCP-Test"))
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        await _call(client)
        assert _name(await _call(client, args={"port": REAL})) == "Real"
        assert _name(await _call(client)) == "MCP-Test"
    assert len(forms.shown) == 1


async def test_a_vanished_pick_asks_again(monkeypatch):
    world = World(monkeypatch)
    forms = Forms(pick("MCP-Test"), pick("Real"))
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        await _call(client)
        world.only(REAL)
        assert _name(await _call(client)) == "Real"
    assert forms.shown[1].options == [REAL_LABEL]
    assert "no longer answers" in forms.shown[1].message
    assert TEST_LABEL in forms.shown[1].message


async def test_a_different_project_on_the_picked_port_asks_again(monkeypatch):
    world = World(monkeypatch)
    forms = Forms(pick("MCP-Test"), pick("Real copy"))
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        await _call(client)
        world.cores[TEST] = _core("Real copy")
        world.instances[1] = _info(TEST, "Real copy")
        assert _name(await _call(client)) == "Real copy"
    assert len(forms.shown) == 2
    assert "no longer answers" in forms.shown[1].message


async def test_a_replaced_pick_asks_again_with_one_project_left(monkeypatch):
    world = World(monkeypatch)
    forms = Forms(pick("MCP-Test"), pick("Real copy"))
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        await _call(client)
        world.only(TEST)
        world.cores[TEST] = _core("Real copy")
        world.instances = [_info(TEST, "Real copy")]
        assert _name(await _call(client)) == "Real copy"
    assert len(forms.shown) == 2


async def test_declining_the_pick_is_an_error_without_names(monkeypatch):
    World(monkeypatch)
    forms = Forms("decline")
    async with Client(build_server(mode="verdicts"), elicitation_handler=forms) as client:
        result = await _call(client, "get_model_summary")
    assert result == {"error": picker.NO_PROJECT_CHOSEN}
    assert "MCP-Test" not in json.dumps(result) and "Real" not in json.dumps(result)


async def test_without_forms_several_projects_keep_todays_error(monkeypatch):
    world = World(monkeypatch)
    async with Client(build_server(mode="full")) as client:
        result = await _call(client)
    assert "Multiple Archicad instances running" in result["error"]
    assert all(core.calls == [] for core in world.cores.values())


async def test_with_forms_off_several_projects_keep_todays_error(monkeypatch):
    World(monkeypatch)
    forms = Forms(pick("MCP-Test"))
    async with Client(build_server(mode="full", forms=False),
                      elicitation_handler=forms) as client:
        result = await _call(client)
    assert "Multiple Archicad instances running" in result["error"]
    assert forms.shown == []


async def test_a_failed_pick_keeps_todays_error(monkeypatch):
    World(monkeypatch)
    async with Client(build_server(mode="full"),
                      elicitation_handler=Forms("raise")) as client:
        result = await _call(client)
    assert "Multiple Archicad instances running" in result["error"]


async def test_one_project_never_asks(monkeypatch):
    World(monkeypatch).only(TEST)
    forms = Forms(pick("MCP-Test"))
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        assert _name(await _call(client)) == "MCP-Test"
    assert forms.shown == []


async def test_a_default_port_never_asks(monkeypatch):
    World(monkeypatch)
    forms = Forms(pick("MCP-Test"))
    async with Client(build_server(mode="full", port=REAL), elicitation_handler=forms) as client:
        assert _name(await _call(client)) == "Real"
    assert forms.shown == []


async def test_list_instances_marks_the_pick_in_full_mode_only(monkeypatch):
    World(monkeypatch)
    forms = Forms(pick("MCP-Test"))
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        before = await _call(client, "list_instances")
        await _call(client)
        after = await _call(client, "list_instances")
    assert not any("picked" in i for i in before["instances"])
    assert [i["port"] for i in after["instances"] if i.get("picked")] == [TEST]
    async with Client(build_server(mode="verdicts"),
                      elicitation_handler=Forms(pick("MCP-Test"))) as client:
        await _call(client, "get_model_summary")
        listed = await _call(client, "list_instances")
    assert not any("picked" in i for i in listed["instances"])


def test_option_labels():
    assert picker.option_label(_info(REAL, "")) == "Untitled (Archicad 29, port 19723)"
    assert picker.option_label(_info(REAL, None, tapir_available=False)) == (
        "Project name unknown, Tapir is missing (Archicad 29, port 19723)")
    assert picker.option_label(_info(REAL, "Real")) == REAL_LABEL


async def test_a_busy_picked_project_gives_the_busy_error_without_reading_it(monkeypatch):
    world = World(monkeypatch)
    forms = Forms(pick("MCP-Test"))
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        await _call(client)
        world.instances[1] = _info(TEST, None, tapir_available=False,
                                   status_error="timed out after 2 s on API.IsAddOnCommandAvailable")
        calls = len(world.cores[TEST].calls)
        result = await _call(client)
        assert "probably busy" in result["error"] and "MCP-Test" not in result["error"]
        assert len(world.cores[TEST].calls) == calls
        world.instances[1] = _info(TEST, "MCP-Test")
        assert _name(await _call(client)) == "MCP-Test"
    assert len(forms.shown) == 1


async def test_a_timed_out_identity_read_is_not_a_match(monkeypatch):
    from multiconn_archicad.errors import CommandTimeoutError
    world = World(monkeypatch)
    forms = Forms(pick("MCP-Test"), pick("MCP-Test"))
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        await _call(client)
        def hang(_):
            raise CommandTimeoutError("busy")
        world.cores[TEST].tapir_responses["GetProjectInfo"] = hang
        await _call(client)
    assert len(forms.shown) == 2


# ---------- a lost pick is replaced only by a choice in a form ----------

async def test_a_lost_pick_with_a_failed_form_does_not_move_to_the_project_left(monkeypatch):
    world = World(monkeypatch)
    forms = Forms(pick("MCP-Test"), "raise")
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        await _call(client)
        world.only(REAL)
        result = await _call(client)
    assert result == {"error": picker.PICK_LOST}
    assert "Real" not in result["error"] and "MCP-Test" not in result["error"]
    assert world.cores[REAL].calls == []


async def test_a_lost_pick_with_a_failed_form_names_no_project_in_verdicts_mode(monkeypatch):
    world = World(monkeypatch)
    forms = Forms(pick("MCP-Test"), "raise")
    async with Client(build_server(mode="verdicts"), elicitation_handler=forms) as client:
        await _call(client, "get_model_summary")
        world.only(REAL)
        result = await _call(client, "get_model_summary")
    assert result == {"error": picker.PICK_LOST}
    assert world.cores[REAL].calls == []


async def test_a_declined_re_pick_keeps_asking_instead_of_using_the_project_left(monkeypatch):
    world = World(monkeypatch)
    forms = Forms(pick("MCP-Test"), "decline", pick("Real"))
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        await _call(client)
        world.only(REAL)
        assert await _call(client) == {"error": picker.NO_PROJECT_CHOSEN}
        assert world.cores[REAL].calls == []
        assert _name(await _call(client)) == "Real"
    assert len(forms.shown) == 3 and "no longer answers" in forms.shown[2].message


async def test_a_lost_pick_outlasts_a_moment_with_no_project_open(monkeypatch):
    world = World(monkeypatch)
    forms = Forms(pick("MCP-Test"), pick("Real"))
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        await _call(client)
        world.instances = [_info(TEST, None, tapir_available=False, project_open=False,
                                 status_error="code 4001: Invalid program status")]
        assert "refused the API request" in (await _call(client))["error"]
        world.instances = [_info(REAL, "Real")]
        assert _name(await _call(client)) == "Real"
    assert len(forms.shown) == 2 and "no longer answers" in forms.shown[1].message


async def test_a_pick_whose_identity_could_not_be_read_is_asked_plainly_again(monkeypatch):
    from multiconn_archicad.errors import CommandTimeoutError
    world = World(monkeypatch)
    readable = world.cores[TEST].tapir_responses["GetProjectInfo"]

    def hang(_):
        raise CommandTimeoutError("busy")
    world.cores[TEST].tapir_responses["GetProjectInfo"] = hang
    forms = Forms(pick("MCP-Test"))
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        await _call(client)
        world.cores[TEST].tapir_responses["GetProjectInfo"] = readable
        assert _name(await _call(client)) == "MCP-Test"
        assert _name(await _call(client)) == "MCP-Test"
    assert len(forms.shown) == 2
    assert forms.shown[1].message.startswith("Several Archicad projects are open")
    assert "no longer answers" not in forms.shown[1].message


async def test_a_pick_without_tapir_remembers_the_port_alone(monkeypatch):
    world = World(monkeypatch)
    world.instances[1] = _info(TEST, None, tapir_available=False)
    world.cores[TEST].official_responses["API.IsAddOnCommandAvailable"] = {"available": False}
    forms = Forms(pick("Tapir is missing"))
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        first = await _call(client)
        second = await _call(client)
    assert "error" not in first and "error" not in second
    assert len(forms.shown) == 1
    assert forms.shown[0].options[1] == (
        "Project name unknown, Tapir is missing (Archicad 29, port 19724)")
    assert world.cores[REAL].calls == []


async def test_list_instances_does_not_mark_a_pick_replaced_on_its_port(monkeypatch):
    world = World(monkeypatch)
    forms = Forms(pick("MCP-Test"))
    async with Client(build_server(mode="full"), elicitation_handler=forms) as client:
        await _call(client)
        world.cores[TEST] = _core("Real copy")
        world.instances[1] = _info(TEST, "Real copy")
        listed = await _call(client, "list_instances")
    assert not any(i.get("picked") for i in listed["instances"])
    assert world.cores[TEST].calls == []  # the mark reads nothing from Archicad
