"""What modify_elements knows about each Modify command's fields.

The facts behind these tables were read in the Tapir source (tag 1.5.9, the
same at 1.7.1) on 19.10.2026; see docs/superpowers/specs/2026-10-19-modify-elements-design.md.
"""
import pytest

from archicad_mcp.core.modify_fields import (
    ELEMENT_ANSWERS,
    TYPE_COMMANDS,
    absolute_z,
    allowed_fields,
    compared,
    complete,
    current_value,
    expected_read,
    home_story,
    item_schema,
    refusal,
    side_effects,
    summarize,
    values_match,
)
from tests.fixtures.modify_elements import all_details, load

D = all_details()
SLAB = D["05C7A02F-4251-6F40-8407-67893BEFF6AC"]
SLAB2 = D["8BD33B9C-5B7D-5C46-8B28-9EC1CB9310CC"]
OBJECT = D["5349C8FC-A4BF-3548-A614-77BEB2CE4261"]
MESH = D["D4DB880C-8083-F749-B27F-0886B2D6044B"]
WALL, WALL_TRAPEZOID = D["WALL-1"], D["WALL-2"]
SLAB_B = D["SLAB-B"]                      # Basic: thickness applies
DOOR, ROOF_M, ROOF_S = D["DOOR-1"], D["ROOF-M"], D["ROOF-S"]
TEXT, MORPH = D["TEXT-1"], D["MORPH-1"]
ENTRIES = {"slab": SLAB, "object": OBJECT, "mesh": MESH, "morph": MORPH,
           "roof_single": ROOF_S}
NEW = (1, 7, 1)


def test_every_type_maps_to_a_command_in_the_bundled_definitions():
    assert set(TYPE_COMMANDS) == {"Wall", "Beam", "Slab", "Column", "Window", "Door",
                                  "Morph", "Roof", "Mesh", "Object", "Lamp", "Text", "Label",
                                  "Stair", "Railing", "CutPlane", "Elevation", "Detail",
                                  "Worksheet", "Hatch", "PolyLine", "AngleDimension",
                                  "RadialDimension", "CurtainWallPanel", "Picture",
                                  "CurtainWall"}
    assert all(item_schema(c)["properties"] for c in TYPE_COMMANDS.values())


def test_a_panel_takes_its_class_and_from_tapir_3_1_0_its_own_settings():
    assert allowed_fields("ModifyCurtainWallPanels") == {
        "classIndex", "centroid", "isHidden", "isDefaultSubElement", "className"}
    assert "panelId" not in item_schema("ModifyCurtainWallPanels").get("required", [])


CW = D["CW-1"]                            # frame classes 4 and 5, panel classes 1 and 2
CLASSES = "ModifyCurtainWallClasses"


def test_a_curtain_wall_takes_only_its_class_lists():
    assert TYPE_COMMANDS["CurtainWall"] == CLASSES
    assert allowed_fields(CLASSES) == {"frameClasses", "panelClasses", "addPanelClasses"}
    assert "elementId" not in item_schema(CLASSES).get("required", [])


@pytest.mark.parametrize("field", ["thickness", "height", "frames", "panels"])
def test_a_curtain_walls_other_fields_do_not_go_with_its_classes(field):
    assert refusal(CLASSES, field, {field: 1, "panelClasses": []}, CW, (2, 2, 0)) == (
        "a curtain wall's frameClasses, panelClasses and addPanelClasses go through "
        "ModifyCurtainWallClasses and its other settings through ModifyCurtainWalls, one command per element in a "
        "call: send the classes and the other settings in two calls")


def test_a_curtain_walls_command_follows_its_fields():
    from archicad_mcp.core.modify_fields import CURTAIN_WALLS, command_for
    assert command_for("CurtainWall", {"panelClasses": []}) == CLASSES
    assert command_for("CurtainWall", {"zoneRel": "None"}) == CURTAIN_WALLS
    assert command_for("CurtainWall", {"zoneRel": "None", "frameClasses": []}) == CLASSES
    assert command_for("CurtainWall", {"addPanelClasses": []}) == CLASSES
    assert command_for("Wall", {"height": 3}) == "ModifyWalls"
    assert {"zoneRel", "boundaryFrame", "cornerFrame", "height", "offset",
            "frameCutLineTypeId"} <= allowed_fields(CURTAIN_WALLS)
    assert "floorIndex" not in allowed_fields(CURTAIN_WALLS)


def test_every_modify_command_is_sent_in_order_once():
    from archicad_mcp.core.modify_fields import LIST_KEYS, MODIFY_COMMANDS
    assert len(MODIFY_COMMANDS) == len(set(MODIFY_COMMANDS))
    assert set(MODIFY_COMMANDS) == set(LIST_KEYS)


@pytest.mark.parametrize("field", ["frameClasses", "panelClasses"])
def test_curtain_wall_classes_are_refused_before_tapir_2_2_0(field):
    assert refusal(CLASSES, field, {field: []}, CW, (2, 1, 0)) == (
        "ModifyCurtainWallClasses arrived in Tapir 2.2.0, and this Archicad has 2.1.0; "
        "install_tapir updates it")
    assert refusal(CLASSES, field, {field: []}, CW, (2, 2, 0)) is None


def test_curtain_wall_classes_are_read_by_class():
    frames = current_value(CLASSES, "frameClasses", CW)
    assert list(frames) == ["4 (Mullion 60)", "5 (Transom 50)"]
    assert frames["4 (Mullion 60)"]["frameContour"]["a1"] == 0.03
    assert list(current_value(CLASSES, "panelClasses", CW)) == ["1 (Glass)", "2 (Spandrel)"]
    assert current_value(CLASSES, "panelClasses", {"details": {}}) is None
    assert compared(CLASSES, "frameClasses") and compared(CLASSES, "panelClasses")


def test_a_panel_class_reads_its_panel_type_from_has_library_part():
    # Tapir takes panelType and reads it back as hasLibraryPart.
    entry = {"details": {"panelClasses": [
        {"classIndex": 1, "className": "Glass", "thickness": 0.02, "hasLibraryPart": False},
        {"classIndex": 2, "className": "Door", "thickness": 0.04, "hasLibraryPart": True,
         "libraryPartIndex": 7, "libraryPartName": "Curtain Wall Panel - Door"}]}}
    read = current_value(CLASSES, "panelClasses", entry)
    assert read["1 (Glass)"]["panelType"] == "Generic"
    assert read["2 (Door)"]["panelType"] == "LibraryPart"
    added = current_value(CLASSES, "addPanelClasses", entry)
    assert list(added) == ["Glass", "Door"] and added["Door"]["thickness"] == 0.04
    assert current_value(CLASSES, "addPanelClasses", {"details": {}}) is None


def test_a_class_change_warns_that_the_whole_class_takes_it():
    assert side_effects(CLASSES, {"frameClasses": [], "panelClasses": []}, CW) == [
        "every frame of a changed frame class in this curtain wall takes the new values; "
        "a frame customized apart from its class keeps its own",
        "every panel of a changed panel class in this curtain wall takes the new values; "
        "a panel customized apart from its class keeps its own"]
    assert len(side_effects(CLASSES, {"panelClasses": []}, CW)) == 1


def test_a_picture_takes_its_settings_and_answers_elements():
    assert allowed_fields("ModifyPictures") == {"position", "anchorPoint", "width", "height",
                                                "angle", "mirrored", "transparent", "name"}
    assert ELEMENT_ANSWERS == {"ModifyPictures"}
    picture = D["PICTURE-1"]
    assert all(current_value("ModifyPictures", name, picture) is not None
               for name in allowed_fields("ModifyPictures"))
    assert all(compared("ModifyPictures", name) for name in allowed_fields("ModifyPictures"))


def test_allowed_fields():
    assert {"level", "sublines"} <= allowed_fields("ModifyMeshes")
    assert not {"floorIndex", "meshData", "elementId"} & allowed_fields("ModifyMeshes")
    assert {"height", "thickness"} <= allowed_fields("ModifyWalls")
    assert "elementId" not in allowed_fields("ModifyWalls")
    assert "floorIndex" not in allowed_fields("ModifyTexts")


@pytest.mark.parametrize("command,field,fields,entry_key,fragment", [
    ("ModifyObjects", "offset", {"offset": {"x": 1, "y": 0}}, "object", "discards"),
    ("ModifyObjects", "useFixedAngle", {"useFixedAngle": True}, "object", "discards"),
    ("ModifyLamps", "lightColor", {"lightColor": {}}, "object", "discards"),
    ("ModifyMorphs", "rotationDegreesZ", {"rotationDegreesZ": 90}, "morph", "xAxis"),
    ("ModifySlabs", "polygonArcs", {"polygonArcs": []}, "slab", "polygonOutline"),
    ("ModifyMeshes", "holes", {"holes": []}, "mesh", "polygonCoordinates"),
    ("ModifyMeshes", "polygonArcs", {"polygonArcs": []}, "mesh", "polygonCoordinates"),
    ("ModifyMeshes", "contourPen", {"contourPen": 0}, "mesh", "0 or less"),
    ("ModifyMeshes", "floorIndex", {"floorIndex": 1}, "mesh", "story"),
    ("ModifyTexts", "floorIndex", {"floorIndex": 1}, "slab", "story"),
    ("ModifyWalls", "elementId", {"elementId": {}}, "slab", "guid"),
    ("ModifyRoofs", "thickness", {"thickness": 0.2}, "roof_single", "single-plane"),
    ("ModifySlabs", "zCoordinate", {"zCoordinate": 1.0, "story": 1}, "slab", "story"),
    ("ModifySlabs", "thickness", {"thickness": 0.25}, "slab", "Basic"),
    ("ModifyBeams", "level", {"level": 0.5, "story": 1, "keep_elevation": True}, "slab",
     "keep_elevation"),
    ("ModifyWalls", "bottomOffset", {"bottomOffset": 0.1, "story": 1, "keep_elevation": True},
     "slab", "keep_elevation"),
])
def test_refused_fields_name_the_reason(command, field, fields, entry_key, fragment):
    assert fragment in refusal(command, field, fields, ENTRIES[entry_key], NEW)


@pytest.mark.parametrize("command,field,fields,entry_key", [
    # #1408: ModifyMeshes rebuilds the polygon from holes or arcs sent alone
    ("ModifyMeshes", "holes", {"holes": []}, "mesh"),
    ("ModifyMeshes", "polygonArcs", {"polygonArcs": []}, "mesh"),
    # #1144: rotationDegreesZ turns the morph about the vertical axis through its origin
    ("ModifyMorphs", "rotationDegreesZ", {"rotationDegreesZ": 90}, "morph"),
])
def test_tapir_1_7_3_takes_what_older_tapir_ignored_or_got_wrong(command, field, fields,
                                                                entry_key):
    assert refusal(command, field, fields, ENTRIES[entry_key], (1, 7, 3)) is None


def test_from_1_7_3_new_mesh_coordinates_keep_the_holes():
    coords = MESH["details"]["polygonCoordinates"]
    assert any("removes the holes" in w
               for w in side_effects("ModifyMeshes", {"polygonCoordinates": coords}, MESH, NEW))
    assert not any("removes the holes" in w for w in side_effects(
        "ModifyMeshes", {"polygonCoordinates": coords}, MESH, (1, 7, 3)))


@pytest.mark.parametrize("command,field,fields,entry", [
    ("ModifySlabs", "thickness", {"thickness": 0.25}, SLAB_B),
    ("ModifySlabs", "holes", {"holes": []}, SLAB),          # slabs reuse the outline
    ("ModifySlabs", "polygonArcs", {"polygonArcs": [], "polygonOutline": []}, SLAB),
    ("ModifyMeshes", "contourPen", {"contourPen": 3}, MESH),
    ("ModifyRoofs", "thickness", {"thickness": 0.2}, ROOF_M),
])
def test_ordinary_fields_are_not_refused(command, field, fields, entry):
    assert refusal(command, field, fields, entry, NEW) is None


def test_dimensions_refused_only_on_old_tapir_with_fix_size_off():
    fields = {"dimensions": {"x": 1.2}}
    assert OBJECT["details"]["useFixSize"] is False
    assert "1.6.0" in refusal("ModifyObjects", "dimensions", fields, OBJECT, (1, 5, 10))
    assert refusal("ModifyObjects", "dimensions", fields, OBJECT, NEW) is None
    fixed = {**OBJECT, "details": {**OBJECT["details"], "useFixSize": True}}
    assert refusal("ModifyObjects", "dimensions", fields, fixed, (1, 5, 10)) is None


@pytest.mark.parametrize("command, field, value", [
    ("ModifyBeams", "begCut", {"cutType": "Vertical"}),
    ("ModifyBeams", "endCut", {"cutType": "Custom", "customAngle": 0.785398}),
    ("ModifySections", "mainCoordinates", [{"x": 0, "y": 0}, {"x": 5, "y": 0}]),
])
def test_fields_new_in_tapir_2_1_0_are_refused_on_an_older_one(command, field, value):
    # An older Tapir validates the item against its own schema, which lacks these,
    # so it would refuse the element's whole change.
    reason = refusal(command, field, {field: value}, {}, (2, 0, 2))
    assert "2.1.0" in reason and "2.0.2" in reason
    assert refusal(command, field, {field: value}, {}, (2, 1, 0)) is None


_OUTLINE = [{"x": 0, "y": 0}, {"x": 4, "y": 0}, {"x": 4, "y": 0.3}, {"x": 0, "y": 0.3}]


@pytest.mark.parametrize("command, field, value", [
    ("ModifyColumns", "begCut", {"cutType": "Vertical"}),
    ("ModifyColumns", "endCut", {"cutType": "Custom", "customAngle": 0.785398}),
    ("ModifyWalls", "polygonOutline", _OUTLINE),
])
def test_fields_new_in_tapir_2_2_0_are_refused_on_an_older_one(command, field, value):
    reason = refusal(command, field, {field: value}, {}, (2, 1, 0))
    assert "2.2.0" in reason and "2.1.0" in reason
    assert refusal(command, field, {field: value}, {}, (2, 2, 0)) is None


def test_polygonal_wall_arcs_are_refused_on_an_older_tapir_and_need_the_outline():
    fields = {"polygonOutline": _OUTLINE,
              "polygonArcs": [{"begIndex": 1, "endIndex": 2, "arcAngle": 0.5}]}
    assert "2.2.0" in refusal("ModifyWalls", "polygonArcs", fields, {}, (2, 1, 0))
    assert refusal("ModifyWalls", "polygonArcs", fields, {}, (2, 2, 0)) is None
    alone = {"polygonArcs": fields["polygonArcs"]}
    # Live 07.12.2026: Tapir 2.2.0 refuses the item, where for a slab it ignores the arcs.
    reason = refusal("ModifyWalls", "polygonArcs", alone, {}, (2, 2, 0))
    assert "refuses polygonArcs without polygonOutline" in reason


@pytest.mark.parametrize("command, cut", [("ModifyColumns", "Vertical"),
                                          ("ModifyBeams", "Horizontal")])
@pytest.mark.parametrize("field", ["begCut", "endCut"])
def test_a_cut_archicad_turns_around_is_refused_unless_the_element_is_slanted(
        command, cut, field):
    # Live 07.12.2026 (AC 29, Tapir 2.2.0): Archicad made the cut the other plane, the
    # custom cut it had was lost, and Tapir answered failure all the same.
    upright = {"details": {"isSlanted": False}}
    reason = refusal(command, field, {field: {"cutType": cut}}, upright, (2, 2, 0))
    assert cut in reason and "slanted" in reason
    slanted = {"details": {"isSlanted": True}}
    assert refusal(command, field, {field: {"cutType": cut}}, slanted, (2, 2, 0)) is None
    made_slanted = {field: {"cutType": cut}, "isSlanted": True}
    assert refusal(command, field, made_slanted, upright, (2, 2, 0)) is None
    made_upright = {field: {"cutType": cut}, "isSlanted": False}
    assert refusal(command, field, made_upright, slanted, (2, 2, 0)) is not None
    custom = {field: {"cutType": "Custom", "customAngle": 0.4}}
    assert refusal(command, field, custom, upright, (2, 2, 0)) is None


@pytest.mark.parametrize("command, field, value", [
    ("ModifyBeams", "holeDefaults", {"type": "Circle"}),
    ("ModifyColumns", "zoneRel", "ZoneBoundary"),
    ("ModifyHatches", "areaTextPen", 3),
    ("ModifyPolylines", "lineCategory", "Cut"),
    ("ModifyRailings", "defaultNode", {"isStatic": True}),
])
def test_fields_new_in_tapir_3_0_0_are_refused_on_an_older_one(command, field, value):
    reason = refusal(command, field, {field: value}, {}, (2, 2, 0))
    assert "3.0.0" in reason and "2.2.0" in reason
    assert refusal(command, field, {field: value}, {}, (3, 0, 0)) is None


@pytest.mark.parametrize("command, field, value, named", [
    ("ModifyAngleDimensions", "textBox", {"useLeaderLine": True, "pen": 1},
     "textBox.useLeaderLine"),
    ("ModifyLabels", "symbolStyle", {"pen": 3}, "symbolStyle.pen"),
    ("ModifyMeshes", "floorFill", {"use3DHatching": True}, "floorFill.use3DHatching"),
    ("ModifyStairs", "treads", [{"index": 0}, {"index": 1, "libraryPartGuid": "x"}],
     "treads.[].libraryPartGuid"),
    ("ModifyRailings", "segments",
     [{"balusterSets": [{"index": 0, "baluster": {"symbolId": "x"}}]}],
     "segments.[].balusterSets[].baluster"),
])
def test_parts_new_in_tapir_3_0_0_of_older_fields_are_refused_on_an_older_one(
        command, field, value, named):
    reason = refusal(command, field, {field: value}, {}, (2, 2, 0))
    assert named in reason and "3.0.0" in reason and "2.2.0" in reason
    assert refusal(command, field, {field: value}, {}, (3, 0, 0)) is None


@pytest.mark.parametrize("command, field, value", [
    ("ModifyAngleDimensions", "textBox", {"pen": 1}),
    ("ModifyStairs", "treads", [{"index": 0, "riserHeight": 0.17}]),
    ("ModifyRailings", "segments", [{"balusterSets": [{"index": 0}]}]),
])
def test_the_older_parts_of_those_fields_pass_an_older_tapir(command, field, value):
    assert refusal(command, field, {field: value}, {}, (2, 2, 0)) is None


def _schema_paths(schema, prefix=""):
    found = set()
    if not isinstance(schema, dict):
        return found
    for key, sub in schema.get("properties", {}).items():
        found.add(prefix + key)
        found |= _schema_paths(sub, prefix + key + ".")
    if "items" in schema:
        found.add(prefix + "[]")
        found |= _schema_paths(schema["items"], prefix + "[].")
    for key in ("oneOf", "anyOf", "allOf"):
        for sub in schema.get(key, []):
            found |= _schema_paths(sub, prefix)
    return found


@pytest.mark.parametrize("command, field, value", [
    ("ModifyAngleDimensions", "customText", "ANGLE <MEASUREDVALUE>"),
    ("ModifyCurtainWallPanels", "isHidden", True),
    ("ModifyCurtainWalls", "cutFillPen", {"overridden": False}),
    ("ModifyCurtainWalls", "segmentDefaults", {"pen": 3}),
    ("ModifyDetailMarkers", "markerReference", {"markerType": "Unlinked"}),
    ("ModifyDoors", "jambDepthLeft", 0.05),
    ("ModifyRoofs", "junctionOrder", 5200),
    ("ModifyWindows", "wallCutUsing", True),
])
def test_fields_new_in_tapir_3_1_0_are_refused_on_an_older_one(command, field, value):
    reason = refusal(command, field, {field: value}, {}, (3, 0, 0))
    assert "3.1.0" in reason and "3.0.0" in reason
    assert refusal(command, field, {field: value}, {}, (3, 1, 0)) is None


@pytest.mark.parametrize("field, value, named", [
    ("addPanelClasses", [{"newClassName": "Door"}], "addPanelClasses"),
    ("panelClasses", [{"classIndex": 1, "libraryPartName": "X", "panelType": "LibraryPart"}],
     "panelClasses.[].libraryPartName, panelClasses.[].panelType"),
    ("panelClasses", [{"classIndex": 1, "libraryPartIndex": 7}],
     "panelClasses.[].libraryPartIndex"),
])
def test_library_part_panel_classes_are_refused_before_tapir_3_2_0(field, value, named):
    reason = refusal(CLASSES, field, {field: value}, CW, (3, 1, 0))
    assert f"takes {named} from Tapir 3.2.0" in reason and "3.1.0" in reason
    assert refusal(CLASSES, field, {field: value}, CW, (3, 2, 0)) is None


@pytest.mark.parametrize("command", ["ModifyObjects", "ModifyLamps"])
@pytest.mark.parametrize("field, value", [("offset", {"x": 1, "y": 0}), ("useFixedAngle", True)])
def test_an_objects_offset_and_fixed_angle_stay_refused_on_tapir_3_2_0(command, field, value):
    # Live 29.12.2026 (AC 29, Tapir 3.2.0): kept on none of six library parts. Tapir now
    # fails the item, but only after its other fields landed.
    for tapir in ((3, 1, 0), (3, 2, 0)):
        reason = refusal(command, field, {field: value}, OBJECT, tapir)
        assert "discards" in reason and "from 3.2.0 it fails" in reason


@pytest.mark.parametrize("axis", ["xAxis", "yAxis", "zAxis"])
def test_morph_axes_warn_before_tapir_3_2_0_that_they_turn_the_other_way(axis):
    [warning] = side_effects("ModifyMorphs", {axis: {"x": 1, "y": 0}}, MORPH, (3, 1, 0))
    assert "opposite way" in warning and "3.2.0" in warning
    assert side_effects("ModifyMorphs", {axis: {"x": 1, "y": 0}}, MORPH, (3, 2, 0)) == []


# From a comparison of Tapir's own 3.0.0 and 3.1.0 definitions, not from the table under test.
_INSETS = {"jambDepthHead", "jambDepthLeft", "jambDepthRight", "jambDepthSill", "wallCutUsing"}
NEW_IN_3_1_0 = {
    "ModifyAngleDimensions": {"customText", "textContent"},
    "ModifyCurtainWallPanels": {"centroid", "className", "isDefaultSubElement", "isHidden"},
    "ModifyCurtainWalls": {"boundaryFrameClass", "cornerFrameClass", "cutFillBackgroundPen",
                           "cutFillPen", "junctionType", "segment", "segmentDefaults"},
    "ModifyDetailMarkers": {"markerReference"},
    "ModifyDoors": _INSETS,
    "ModifyRoofs": {"edgeTrim", "junctionOrder"},
    "ModifyWindows": _INSETS,
}


def test_every_field_new_in_tapir_3_1_0_is_gated():
    from archicad_mcp.core.modify_fields import FIELD_SINCE
    gated = {key for key, since in FIELD_SINCE.items() if since == (3, 1, 0)}
    assert gated == {(c, field) for c, fields in NEW_IN_3_1_0.items() for field in fields}


def test_every_field_new_in_tapir_3_2_0_is_gated():
    # From a comparison of Tapir's own 3.1.0 and 3.2.0 definitions.
    from archicad_mcp.core.modify_fields import FIELD_SINCE, SUBFIELD_SINCE
    assert {key for key, since in FIELD_SINCE.items() if since == (3, 2, 0)} == {
        (CLASSES, "addPanelClasses")}
    assert {key: set(parts) for key, (parts, since) in SUBFIELD_SINCE.items()
            if since == (3, 2, 0)} == {(CLASSES, "panelClasses"): {
                "[].libraryPartIndex", "[].libraryPartName", "[].panelType"}}


def test_parts_of_railing_segments_are_gated_by_the_release_that_brought_each():
    new = [{"slantAngle": 0.1, "toprail": {"symbolId": "x"}}]
    reason = refusal("ModifyRailings", "segments", {"segments": new}, {}, (3, 0, 0))
    assert "segments.[].slantAngle, segments.[].toprail.symbolId from Tapir 3.1.0" in reason
    assert refusal("ModifyRailings", "segments", {"segments": new}, {}, (3, 1, 0)) is None
    older = [{"handrailModel": {"symbolId": "x"}}]
    assert "3.0.0" in refusal("ModifyRailings", "segments", {"segments": older}, {}, (2, 2, 0))
    assert refusal("ModifyRailings", "segments", {"segments": older}, {}, (3, 0, 0)) is None


def test_the_home_story_link_is_refused_for_the_story_on_every_command_that_takes_it():
    from archicad_mcp.core.modify_fields import MODIFY_COMMANDS, NO_COMMON_FIELDS
    link = {"linkToSettings": {"homeStoryDifference": 1}}
    taking = {c for c in MODIFY_COMMANDS if "linkToSettings" in allowed_fields(c)}
    assert {"ModifyWalls", "ModifySlabs", "ModifyMorphs", "ModifyObjects", "ModifyLamps",
            "ModifyBeams", "ModifyRoofs"} <= taking
    for command in taking:
        for tapir in ((3, 0, 0), (3, 1, 0)):
            assert "give the story as 'story'" in refusal(command, "linkToSettings", link, {},
                                                          tapir), command
    # The way out the reason names must be open to them.
    assert not taking & {TYPE_COMMANDS.get(t) for t in NO_COMMON_FIELDS}


@pytest.mark.parametrize("command, field", [
    ("ModifyBeams", "junctionSequence"), ("ModifyWalls", "connectionPriority"),
    ("ModifyHatches", "areaTextContent"), ("ModifyHatches", "areaTextLayerId"),
    ("ModifyHatches", "areaTextLeaderPoints"), ("ModifyCurtainWalls", "boundaryFramePosition"),
    ("ModifyCurtainWalls", "junctionPlacement"), ("ModifyCurtainWalls", "accessoryType"),
])
def test_fields_archicad_never_keeps_are_refused_before_they_fail_the_element(command, field):
    assert field in allowed_fields(command)
    assert "Archicad keeps no value" in refusal(command, field, {field: 1}, {}, (3, 1, 0))


@pytest.mark.parametrize("command, own, other", [
    ("ModifyCurtainWallPanels", {"isHidden": False}, {"classIndex": 2}),
    ("ModifyCurtainWalls", {"segmentDefaults": {"pen": 3}}, {"height": 3.2}),
    ("ModifyCurtainWalls", {"segment": {}}, {"cornerFrameClass": {"className": "A"}}),
])
def test_fields_with_a_change_of_their_own_refuse_the_others_beside_them(command, own, other):
    both = {**own, **other}
    entry = {"details": {"classIndex": 1}}
    for field in both:
        assert "send them in two calls" in refusal(command, field, both, entry, (3, 1, 0))
    for one in (own, other):
        # Story, layer and ID go out with another command, so they may stay.
        fields = {**one, "layer": "A", "id": "CW-7"}
        assert refusal(command, next(iter(one)), fields, entry, (3, 1, 0)) is None


def test_fields_of_one_own_change_may_go_together():
    fields = {"segmentDefaults": {"pen": 3}, "cornerFrameClass": {"className": "A"}}
    for field in fields:
        assert refusal("ModifyCurtainWalls", field, fields, CW, (3, 1, 0)) is None


def test_hiding_a_panel_says_that_it_deletes_it():
    [warning] = side_effects("ModifyCurtainWallPanels", {"isHidden": True}, {"details": {}})
    assert "deletes the panel" in warning
    assert side_effects("ModifyCurtainWallPanels", {"isHidden": False}, {"details": {}}) == []


def test_every_gated_field_and_part_is_in_the_bundled_definitions():
    from archicad_mcp.core.modify_fields import (
        FIELD_SINCE,
        SUBFIELD_SINCE,
        SUBFIELD_SINCE_3_1,
        item_schema,
    )
    for (command, field) in FIELD_SINCE:
        assert field in _schema_paths(item_schema(command)), (command, field)
    for (command, field), (parts, _) in [*SUBFIELD_SINCE.items(),
                                         *SUBFIELD_SINCE_3_1.items()]:
        paths = _schema_paths(item_schema(command))
        for part in parts:
            dotted = f"{field}.{part}".replace(".[]", "[]").replace("[]", ".[]")
            assert dotted in paths, (command, field, part)


def test_a_polygonal_geometry_type_is_refused_on_an_older_tapir():
    # The field is old; the value is new, and an older Tapir's enum refuses it.
    fields = {"geometryType": "Polygonal", "polygonOutline": _OUTLINE}
    reason = refusal("ModifyWalls", "geometryType", fields, {}, (2, 1, 0))
    assert "Polygonal" in reason and "2.2.0" in reason and "2.1.0" in reason
    assert refusal("ModifyWalls", "geometryType", fields, {}, (2, 2, 0)) is None
    assert refusal("ModifyWalls", "geometryType", {"geometryType": "Trapezoid"}, {},
                   (2, 1, 0)) is None


def test_completion():
    assert complete("ModifyObjects", "coordinates", {"x": 5.0}, OBJECT) == \
        {"x": 5.0, "y": 0, "z": 0}
    assert complete("ModifyObjects", "dimensions", {"x": 1.2}, OBJECT) == \
        {"x": 1.2, "y": 1, "z": 1.89}
    assert complete("ModifyMorphs", "translation", {"z": 1.0}, MORPH) == \
        {"x": 0, "y": 0, "z": 1.0}
    assert complete("ModifyTexts", "coordinate", {"x": 1.0}, TEXT) == \
        {"x": 1.0, "y": 2.5, "z": 0}
    merged = complete("ModifyWalls", "visibility", {"showAllAbove": True}, WALL)
    assert merged["showAllAbove"] is True
    assert merged["showOnHome"] == WALL["details"]["visibility"]["showOnHome"]
    assert merged["showRelBelow"] == 0
    orientation = complete("ModifySlabs", "floorFill",
                           {"orientation": {"matrix00": 2}}, SLAB)["orientation"]
    assert orientation["matrix00"] == 2 and orientation["matrix11"] == 1
    assert orientation["type"] == "Global"
    assert complete("ModifySlabs", "thickness", 0.25, SLAB) == 0.25
    assert complete("ModifyWalls", "begCoordinate", {"y": 1}, WALL) == {"x": 0, "y": 1}


def test_completion_does_not_touch_the_entry():
    complete("ModifyWalls", "visibility", {"showAllAbove": True}, WALL)
    assert WALL["details"]["visibility"]["showAllAbove"] is False


def test_current_values_are_in_the_write_frame():
    assert current_value("ModifySlabs", "zCoordinate", SLAB2) == 3.25   # absolute
    assert current_value("ModifySlabs", "thickness", SLAB) == 0.3
    assert current_value("ModifyRoofs", "level", ROOF_M) == 3.5       # not details.level
    assert current_value("ModifyRoofs", "polygonOutline", ROOF_M) == \
        ROOF_M["details"]["pivotPolygonOutline"]
    assert current_value("ModifyRoofs", "levels", ROOF_M) == \
        [{"levelHeight": 0, "levelAngle": 0.5235987755982988}]
    assert current_value("ModifyWalls", "thickness", WALL) == 0.3
    assert current_value("ModifyObjects", "coordinates", OBJECT) == \
        {"x": 3.676672178, "y": 0, "z": 0}
    assert current_value("ModifyTexts", "coordinate", TEXT) == {"x": 1.5, "y": 2.5, "z": 0}
    assert current_value("ModifyMorphs", "translation", MORPH) == {"x": 1, "y": 2, "z": 0}
    assert current_value("ModifyDoors", "reveal", DOOR) is None
    assert current_value("ModifyDoors", "width", DOOR) == 0.9


def test_expected_read_of_a_morph_translation_adds_the_origin():
    assert expected_read("ModifyMorphs", "translation", {"x": 1, "y": 0, "z": 0}, MORPH) == \
        {"x": 2, "y": 2, "z": 0}
    assert expected_read("ModifySlabs", "thickness", 0.25, SLAB) == 0.25


def test_absolute_z_and_home_story():
    stories = load("stories.json")["stories"]
    assert absolute_z("ModifyObjects", "coordinates", {"x": 0, "y": 0, "z": 2.5}) == 2.5
    assert absolute_z("ModifySlabs", "zCoordinate", 3.25) == 3.25
    assert absolute_z("ModifyRoofs", "level", 3.5) == 3.5
    assert absolute_z("ModifyTexts", "coordinate", {"x": 0, "y": 0, "z": 3}) == 3
    assert absolute_z("ModifyBeams", "level", 0.5) is None
    assert absolute_z("ModifySlabs", "thickness", 0.5) is None
    assert [home_story(z, stories) for z in (2.5, 3.0, 3.25, 7.0, -1.0)] == [0, 1, 1, 2, 0]


def test_side_effects():
    outline = [{"x": 0, "y": 0}, {"x": 1, "y": 0}, {"x": 1, "y": 1}]
    assert any("removes the holes" in w
               for w in side_effects("ModifySlabs", {"polygonOutline": outline}, SLAB))
    assert any("edge" in w for w in side_effects("ModifySlabs", {"holes": []}, SLAB))
    assert not any("removes the holes" in w for w in side_effects(
        "ModifySlabs", {"polygonOutline": outline, "holes": []}, SLAB))
    assert any("start thickness" in w
               for w in side_effects("ModifyWalls", {"thickness": 0.2}, WALL_TRAPEZOID))
    assert not side_effects("ModifyWalls", {"thickness": 0.2}, WALL)
    assert any("word wrap" in w for w in side_effects("ModifyTexts", {"text": "A"}, TEXT))
    assert any("word wrap" in w
               for w in side_effects("ModifyTexts", {"style": {"height": 3}}, TEXT))
    assert not side_effects("ModifyTexts", {"style": {"angle": 0.1}}, TEXT)
    assert any("geometry" in w for w in side_effects("ModifyMorphs", {"body": {}}, MORPH))
    assert any("size" in w for w in side_effects("ModifyObjects", {"useFixSize": True}, OBJECT))


def test_summarize_and_compared():
    assert summarize(MESH["details"]["polygonCoordinates"]) == "25 points"
    assert summarize(MESH["details"]["sublines"]) == "3 items"
    assert summarize(0.3) == 0.3
    assert summarize({"x": 1, "y": 2}) == {"x": 1, "y": 2}
    assert summarize([1, 2]) == [1, 2]
    body = {"vertices": [{"x": i, "y": 0, "z": 0} for i in range(20)], "edges": []}
    assert summarize(body) == "an object of 2 fields"
    assert compared("ModifySlabs", "thickness")
    assert compared("ModifyObjects", "coordinates")
    assert not compared("ModifySlabs", "polygonOutline")
    assert not compared("ModifyHatches", "coordinates")
    assert not compared("ModifyPolylines", "arcs")
    assert compared("ModifyHatches", "fillPenIndex")
    assert not compared("ModifyPolylines", "lineTypeIndex")
    assert not compared("ModifyRadialDimensions", "customText")
    assert not compared("ModifyMeshes", "sublines")
    assert not compared("ModifyDoors", "reveal")


def test_values_match():
    assert values_match(0.25, 0.2500000001)
    assert not values_match(0.25, 0.26)
    assert values_match({"guid": "a8836ee9-5c72-492b-a7f6-30efed26b3ee"},
                        {"guid": "A8836EE9-5C72-492B-A7F6-30EFED26B3EE"})
    assert values_match({"overridden": True},
                        {"overridden": True, "attributeId": {"guid": "X"}})
    assert not values_match({"overridden": True}, {"overridden": False})
    assert values_match(True, True) and not values_match(True, 1)
    assert not values_match("Note", "note")


def test_thickness_follows_the_structure():
    # Live 19.10.2026: ModifySlabs thickness on a Composite slab answered success
    # and the slab kept its composite's 0.3 m.
    assert SLAB["details"]["structureType"] == "Composite"
    assert refusal("ModifySlabs", "thickness", {"thickness": 0.25, "structureType": "Basic"},
                   SLAB, NEW) is None
    assert refusal("ModifySlabs", "thickness", {"thickness": 0.25, "buildingMaterialId": "C"},
                   SLAB, NEW) is None
    assert refusal("ModifyWalls", "thickness", {"thickness": 0.25}, WALL, NEW) is None
    assert "Basic" in refusal("ModifyWalls", "thickness",
                              {"thickness": 0.25, "compositeId": "X"}, WALL, NEW)


def test_height_on_a_wall_whose_top_is_already_unlinked_says_nothing():
    """Live 23.10.2026 (AC 29, Test.pln): twelve light-well walls created with an
    explicit height (relativeTopStory 0) were warned that height unlinks their top."""
    assert not any("relativeTopStory" in w
                   for w in side_effects("ModifyWalls", {"height": 1.85}, WALL))


def test_height_on_a_wall_linked_to_a_story_warns_that_it_unlinks_it():
    linked = dict(WALL, details=dict(WALL["details"], relativeTopStory=1))
    assert any("relativeTopStory" in w
               for w in side_effects("ModifyWalls", {"height": 3.0}, linked))


# A hatch's RGB fill colours show in its details only while they override the pen.
HATCH = D["HATCH-1"]
RED = {"red": 1, "green": 0.5, "blue": 0}


@pytest.mark.parametrize("pen, colour, words", [
    ("fillPenIndex", "foregroundColor", "foreground colour"),
    ("fillBackgroundPenIndex", "backgroundColor", "background colour"),
])
def test_a_hatch_pen_warns_that_it_switches_off_the_rgb_colour(pen, colour, words):
    coloured = dict(HATCH, details=dict(HATCH["details"], **{colour: RED}))
    assert side_effects("ModifyHatches", {pen: 5}, coloured) == [
        f"switches off the hatch's RGB {words} (1, 0.5, 0); give {colour} to keep it"]


def test_a_hatch_pen_says_nothing_when_the_colour_is_given_or_there_is_none():
    coloured = dict(HATCH, details=dict(HATCH["details"], foregroundColor=RED,
                                        backgroundColor=RED))
    assert not side_effects("ModifyHatches", {"fillPenIndex": 5, "foregroundColor": RED,
                                              "fillBackgroundPenIndex": 0,
                                              "backgroundColor": RED}, coloured)
    assert "foregroundColor" not in HATCH["details"]
    assert not side_effects("ModifyHatches", {"fillPenIndex": 5,
                                              "fillBackgroundPenIndex": 0}, HATCH)


@pytest.mark.parametrize("field, value", [("offset", 0.1), ("frameCutLinePen", 3),
                                          ("visibility", {"showOnHome": True})])
def test_curtain_wall_settings_from_tapir_2_0_1_are_refused_on_an_older_one(field, value):
    reason = refusal("ModifyCurtainWalls", field, {field: value}, CW, (2, 0, 0))
    assert "2.0.1" in reason and "2.0.0" in reason
    assert refusal("ModifyCurtainWalls", field, {field: value}, CW, (2, 0, 1)) is None


def test_curtain_wall_geometry_from_tapir_1_8_0_needs_no_field_gate():
    assert refusal("ModifyCurtainWalls", "height", {"height": 3.2}, CW, (1, 8, 0)) is None


# ---------- parts of a list picked by their place (live 24.12.2026, Tapir 3.1.0) ----------

RAILING = {"details": {"segments": [{"height": 1.0, "slantAngle": 1.57, "toprailModel": {
    "visible": True}}, {"height": 1.0, "slantAngle": 1.57, "toprailModel": {"visible": True}}]}}


def test_a_part_picked_by_its_index_compares_with_that_part_of_the_read():
    sent = [{"index": 1, "slantAngle": 1.4}]
    assert compared("ModifyRailings", "segments", sent, RAILING)
    expected = expected_read("ModifyRailings", "segments", sent, RAILING)
    assert expected == {"segment 1": {"slantAngle": 1.4}}
    assert not values_match(expected, current_value("ModifyRailings", "segments", RAILING))
    landed = {"details": {"segments": [RAILING["details"]["segments"][0],
                                       {"height": 1.0, "slantAngle": 1.4}]}}
    assert values_match(expected, current_value("ModifyRailings", "segments", landed))
    other = {"details": {"segments": [{"slantAngle": 1.4}, {"slantAngle": 1.57}]}}
    assert not values_match(expected, current_value("ModifyRailings", "segments", other))


@pytest.mark.parametrize("command", ["ModifyBeams", "ModifyColumns"])
def test_a_beam_or_column_segment_is_picked_by_its_index_or_its_place(command):
    entry = {"details": {"segments": [{"depth": 0.3}, {"depth": 0.3}]}}
    for sent in ([{"segmentIndex": 1, "depth": 0.4}], [{}, {"depth": 0.4}]):
        assert expected_read(command, "segments", sent, entry)["segment 1"] == {"depth": 0.4}
        assert compared(command, "segments", sent, entry)


@pytest.mark.parametrize("sent", [
    [{"index": 0, "toprail": {"visible": False}}],               # not in the read
    [{"index": 0, "height": 1.1, "panels": [{"index": 0}]}],     # a list of parts of its own
    [{"index": 5, "height": 1.1}],                               # no such segment
])
def test_a_part_the_read_does_not_show_whole_is_not_compared(sent):
    assert not compared("ModifyRailings", "segments", sent, RAILING)
