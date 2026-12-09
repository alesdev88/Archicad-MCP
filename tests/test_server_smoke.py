import json

from fastmcp import Client

import archicad_mcp.server as server_mod
from archicad_mcp.connection import ArchicadConnection
from archicad_mcp.core.part_records import PartRecord, PartRecords
from archicad_mcp.server import build_server
from tests.fixtures.learned_parts import bed_record
from tests.fixtures.modify_project import ModifyProject
from tests.test_part_learning import Fake


async def test_verdicts_mode_omits_the_schedule_scheme_tools():
    mcp = build_server(mode="verdicts")
    async with Client(mcp) as client:
        names = {t.name for t in await client.list_tools()}
    assert "read_schedule_scheme" not in names
    assert "edit_schedule_scheme" not in names
    assert "validate_schedule_scheme" not in names


LIBRARY_PART_TOOLS = {"learn_library_part", "record_library_part", "list_library_part_records"}


async def test_the_three_tools_exist_in_full_mode_only():
    async with Client(build_server(mode="full")) as client:
        full = {t.name for t in await client.list_tools()}
    async with Client(build_server(mode="verdicts")) as client:
        verdicts = {t.name for t in await client.list_tools()}
    assert LIBRARY_PART_TOOLS <= full
    assert not LIBRARY_PART_TOOLS & verdicts


async def _descriptions():
    async with Client(build_server(mode="full")) as client:
        return {t.name: t.description for t in await client.list_tools()}


async def test_no_tool_description_has_an_em_or_en_dash():
    for name, text in (await _descriptions()).items():
        assert not {"\N{EM DASH}", "\N{EN DASH}"} & set(text), name


async def test_the_descriptions_say_what_could_not_be_read():
    text = {name: " ".join(t.split()) for name, t in (await _descriptions()).items()}
    assert ("'not_read' lists the properties nothing could read on some elements, with the "
            "reason (the official API refuses them, and Tapir 2.0.0 or newer was not there "
            "or did not answer); such a pair matches no operator, so check it before "
            "trusting a count.") in text["find_elements"]
    assert ("What could not be read for an element (a kind, a property or the layer) is "
            "named in its 'unreadable' with the reason; a property the official API refuses "
            "(on 2D elements and sub-elements, and definitions it does not support) is read "
            "through Tapir 2.0.0 or newer.") in text["get_element_data"]
    assert "named in its 'unreadable'. " not in text["get_element_data"]
    assert ("with the reason (value type, enum, unknown parameter, a property the official "
            "API cannot read, or an element Archicad would refuse") in text["set_element_data"]
    assert "cannot read cannot be written" not in text["set_element_data"]


async def _call(client, tool, args):
    result = await client.call_tool(tool, args)
    return json.loads(result.content[-1].text)


async def test_recording_and_listing_share_one_store(monkeypatch, tmp_path):
    monkeypatch.setattr("archicad_mcp.core.part_records.data_root", lambda: tmp_path)
    PartRecords().save(PartRecord(name="Bed Double 01", guid="6B4F1A52", kind="object",
                                  learned="2026-10-22", footprint={"xMin": [0.0, 0.0]}))
    async with Client(build_server(mode="full")) as client:
        recorded = await _call(client, "record_library_part",
                               {"name": "Bed Double 01", "head": "+y"})
        listed = await _call(client, "list_library_part_records", {})
        refused = await _call(client, "record_library_part", {"name": "Chair 01", "head": "+y"})
    assert recorded["record"]["head"] == "+y" and recorded["missing"] == ["one_sided"]
    assert [r["head"] for r in listed["records"]] == ["+y"]
    assert listed["path"] == str(tmp_path / "library-parts.json")
    assert "learn_library_part" in refused["error"]


async def test_an_unreadable_file_does_not_stop_the_server_only_the_tools(monkeypatch, tmp_path):
    monkeypatch.setattr("archicad_mcp.core.part_records.data_root", lambda: tmp_path)
    (tmp_path / "library-parts.json").write_text("{broken", encoding="utf-8")
    async with Client(build_server(mode="full")) as client:
        listed = await _call(client, "list_library_part_records", {})
        recorded = await _call(client, "record_library_part", {"name": "A", "head": "+y"})
    assert str(tmp_path / "library-parts.json") in listed["error"]
    assert str(tmp_path / "library-parts.json") in recorded["error"]
    assert (tmp_path / "library-parts.json").read_text(encoding="utf-8") == "{broken"


async def test_learning_hands_back_the_picture_and_stores_the_measurement(monkeypatch, tmp_path):
    monkeypatch.setattr("archicad_mcp.core.part_records.data_root", lambda: tmp_path)
    fake = Fake()
    monkeypatch.setattr(server_mod, "get_connection", lambda port: fake.connection())
    async with Client(build_server(mode="full")) as client:
        result = await client.call_tool("learn_library_part",
                                        {"name": "Bed Double 01", "kind": "object"})
        recorded = await _call(client, "record_library_part",
                               {"name": "Bed Double 01", "head": "+y", "one_sided": False})
    assert [block.type for block in result.content] == ["image", "text"]
    assert result.content[0].mimeType == "image/png"
    reply = json.loads(result.content[1].text)
    assert "png" not in reply and reply["part"] == "Bed Double 01"
    assert reply["next"] == ["head", "one_sided"] and fake.remaining == []
    assert recorded["missing"] == [] and recorded["record"]["footprint"] == reply["measured"]


async def test_learning_names_the_tapir_it_needs_before_placing_anything(monkeypatch, tmp_path):
    monkeypatch.setattr("archicad_mcp.core.part_records.data_root", lambda: tmp_path)
    fake = Fake()
    fake.connection()
    core = fake.core
    core.official_responses["API.IsAddOnCommandAvailable"] = lambda p: {
        "available": p["addOnCommandId"]["commandName"] != "SaveCurrentWindowAsImage"}
    monkeypatch.setattr(server_mod, "get_connection",
                        lambda port: ArchicadConnection(19723, core=core))
    async with Client(build_server(mode="full")) as client:
        result = await client.call_tool("learn_library_part",
                                        {"name": "Bed Double 01", "kind": "object"})
    assert [block.type for block in result.content] == ["text"]
    assert "1.7.2" in json.loads(result.content[0].text)["error"]
    assert fake.created_guids == []


async def test_modify_elements_places_from_the_learned_parts_store(monkeypatch, tmp_path):
    monkeypatch.setattr("archicad_mcp.core.part_records.data_root", lambda: tmp_path)
    bed, part = "5349C8FC-A4BF-3548-A614-77BEB2CE4261", "B5D0A1C2-7E4F-4C11-9A3B-0D6E2F8A1B01"
    PartRecords().save(bed_record(guid=part))
    project = ModifyProject()
    project.set_part(bed, "Bed Double 01", part)
    monkeypatch.setattr(server_mod, "get_connection", lambda port: project.connect())
    placement = {"center": {"x": 2.0, "y": 3.0}, "head": {"x": 0.0, "y": -1.0},
                 "size": {"length": 2.0, "width": 1.6, "height": 0.5}}
    async with Client(build_server(mode="full")) as client:
        out = await _call(client, "modify_elements",
                          {"changes": [{"guid": bed, "placement": placement}]})
    [planned] = out["planned"]
    assert planned["placement"] == {"part": "Bed Double 01"}
    assert set(planned["changes"]) == {"coordinates", "angle", "reflected", "dimensions"}


async def test_modify_elements_replaces_pictures_only_when_asked(monkeypatch):
    project = ModifyProject()
    monkeypatch.setattr(server_mod, "get_connection", lambda port: project.connect())
    change = {"changes": [{"guid": "PICTURE-1", "width": 2.0}], "dry_run": False}
    async with Client(build_server(mode="full")) as client:
        held = await _call(client, "modify_elements", change)
        replaced = await _call(client, "modify_elements", {**change, "replace_pictures": True})
    assert held["modified"] == 0
    assert "Pass replace_pictures=true" in held["skipped"][0]["reason"]
    assert replaced["modified"] == 1
    assert replaced["replaced"] == [{"guid": "PICTURE-1", "new_guid": "PICTURE-1-NEW"}]


async def test_modify_elements_commits_in_one_undo_step_when_asked(monkeypatch):
    project = ModifyProject(version="2.2.0")
    monkeypatch.setattr(server_mod, "get_connection", lambda port: project.connect())
    change = {"changes": [{"guid": "SLAB-B", "thickness": 0.25}], "dry_run": False,
              "one_undo_step": True}
    async with Client(build_server(mode="full")) as client:
        out = await _call(client, "modify_elements", change)
    assert out["modified"] == 1
    assert out["one_undo_step"] == {"undo_name": "modify_elements", "commands": 1}
    [step] = project.sent("ExecuteCommands")
    assert [c["command"] for c in step["commands"]] == ["ModifySlabs"]
