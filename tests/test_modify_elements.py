"""modify_elements planning and dry run, against a fake Tapir built from the
answers recorded on MCP-Test (tests/fixtures/modify_elements)."""
import copy
import math

import pytest

from archicad_mcp.core.modify import modify_elements, plan_changes
from archicad_mcp.core.modify_fields import PICTURE_REPLACED
from archicad_mcp.core.part_records import PartRecords
from tests.fixtures.learned_parts import LEAVES, bed_record, door_record, store
from tests.fixtures.modify_project import ModifyProject

SLAB = "05C7A02F-4251-6F40-8407-67893BEFF6AC"     # SLA - 001, story 0, layer 33
SLAB2 = "8BD33B9C-5B7D-5C46-8B28-9EC1CB9310CC"    # SLA - 002, story 1, z 3.25
OBJECT = "5349C8FC-A4BF-3548-A614-77BEB2CE4261"   # FU - 003, story 0, layer 3
MESH = "D4DB880C-8083-F749-B27F-0886B2D6044B"     # TR - 005, story 1, layer 45
SLAB_B = "SLAB-B"                                 # SLA - 101, Basic, story 0, layer 33

WRITES = ("Modify", "SetDetails", "Move", "SetSuspend", "Lock", "Unlock", "SetGDL")


def _dry(project, changes):
    return modify_elements(project.connect(), changes)


def _reason(out, guid):
    for group in out.get("skipped", []):
        if guid in group["guids"]:
            return group["reason"]
    raise AssertionError(f"{guid} not skipped: {out}")


def _warnings(out, guid):
    return [w["warning"] for w in out.get("warnings", []) if guid in w["guids"]]


def _planned(out, guid):
    [entry] = [p for p in out["planned"] if p["guid"] == guid]
    return entry


def test_dry_run_shows_current_and_new_per_field():
    out = _dry(ModifyProject(), [{"guid": SLAB_B, "layer": "Finish - Floor", "thickness": 0.25}])
    assert out["dry_run"] is True and out["requested"] == 1 and out["planned_count"] == 1
    entry = _planned(out, SLAB_B)
    assert entry["id"] == "SLA - 101" and entry["type"] == "Slab"
    assert entry["changes"] == {
        "layer": {"current": "Structural - Bearing", "new": "Finish - Floor"},
        "thickness": {"current": 0.2, "new": 0.25}}
    assert "skipped" not in out


def test_dry_run_sends_nothing():
    project = ModifyProject()
    project.groups = {OBJECT: "GROUP-1"}
    _dry(project, [{"guid": SLAB, "layer": "Finish - Floor", "story": 1, "keep_elevation": True},
                   {"guid": OBJECT, "angle": 0.5, "draw_order": 1},
                   {"guid": MESH, "level": 0.3}])
    assert not [name for name, _ in project.core.calls if name.startswith(WRITES)]


def test_layer_names_match_exactly_then_trimmed_and_case_insensitive():
    out = _dry(ModifyProject(), [{"guid": SLAB, "layer": "interior - furniture"},
                                 {"guid": OBJECT, "layer": "Nope"}])
    assert _planned(out, SLAB)["changes"]["layer"]["new"] == "Interior - Furniture "
    assert "no layer named 'Nope'" in _reason(out, OBJECT)


def test_story_by_index_or_name():
    out = _dry(ModifyProject(), [{"guid": SLAB2, "story": "Ground Floor"},
                                 {"guid": SLAB, "story": 7},
                                 {"guid": MESH, "story": ""}])
    assert _planned(out, SLAB2)["changes"]["story"] == {"current": 1, "new": 0}
    assert "no story 7" in _reason(out, SLAB)
    assert "no story named ''" in _reason(out, MESH)


def test_story_change_warns_how_far_it_moves():
    moves = _dry(ModifyProject(), [{"guid": SLAB, "story": 1}])
    assert any("moves by +3.00 m" in w for w in _warnings(moves, SLAB))
    stays = _dry(ModifyProject(), [{"guid": SLAB, "story": 1, "keep_elevation": True}])
    assert any("stays at the same height" in w and "-3.00 m" in w
               for w in _warnings(stays, SLAB))


def test_keep_elevation_rules():
    out = _dry(ModifyProject(), [{"guid": SLAB, "keep_elevation": True, "layer": "Finish - Floor"},
                                 {"guid": "TEXT-1", "story": 1, "keep_elevation": True},
                                 {"guid": MESH, "story": 0, "keep_elevation": "yes"}])
    assert "give 'story' too" in _reason(out, SLAB)
    assert "no elevation" in _reason(out, "TEXT-1")
    assert "true or false" in _reason(out, MESH)


def test_unknown_field_lists_the_allowed_ones():
    out = _dry(ModifyProject(), [{"guid": SLAB, "height": 3}])
    reason = _reason(out, SLAB)
    assert "ModifySlabs has no field 'height'" in reason and "thickness" in reason


def test_layer_only_change_on_a_type_without_a_command():
    # Hatches and curtain walls have a command now, so the command-less case is a zone.
    project = ModifyProject()
    zone = _element(project, "ZONE-1", "Zone")
    out = _dry(project, [{"guid": zone, "layer": "Shell - General"}])
    assert _planned(out, zone)["changes"]["layer"]["new"] == "Shell - General"
    out = _dry(project, [{"guid": zone, "thickness": 0.2}])
    assert "only story, layer, draw_order and id" in _reason(out, zone)


@pytest.mark.parametrize("guid, field, value, current", [
    ("HATCH-1", "fillPenIndex", 5, 1), ("POLYLINE-1", "linePenIndex", 3, 1),
    ("ANGLE-1", "smallArc", True, False), ("RADIAL-1", "prefix", "R=", "R"),
])
def test_the_new_2d_types_plan_with_current_and_new(guid, field, value, current):
    out = _dry(ModifyProject(), [{"guid": guid, field: value}])
    assert _planned(out, guid)["changes"][field] == {"current": current, "new": value}


def test_hatch_attribute_names_resolve():
    project = ModifyProject()
    changes = [{"guid": "HATCH-1", "fillId": "Background", "contourLineTypeId": "Dashed"}]
    out = _dry(project, changes)
    assert _planned(out, "HATCH-1")["changes"]["fillId"]["new"] == "Background"
    [planned] = plan_changes(project.connect(), changes).planned
    assert planned.item["fillId"] == {"guid": "1D87AE9A-3C74-4A1A-BE7C-56B7651F0F3C"}
    assert planned.item["contourLineTypeId"] == {"guid": project.attribute_guid("Line", "Dashed")}


ARCS = [{"begIndex": 0, "endIndex": 1, "arcAngle": 1.0}]


def test_arcs_without_coordinates_are_refused():
    out = _dry(ModifyProject(), [{"guid": "HATCH-1", "arcs": ARCS},
                                 {"guid": "POLYLINE-1", "arcs": ARCS}])
    assert "Tapir ignores arcs unless coordinates is sent too" in _reason(out, "HATCH-1")
    assert "Tapir ignores arcs unless coordinates is sent too" in _reason(out, "POLYLINE-1")


def test_hatch_holes_without_coordinates_are_refused():
    out = _dry(ModifyProject(), [{"guid": "HATCH-1", "holes": []}])
    assert "Tapir ignores holes unless coordinates is sent too" in _reason(out, "HATCH-1")


def test_a_dimension_line_cannot_be_moved():
    line = {"begCoordinate": {"x": 0, "y": 0}, "endCoordinate": {"x": 2, "y": 0}}
    out = _dry(ModifyProject(), [{"guid": "ANGLE-1", "firstLine": line}])
    assert "ModifyAngleDimensions has no field 'firstLine'" in _reason(out, "ANGLE-1")


# Curtain wall panels: PANEL-1 (class 1, Glass), PANEL-0 (deleted) and PANEL-C
# (customized) belong to CW-1.

def test_a_panel_class_plans_with_the_class_name():
    out = _dry(ModifyProject(), [{"guid": "PANEL-1", "classIndex": 2}])
    assert _planned(out, "PANEL-1")["changes"]["classIndex"] == {"current": "1 (Glass)", "new": 2}
    assert not _warnings(out, "PANEL-1")


@pytest.mark.parametrize("value", [0, -1])
def test_a_panel_class_below_one_is_refused(value):
    out = _dry(ModifyProject(), [{"guid": "PANEL-1", "classIndex": value}])
    assert ("classIndex takes a panel class, 1 or more: 0 is a deleted panel and -1 a "
            "customized one") in _reason(out, "PANEL-1")


def test_a_deleted_panel_is_refused():
    out = _dry(ModifyProject(), [{"guid": "PANEL-0", "classIndex": 2}])
    assert ("this panel is deleted; assigning a class would bring it back"
            in _reason(out, "PANEL-0"))


def test_a_customized_panel_warns():
    out = _dry(ModifyProject(), [{"guid": "PANEL-C", "classIndex": 2}])
    assert _planned(out, "PANEL-C")["changes"]["classIndex"]["new"] == 2
    assert _warnings(out, "PANEL-C") == [
        "the panel's own settings are replaced by those of class 2"]


@pytest.mark.parametrize("field, value", [("layer", "Shell - General"), ("story", 1),
                                          ("draw_order", 2), ("id", "P1")])
def test_a_panel_refuses_the_common_fields(field, value):
    out = _dry(ModifyProject(version="2.0.2"), [{"guid": "PANEL-1", field: value}])
    assert _reason(out, "PANEL-1") == (
        "a curtain wall panel belongs to its curtain wall: its story, layer, draw order and "
        "ID are the curtain wall's")


@pytest.mark.parametrize("state, words", [
    ({"not_editable": {"CW-1"}}, "not editable"),
    ({"not_editable": {"CW-1"}, "locked_layers": {54}}, "locked layer 'Shell - General'"),
    ({"locked_property": {"CW-1"}}, "Edit > Locking"),
    ({"elsewhere": {"CW-1"}}, "in another view's database"),
])
def test_a_panel_gets_the_reason_its_curtain_wall_gets(state, words):
    project = ModifyProject()
    for name, value in state.items():
        setattr(project, name, value)
    wall = _dry(project, [{"guid": "CW-1", "layer": "Finish - Floor"}])
    panel = _dry(project, [{"guid": "PANEL-1", "classIndex": 2}])
    assert words in _reason(wall, "CW-1")
    assert _reason(panel, "PANEL-1") == "its curtain wall CW-1: " + _reason(wall, "CW-1")


def test_a_panel_beside_its_curtain_wall_shares_its_verdict():
    project = ModifyProject()
    project.not_editable = {"CW-1"}
    out = _dry(project, [{"guid": "CW-1", "layer": "Finish - Floor"},
                         {"guid": "PANEL-1", "classIndex": 2},
                         {"guid": SLAB_B, "thickness": 0.25}])
    assert _reason(out, "PANEL-1") == "its curtain wall CW-1: " + _reason(out, "CW-1")
    assert [p["guid"] for p in out["planned"]] == [SLAB_B]


def test_a_panel_without_an_owner_is_skipped():
    no_owner = ModifyProject()
    no_owner.owners = {}
    no_command = ModifyProject()
    no_command.missing_commands = {"GetHierarchicalElementOwners"}
    for project in (no_owner, no_command):
        out = _dry(project, [{"guid": "PANEL-1", "classIndex": 2}])
        assert _reason(out, "PANEL-1") == (
            "the curtain wall this panel belongs to could not be found")


def test_only_panels_ask_for_their_curtain_wall():
    project = ModifyProject()
    _dry(project, [{"guid": SLAB_B, "thickness": 0.25}])
    probed = [p["addOnCommandId"]["commandName"]
              for p in project.sent("API.IsAddOnCommandAvailable")]
    assert "GetHierarchicalElementOwners" not in probed
    assert not project.sent("GetHierarchicalElementOwners")
    _dry(project, [{"guid": SLAB_B, "thickness": 0.25}, {"guid": "PANEL-1", "classIndex": 2}])
    assert project.sent("GetHierarchicalElementOwners") == [
        {"elements": [{"elementId": {"guid": "PANEL-1"}}], "ownerMode": "root"}]


# Curtain wall classes (ModifyCurtainWallClasses, Tapir 2.2.0): CW-1 has frame classes
# 4 (Mullion 60) and 5 (Transom 50), and panel classes 1 (Glass, outer surface Glass - Blue)
# and 2 (Spandrel, no surface overridden).

def _classes(**fields):
    return [{"guid": "CW-1", **fields}]


def test_curtain_wall_classes_show_current_and_new_per_class():
    project = ModifyProject(version="2.2.0")
    out = _dry(project, _classes(
        frameClasses=[{"classIndex": 4, "frameContour": {"a1": 0.035, "a2": 0.035}}],
        panelClasses=[{"className": "Glass", "thickness": 0.03, "outerSurfaceId": "Paint - White"},
                      {"classIndex": 2, "innerSurfaceId": "Glass - Blue"}]))
    changes = _planned(out, "CW-1")["changes"]
    assert changes["frameClasses"] == {
        "current": {"4 (Mullion 60)": {"frameContour": {"a1": 0.03, "a2": 0.03}}},
        "new": {"4 (Mullion 60)": {"frameContour": {"a1": 0.035, "a2": 0.035}}}}
    assert changes["panelClasses"] == {
        "current": {"1 (Glass)": {"thickness": 0.024, "outerSurfaceId": "Glass - Blue"},
                    "2 (Spandrel)": {"innerSurfaceId": "not overridden"}},
        "new": {"1 (Glass)": {"thickness": 0.03, "outerSurfaceId": "Paint - White"},
                "2 (Spandrel)": {"innerSurfaceId": "Glass - Blue"}}}
    assert _warnings(out, "CW-1") == [
        "every frame of a changed frame class in this curtain wall takes the new values; "
        "a frame customized apart from its class keeps its own",
        "every panel of a changed panel class in this curtain wall takes the new values; "
        "a panel customized apart from its class keeps its own"]
    assert not [name for name, _ in project.core.calls if name.startswith(WRITES)]


def test_a_curtain_wall_class_goes_out_by_its_index_with_surfaces_by_guid():
    project = ModifyProject(version="2.2.0")
    changes = _classes(panelClasses=[{"className": " glass ", "thickness": 0.03,
                                      "outerSurfaceId": "Paint - White",
                                      "edgeSurfaceId": {"guid": project.attribute_guid(
                                          "Surface", "Glass - Blue")}}])
    [planned] = plan_changes(project.connect(), changes).planned
    assert planned.command == "ModifyCurtainWallClasses"
    assert planned.item == {"panelClasses": [{
        "classIndex": 1, "thickness": 0.03,
        "outerSurfaceId": {"guid": project.attribute_guid("Surface", "Paint - White")},
        "edgeSurfaceId": {"guid": project.attribute_guid("Surface", "Glass - Blue")}}]}
    shown = _planned(_dry(project, changes), "CW-1")["changes"]["panelClasses"]
    assert shown["new"]["1 (Glass)"]["edgeSurfaceId"] == "Glass - Blue"


@pytest.mark.parametrize("fields, reason", [
    ({"panelClasses": [{"classIndex": 3, "thickness": 0.03}]},
     "panelClasses: this curtain wall has no panel class 3; its panel classes are "
     "1 (Glass), 2 (Spandrel)"),
    ({"panelClasses": [{"className": "Glazing", "thickness": 0.03}]},
     "panelClasses: no panel class named 'Glazing'; its panel classes are "
     "1 (Glass), 2 (Spandrel)"),
    ({"frameClasses": [{"className": "Mullion 80", "frameContour": {"a1": 0.04}}]},
     "frameClasses: no frame class named 'Mullion 80'; its frame classes are "
     "4 (Mullion 60), 5 (Transom 50)"),
    ({"frameClasses": [{"classIndex": 4, "className": "Transom 50",
                        "frameContour": {"a1": 0.04}}]},
     "frameClasses: classIndex 4 is 'Mullion 60', not 'Transom 50'"),
    ({"frameClasses": [{"frameContour": {"a1": 0.04}}]},
     "frameClasses: each item picks its frame class by classIndex or className"),
    ({"frameClasses": [{"classIndex": 5}]},
     "frameClasses: frame class 5 (Transom 50) is given without a field to change"),
    ({"panelClasses": [{"classIndex": 1, "thickness": 0.03},
                       {"className": "Glass", "outerSurfaceId": "Paint - White"}]},
     "panelClasses: panel class 1 (Glass) is given twice"),
    ({"panelClasses": []}, "panelClasses lists no class to change"),
])
def test_a_class_the_curtain_wall_does_not_have_is_refused(fields, reason):
    out = _dry(ModifyProject(version="2.2.0"), _classes(**fields))
    assert _reason(out, "CW-1") == reason


def test_a_curtain_wall_without_custom_frame_classes_says_so():
    project = ModifyProject(version="2.2.0")
    project.elements["CW-1"]["details"]["frameClasses"] = []
    out = _dry(project, _classes(frameClasses=[{"classIndex": 4, "frameContour": {"a1": 0.04}}]))
    assert _reason(out, "CW-1") == (
        "frameClasses: this curtain wall has no frame class 4; it has no custom frame classes")


def test_classes_archicad_did_not_return_cannot_be_picked():
    project = ModifyProject(version="2.2.0")
    del project.elements["CW-1"]["details"]["panelClasses"]
    out = _dry(project, _classes(panelClasses=[{"classIndex": 1, "thickness": 0.03}]))
    assert _reason(out, "CW-1") == (
        "panelClasses: GetDetailsOfElements does not list this curtain wall's panel classes "
        "(Archicad could not return them), so none can be picked")


@pytest.mark.parametrize("fields, words", [
    ({"frameClasses": [{"classIndex": 3, "frameContour": {"a1": 0.04}}]},
     ("'frameClasses.0.classIndex'", "minimum of 4")),
    ({"frameClasses": [{"classIndex": 4, "frameContour": {"a1": -0.01}}]},
     ("'frameClasses.0.frameContour.a1'",)),
    ({"frameClasses": [{"classIndex": 4, "frameContour": {"width": 0.06}}]},
     ("'frameClasses.0.frameContour'", "width")),
    ({"panelClasses": [{"classIndex": 1, "thickness": 0}]},
     ("'panelClasses.0.thickness'",)),
    ({"panelClasses": [{"classIndex": 1, "buildingMaterialId": "Concrete"}]},
     ("'panelClasses.0'", "buildingMaterialId")),
    ({"panelClasses": {"classIndex": 1, "thickness": 0.03}}, ("'panelClasses'", "array")),
])
def test_class_items_are_checked_against_the_schema(fields, words):
    reason = _reason(_dry(ModifyProject(version="2.2.0"), _classes(**fields)), "CW-1")
    assert reason.startswith("ModifyCurtainWallClasses refuses ")
    for word in words:
        assert word in reason, reason


def test_a_surface_name_that_does_not_exist_is_refused():
    out = _dry(ModifyProject(version="2.2.0"),
               _classes(panelClasses=[{"classIndex": 1, "outerSurfaceId": "Nope"}]))
    assert "no Surface named 'Nope'" in _reason(out, "CW-1")


@pytest.mark.parametrize("field", ["thickness", "height", "frames"])
def test_a_curtain_walls_other_fields_do_not_go_with_its_classes(field):
    out = _dry(ModifyProject(version="2.2.0"), _classes(
        **{field: 1}, panelClasses=[{"classIndex": 1, "thickness": 0.03}]))
    assert _reason(out, "CW-1") == (
        f"{field}: a curtain wall's frameClasses, panelClasses and addPanelClasses go "
        "through ModifyCurtainWallClasses and its other settings through "
        "ModifyCurtainWalls, one command per element in a call: send the classes and the other settings in two "
        "calls")


def test_a_new_panel_class_is_planned_as_a_copy_of_an_existing_one():
    project = ModifyProject(version="3.2.0")
    changes = _classes(addPanelClasses=[
        {"newClassName": "Door", "copyOfClassName": "spandrel",
         "libraryPartName": "Curtain Wall Panel - Door", "outerSurfaceId": "Paint - White"},
        {"newClassName": "Plain"}])
    [planned] = plan_changes(project.connect(), changes).planned
    assert planned.command == "ModifyCurtainWallClasses"
    assert planned.item == {"addPanelClasses": [
        {"newClassName": "Door", "copyOfClassIndex": 2,
         "libraryPartName": "Curtain Wall Panel - Door",
         "outerSurfaceId": {"guid": project.attribute_guid("Surface", "Paint - White")}},
        {"newClassName": "Plain", "copyOfClassIndex": 1}]}
    shown = _planned(_dry(project, changes), "CW-1")["changes"]["addPanelClasses"]
    assert shown == {"current": None, "new": {
        "3 (Door), a copy of 2 (Spandrel)": {"libraryPartName": "Curtain Wall Panel - Door",
                                             "outerSurfaceId": "Paint - White"},
        "4 (Plain), a copy of 1 (Glass)": {}}}


@pytest.mark.parametrize("added, reason", [
    ([{"newClassName": "Glass"}],
     "addPanelClasses: this curtain wall already has a panel class named 'Glass'"),
    ([{"newClassName": "A"}, {"newClassName": "A"}],
     "addPanelClasses: the panel class 'A' is given twice"),
    ([{"newClassName": "A", "copyOfClassIndex": 9}],
     "addPanelClasses: this curtain wall has no panel class 9; its panel classes are "
     "1 (Glass), 2 (Spandrel)"),
    ([{"newClassName": "A", "copyOfClassIndex": 1, "copyOfClassName": "Spandrel"}],
     "addPanelClasses: copyOfClassIndex 1 is 'Glass', not 'Spandrel'"),
    ([], "addPanelClasses lists no class to add"),
])
def test_a_new_panel_class_that_cannot_be_added_is_refused(added, reason):
    out = _dry(ModifyProject(version="3.2.0"), _classes(addPanelClasses=added))
    assert _reason(out, "CW-1") == reason


def test_a_curtain_wall_without_panel_classes_has_none_to_copy():
    project = ModifyProject(version="3.2.0")
    project.elements["CW-1"]["details"]["panelClasses"] = []
    out = _dry(project, _classes(addPanelClasses=[{"newClassName": "Door"}]))
    assert _reason(out, "CW-1") == (
        "addPanelClasses: this curtain wall has no panel class to copy")


def test_a_panel_class_shows_the_library_part_it_has_and_gets():
    door = "Curtain Wall Panel - Door"
    out = _dry(ModifyProject(version="3.2.0"), _classes(panelClasses=[
        {"classIndex": 1, "libraryPartName": door},
        {"classIndex": 2, "panelType": "LibraryPart", "libraryPartName": door}]))
    assert _planned(out, "CW-1")["changes"]["panelClasses"] == {
        "current": {"1 (Glass)": {"libraryPartName": "Built-in CW Panel"},
                    "2 (Spandrel)": {"panelType": "Generic", "libraryPartName": None}},
        "new": {"1 (Glass)": {"libraryPartName": door},
                "2 (Spandrel)": {"panelType": "LibraryPart", "libraryPartName": door}}}


@pytest.mark.parametrize("fields, words", [
    ({"panelType": "Generic", "libraryPartName": "Built-in CW Panel"},
     "a Generic panel class takes no library part"),
    ({"panelType": "Generic", "libraryPartIndex": 11},
     "a Generic panel class takes no library part"),
    ({"libraryPartName": "Built-in CW Panel", "libraryPartIndex": 11},
     "give libraryPartName or libraryPartIndex, not both"),
    ({"libraryPartName": " "}, "libraryPartName is empty"),
    ({"libraryPartName": "Curtain Wall Panel - Dor"},
     "no loaded library part named 'Curtain Wall Panel - Dor'; closest: "
     "Curtain Wall Panel - Door"),
])
@pytest.mark.parametrize("name, pick", [("panelClasses", {"classIndex": 1}),
                                        ("addPanelClasses", {"newClassName": "New"})])
def test_a_library_part_tapir_would_refuse_is_refused_in_the_dry_run(name, pick, fields, words):
    # Tapir fails the curtain wall's whole class change over one such item.
    out = _dry(ModifyProject(version="3.2.0"), _classes(**{name: [{**pick, **fields}]}))
    assert _reason(out, "CW-1").startswith(f"{name}: {words}")


def test_a_library_part_is_sent_unchecked_when_the_library_cannot_be_listed():
    project = ModifyProject(version="3.2.0")
    project.raise_on = {"GetAvailableLibraryParts"}
    [planned] = plan_changes(project.connect(), _classes(
        panelClasses=[{"classIndex": 1, "libraryPartName": "X.gsm"}])).planned
    assert planned.item["panelClasses"] == [{"classIndex": 1, "libraryPartName": "X.gsm"}]
    assert planned.expected["panelClasses"] == {"1 (Glass)": {"libraryPartName": "X"}}


def test_a_new_class_name_longer_than_tapir_takes_is_refused():
    for length, refused in ((254, False), (255, True)):
        out = _dry(ModifyProject(version="3.2.0"),
                   _classes(addPanelClasses=[{"newClassName": "n" * length}]))
        assert bool(out.get("skipped")) is refused
    assert "at most 254 characters" in _reason(out, "CW-1")


def test_a_generic_panel_class_warns_that_archicad_does_not_keep_it():
    out = _dry(ModifyProject(version="3.2.0"),
               _classes(panelClasses=[{"classIndex": 1, "panelType": "Generic"}]))
    assert any("keep no Generic panel class" in w for w in _warnings(out, "CW-1"))


def test_a_nominal_width_of_0_is_refused_before_tapir_3_2_0():
    out = _dry(ModifyProject(version="3.1.0"), _classes(nominalWidth=0))
    assert "takes nominalWidth 0 from Tapir 3.2.0" in _reason(out, "CW-1")
    assert _dry(ModifyProject(version="3.2.0"), _classes(nominalWidth=0))["planned_count"] == 1
    assert _dry(ModifyProject(version="3.1.0"), _classes(nominalWidth=0.1))["planned_count"] == 1


def test_a_curtain_walls_own_settings_go_through_modify_curtain_walls():
    project = ModifyProject(version="3.0.0")
    changes = _classes(zoneRel="SubtractFromZone", height=3.2)
    [planned] = plan_changes(project.connect(), changes).planned
    assert planned.command == "ModifyCurtainWalls"
    assert planned.item == {"zoneRel": "SubtractFromZone", "height": 3.2}
    out = modify_elements(project.connect(), changes, dry_run=False)
    assert out["modified"] == 1, out
    sent = [p for name, p in project.core.calls if name == "ModifyCurtainWalls"]
    assert sent[0]["curtainWallsWithDetails"][0]["elementId"] == {"guid": "CW-1"}


def test_a_field_modify_curtain_walls_does_not_take_is_named():
    out = _dry(ModifyProject(version="3.0.0"), _classes(thickness=0.3))
    reason = _reason(out, "CW-1")
    assert reason.startswith("ModifyCurtainWalls has no field 'thickness'")


def test_curtain_wall_zone_relation_needs_tapir_3_0_0():
    out = _dry(ModifyProject(version="2.2.0"), _classes(zoneRel="None"))
    assert _reason(out, "CW-1") == (
        "zoneRel: ModifyCurtainWalls takes zoneRel from Tapir 3.0.0, and this Archicad has "
        "2.2.0; install_tapir updates it")


def test_a_curtain_wall_line_type_goes_by_name():
    project = ModifyProject(version="3.0.0")
    [planned] = plan_changes(project.connect(), _classes(frameCutLineTypeId="Dashed")).planned
    assert planned.item["frameCutLineTypeId"] == {"guid": project.attribute_guid("Line",
                                                                                 "Dashed")}


def test_a_curtain_wall_takes_the_common_fields_beside_its_classes():
    out = _dry(ModifyProject(version="2.2.0"), _classes(
        layer="Finish - Floor", panelClasses=[{"classIndex": 2, "thickness": 0.06}]))
    assert set(_planned(out, "CW-1")["changes"]) == {"layer", "panelClasses"}


def test_curtain_wall_classes_need_tapir_2_2_0():
    change = _classes(panelClasses=[{"classIndex": 1, "thickness": 0.03}])
    old = _dry(ModifyProject(version="2.1.0"), change)
    assert _reason(old, "CW-1") == (
        "panelClasses: ModifyCurtainWallClasses arrived in Tapir 2.2.0, and this Archicad "
        "has 2.1.0; install_tapir updates it")
    unregistered = ModifyProject(version="2.2.0")
    unregistered.missing_commands = {"ModifyCurtainWallClasses"}
    reason = _reason(_dry(unregistered, change), "CW-1")
    assert "has no ModifyCurtainWallClasses" in reason and "install_tapir updates it" in reason


# Pictures: PICTURE-1 and PICTURE-2, 1 x 1 m on layer 48. ModifyPictures replaces a
# picture by a new one with a new GUID (live 01.12.2026).

def test_a_picture_change_plans_with_current_and_new():
    out = _dry(ModifyProject(), [{"guid": "PICTURE-1", "width": 2.0, "transparent": True}])
    assert out["planned_count"] == 1
    assert _planned(out, "PICTURE-1")["changes"] == {
        "width": {"current": 1, "new": 2.0}, "transparent": {"current": False, "new": True}}


def test_a_picture_change_warns_that_it_is_replaced():
    out = _dry(ModifyProject(), [{"guid": "PICTURE-1", "width": 2.0}])
    [w] = _warnings(out, "PICTURE-1")
    assert w == PICTURE_REPLACED + "; without replace_pictures=true the commit skips it"


def test_a_picture_change_warns_that_the_commit_replaces_it_when_asked():
    project = ModifyProject()
    out = modify_elements(project.connect(), [{"guid": "PICTURE-1", "width": 2.0}],
                          replace_pictures=True)
    [w] = _warnings(out, "PICTURE-1")
    assert w == PICTURE_REPLACED + "; replace_pictures=true is given, so the commit replaces it"
    assert out["dry_run"] is True
    assert not [name for name, _ in project.core.calls if name.startswith(WRITES)]


def test_plan_changes_keeps_a_picture_planned_either_way():
    for replace in (False, True):
        plan = plan_changes(ModifyProject().connect(), [{"guid": "PICTURE-1", "width": 2.0}],
                            replace_pictures=replace)
        assert [(p.guid, p.command) for p in plan.planned] == [("PICTURE-1", "ModifyPictures")]
        assert not plan.skipped


@pytest.mark.parametrize("field, value", [("layer", "Shell - General"), ("story", 1),
                                          ("draw_order", 2), ("id", "P1")])
def test_a_picture_refuses_the_common_fields(field, value):
    out = _dry(ModifyProject(version="2.0.2"), [{"guid": "PICTURE-1", field: value}])
    assert _reason(out, "PICTURE-1") == (
        "Archicad cannot change a picture in place, so its story, layer, draw order and ID "
        "cannot be set (SetDetailsOfElements refuses a picture)")


def test_a_picture_refuses_what_modify_pictures_does_not_take():
    out = _dry(ModifyProject(), [{"guid": "PICTURE-1", "pixelWidth": 400}])
    assert "ModifyPictures has no field 'pixelWidth'" in _reason(out, "PICTURE-1")


def test_refusals_from_the_field_table():
    out = _dry(ModifyProject(), [
        {"guid": OBJECT, "offset": {"x": 1, "y": 0}},
        {"guid": "MORPH-1", "rotationDegreesZ": 90},
        {"guid": "DOOR-1", "story": 1},
        {"guid": SLAB, "story": 1, "zCoordinate": 3.0},
        {"guid": "ROOF-S", "thickness": 0.2},
    ])
    assert "discards" in _reason(out, OBJECT)
    assert "xAxis" in _reason(out, "MORPH-1")
    assert "host" in _reason(out, "DOOR-1")
    assert "fight" in _reason(out, SLAB)
    assert "single-plane" in _reason(out, "ROOF-S")
    assert out["planned_count"] == 0


def test_attribute_names_are_resolved_and_shown_by_name():
    project = ModifyProject()
    changes = [{"guid": SLAB, "compositeId": "Slab 250"},
               {"guid": SLAB2, "compositeId": "Nope"},
               {"guid": "WALL-1", "sideMaterial": "Paint - White",
                "cutFillPen": {"penIndex": 5}},
               {"guid": MESH, "lineTypeIndex": "Dashed"}]
    out = _dry(project, changes)
    assert _planned(out, SLAB)["changes"]["compositeId"] == {"current": "Generic",
                                                            "new": "Slab 250"}
    assert "no Composite named 'Nope'" in _reason(out, SLAB2)
    plan = plan_changes(project.connect(), changes)
    items = {p.guid: p.item for p in plan.planned}
    assert items[SLAB]["compositeId"] == {"guid": project.attribute_guid("Composite", "Slab 250")}
    assert items["WALL-1"]["sideMaterial"] == {
        "overridden": True,
        "attributeId": {"guid": project.attribute_guid("Surface", "Paint - White")}}
    assert items["WALL-1"]["cutFillPen"] == {"overridden": True, "penIndex": 5}
    assert items[MESH]["lineTypeIndex"] == 4


def test_partial_coordinates_are_completed_and_rehoming_warned():
    project = ModifyProject()
    project.elements[OBJECT]["floorIndex"] = 1
    project.elements[OBJECT]["details"]["origin"]["z"] = 2.5
    changes = [{"guid": OBJECT, "coordinates": {"x": 5}}]
    out = _dry(project, changes)
    [planned] = plan_changes(project.connect(), changes).planned
    assert planned.item["coordinates"] == {"x": 5, "y": 0, "z": 2.5}
    assert _planned(out, OBJECT)["changes"]["coordinates"] == {
        "current": {"x": 3.676672178, "y": 0, "z": 2.5}, "new": {"x": 5, "y": 0, "z": 2.5}}
    assert any("moves from story 1 to story 0" in w for w in _warnings(out, OBJECT))


def test_schema_failures_are_skips():
    out = _dry(ModifyProject(), [{"guid": SLAB_B, "thickness": 0},
                                 {"guid": OBJECT, "draw_order": 15},
                                 {"guid": MESH, "draw_order": 0}])
    assert "thickness" in _reason(out, SLAB_B) and "minimum" in _reason(out, SLAB_B)
    assert "0 to 14" in _reason(out, OBJECT)
    assert _planned(out, MESH)["changes"]["draw_order"] == {"current": 7, "new": 0}


def test_editability_and_lock_reasons():
    project = ModifyProject()
    project.hidden = {MESH}
    project.locked_property = {OBJECT}               # IsEditable still says editable
    project.elements[SLAB2]["hotlinkId"] = {"guid": "HOTLINK-1"}
    project.not_editable = {SLAB2, "WALL-1"}
    project.elements["WALL-1"]["layerIndex"] = 56
    project.locked_layers = {56}
    out = _dry(project, [{"guid": g, "layer": "Finish - Floor"}
                         for g in (MESH, OBJECT, SLAB2, "WALL-1", SLAB)])
    assert "hidden layer" in _reason(out, MESH)
    assert "Edit > Locking" in _reason(out, OBJECT)
    assert "hotlinked module" in _reason(out, SLAB2)
    assert "'- Hidden'" in _reason(out, "WALL-1")
    assert out["planned_count"] == 1


def test_layout_window_refuses_with_the_window_named():
    project = ModifyProject(window="Layout")
    out = _dry(project, [{"guid": SLAB, "layer": "Finish - Floor"},
                         {"guid": OBJECT, "angle": 1.0}])
    assert out["planned_count"] == 0
    assert all("Layout" in g["reason"] for g in out["skipped"])
    assert out["active_window"] == "Layout"


def test_grouped_elements_warn_with_the_suspend_state():
    project = ModifyProject()
    project.groups = {OBJECT: "GROUP-1", "CW-1": "GROUP-1"}
    out = _dry(project, [{"guid": OBJECT, "angle": 0.5}, {"guid": SLAB_B, "thickness": 0.25}])
    assert any("Suspend Groups is off" in w for w in _warnings(out, OBJECT))
    assert _planned(out, SLAB_B) and not _warnings(out, SLAB_B)


def test_old_or_missing_tapir_is_refused_before_any_read():
    old = ModifyProject(version="1.5.8")
    out = _dry(old, [{"guid": SLAB, "thickness": 0.2}])
    assert "1.5.9" in out["error"] and "1.5.8" in out["error"]
    assert "GetDetailsOfElements" not in [name for name, _ in old.core.calls]
    missing = ModifyProject(tapir=False)
    assert "Tapir" in _dry(missing, [{"guid": SLAB, "thickness": 0.2}])["error"]


def test_object_dimensions_depend_on_the_tapir_version():
    old = ModifyProject(version="1.5.10")
    assert "1.6.0" in _reason(_dry(old, [{"guid": OBJECT, "dimensions": {"x": 1.2}}]), OBJECT)
    new = ModifyProject(version="1.7.1")
    [planned] = plan_changes(new.connect(), [{"guid": OBJECT, "dimensions": {"x": 1.2}}]).planned
    assert planned.item["dimensions"] == {"x": 1.2, "y": 1, "z": 1.89}


def test_duplicate_guids_merge_and_conflicts_skip():
    out = _dry(ModifyProject(), [{"guid": SLAB_B, "layer": "Finish - Floor"},
                                 {"guid": SLAB_B, "thickness": 0.25},
                                 {"guid": OBJECT, "angle": 0.5},
                                 {"guid": OBJECT, "angle": 0.7}])
    assert out["requested"] == 2
    assert set(_planned(out, SLAB_B)["changes"]) == {"layer", "thickness"}
    assert "two different values" in _reason(out, OBJECT)


def test_planned_list_is_capped():
    project = ModifyProject()
    template = project.elements[SLAB]
    guids = [f"S-{i:02d}" for i in range(60)]
    for g in guids:
        project.elements[g] = copy.deepcopy(template)
    out = _dry(project, [{"guid": g, "layer": "Finish - Floor"} for g in guids])
    assert out["planned_count"] == 60 and len(out["planned"]) == 50 and out["not_shown"] == 10


def test_missing_command_is_a_skip():
    project = ModifyProject()
    project.missing_commands = {"ModifyMeshes"}
    reason = _reason(_dry(project, [{"guid": MESH, "level": 0.3}]), MESH)
    assert "ModifyMeshes" in reason and "1.5.4" in reason


def test_malformed_change_refuses_the_call():
    project = ModifyProject()
    assert _dry(project, [{"guid": SLAB, "layer": "X"}, {"layer": "X"}]) == \
        {"error": "change 2 has no guid"}
    assert project.core.calls == []


def test_long_values_are_summarized():
    project = ModifyProject()
    polygon = project.elements[MESH]["details"]["polygonCoordinates"]
    out = _dry(project, [{"guid": MESH, "polygonCoordinates": polygon}])
    assert _planned(out, MESH)["changes"]["polygonCoordinates"] == {
        "current": "25 points", "new": "25 points"}
    assert any("removes the holes" in w for w in _warnings(out, MESH))


def test_lowercase_guids_plan_like_uppercase():
    out = _dry(ModifyProject(), [{"guid": SLAB.lower(), "referencePlaneLocation": "Top"}])
    assert out["planned"][0]["guid"] == SLAB


def test_empty_and_fieldless_changes():
    project = ModifyProject()
    assert _dry(project, []) == {"dry_run": True, "requested": 0, "planned_count": 0}
    assert project.core.calls == []
    out = _dry(ModifyProject(), [{"guid": SLAB, "keep_elevation": False}])
    assert "nothing to change" in _reason(out, SLAB)


def test_door_draw_order_warns_about_the_wall_and_its_openings():
    out = _dry(ModifyProject(), [{"guid": "DOOR-1", "draw_order": 0}])
    assert any("every opening" in w for w in _warnings(out, "DOOR-1"))


def test_keep_elevation_with_a_relative_level_is_refused():
    out = _dry(ModifyProject(), [{"guid": "BEAM-1", "story": 1, "keep_elevation": True,
                                  "level": 0.5}])
    assert "keep_elevation" in _reason(out, "BEAM-1")


def test_large_objects_show_only_the_keys_that_change():
    out = _dry(ModifyProject(), [{"guid": SLAB, "floorFill": {"orientation": {"matrix00": 2}}},
                                 {"guid": "TEXT-1", "style": {"height": 3.5}}])
    assert _planned(out, SLAB)["changes"]["floorFill"] == {
        "current": {"orientation": {"matrix00": 1}}, "new": {"orientation": {"matrix00": 2}}}
    assert _planned(out, "TEXT-1")["changes"]["style"] == {
        "current": {"height": 2.5}, "new": {"height": 3.5}}


def test_an_element_the_details_read_cannot_find_is_skipped():
    # An element IsEditable passes but GetDetailsOfElements does not find (as
    # floor-plan labels from a Layout, 28.09.2026) is skipped as not found. From
    # the floor plan the details read finds other views' elements; the next
    # test covers those.
    project = ModifyProject()
    project.other_database = {"TEXT-1"}
    out = _dry(project, [{"guid": "TEXT-1", "layer": "Finish - Floor"}])
    assert "not found" in _reason(out, "TEXT-1")


def test_an_element_of_another_database_seen_from_the_floor_plan_is_skipped():
    # Write test on MCP-Test, 19.10.2026, floor plan active: IsEditable passed
    # a layout Text, the details read found it, and MoveElements answered
    # success and left it. Tapir GetAllElements did not list it.
    project = ModifyProject()
    project.elsewhere = {"TEXT-1"}
    out = _dry(project, [{"guid": "TEXT-1", "layer": "Finish - Floor"},
                         {"guid": SLAB_B, "layer": "Finish - Floor"}])
    assert _reason(out, "TEXT-1").startswith("in another view's database")
    assert [p["guid"] for p in out["planned"]] == [SLAB_B]
    for read in project.sent("API.GetPropertyValuesOfElements"):
        assert {"elementId": {"guid": "TEXT-1"}} not in read["elements"]


def test_thickness_on_a_composite_slab_is_refused():
    # Live 19.10.2026: Archicad kept the composite's thickness and answered success.
    out = _dry(ModifyProject(), [{"guid": SLAB, "thickness": 0.25},
                                 {"guid": SLAB2, "thickness": 0.25, "structureType": "Basic",
                                  "buildingMaterialId": "Concrete"}])
    assert "Basic" in _reason(out, SLAB) and "Composite" in _reason(out, SLAB)
    assert _planned(out, SLAB2)["changes"]["thickness"] == {"current": 0.3, "new": 0.25}


# ---------- placement: a placed learned part corrected by what the sketch shows ----------

BED_PART = "B5D0A1C2-7E4F-4C11-9A3B-0D6E2F8A1B01"     # main GUID of "Bed Double 01"
DOOR_PART = "D0E2C4A6-1B3D-4F5A-8C7E-9A0B1C2D3E01"    # main GUID of "Door"
# WALL-1 runs from (0, 0) to (5, 0): left of it is +y.


def _bed_project(tmp_path, **record):
    """OBJECT as a placed Bed Double 01 (at (3.68, 0), story 0, angle 0, 1 x 1 x 1.89)."""
    project = ModifyProject()
    project.set_part(OBJECT, "Bed Double 01", BED_PART)
    return project, store(tmp_path, bed_record(guid=BED_PART, **record))


def _bed(head=None, **placement) -> dict:
    """2 m long and 1.6 m wide, centred on (2, 3), the head pointing -y."""
    shown = {"center": {"x": 2.0, "y": 3.0},
             "size": {"length": 2.0, "width": 1.6, "height": 0.5},
             "head": head or {"x": 0.0, "y": -1.0}}
    shown.update(placement)
    return shown


def _door_project(tmp_path, center_offset=1.0, **record):
    """DOOR-1 as a placed "Door" in WALL-1, its centre 1 m along the wall, hinged at
    the end jamb and opening left (reflected false, oSide true: ft), with refSide false
    as a door placed through the API reads it (Probe results (d))."""
    project = ModifyProject()
    project.set_part("DOOR-1", "Door", DOOR_PART)
    project.elements["DOOR-1"]["details"]["centerOffset"] = center_offset
    project.elements["DOOR-1"]["details"]["refSide"] = False
    return project, store(tmp_path, door_record(guid=DOOR_PART, **record))


def _swing(hinge_x: float, toward_y: float, **placement) -> dict:
    return {"hinge_near": {"x": hinge_x, "y": 0.0}, "opens_toward": {"x": 1.0, "y": toward_y},
            **placement}


def _writes(project) -> list[str]:
    return [name for name in project.command_names() if name.startswith(WRITES)]


def test_a_placed_bed_turned_by_its_head_shows_new_coordinates_and_angle(tmp_path):
    project, records = _bed_project(tmp_path)
    out = modify_elements(project.connect(), [{"guid": OBJECT, "placement": _bed()}],
                          records=records)
    entry = _planned(out, OBJECT)
    changes = entry["changes"]
    # The head (local +y) turns to plan -y: half a turn.
    assert changes["angle"]["current"] == 0
    assert changes["angle"]["new"] == pytest.approx(math.pi)
    # Half a turn about the foot end: the insertion point goes half the length north
    # of the centre, so the bed covers x 1.2 to 2.8, y 2 to 4, its head at y 2.
    assert changes["coordinates"]["current"] == {"x": 3.676672178, "y": 0, "z": 0}
    assert changes["coordinates"]["new"] == pytest.approx({"x": 2.0, "y": 4.0, "z": 0})
    assert changes["dimensions"] == {"current": {"x": 1, "y": 1, "z": 1.89},
                                     "new": {"x": 1.6, "y": 2.0, "z": 0.5}}
    assert changes["reflected"] == {"current": False, "new": False}
    assert entry["placement"] == {"part": "Bed Double 01"}
    assert "skipped" not in out and "warnings" not in out
    assert _writes(project) == []


def test_a_placed_object_keeps_its_story_and_elevation(tmp_path):
    project, records = _bed_project(tmp_path)
    project.elements[OBJECT]["floorIndex"] = 1
    project.elements[OBJECT]["details"]["origin"]["z"] = 3.4     # 0.4 m above story 1
    changes = [{"guid": OBJECT, "placement": _bed()}]
    [planned] = plan_changes(project.connect(), changes, records=records).planned
    assert planned.item["coordinates"]["z"] == 3.4
    assert planned.story is None
    out = modify_elements(project.connect(), changes, records=records)
    assert "story" not in _planned(out, OBJECT)["changes"]
    assert not _warnings(out, OBJECT)      # no "moves from story 1 to story ..."


def test_a_height_in_the_centre_is_refused(tmp_path):
    project, records = _bed_project(tmp_path)
    out = modify_elements(project.connect(),
                          [{"guid": OBJECT, "placement": _bed(center={"x": 2, "y": 3, "z": 0.4})}],
                          records=records)
    [error] = out.values()
    assert error.startswith(f"change 1 ({OBJECT}): placement.center takes x and y only")
    assert "story" in error and "coordinates" in error
    assert _writes(project) == []


def test_the_height_falls_back_to_the_record_then_the_element(tmp_path):
    no_height = {"length": 2.0, "width": 1.6}
    project, records = _bed_project(tmp_path, height=0.45)
    [planned] = plan_changes(project.connect(), [{"guid": OBJECT,
                                                  "placement": _bed(size=no_height)}],
                             records=records).planned
    assert planned.item["dimensions"] == {"x": 1.6, "y": 2.0, "z": 0.45}

    project, records = _bed_project(tmp_path / "current")
    [planned] = plan_changes(project.connect(), [{"guid": OBJECT,
                                                  "placement": _bed(size=no_height)}],
                             records=records).planned
    assert planned.item["dimensions"] == {"x": 1.6, "y": 2.0, "z": 1.89}

    del project.elements[OBJECT]["details"]["dimensions"]
    out = modify_elements(project.connect(), [{"guid": OBJECT,
                                               "placement": _bed(size=no_height)}],
                          records=records)
    assert out["error"].startswith(f"change 1 ({OBJECT}): give size.height in metres")
    assert "holds no height" in out["error"]


def test_a_footprint_off_the_size_asked_warns_and_one_of_no_width_is_an_error(tmp_path):
    headboard = {"xMin": [-0.5, 0], "xMax": [0.5, 0], "yMin": [0, 0], "yMax": [1, 0.1]}
    project, records = _bed_project(tmp_path, footprint=headboard)
    out = modify_elements(project.connect(), [{"guid": OBJECT, "placement": _bed()}],
                          records=records)
    [warning] = _warnings(out, OBJECT)
    assert warning.startswith("covers 2.10 m along its head and 1.60 m across")

    flat = {"xMin": [-1, 0.5], "xMax": [1, -0.5], "yMin": [-1, 0.5], "yMax": [1, -0.5]}
    project, records = _bed_project(tmp_path / "flat", footprint=flat)
    out = modify_elements(project.connect(), [{"guid": OBJECT, "placement": _bed(
        size={"length": 0.5, "width": 0.5, "height": 0.9})}], records=records)
    assert out["error"].startswith(f"change 1 ({OBJECT}): the footprint recorded for "
                                   "'Bed Double 01' covers 0.00 x 0.00 m")


def test_a_door_hinged_at_the_other_jamb_flips_reflected(tmp_path):
    project, records = _door_project(tmp_path)
    # The hinge moves to the begin jamb, still opening left: tt.
    out = modify_elements(project.connect(), [{"guid": "DOOR-1", "placement": _swing(0.6, 2.0)}],
                          records=records)
    entry = _planned(out, "DOOR-1")
    assert entry["changes"] == {"reflected": {"current": False, "new": True},
                                "oSide": {"current": True, "new": True}}
    assert entry["placement"] == {"part": "Door", "hinge": "begin", "swing": "left"}
    # The wall is the door's owner, read for its begin and end points.
    assert {"elements": [{"elementId": {"guid": "WALL-1"}}]} in project.sent(
        "GetDetailsOfElements")
    assert _writes(project) == []


def test_a_door_with_ref_side_true_cannot_be_placed(tmp_path):
    project, records = _door_project(tmp_path)
    project.elements["DOOR-1"]["details"]["refSide"] = True
    out = modify_elements(project.connect(), [{"guid": "DOOR-1", "placement": _swing(0.6, 2.0)}],
                          records=records)
    [error] = out.values()
    assert error.startswith("change 1 (DOOR-1): ") and "refSide true" in error
    assert "refSide false" in error and "reflected and oSide" in error
    # Nor can a change that turns it to refSide true.
    project, records = _door_project(tmp_path / "turned")
    out = modify_elements(project.connect(), [{"guid": "DOOR-1", "refSide": True,
                                               "placement": _swing(0.6, 2.0)}], records=records)
    assert "refSide true" in out["error"]
    assert _writes(project) == []


def test_a_door_in_a_wall_flipped_otherwise_than_where_it_was_learned_warns(tmp_path):
    # WALL-1 has flipped false.
    project, records = _door_project(tmp_path, wall_flipped=True)
    out = modify_elements(project.connect(), [{"guid": "DOOR-1", "placement": _swing(0.6, 2.0)}],
                          records=records)
    [warning] = _warnings(out, "DOOR-1")
    assert warning.startswith("stands in a wall with flipped false, and 'Door' was learned "
                              "in a wall with flipped true")
    project, records = _door_project(tmp_path / "same", wall_flipped=False)
    out = modify_elements(project.connect(), [{"guid": "DOOR-1", "placement": _swing(0.6, 2.0)}],
                          records=records)
    assert not _warnings(out, "DOOR-1")


def test_a_door_in_a_curved_wall_cannot_be_placed(tmp_path):
    project, records = _door_project(tmp_path)
    project.elements["WALL-1"]["details"]["arcAngle"] = 1.2
    out = modify_elements(project.connect(), [{"guid": "DOOR-1", "placement": _swing(0.6, 2.0)}],
                          records=records)
    assert out["error"].startswith("change 1 (DOOR-1): wall WALL-1 is curved")


def test_a_hinge_point_at_the_doors_centre_makes_the_call_an_error(tmp_path):
    project, records = _door_project(tmp_path)
    out = modify_elements(project.connect(), [{"guid": "DOOR-1", "placement": _swing(1.0, 2.0)}],
                          records=records)
    assert out["error"].startswith("change 1 (DOOR-1): placement.hinge_near")


def test_a_doors_centre_comes_from_its_details_unless_the_change_gives_one(tmp_path):
    project, records = _door_project(tmp_path, center_offset=3.0)
    # 2.5 m along the wall lies before the centre at 3.0: the begin jamb, opening left.
    [kept] = plan_changes(project.connect(), [{"guid": "DOOR-1", "placement": _swing(2.5, 2.0)}],
                          records=records).planned
    assert (kept.item["reflected"], kept.item["oSide"]) == (True, True)
    # Moved to 2.0, the same point lies past the centre: the end jamb.
    [moved] = plan_changes(project.connect(), [{"guid": "DOOR-1", "centerOffset": 2.0,
                                                "placement": _swing(2.5, 2.0)}],
                           records=records).planned
    assert moved.item == {"centerOffset": 2.0, "reflected": False, "oSide": True}


def test_a_centre_given_in_another_change_moves_the_hinge_too(tmp_path):
    project, records = _door_project(tmp_path, center_offset=1.0)
    # Moved to 3.0 by its own change, 2.5 m along the wall lies before the centre: the
    # begin jamb, opening left (tt), as when both are in one change.
    together = [{"guid": "DOOR-1", "centerOffset": 3.0, "placement": _swing(2.5, 2.0)}]
    apart = [{"guid": "DOOR-1", "centerOffset": 3.0},
             {"guid": "DOOR-1", "placement": _swing(2.5, 2.0)}]
    for changes in (together, apart):
        [planned] = plan_changes(project.connect(), changes, records=records).planned
        assert planned.item == {"centerOffset": 3.0, "reflected": True, "oSide": True}


def test_leaves_show_in_the_dry_run_and_nothing_is_written(tmp_path):
    project, records = _door_project(tmp_path, leaves=2, leaf_states=LEAVES)
    out = modify_elements(project.connect(),
                          [{"guid": "DOOR-1", "placement": _swing(0.6, -2.0, leaves="left open")}],
                          records=records)
    assert _planned(out, "DOOR-1")["placement"] == {
        "part": "Door", "hinge": "begin", "swing": "right",
        "leaves": {"state": "left open", "parameters": LEAVES["left open"]}}
    assert project.parameter_writes == [] and _writes(project) == []


def test_an_element_of_an_unlearned_part_makes_the_call_an_error(tmp_path):
    project, _ = _bed_project(tmp_path)
    changes = [{"guid": SLAB_B, "thickness": 0.25}, {"guid": OBJECT, "placement": _bed()}]
    for dry_run in (True, False):
        out = modify_elements(project.connect(), changes, dry_run=dry_run,
                              records=store(tmp_path / "empty"))
        assert list(out) == ["error"]
        assert out["error"].startswith(f"change 2 ({OBJECT}): 'Bed Double 01' has not been "
                                       "learned")
        assert "learn_library_part" in out["error"]
    assert _writes(project) == []


def test_a_record_for_another_part_makes_the_call_an_error(tmp_path):
    project = ModifyProject()
    project.set_part(OBJECT, "Bed Double 01", BED_PART)
    records = store(tmp_path, bed_record(guid="lib-1"))
    out = modify_elements(project.connect(), [{"guid": OBJECT, "placement": _bed()}],
                          records=records)
    assert "lib-1" in out["error"] and BED_PART in out["error"]
    assert "(learn_library_part)" in out["error"]


def test_a_record_that_lacks_fields_makes_the_call_an_error(tmp_path):
    project, records = _bed_project(tmp_path, head=None)
    out = modify_elements(project.connect(), [{"guid": OBJECT, "placement": _bed()}],
                          records=records)
    assert "lacks head" in out["error"] and "record_library_part" in out["error"]


def test_every_change_that_cannot_be_placed_is_named(tmp_path):
    project, records = _bed_project(tmp_path)
    out = modify_elements(project.connect(), [
        {"guid": OBJECT, "placement": _bed(size={"length": 2.0})},
        {"guid": SLAB, "placement": _bed()},
        {"guid": "DOOR-1", "placement": _swing(0.6, 2.0)}], records=records)
    shape, slab, door = out["error"].split("\n")
    assert shape.startswith(f"change 1 ({OBJECT}): placement/size")
    assert "width" in shape and "placement_schema" in shape
    assert slab == (f"change 2 ({SLAB}): placement places an object, lamp, door or window; "
                    "this element is a Slab")
    assert door.startswith("change 3 (DOOR-1): ") and "'Door 29' has not been learned" in door


def test_a_field_placement_sets_given_too_makes_the_call_an_error(tmp_path):
    project, records = _bed_project(tmp_path)
    out = modify_elements(project.connect(), [{"guid": OBJECT, "placement": _bed(),
                                               "coordinates": {"x": 0}}], records=records)
    assert out == {"error": f"change 1 ({OBJECT}): placement sets coordinates; leave one out"}
    # Another change for the same element counts too.
    out = modify_elements(project.connect(), [{"guid": OBJECT, "angle": 0.5, "layer": "Shell"},
                                              {"guid": OBJECT, "placement": _bed()}],
                          records=records)
    assert out == {"error": f"change 2 ({OBJECT}): placement sets angle; leave one out"}
    door, door_records = _door_project(tmp_path / "door")
    out = modify_elements(door.connect(), [{"guid": "DOOR-1", "oSide": False,
                                            "placement": _swing(0.6, 2.0)}],
                          records=door_records)
    assert out == {"error": "change 1 (DOOR-1): placement sets oSide; leave one out"}


def test_a_story_change_with_an_objects_placement_makes_the_call_an_error(tmp_path):
    project, records = _bed_project(tmp_path)
    out = modify_elements(project.connect(), [{"guid": OBJECT, "story": 1,
                                               "placement": _bed()}], records=records)
    assert out["error"].startswith(f"change 1 ({OBJECT}): placement keeps the element's story")


def test_a_door_whose_wall_cannot_be_read_makes_the_call_an_error(tmp_path):
    project, records = _door_project(tmp_path)
    project.elements["DOOR-1"]["details"]["ownerElementId"] = {"guid": "WALL-GONE"}
    out = modify_elements(project.connect(), [{"guid": "DOOR-1", "placement": _swing(0.6, 2.0)}],
                          records=records)
    assert out["error"].startswith("change 1 (DOOR-1): wall WALL-GONE could not be read")


def test_two_placements_for_one_element_must_agree(tmp_path):
    project, records = _door_project(tmp_path, leaves=2, leaf_states=LEAVES)
    same = {"guid": "DOOR-1", "placement": _swing(0.6, 2.0)}
    [planned] = plan_changes(project.connect(), [same, dict(same)], records=records).planned
    assert planned.item == {"reflected": True, "oSide": True}
    out = modify_elements(project.connect(),
                          [same, {"guid": "door-1",
                                  "placement": _swing(0.6, 2.0, leaves="left open")}],
                          records=records)
    assert out["error"].startswith("change 2 (DOOR-1): ")
    assert "another placement" in out["error"]


def test_a_placement_on_an_element_not_found_is_skipped_as_not_found(tmp_path):
    project, records = _bed_project(tmp_path)
    out = modify_elements(project.connect(), [{"guid": "NOPE", "placement": _bed()}],
                          records=records)
    assert "not found" in _reason(out, "NOPE")


def test_changes_without_placement_never_read_the_records(tmp_path):
    broken = tmp_path / "library-parts.json"
    broken.write_text("{not json", encoding="utf-8")
    out = modify_elements(ModifyProject().connect(), [{"guid": SLAB_B, "thickness": 0.25}],
                          records=PartRecords(broken))
    assert out["planned_count"] == 1


def test_an_element_id_is_planned_from_tapir_1_7_3():
    out = _dry(ModifyProject(version="1.7.3"), [{"guid": SLAB, "id": "SLA - 101"}])
    assert _planned(out, SLAB)["changes"]["id"] == {"current": "SLA - 001", "new": "SLA - 101"}
    old = _dry(ModifyProject(version="1.7.2"), [{"guid": SLAB, "id": "SLA - 101"}])
    assert "1.7.3" in _reason(old, SLAB) and "set_element_data" in _reason(old, SLAB)
    bad = _dry(ModifyProject(version="1.7.3"), [{"guid": SLAB, "id": 101}])
    assert "text" in _reason(bad, SLAB)


def _element(project, guid, kind, **details):
    project.elements[guid] = {"type": kind, "id": "", "floorIndex": 0, "layerIndex": 1,
                              "drawIndex": 1, "details": details}
    return guid


def test_a_marker_dry_run_shows_the_reference_id_under_its_own_name():
    project = ModifyProject(version="1.8.2")
    guid = _element(project, "MARK-1", "CutPlane", idStr="S-1")
    changes = _planned(_dry(project, [{"guid": guid, "reference_id": "S-2"}]), guid)["changes"]
    assert changes == {"reference_id": {"current": "S-1", "new": "S-2"}}


@pytest.mark.parametrize("kind, command, change", [
    ("Stair", "ModifyStairs", {"flightWidth": 1.2}),
    ("Railing", "ModifyRailings", {"height": 1.1}),
    ("CutPlane", "ModifySections", {"name": "A"}),
    ("Detail", "ModifyDetailMarkers", {"reference_id": "A"}),
    ("Picture", "ModifyPictures", {"width": 2.0}),
])
def test_the_new_commands_are_refused_on_a_tapir_without_them(kind, command, change):
    project = ModifyProject(version="1.8.0")
    project.missing_commands = {command}
    guid = _element(project, "EL-1", kind)
    assert f"has no {command}" in _reason(_dry(project, [{"guid": guid, **change}]), guid)


def test_a_railing_gives_its_story_as_story():
    project = ModifyProject(version="1.8.2")
    guid = _element(project, "RAIL-1", "Railing", height=1.0)
    assert "'story'" in _reason(_dry(project, [{"guid": guid, "floorIndex": 1}]), guid)


def test_a_railing_bottom_offset_cannot_go_with_keep_elevation():
    project = ModifyProject(version="1.8.2")
    guid = _element(project, "RAIL-1", "Railing", bottomOffset=0.0)
    out = _dry(project, [{"guid": guid, "story": 1, "keep_elevation": True, "bottomOffset": 0.1}])
    assert "keep_elevation" in _reason(out, guid)


def test_marker_arcs_need_their_clip_polygon():
    project = ModifyProject(version="1.8.2")
    guid = _element(project, "MARK-1", "Detail", clipPolygon=[])
    arcs = [{"begIndex": 0, "endIndex": 1, "arcAngle": 0.5}]
    assert "clipPolygon" in _reason(_dry(project, [{"guid": guid, "polygonArcs": arcs}]), guid)


def test_a_new_clip_polygon_is_shown_by_its_size():
    project = ModifyProject(version="1.8.2")
    square = [{"x": 0, "y": 0}, {"x": 1, "y": 0}, {"x": 1, "y": 1}, {"x": 0, "y": 1}]
    guid = _element(project, "MARK-1", "Detail", clipPolygon=square)
    changes = _planned(_dry(project, [{"guid": guid, "clipPolygon": square}]), guid)["changes"]
    assert changes["clipPolygon"]["new"] == "4 points"


@pytest.mark.parametrize("kind, change, word", [
    ("Stair", {"stepNum": 14}, "solves"),
    ("Stair", {"flightWidth": 1.2}, "solves"),
    ("Railing", {"height": 1.1}, "every segment"),
])
def test_what_a_field_changes_besides_itself_is_warned(kind, change, word):
    project = ModifyProject(version="1.8.2")
    guid = _element(project, "EL-1", kind)
    out = _dry(project, [{"guid": guid, **change}])
    assert any(word in w for w in _warnings(out, guid))


def test_finish_visibility_on_a_stair_warns_of_nothing():
    project = ModifyProject(version="1.8.2")
    guid = _element(project, "EL-1", "Stair", finishVisible=True)
    out = _dry(project, [{"guid": guid, "finishVisible": False}])
    assert not _warnings(out, guid)


def test_a_modify_placement_still_needs_a_size(tmp_path):
    project, records = _bed_project(tmp_path, own_size={"a": 1.6, "b": 2.0, "height": 0.6})
    placement = _bed()
    del placement["size"]
    out = modify_elements(project.connect(), [{"guid": OBJECT, "placement": placement}],
                          records=records)
    assert out["error"].startswith(f"change 1 ({OBJECT})") and "size" in out["error"]
