"""modify_elements commits: Tapir-ordered sends, keep_elevation, readback.

The fake applies writes the way the Tapir source does (1.5.9 to 1.7.1):
SetDetailsOfElements answers doors and windows first, a story change keeps the
height above the story, a draw order step can do nothing and still answer
success.
"""
import math

import pytest
from multiconn_archicad.errors import TapirCommandError

from archicad_mcp.core.modify import Planned, modify_elements
from archicad_mcp.core.modify_commit import setdetails_order
from archicad_mcp.core.modify_fields import PICTURE_REPLACED
from tests.fixtures.learned_parts import LEAVES, bed_record, door_record, store
from tests.fixtures.modify_project import ModifyProject

SLAB = "05C7A02F-4251-6F40-8407-67893BEFF6AC"
OBJECT = "5349C8FC-A4BF-3548-A614-77BEB2CE4261"
MESH = "D4DB880C-8083-F749-B27F-0886B2D6044B"
SLAB_B = "SLAB-B"          # Basic, so thickness applies
FINISH_FLOOR = 51
WRITES = ("Modify", "SetDetails", "Move", "SetSuspend")


def _commit(project, changes):
    return modify_elements(project.connect(), changes, dry_run=False)


def _reason(out, guid):
    for group in out.get("skipped", []):
        if guid in group["guids"]:
            return group["reason"]
    raise AssertionError(f"{guid} not skipped: {out}")


def test_commit_sends_setdetails_then_modify_and_reads_back():
    project = ModifyProject()
    out = _commit(project, [{"guid": SLAB_B, "layer": "Finish - Floor", "thickness": 0.25}])
    assert out == {"dry_run": False, "requested": 1, "modified": 1}
    names = project.command_names()
    assert names.index("SetDetailsOfElements") < names.index("ModifySlabs")
    assert project.elements[SLAB_B]["layerIndex"] == FINISH_FLOOR
    assert project.elements[SLAB_B]["details"]["thickness"] == 0.25


def test_commit_sends_nothing_to_an_element_of_another_database():
    project = ModifyProject()
    project.elsewhere = {"TEXT-1"}
    out = _commit(project, [{"guid": "TEXT-1", "layer": "Finish - Floor"}])
    assert out["modified"] == 0
    assert not [n for n in project.command_names() if n.startswith(WRITES)]


def test_setdetails_order_matches_tapir():
    def planned(guid, kind, **kw):
        return Planned(guid=guid, type=kind, id=None, entry={}, **kw)
    batch = [planned("S", "Slab", layer=51), planned("DOOR-1", "Door", layer=51),
             planned("WINDOW-1", "Window", draw_order=5),
             planned("DOOR-2", "Door", draw_order=9)]
    assert [p.guid for p in setdetails_order(batch)] == ["DOOR-1", "DOOR-2", "S", "WINDOW-1"]


def test_results_are_matched_by_tapir_order():
    project = ModifyProject()
    project.fail_setdetails = {SLAB: {"code": 6001, "message": "denied"}}
    out = _commit(project, [{"guid": SLAB, "layer": "Finish - Floor"},
                            {"guid": "DOOR-1", "layer": "Finish - Floor"},
                            {"guid": "WINDOW-1", "draw_order": 5},
                            {"guid": "DOOR-2", "draw_order": 9}])
    assert out["failed"] == [{"code": 6001, "message": "denied", "count": 1,
                              "sample": [{"guid": SLAB, "command": "SetDetailsOfElements"}]}]
    assert out["modified"] == 3


def test_failed_story_change_drops_the_modify_item():
    project = ModifyProject()
    project.fail_setdetails = {"BEAM-1": {"code": 1, "message": "no"}}
    out = _commit(project, [{"guid": "BEAM-1", "story": 1, "level": 0.5}])
    [group] = out["not_sent"]
    assert group["guids"] == ["BEAM-1"] and "story" in group["reason"]
    assert "ModifyBeams" not in project.command_names()
    assert out["modified"] == 0


def test_success_that_did_not_land_is_not_applied():
    project = ModifyProject()
    project.ignore_draw = {SLAB}
    out = _commit(project, [{"guid": SLAB, "draw_order": 1}])
    assert out["not_applied"] == [{"field": "draw_order", "count": 1,
                                   "sample": [{"guid": SLAB, "sent": 1, "read": 7}]}]
    assert out["modified"] == 0


def test_partly_applied_failures():
    project = ModifyProject()
    project.partial = {"BEAM-1"}
    out = _commit(project, [{"guid": "BEAM-1", "width": 0.3, "level": 0.5}])
    assert out["partly_applied"] == {"count": 1, "guids": ["BEAM-1"]}
    assert out["failed"][0]["sample"] == [{"guid": "BEAM-1", "command": "ModifyBeams"}]
    assert out["modified"] == 0


def test_keep_elevation_moves_back_with_groups_suspended():
    project = ModifyProject()
    project.groups = {OBJECT: "GROUP-1", "CW-1": "GROUP-1"}
    out = _commit(project, [{"guid": OBJECT, "story": 1, "keep_elevation": True}])
    writes = [n for n in project.command_names() if n.startswith(WRITES)]
    assert writes == ["SetDetailsOfElements", "SetSuspendGroupsMode", "MoveElements",
                      "SetSuspendGroupsMode"]
    [move] = project.sent("MoveElements")
    assert move["elementsWithMoveVectors"][0]["moveVector"] == {"x": 0, "y": 0, "z": -3.0}
    assert project.suspend_history == [True, False]
    assert project.elements[OBJECT]["floorIndex"] == 1
    assert project.elements[OBJECT]["details"]["origin"]["z"] == 0
    assert out["modified"] == 1


def test_suspend_groups_restored_when_move_raises():
    project = ModifyProject()
    project.groups = {OBJECT: "GROUP-1"}
    project.raise_on = {"MoveElements"}
    out = _commit(project, [{"guid": OBJECT, "story": 1, "keep_elevation": True}])
    assert "MoveElements" in out["stopped"]["message"]
    assert project.suspend_history[-1] is False and project.suspend is False


def _not_sent(out) -> dict[str, str]:
    return {g: group["reason"] for group in out.get("not_sent", []) for g in group["guids"]}


def test_raising_command_stops_and_reports():
    project = ModifyProject()
    project.raise_on = {"ModifySlabs"}
    out = _commit(project, [{"guid": SLAB_B, "layer": "Finish - Floor", "thickness": 0.25},
                            {"guid": MESH, "level": 0.3}])
    assert "ModifySlabs" in out["stopped"]["message"]
    reasons = _not_sent(out)
    assert "stopped before Archicad answered" in reasons[SLAB_B]
    assert "the run stopped" in reasons[MESH]
    assert "not_applied" not in out          # nothing answered success
    assert out["partly_applied"] == {"count": 1, "guids": [SLAB_B]}   # the layer landed
    assert project.elements[SLAB_B]["layerIndex"] == FINISH_FLOOR
    assert "ModifyMeshes" not in project.command_names()
    assert out["modified"] == 0


def test_a_stop_before_a_later_command_reports_what_landed():
    project = ModifyProject()
    project.raise_on = {"ModifyWalls"}       # walls go before slabs
    out = _commit(project, [{"guid": "WALL-1", "height": 2.8},
                            {"guid": SLAB_B, "layer": "Finish - Floor", "thickness": 0.25}])
    reasons = _not_sent(out)
    assert "stopped before Archicad answered" in reasons["WALL-1"]
    assert "the run stopped" in reasons[SLAB_B]
    assert out["partly_applied"]["guids"] == [SLAB_B]
    assert "not_applied" not in out


def test_a_readback_that_fails_still_reports():
    # The connection dies at the move: the move, the restore and the readback
    # all raise. The story change has already lifted the slab.
    project = ModifyProject()
    project.dead_after = "MoveElements"
    out = _commit(project, [{"guid": SLAB, "story": 1, "keep_elevation": True}])
    assert out["modified"] == 0
    assert "ongoing user input" in out["stopped"]["message"]
    assert out["unconfirmed"]["guids"] == [SLAB]
    assert "dry run" in out["unconfirmed"]["note"]


def test_suspend_groups_that_will_not_turn_on_skips_the_move():
    project = ModifyProject()
    project.groups = {OBJECT: "GROUP-1"}
    project.suspend_fail = {True}
    out = _commit(project, [{"guid": OBJECT, "story": 1, "keep_elevation": True}])
    assert "MoveElements" not in project.command_names()
    assert "Suspend Groups" in _not_sent(out)[OBJECT]
    assert out["partly_applied"]["guids"] == [OBJECT]     # it moved with the story
    assert out["modified"] == 0


def test_suspend_groups_left_on_is_reported():
    project = ModifyProject()
    project.groups = {OBJECT: "GROUP-1"}
    project.suspend_fail = {False}
    out = _commit(project, [{"guid": OBJECT, "story": 1, "keep_elevation": True}])
    assert "left on" in out["suspend_groups"]
    assert project.suspend is True


def test_a_failed_move_is_named_in_the_skip():
    project = ModifyProject()
    project.fail = {("MoveElements", OBJECT): {"code": 5, "message": "cannot move"}}
    out = _commit(project, [{"guid": OBJECT, "story": 1, "keep_elevation": True,
                             "angle": 0.5}])
    reason = _not_sent(out)[OBJECT]
    assert "move" in reason and "story, layer or draw order" not in reason
    assert "ModifyObjects" not in project.command_names()


def test_a_draw_order_reset_is_unverified():
    project = ModifyProject()
    out = _commit(project, [{"guid": SLAB, "draw_order": 0}])
    assert out["unverified"] == {"draw_order": 1}
    assert out["modified"] == 1


def test_group_mates_changed_are_reported():
    project = ModifyProject()
    project.groups = {OBJECT: "GROUP-1", "CW-1": "GROUP-1"}
    project.mate_changes = {"CW-1": {"layerIndex": 2}}
    out = _commit(project, [{"guid": OBJECT, "angle": 0.5}])
    assert out["group_mates_changed"] == {"count": 1, "guids": ["CW-1"]}
    assert out["modified"] == 1


def test_geometry_lists_are_unverified():
    project = ModifyProject()
    outline = [{"x": 0, "y": 0}, {"x": 3, "y": 0}, {"x": 3, "y": 3}, {"x": 0, "y": 3}]
    out = _commit(project, [{"guid": SLAB, "polygonOutline": outline, "holes": []}])
    assert out["unverified"] == {"holes": 1, "polygonOutline": 1}
    assert out["modified"] == 1


def test_a_hatch_polygon_is_sent_and_left_unverified():
    project = ModifyProject()
    square = [{"x": 0, "y": 0}, {"x": 2, "y": 0}, {"x": 2, "y": 2}, {"x": 0, "y": 2}]
    out = _commit(project, [{"guid": "HATCH-1", "coordinates": square, "arcs": [], "holes": []}])
    assert out["modified"] == 1
    assert {"coordinates", "arcs"} <= set(out["unverified"])
    assert project.elements["HATCH-1"]["details"]["coordinates"] == square


def test_each_2d_command_reads_back():
    project = ModifyProject()
    out = _commit(project, [{"guid": "HATCH-1", "fillPenIndex": 5},
                            {"guid": "POLYLINE-1", "linePenIndex": 3},
                            {"guid": "ANGLE-1", "smallArc": True},
                            {"guid": "RADIAL-1", "prefix": "R="}])
    assert out == {"dry_run": False, "requested": 4, "modified": 4}
    assert {"ModifyHatches", "ModifyPolylines", "ModifyAngleDimensions",
            "ModifyRadialDimensions"} <= set(project.command_names())


def test_a_panel_class_is_sent_as_panel_id_and_read_back():
    project = ModifyProject()
    out = _commit(project, [{"guid": "PANEL-1", "classIndex": 2}])
    assert project.sent("ModifyCurtainWallPanels") == [
        {"panelsWithDetails": [{"panelId": {"guid": "PANEL-1"}, "classIndex": 2}]}]
    assert out == {"dry_run": False, "requested": 1, "modified": 1}
    assert project.elements["PANEL-1"]["details"]["classIndex"] == 2


def test_a_panel_class_archicad_refused_is_reported():
    project = ModifyProject()
    project.fail = {("ModifyCurtainWallPanels", "PANEL-1"): {"code": 1, "message": "no"}}
    out = _commit(project, [{"guid": "PANEL-1", "classIndex": 2}])
    assert out["modified"] == 0
    assert out["failed"] == [{"code": 1, "message": "no", "count": 1, "sample": [
        {"guid": "PANEL-1", "command": "ModifyCurtainWallPanels"}]}]
    assert project.elements["PANEL-1"]["details"]["classIndex"] == 1


# ---------- curtain wall classes (ModifyCurtainWallClasses, Tapir 2.2.0) ----------

def test_curtain_wall_classes_are_sent_by_index_and_read_back():
    project = ModifyProject(version="2.2.0")
    white = project.attribute_guid("Surface", "Paint - White")
    out = _commit(project, [{"guid": "CW-1", "layer": "Finish - Floor",
                             "frameClasses": [{"className": "Transom 50",
                                               "frameContour": {"b1": 0.12}}],
                             "panelClasses": [{"classIndex": 2, "thickness": 0.06,
                                               "edgeSurfaceId": "Paint - White"}]}])
    assert project.sent("ModifyCurtainWallClasses") == [{"curtainWallsWithClasses": [{
        "elementId": {"guid": "CW-1"},
        "frameClasses": [{"classIndex": 5, "frameContour": {"b1": 0.12}}],
        "panelClasses": [{"classIndex": 2, "thickness": 0.06, "edgeSurfaceId": {"guid": white}}],
    }]}]
    names = project.command_names()
    assert names.index("SetDetailsOfElements") < names.index("ModifyCurtainWallClasses")
    assert out["modified"] == 1
    assert not {"failed", "not_applied", "partly_applied", "unverified"} & set(out)
    details = project.elements["CW-1"]["details"]
    assert details["frameClasses"][1]["frameContour"] == {"a1": 0.025, "a2": 0.025,
                                                          "b1": 0.12, "b2": 0.05}
    assert details["panelClasses"][1]["edgeSurfaceId"] == {"guid": white}


def test_a_class_archicad_did_not_keep_is_not_applied():
    project = ModifyProject(version="2.2.0")
    project.unkept_classes = {("CW-1", "panelClasses", 1)}
    out = _commit(project, [{"guid": "CW-1",
                             "frameClasses": [{"classIndex": 4, "frameContour": {"a1": 0.035}}],
                             "panelClasses": [{"classIndex": 1, "thickness": 0.03},
                                              {"classIndex": 2, "thickness": 0.06}]}])
    assert out["modified"] == 0
    assert out["not_applied"] == [{"field": "panelClasses", "count": 1, "sample": [{
        "guid": "CW-1",
        "sent": {"1 (Glass)": {"thickness": 0.03}, "2 (Spandrel)": {"thickness": 0.06}},
        "read": {"1 (Glass)": {"thickness": 0.024}, "2 (Spandrel)": {"thickness": 0.06}}}]}]
    assert out["partly_applied"] == {"count": 1, "guids": ["CW-1"]}


def test_a_class_change_archicad_refused_is_reported():
    project = ModifyProject(version="2.2.0")
    project.fail = {("ModifyCurtainWallClasses", "CW-1"): {
        "code": 1, "message": "Archicad did not keep the thickness of panel class 1"}}
    out = _commit(project, [{"guid": "CW-1",
                             "panelClasses": [{"classIndex": 1, "thickness": 0.03}]}])
    assert out["modified"] == 0 and "not_applied" not in out
    assert out["failed"] == [{
        "code": 1, "message": "Archicad did not keep the thickness of panel class 1",
        "count": 1, "sample": [{"guid": "CW-1", "command": "ModifyCurtainWallClasses"}]}]


def test_new_panel_classes_are_added_and_reported_with_their_index():
    project = ModifyProject(version="3.2.0")
    out = _commit(project, [{"guid": "CW-1", "addPanelClasses": [
        {"newClassName": "Door", "libraryPartName": "CW Panel Door 29.gsm",
         "thickness": 0.04}, {"newClassName": "Plain"}]}])
    assert out["modified"] == 1, out
    assert not {"failed", "not_applied", "partly_applied", "unverified"} & set(out)
    assert out["added_panel_classes"] == [{"guid": "CW-1", "classes": [
        {"classIndex": 3, "className": "Door"}, {"classIndex": 4, "className": "Plain"}]}]
    added = project.elements["CW-1"]["details"]["panelClasses"][2]
    assert added["hasLibraryPart"] is True and added["thickness"] == 0.04


PANEL_DOOR = "Curtain Wall Panel - Door"


@pytest.mark.parametrize("part", [
    {"libraryPartName": PANEL_DOOR}, {"libraryPartName": "CW Panel Door 29.gsm"},
    {"libraryPartName": "CW Panel Door 29"}, {"libraryPartName": "curtain wall panel - door"},
    {"libraryPartIndex": 12}])
def test_a_panel_class_library_part_lands_under_any_of_its_names(part):
    project = ModifyProject(version="3.2.0")
    out = _commit(project, [{"guid": "CW-1", "panelClasses": [{"classIndex": 1, **part}]}])
    assert out["modified"] == 1, out
    assert not {"failed", "not_applied", "partly_applied", "unverified"} & set(out)
    assert project.elements["CW-1"]["details"]["panelClasses"][0]["libraryPartName"] == PANEL_DOOR


@pytest.mark.parametrize("part", [{"libraryPartName": PANEL_DOOR}, {"libraryPartIndex": 12}])
def test_a_library_part_that_never_landed_is_not_reported_as_modified(part):
    # The class holds another library part already, so "a library part panel" proves nothing.
    project = ModifyProject(version="3.2.0")
    project.raise_on = {"ModifyCurtainWallClasses"}
    out = _commit(project, [{"guid": "CW-1", "panelClasses": [{"classIndex": 1, **part}]}])
    assert out["modified"] == 0 and "stopped" in out
    assert "the read shows it did not land" in _not_sent(out)["CW-1"]


def test_a_library_part_archicad_did_not_keep_is_not_applied():
    project = ModifyProject(version="3.2.0")
    project.unkept_classes = {("CW-1", "panelClasses", 1)}
    out = _commit(project, [{"guid": "CW-1", "panelClasses": [
        {"classIndex": 1, "libraryPartName": PANEL_DOOR}]}])
    assert out["modified"] == 0
    [row] = out["not_applied"][0]["sample"]
    assert row["sent"] == {"1 (Glass)": {"libraryPartName": PANEL_DOOR}}
    assert row["read"] == {"1 (Glass)": {"libraryPartName": "Built-in CW Panel"}}


def test_a_landed_library_part_counts_when_another_change_did_not():
    project = ModifyProject(version="3.2.0")
    project.ignore_draw = {"CW-1"}
    out = _commit(project, [{"guid": "CW-1", "draw_order": 12, "panelClasses": [
        {"classIndex": 1, "libraryPartName": PANEL_DOOR}]}])
    assert out["partly_applied"] == {"count": 1, "guids": ["CW-1"]}


def test_new_panel_classes_are_reported_when_the_answer_was_lost():
    project = ModifyProject(version="3.2.0")
    project.raise_after = {"ModifyCurtainWallClasses"}
    out = _commit(project, [{"guid": "CW-1", "addPanelClasses": [{"newClassName": "Door"}]}])
    assert out["modified"] == 1 and "stopped" in out
    assert out["added_panel_classes"] == [
        {"guid": "CW-1", "classes": [{"classIndex": 3, "className": "Door"}]}]


def test_new_panel_classes_tapir_refused_are_failed():
    project = ModifyProject(version="3.2.0")
    project.fail = {("ModifyCurtainWallClasses", "CW-1"): {"code": 1, "message": "no"}}
    out = _commit(project, [{"guid": "CW-1", "addPanelClasses": [{"newClassName": "Door"}]}])
    assert out["modified"] == 0 and out["failed"][0]["message"] == "no"
    assert "added_panel_classes" not in out


def test_a_new_panel_class_missing_after_a_success_is_not_applied():
    # Tapir reads the class back and fails the item itself; this is the net under it.
    project = ModifyProject(version="3.2.0")
    project.unkept_classes = {("CW-1", "addPanelClasses", 3)}
    out = _commit(project, [{"guid": "CW-1", "addPanelClasses": [{"newClassName": "Door"}]}])
    assert out["modified"] == 0
    assert out["not_applied"] == [{"field": "addPanelClasses", "count": 1, "sample": [
        {"guid": "CW-1", "sent": {"Door": {}}, "read": {"Door": None}}]}]
    assert "added_panel_classes" not in out


def test_commit_with_everything_skipped_sends_nothing():
    project = ModifyProject()
    out = _commit(project, [{"guid": "NOPE", "layer": "Finish - Floor"}])
    assert out["modified"] == 0 and out["skipped"][0]["guids"] == ["NOPE"]
    assert not [n for n in project.command_names() if n.startswith(WRITES)]


# ---------- pictures: replaced by a new picture, only with replace_pictures ----------

def _replace(project, changes):
    return modify_elements(project.connect(), changes, dry_run=False, replace_pictures=True)


def test_a_picture_is_not_replaced_without_the_opt_in():
    project = ModifyProject()
    out = _commit(project, [{"guid": "PICTURE-1", "width": 2.0},
                            {"guid": SLAB_B, "thickness": 0.25}])
    assert "ModifyPictures" not in project.command_names()
    assert out["modified"] == 1 and "Pass replace_pictures=true" in _reason(out, "PICTURE-1")
    assert _reason(out, "PICTURE-1") == (
        "not sent: it " + PICTURE_REPLACED + ". Pass replace_pictures=true to replace it")
    # The skip says it, so the dry run's warning is not repeated.
    assert "warnings" not in out and "replaced" not in out
    assert project.elements["PICTURE-1"]["details"]["width"] == 1
    assert project.elements[SLAB_B]["details"]["thickness"] == 0.25


def test_a_picture_alone_without_the_opt_in_sends_nothing():
    project = ModifyProject()
    project.groups = {"PICTURE-1": "GROUP-1"}
    out = _commit(project, [{"guid": "PICTURE-1", "width": 2.0}])
    assert out["modified"] == 0 and out["skipped"][0]["guids"] == ["PICTURE-1"]
    assert not [n for n in project.command_names() if n.startswith(WRITES)]
    assert not project.sent("GetElementsOfGroups")


def test_a_replaced_picture_is_read_back_under_its_new_guid():
    project = ModifyProject()
    out = _replace(project, [{"guid": "PICTURE-1", "width": 2.0}])
    assert project.sent("ModifyPictures") == [
        {"picturesWithDetails": [{"elementId": {"guid": "PICTURE-1"}, "width": 2.0}]}]
    assert out["modified"] == 1
    assert out["replaced"] == [{"guid": "PICTURE-1", "new_guid": "PICTURE-1-NEW"}]
    assert "failed" not in out and "not_applied" not in out
    read = project.sent("GetDetailsOfElements")[-1]["elements"]
    assert read == [{"elementId": {"guid": "PICTURE-1-NEW"}}]
    [warning] = out["warnings"]
    assert warning["warning"] == (
        PICTURE_REPLACED + "; replace_pictures=true is given, so the commit replaces it")


def test_an_unchanged_picture_is_skipped_not_replaced():
    project = ModifyProject()
    width = project.elements["PICTURE-1"]["details"]["width"]
    out = _replace(project, [{"guid": "PICTURE-1", "width": width}])
    assert _reason(out, "PICTURE-1") == (
        "nothing to change: every field already has this value, and ModifyPictures would "
        "replace the picture anyway")
    assert out["modified"] == 0 and "replaced" not in out and "warnings" not in out
    assert not [n for n in project.command_names() if n.startswith(WRITES)]
    assert "PICTURE-1" in project.elements


@pytest.mark.parametrize("when, said", [
    ("raise_after", "the picture no longer reads under its GUID: Archicad may have replaced "
                    "it under a new GUID it did not report; find it before retrying"),
    ("raise_on", "the read shows it did not land"),
])
def test_a_picture_change_that_stopped_says_what_the_read_found(when, said):
    project = ModifyProject()
    setattr(project, when, {"ModifyPictures"})
    out = _replace(project, [{"guid": "PICTURE-1", "width": 2.0}])
    assert out["modified"] == 0 and "replaced" not in out
    assert out["not_sent"] == [{
        "reason": "ModifyPictures stopped before Archicad answered (ModifyPictures timed "
                  "out), and " + said, "count": 1, "guids": ["PICTURE-1"]}]


def test_a_replaced_picture_is_judged_by_what_its_new_guid_reads():
    project = ModifyProject()
    project._WRITE_KEYS = {("ModifyPictures", "width"): "elsewhere"}
    out = _replace(project, [{"guid": "PICTURE-1", "width": 2.0}])
    assert out["modified"] == 0
    assert out["not_applied"] == [{"field": "width", "count": 1, "sample": [
        {"guid": "PICTURE-1", "sent": 2.0, "read": 1}]}]
    assert out["replaced"] == [{"guid": "PICTURE-1", "new_guid": "PICTURE-1-NEW"}]


def test_a_failed_picture_is_not_listed_as_replaced():          # Review Focus 1
    project = ModifyProject()
    project.fail = {("ModifyPictures", "PICTURE-2"): {"code": 1, "message": "no"}}
    out = _replace(project, [{"guid": "PICTURE-1", "width": 2.0},
                             {"guid": "PICTURE-2", "width": 2.0}])
    assert out["replaced"] == [{"guid": "PICTURE-1", "new_guid": "PICTURE-1-NEW"}]
    assert out["modified"] == 1
    assert out["failed"] == [{"code": 1, "message": "no", "count": 1, "sample": [
        {"guid": "PICTURE-2", "command": "ModifyPictures"}]}]
    assert project.elements["PICTURE-2"]["details"]["width"] == 1
    assert "PICTURE-1" not in project.elements


def test_a_picture_archicad_did_not_answer_for_is_a_failure():
    project = ModifyProject()
    conn = project.connect()
    project.core.tapir_responses["ModifyPictures"] = lambda p: {"elements": [
        {"elementId": {"guid": "PICTURE-1-NEW"}}]}
    out = modify_elements(conn, [{"guid": "PICTURE-1", "width": 2.0},
                                 {"guid": "PICTURE-2", "width": 2.0}],
                          dry_run=False, replace_pictures=True)
    assert out["replaced"] == [{"guid": "PICTURE-1", "new_guid": "PICTURE-1-NEW"}]
    assert out["failed"] == [{"code": None, "message": "Archicad returned no result for it",
                              "count": 1, "sample": [
                                  {"guid": "PICTURE-2", "command": "ModifyPictures"}]}]


def test_a_picture_answered_with_a_malformed_element_id_is_a_failure():
    project = ModifyProject()
    conn = project.connect()
    project.core.tapir_responses["ModifyPictures"] = lambda p: {"elements": [
        {"elementId": "PICTURE-1-NEW"}]}
    out = modify_elements(conn, [{"guid": "PICTURE-1", "width": 2.0}],
                          dry_run=False, replace_pictures=True)
    assert "replaced" not in out
    assert out["failed"] == [{"code": None, "message": "Archicad returned no result for it",
                              "count": 1, "sample": [
                                  {"guid": "PICTURE-1", "command": "ModifyPictures"}]}]


def test_a_picture_answered_under_its_own_guid_is_not_listed_as_replaced():
    project = ModifyProject()
    conn = project.connect()

    def in_place(p):
        for item in p["picturesWithDetails"]:
            project.elements[item["elementId"]["guid"]]["details"]["width"] = item["width"]
        return {"elements": [{"elementId": {"guid": item["elementId"]["guid"].lower()}}
                             for item in p["picturesWithDetails"]]}
    project.core.tapir_responses["ModifyPictures"] = in_place
    out = modify_elements(conn, [{"guid": "PICTURE-1", "width": 2.0}],
                          dry_run=False, replace_pictures=True)
    assert out["modified"] == 1 and "replaced" not in out


def test_a_lower_case_picture_guid_reads_back_its_replacement(): # Review Focus 5
    project = ModifyProject()
    out = _replace(project, [{"guid": "picture-1", "width": 2.0}])
    assert out["modified"] == 1
    assert out["replaced"] == [{"guid": "PICTURE-1", "new_guid": "PICTURE-1-NEW"}]


def test_replaced_pictures_are_listed_in_sending_order_and_never_capped():
    project = ModifyProject()
    guids = [f"PICTURE-{n:02}" for n in range(60, 0, -1)]      # more than REPORT_CAP
    for guid in guids:
        project.elements[guid] = {**project.elements["PICTURE-1"], "details": dict(
            project.elements["PICTURE-1"]["details"])}
    out = _replace(project, [{"guid": g, "width": 2.0} for g in guids])
    assert out["replaced"] == [{"guid": g, "new_guid": f"{g}-NEW"} for g in guids]
    assert out["modified"] == 60


def test_a_picture_beside_other_changes_is_replaced_with_them():
    project = ModifyProject()
    out = _replace(project, [{"guid": SLAB_B, "layer": "Finish - Floor", "thickness": 0.25},
                             {"guid": "PICTURE-1", "angle": 0.5}])
    assert out["modified"] == 2
    assert out["replaced"] == [{"guid": "PICTURE-1", "new_guid": "PICTURE-1-NEW"}]
    assert project.elements["PICTURE-1-NEW"]["details"]["angle"] == 0.5


def test_a_readback_that_fails_still_names_the_replaced_pictures():
    project = ModifyProject()
    conn = project.connect()
    read = project.core.tapir_responses["GetDetailsOfElements"]

    def read_until_replaced(p):
        if "PICTURE-1" not in project.elements:
            raise TapirCommandError(message="Invalid program status (ongoing user input)",
                                    code=4001)
        return read(p)
    project.core.tapir_responses["GetDetailsOfElements"] = read_until_replaced
    out = modify_elements(conn, [{"guid": "PICTURE-1", "width": 2.0}],
                          dry_run=False, replace_pictures=True)
    assert out["unconfirmed"]["guids"] == ["PICTURE-1"]
    assert out["replaced"] == [{"guid": "PICTURE-1", "new_guid": "PICTURE-1-NEW"}]


# ---------- placement: the fields it works out, and the leaves written after ----------

BED_PART = "B5D0A1C2-7E4F-4C11-9A3B-0D6E2F8A1B01"
DOOR_PART = "D0E2C4A6-1B3D-4F5A-8C7E-9A0B1C2D3E01"
# Hinged at WALL-1's begin jamb (the door's centre is 1 m along it), opening left.
TO_BEGIN_LEFT = {"hinge_near": {"x": 0.6, "y": 0.0}, "opens_toward": {"x": 1.0, "y": 2.0}}


def _door(tmp_path):
    """DOOR-1 as a placed "Door", with refSide false as a door placed through the API
    reads it (Probe results (d))."""
    project = ModifyProject()
    project.set_part("DOOR-1", "Door", DOOR_PART)
    project.elements["DOOR-1"]["details"]["centerOffset"] = 1.0
    project.elements["DOOR-1"]["details"]["refSide"] = False
    return project, store(tmp_path, door_record(guid=DOOR_PART, leaves=2, leaf_states=LEAVES))


def _with_leaves(state="left open") -> list[dict]:
    return [{"guid": "DOOR-1", "placement": {**TO_BEGIN_LEFT, "leaves": state}}]


def test_a_placed_bed_lands_turned_on_its_story_and_height(tmp_path):
    project = ModifyProject()
    project.set_part(OBJECT, "Bed Double 01", BED_PART)
    project.elements[OBJECT]["floorIndex"] = 1
    project.elements[OBJECT]["details"]["origin"]["z"] = 3.4
    placement = {"center": {"x": 2.0, "y": 3.0}, "head": {"x": 0.0, "y": -1.0},
                 "size": {"length": 2.0, "width": 1.6, "height": 0.5}}
    out = modify_elements(project.connect(), [{"guid": OBJECT, "placement": placement}],
                          dry_run=False, records=store(tmp_path, bed_record(guid=BED_PART)))
    assert out == {"dry_run": False, "requested": 1, "modified": 1}
    assert "SetDetailsOfElements" not in project.command_names()
    bed = project.elements[OBJECT]
    assert bed["floorIndex"] == 1
    assert bed["details"]["origin"] == pytest.approx({"x": 2.0, "y": 4.0, "z": 3.4})
    assert bed["details"]["angle"] == pytest.approx(math.pi)


def test_leaves_are_written_after_the_commit(tmp_path):
    project, records = _door(tmp_path)
    out = modify_elements(project.connect(), _with_leaves(), dry_run=False, records=records)
    assert project.parameter_writes == [{"elementsWithGDLParameters": [
        {"elementId": {"guid": "DOOR-1"},
         "gdlParameters": [{"name": "gs_leaf_1_open", "value": 1},
                           {"name": "gs_leaf_2_open", "value": 0}]}]}]
    names = project.command_names()
    readback = len(names) - 1 - names[::-1].index("GetDetailsOfElements")
    assert names.index("ModifyDoors") < readback < names.index("SetGDLParametersOfElements")
    assert out["modified"] == 1
    assert out["unverified"] == {"leaves": 1}      # GDL parameters are not read back
    assert "placed_not_set" not in out
    door = project.elements["DOOR-1"]["details"]
    assert (door["reflected"], door["oSide"]) == (True, True)


def _refuse(project):
    project.parameter_error = {"code": -2130313215, "message": "Failed to change the parameters"}


def _time_out(project):
    project.raise_on = {"SetGDLParametersOfElements"}


def _crash(project):
    def boom(params):
        raise RuntimeError("the fake broke")
    project.core.tapir_responses["SetGDLParametersOfElements"] = boom


@pytest.mark.parametrize("make_it_fail, message", [
    (_refuse, "Failed to change the parameters"),
    (_time_out, "SetGDLParametersOfElements timed out"),
    (_crash, "the write stopped on RuntimeError: the fake broke"),
])
def test_a_refused_leaves_write_is_reported_under_placed_not_set(tmp_path, make_it_fail,
                                                                 message):
    project, records = _door(tmp_path)
    conn = project.connect()
    make_it_fail(project)
    out = modify_elements(conn, _with_leaves(), dry_run=False, records=records)
    [unset] = out["placed_not_set"]
    assert unset == {"guid": "DOOR-1", "leaves": "left open",
                     "parameters": LEAVES["left open"], "message": unset["message"]}
    assert message in unset["message"]
    assert out["modified"] == 1                    # the hinge and swing landed
    assert "unverified" not in out
    # Nothing else is sent to the door after the refusal.
    assert project.command_names()[-1] == "SetGDLParametersOfElements"


def test_leaves_are_not_written_when_the_doors_change_fails(tmp_path):
    project, records = _door(tmp_path)
    project.fail = {("ModifyDoors", "DOOR-1"): {"code": 9, "message": "refused"}}
    out = modify_elements(project.connect(), _with_leaves(), dry_run=False, records=records)
    assert "SetGDLParametersOfElements" not in project.command_names()
    [unset] = out["placed_not_set"]
    assert unset["guid"] == "DOOR-1" and unset["message"].startswith("not written")
    assert out["failed"][0]["sample"] == [{"guid": "DOOR-1", "command": "ModifyDoors"}]


def test_leaves_are_not_written_after_the_run_stopped(tmp_path):
    project, records = _door(tmp_path)
    project.raise_on = {"ModifyDoors"}
    out = modify_elements(project.connect(), _with_leaves(), dry_run=False, records=records)
    assert "SetGDLParametersOfElements" not in project.command_names()
    [unset] = out["placed_not_set"]
    assert "the run stopped" in unset["message"]


def test_an_element_id_goes_through_setdetails_from_tapir_1_7_3():
    project = ModifyProject(version="1.7.3")
    out = _commit(project, [{"guid": SLAB, "id": "SLA - 101"}])
    assert out == {"dry_run": False, "requested": 1, "modified": 1}
    [sent] = [p for n, p in project.core.calls if n == "SetDetailsOfElements"]
    assert sent["elementsWithDetails"] == [{"elementId": {"guid": SLAB},
                                            "details": {"id": "SLA - 101"}}]
    assert project.elements[SLAB]["id"] == "SLA - 101"


# The Modify commands of Tapir's main after 1.8.0. Details as GetDetailsOfElements
# reads them there (ElementCommands.cpp): a section's reference ID as idStr, a
# marker's name and reference ID as detailName and detailIdStr.

def _with(project, guid, kind, **details):
    project.elements[guid] = {"type": kind, "id": "", "floorIndex": 0, "layerIndex": 1,
                              "drawIndex": 1, "details": details}
    return guid


def _sent(project, command):
    return [p for c, p in project.core.calls if c == command]


@pytest.mark.parametrize("kind, command, key, before, read_key", [
    ("CutPlane", "ModifySections", "sectionsWithDetails", {"idStr": "S-1"}, "idStr"),
    ("Elevation", "ModifySections", "sectionsWithDetails", {"idStr": "E-1"}, "idStr"),
    ("Detail", "ModifyDetailMarkers", "detailMarkersWithDetails",
     {"detailIdStr": "D-1"}, "detailIdStr"),
    ("Worksheet", "ModifyDetailMarkers", "detailMarkersWithDetails",
     {"detailIdStr": "W-1"}, "detailIdStr"),
])
def test_a_reference_id_goes_out_as_tapirs_id_and_is_read_back(kind, command, key, before,
                                                               read_key):
    project = ModifyProject(version="1.8.2")
    guid = _with(project, "MARK-1", kind, **before)
    out = _commit(project, [{"guid": guid, "reference_id": "NEW"}])
    assert out == {"dry_run": False, "requested": 1, "modified": 1}
    assert _sent(project, command) == [{key: [{"elementId": {"guid": guid}, "id": "NEW"}]}]
    assert project.elements[guid]["details"][read_key] == "NEW"
    assert "SetDetailsOfElements" not in project.command_names()


def test_id_stays_the_element_id_on_a_marker():
    project = ModifyProject(version="1.8.2")
    guid = _with(project, "CUT-1", "CutPlane", idStr="S-1")
    project.elements[guid]["id"] = "OLD"
    out = _commit(project, [{"guid": guid, "id": "SEC-A", "reference_id": "A"}])
    assert out["modified"] == 1
    assert project.elements[guid]["id"] == "SEC-A"
    assert project.elements[guid]["details"]["idStr"] == "A"


def test_a_reference_id_archicad_did_not_take_is_reported():
    project = ModifyProject(version="1.8.2")
    guid = _with(project, "MARK-1", "Detail", detailIdStr="D-1")
    project._WRITE_KEYS = {}     # lands nowhere the read looks
    out = _commit(project, [{"guid": guid, "reference_id": "NEW"}])
    assert out["modified"] == 0
    assert out["not_applied"] == [{"field": "reference_id", "count": 1, "sample": [
        {"guid": guid, "sent": "NEW", "read": "D-1"}]}]


def test_a_marker_name_is_read_from_detail_name():
    project = ModifyProject(version="1.8.2")
    guid = _with(project, "MARK-1", "Worksheet", detailName="Old")
    out = _commit(project, [{"guid": guid, "name": "New"}])
    assert out["modified"] == 1
    assert project.elements[guid]["details"]["detailName"] == "New"


def test_a_stair_and_a_railing_change_by_their_own_commands():
    project = ModifyProject(version="1.8.2")
    stair = _with(project, "STAIR-1", "Stair", flightWidth=1.0, totalHeight=3.0)
    railing = _with(project, "RAIL-1", "Railing", height=1.0, bottomOffset=0.0)
    out = _commit(project, [{"guid": stair, "flightWidth": 1.2},
                            {"guid": railing, "height": 1.1}])
    assert out["modified"] == 2
    assert project.elements[stair]["details"]["flightWidth"] == 1.2
    assert project.elements[railing]["details"]["height"] == 1.1


@pytest.mark.parametrize("version, landed", [("3.1.0", False), ("3.2.0", True)])
def test_a_railing_that_left_its_height_above_the_story_is_reported(version, landed):
    project = ModifyProject(version=version)
    railing = _with(project, "RAIL-1", "Railing", bottomOffset=0.2, zCoordinate=0.2)
    out = _commit(project, [{"guid": railing, "story": 1}])
    assert out["modified"] == int(landed)
    assert any("twice" in w["warning"] for w in out["warnings"]) is not landed
    if not landed:
        assert out["not_applied"] == [{"field": "elevation", "count": 1, "sample": [
            {"guid": railing, "sent": 3.2, "read": 6.2}]}]
        assert out["partly_applied"]["guids"] == [railing]      # the story did change


def test_a_railing_given_a_new_bottom_offset_is_not_held_to_the_old_one():
    project = ModifyProject(version="3.2.0")
    railing = _with(project, "RAIL-1", "Railing", bottomOffset=0.2, zCoordinate=0.2)
    out = _commit(project, [{"guid": railing, "story": 1, "bottomOffset": 0.5}])
    assert out["modified"] == 1 and "not_applied" not in out


def test_a_step_value_archicad_solved_differently_is_reported():
    # "Archicad solves the stair again within its baseline, so it may adjust the step values."
    project = ModifyProject(version="1.8.2")
    stair = _with(project, "STAIR-1", "Stair", stepNum=16)
    project._WRITE_KEYS = {("ModifyStairs", "stepNum"): "elsewhere"}
    out = _commit(project, [{"guid": stair, "stepNum": 14}])
    assert out["not_applied"] == [{"field": "stepNum", "count": 1, "sample": [
        {"guid": stair, "sent": 14, "read": 16}]}]


def test_stair_settings_no_read_holds_are_counted_as_unverified():
    project = ModifyProject(version="1.8.2")
    stair = _with(project, "STAIR-1", "Stair", flightWidth=1.0)
    out = _commit(project, [{"guid": stair, "treadDepthLocked": True,
                             "treads": [{"role": "Run", "visible": True}]}])
    assert out["modified"] == 1
    assert out["unverified"] == {"treadDepthLocked": 1, "treads": 1}
    assert "not_applied" not in out


def test_a_stopped_readback_still_reports_the_commit():
    # Tapir 3.0.0: a GetDetailsOfElements the person stops answers cancelled true. The
    # writes have landed; the report lists the elements as unconfirmed and the stop.
    project = ModifyProject(version="3.0.0")
    conn = project.connect()
    original = conn._core.tapir_responses["GetDetailsOfElements"]

    def details(params):
        if any(name.startswith("Modify") for name, _ in project.core.calls):
            return {"detailsOfElements": [], "cancelled": True}
        return original(params)
    conn._core.tapir_responses["GetDetailsOfElements"] = details
    out = modify_elements(conn, [{"guid": "CW-1", "zoneRel": "None"}], dry_run=False)
    assert out["unconfirmed"]["count"] == 1 and "stopped" in out["stopped"]["message"]


def test_a_column_segment_that_landed_is_not_reported_as_not_applied():
    # Live 24.12.2026: the depth read 0.44, and the report said it was not applied.
    project = ModifyProject(version="3.1.0")
    column = _with(project, "COLUMN-1", "Column", segments=[{"depth": 0.3, "width": 0.3}])
    changes = [{"guid": column, "segments": [{"segmentIndex": 0, "depth": 0.44}]}]
    [planned] = modify_elements(project.connect(), changes)["planned"]
    assert planned["changes"]["segments"] == {"current": {"segment 0": {"depth": 0.3}},
                                              "new": {"segment 0": {"depth": 0.44}}}
    out = _commit(project, changes)
    assert out["modified"] == 1 and "not_applied" not in out
