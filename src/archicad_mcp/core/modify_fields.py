"""What modify_elements knows about each Tapir Modify command's fields.

Pure tables and helpers, no connection. The facts were read in the Tapir
source at tag 1.5.9 on 19.10.2026 and are unchanged at 1.7.1; the design
(docs/superpowers/specs/2026-10-19-modify-elements-design.md) cites the lines.
The ones a caller cannot see from the schemas:

* Absolute z writes (slab and column zCoordinate, roof level, object and lamp
  coordinates.z, text coordinate.z) re-home the element to the highest story
  at or below the z, even when the z is unchanged.
* GetDetailsOfElements reads some fields under other names or frames: a
  wall's thickness is begThickness, a roof's level is its absolute
  zCoordinate (details.level is relative), a morph's translation is a move by
  from its origin.
* Some partial objects are rebuilt from scratch (wall visibility, the fill
  orientations), others are refused unless complete (object coordinates and
  dimensions), so the tool completes them from the current read.
* ModifyHatches and ModifyPolylines replace the polygon as a whole: `arcs` (and a
  hatch's `holes`) are refused unless `coordinates` is sent too, and a hatch's
  outline is the open one (a last point repeating the first is dropped)
  (Tapir 2.0.2, archicad-addon/Sources/ElementCreationCommands.cpp, ModifyOneHatch,
  ModifyOnePolyline).
* Tapir reads those polygons back itself (a hatch by its bounding box, a polyline
  point by point) and answers failure when Archicad kept another, so a success
  there is checked already (same file); the readback here leaves them uncompared.
* ModifyAngleDimensions and ModifyRadialDimensions change settings only, never the
  geometry (the measured lines or arc); ModifyRadialDimensions refuses customText
  with textContent Measured (ExtendedElementCommands.cpp,
  ApplyRadialDimensionSettings).
* ModifyMorphs rotationDegreesZ mixes the x and z rows of the transformation,
  which turns the morph about Y and around the project origin.
* ModifyMorphs (and CreateMorphs) took xAxis, yAxis and zAxis as the rows of the rotation
  before Tapir 3.2.0, which turns the morph the opposite way from the directions given;
  GetDetailsOfElements read them the same way. From 3.2.0 both mean the directions of the
  morph's own axes (ExtendedElementCommands.cpp, tmx).
* ModifyPictures cannot change a picture in place: every call replaces it by a new
  picture with a new GUID, even when the value sent is the current one, and answers
  `elements` (the new elementId or an error per item) instead of executionResults.
  The old GUID no longer reads; layer and draw order survive; SetDetailsOfElements
  refuses a picture (live on MCP-Test, 01.12.2026, Tapir 2.0.2).
* ModifyCurtainWallClasses (Tapir 2.2.0) changes a curtain wall's class defaults, not
  the curtain wall: each frame and panel of a changed class takes the new values, except
  those customized apart from their class. Its classes are the custom frame classes
  (4 and up) and the panel classes (1 and up) GetDetailsOfElements lists for the curtain
  wall, picked by classIndex or className; Tapir reads the change back itself and
  answers failure when Archicad did not keep it (its bundled definition says so).
  From 3.2.0 a panel class takes a library part (read back by its index and its document
  name, whichever name was given), and addPanelClasses adds classes, each a copy of an
  existing one, numbered after them. Tapir checks every item before it writes any, so one
  bad item fails the curtain wall's whole class change (ApplyCurtainWallPanelClassFields).
* Archicad 29 keeps no `offset` or `useFixedAngle` written to an object or a lamp (live on
  MCP-Test, 29.12.2026: six objects of six, one lamp). Up to Tapir 3.1.0 such a change answers
  success; from 3.2.0 Tapir reads it back and fails the item after its other fields landed
  (#4619). So both stay refused before anything is sent.
"""
from __future__ import annotations

import copy
import json
import re
from functools import lru_cache

from archicad_mcp.gateway.registry import build_registry

TYPE_COMMANDS: dict[str, str] = {
    "Wall": "ModifyWalls", "Beam": "ModifyBeams", "Slab": "ModifySlabs",
    "Column": "ModifyColumns", "Window": "ModifyWindows", "Door": "ModifyDoors",
    "Morph": "ModifyMorphs", "Roof": "ModifyRoofs", "Mesh": "ModifyMeshes",
    "Object": "ModifyObjects", "Lamp": "ModifyLamps", "Text": "ModifyTexts",
    "Label": "ModifyLabels",
    # From Tapir's main after 1.8.0, and read from its source, not tried live yet.
    "Stair": "ModifyStairs", "Railing": "ModifyRailings",
    "CutPlane": "ModifySections", "Elevation": "ModifySections",
    "Detail": "ModifyDetailMarkers", "Worksheet": "ModifyDetailMarkers",
    # Tapir 2.0.2.
    "Hatch": "ModifyHatches", "PolyLine": "ModifyPolylines",
    "AngleDimension": "ModifyAngleDimensions", "RadialDimension": "ModifyRadialDimensions",
    "CurtainWallPanel": "ModifyCurtainWallPanels", "Picture": "ModifyPictures",
    # Tapir 2.2.0: a curtain wall's frame and panel classes, nothing else of its own.
    "CurtainWall": "ModifyCurtainWallClasses",
}

LIST_KEYS: dict[str, str] = {
    "ModifyWalls": "wallsWithDetails", "ModifyBeams": "beamsWithDetails",
    "ModifySlabs": "slabsWithDetails", "ModifyColumns": "columnsWithDetails",
    "ModifyWindows": "windowsWithDetails", "ModifyDoors": "doorsWithDetails",
    "ModifyMorphs": "morphsWithDetails", "ModifyRoofs": "roofsWithDetails",
    "ModifyMeshes": "meshesData", "ModifyObjects": "objectsWithDetails",
    "ModifyLamps": "lampsWithDetails", "ModifyTexts": "textsWithDetails",
    "ModifyLabels": "labelsWithDetails",
    "ModifyStairs": "stairsWithDetails", "ModifyRailings": "railingsWithDetails",
    "ModifySections": "sectionsWithDetails", "ModifyDetailMarkers": "detailMarkersWithDetails",
    "ModifyHatches": "hatchesWithDetails", "ModifyPolylines": "polylinesWithDetails",
    "ModifyAngleDimensions": "angleDimensionsWithDetails",
    "ModifyRadialDimensions": "radialDimensionsWithDetails",
    "ModifyCurtainWallPanels": "panelsWithDetails", "ModifyPictures": "picturesWithDetails",
    "ModifyCurtainWallClasses": "curtainWallsWithClasses",
    "ModifyCurtainWalls": "curtainWallsWithDetails",
}

# The key a command's item names its element by, where it is not elementId.
ID_KEYS: dict[str, str] = {"ModifyCurtainWallPanels": "panelId"}

# Commands that answer `elements` (an elementId or an error per item), not executionResults.
ELEMENT_ANSWERS = frozenset({"ModifyPictures"})

# What happens to a picture ModifyPictures is sent for, for the dry run and the commit.
PICTURE_REPLACED = ("is replaced by a new picture with a new GUID, because Archicad cannot "
                    "change a picture in place: its labels, dimensions, properties and "
                    "classifications are lost")

# Types whose story, layer, draw order and Element ID this tool refuses, and why.
NO_COMMON_FIELDS: dict[str, str] = {
    "CurtainWallPanel": ("a curtain wall panel belongs to its curtain wall: its story, layer, "
                         "draw order and ID are the curtain wall's"),
    "Picture": ("Archicad cannot change a picture in place, so its story, layer, draw order "
                "and ID cannot be set (SetDetailsOfElements refuses a picture)"),
}

# This tool's name -> the field Tapir takes. `id` is the Element ID on every element here
# (COMMON_FIELDS), and these commands' own `id` is the reference ID in the marker.
_ALIASES: dict[str, dict[str, str]] = {
    "ModifySections": {"reference_id": "id"},
    "ModifyDetailMarkers": {"reference_id": "id"},
}

# GetDetailsOfElements `fields` and `hotlinkId` arrived in 1.5.9.
MIN_TAPIR = (1, 5, 9)
# Tapir #719 and #720: object dimensions in metres whatever useFixSize says.
DIMENSIONS_FIXED_IN = (1, 6, 0)
# Tapir #1408: ModifyMeshes rebuilds the polygon from any of its parts, keeping the
# ones not sent (holes included). #1144: rotationDegreesZ turns a morph about the
# vertical axis through its own origin.
MESH_PARTS_FIXED_IN = MORPH_ROTATION_FIXED_IN = (1, 7, 3)
# A morph's axes are their directions in the project (before: the rows of the rotation).
MORPH_AXES_FIXED_IN = (3, 2, 0)
MORPH_AXES = ("xAxis", "yAxis", "zAxis")

# Fields a command took only from a later Tapir than the command itself. An older Tapir
# checks the item against its own schema and refuses the element's whole change.
FIELD_SINCE: dict[tuple[str, str], tuple[int, int, int]] = {
    ("ModifyBeams", "begCut"): (2, 1, 0),
    ("ModifyBeams", "endCut"): (2, 1, 0),
    ("ModifySections", "mainCoordinates"): (2, 1, 0),
    ("ModifyColumns", "begCut"): (2, 2, 0),
    ("ModifyColumns", "endCut"): (2, 2, 0),
    ("ModifyWalls", "polygonOutline"): (2, 2, 0),
    ("ModifyWalls", "polygonArcs"): (2, 2, 0),
    ("ModifyBeams", "holeDefaults"): (3, 0, 0),
    ("ModifyColumns", "zoneRel"): (3, 0, 0),
    ("ModifyHatches", "areaTextLeaderLine"): (3, 0, 0),
    ("ModifyHatches", "areaTextPen"): (3, 0, 0),
    ("ModifyHatches", "areaTextSize"): (3, 0, 0),
    ("ModifyHatches", "contourPenWeight"): (3, 0, 0),
    ("ModifyPolylines", "lineCategory"): (3, 0, 0),
    ("ModifyRailings", "defaultNode"): (3, 0, 0),
    ("ModifyRailings", "defaultSegment"): (3, 0, 0),
    # ModifyCurtainWalls came in 1.8.0 with geometry and patterns only; read from the
    # definitions at the release tags.
    ("ModifyCurtainWalls", "aboveViewLinePen"): (2, 0, 1),
    ("ModifyCurtainWalls", "aboveViewLineTypeId"): (2, 0, 1),
    ("ModifyCurtainWalls", "belowViewLinePen"): (2, 0, 1),
    ("ModifyCurtainWalls", "belowViewLineTypeId"): (2, 0, 1),
    ("ModifyCurtainWalls", "cutProjectionMode"): (2, 0, 1),
    ("ModifyCurtainWalls", "displayOption"): (2, 0, 1),
    ("ModifyCurtainWalls", "flipped"): (2, 0, 1),
    ("ModifyCurtainWalls", "frameCutLinePen"): (2, 0, 1),
    ("ModifyCurtainWalls", "frameCutLineTypeId"): (2, 0, 1),
    ("ModifyCurtainWalls", "isAutoOnStoryVisibility"): (2, 0, 1),
    ("ModifyCurtainWalls", "nominalWidth"): (2, 0, 1),
    ("ModifyCurtainWalls", "offset"): (2, 0, 1),
    ("ModifyCurtainWalls", "overheadProjectionMode"): (2, 0, 1),
    ("ModifyCurtainWalls", "panelCutLinePen"): (2, 0, 1),
    ("ModifyCurtainWalls", "panelCutLineTypeId"): (2, 0, 1),
    ("ModifyCurtainWalls", "pen"): (2, 0, 1),
    ("ModifyCurtainWalls", "uncutProjectionMode"): (2, 0, 1),
    ("ModifyCurtainWalls", "useFrameTypesAttributes"): (2, 0, 1),
    ("ModifyCurtainWalls", "usePanelTypesAttributes"): (2, 0, 1),
    ("ModifyCurtainWalls", "viewDepthLimitation"): (2, 0, 1),
    ("ModifyCurtainWalls", "visibility"): (2, 0, 1),
    ("ModifyCurtainWalls", "boundaryFrame"): (3, 0, 0),
    ("ModifyCurtainWalls", "cornerFrame"): (3, 0, 0),
    ("ModifyCurtainWalls", "distanceInside"): (3, 0, 0),
    ("ModifyCurtainWalls", "distanceOutside"): (3, 0, 0),
    ("ModifyCurtainWalls", "zoneRel"): (3, 0, 0),
    ("ModifyAngleDimensions", "customText"): (3, 1, 0),
    ("ModifyAngleDimensions", "textContent"): (3, 1, 0),
    ("ModifyCurtainWallPanels", "centroid"): (3, 1, 0),
    ("ModifyCurtainWallPanels", "className"): (3, 1, 0),
    ("ModifyCurtainWallPanels", "isDefaultSubElement"): (3, 1, 0),
    ("ModifyCurtainWallPanels", "isHidden"): (3, 1, 0),
    ("ModifyCurtainWalls", "boundaryFrameClass"): (3, 1, 0),
    ("ModifyCurtainWalls", "cornerFrameClass"): (3, 1, 0),
    ("ModifyCurtainWalls", "cutFillBackgroundPen"): (3, 1, 0),
    ("ModifyCurtainWalls", "cutFillPen"): (3, 1, 0),
    ("ModifyCurtainWalls", "junctionType"): (3, 1, 0),
    ("ModifyCurtainWalls", "segment"): (3, 1, 0),
    ("ModifyCurtainWalls", "segmentDefaults"): (3, 1, 0),
    ("ModifyDetailMarkers", "markerReference"): (3, 1, 0),
    ("ModifyDoors", "jambDepthHead"): (3, 1, 0),
    ("ModifyDoors", "jambDepthLeft"): (3, 1, 0),
    ("ModifyDoors", "jambDepthRight"): (3, 1, 0),
    ("ModifyDoors", "jambDepthSill"): (3, 1, 0),
    ("ModifyDoors", "wallCutUsing"): (3, 1, 0),
    ("ModifyRoofs", "edgeTrim"): (3, 1, 0),
    ("ModifyRoofs", "junctionOrder"): (3, 1, 0),
    ("ModifyWindows", "jambDepthHead"): (3, 1, 0),
    ("ModifyWindows", "jambDepthLeft"): (3, 1, 0),
    ("ModifyWindows", "jambDepthRight"): (3, 1, 0),
    ("ModifyWindows", "jambDepthSill"): (3, 1, 0),
    ("ModifyWindows", "wallCutUsing"): (3, 1, 0),
    ("ModifyCurtainWallClasses", "addPanelClasses"): (3, 2, 0),
}
# Parts of an older field a command took only from a later Tapir, by path inside the
# field's value ("a.b" a key below a key, "[]" every item of a list): the first new key
# on each path of the 3.0.0 definitions that the 2.2.0 ones lack.
SUBFIELD_SINCE: dict[tuple[str, str], tuple[tuple[str, ...], tuple[int, int, int]]] = {
    ("ModifyAngleDimensions", "textBox"): (("layerId", "useLeaderLine"), (3, 0, 0)),
    ("ModifyRadialDimensions", "textBox"): (("layerId", "useLeaderLine"), (3, 0, 0)),
    ("ModifyLabels", "symbolStyle"): ((
        "angle", "fixPoint", "isAutoOnStoryVisibility", "level", "lightIsOn", "lineTypeId",
        "linkToSettings", "offset", "pen", "reflected", "sectionContourPen",
        "sectionFillBackgroundPen", "sectionFillId", "sectionFillPen", "surfaceId",
        "useFixSize", "useFixedAngle", "useObjectLineTypes", "useObjectMaterials",
        "useObjectPens", "useObjectSectionAttributes", "visibility", "xRatio", "yRatio"),
        (3, 0, 0)),
    ("ModifyMeshes", "floorFill"): (("use3DHatching",), (3, 0, 0)),
    ("ModifyRailings", "nodes"): ((
        "[].handrailConnections", "[].handrailEnds", "[].post.symbolId",
        "[].railConnection", "[].railEnd", "[].toprailConnection", "[].toprailEnd",
        "[].visiblePostNum"), (3, 0, 0)),
    ("ModifyRailings", "segments"): ((
        "[].balusterSets[].baluster", "[].handrailModel", "[].handrailsModel",
        "[].pattern.balusterSet.baluster", "[].pattern.innerPost.symbolId",
        "[].railModel", "[].railsModel", "[].toprailModel"), (3, 0, 0)),
    ("ModifyStairs", "risers"): (("[].libraryPartGuid",), (3, 0, 0)),
    ("ModifyStairs", "structures"): (("[].libraryPartGuid",), (3, 0, 0)),
    ("ModifyStairs", "treads"): (("[].isCustom", "[].libraryPartGuid", "[].zOffset"),
                                 (3, 0, 0)),
    ("ModifyCurtainWallClasses", "panelClasses"): (
        ("[].libraryPartIndex", "[].libraryPartName", "[].panelType"), (3, 2, 0)),
}
# The same for the 3.1.0 definitions against the 3.0.0 ones, in fields that already have an
# entry above (a railing segment's skewing) or gained their first part since.
SUBFIELD_SINCE_3_1: dict[tuple[str, str], tuple[tuple[str, ...], tuple[int, int, int]]] = {
    ("ModifyRailings", "segments"): (("[].relativeSkewingAngle", "[].skewAngle",
                                      "[].slantAngle", "[].toprail.symbolId"), (3, 1, 0)),
}
# Commands sent only from the Tapir release that brought them. A build of Tapir's main
# before it may register the command with another schema, so the version is checked as
# well as the registration.
COMMAND_SINCE: dict[str, tuple[int, int, int]] = {"ModifyCurtainWallClasses": (2, 2, 0)}
# Values a field took only from a later Tapir than the field: an older one's schema
# refuses them, and with them the element's whole change.
VALUE_SINCE: dict[tuple[str, str, str | float], tuple[int, int, int]] = {
    ("ModifyWalls", "geometryType", "Polygonal"): (2, 2, 0),
    # What a curtain wall made with the tool defaults reads (#4129).
    ("ModifyCurtainWalls", "nominalWidth", 0): (3, 2, 0),
}
# End cuts Archicad does not keep unless the element is slanted. Live 07.12.2026 (AC 29,
# Tapir 2.2.0, MCP-Test): it made the cut the other plane, the custom cut the element had
# was lost, and Tapir answered failure all the same. A create of these fails cleanly.
_CUT_NEEDS_SLANT: dict[str, tuple[str, str, str]] = {
    "ModifyColumns": ("Vertical", "an upright column", "Horizontal"),
    "ModifyBeams": ("Horizontal", "a level beam", "Vertical"),
}

# Before it a railing's story change moved its bottom offset too, so the railing went twice
# as far as its story (Tapir #4518). 3.2.0 reads it back, but not inside ExecuteCommands.
RAILING_STORY_FIXED_IN = (3, 2, 0)

COMMON_FIELDS = frozenset({"story", "layer", "draw_order", "keep_elevation", "id"})
# Tapir #906: SetDetailsOfElements writes the Element ID.
ELEMENT_ID_TAPIR = (1, 7, 3)

# Types with no elevation of their own: keep_elevation means nothing for them.
FLAT_TYPES = frozenset({
    "Text", "Label", "Dimension", "RadialDimension", "LevelDimension",
    "AngleDimension", "Hatch", "Line", "PolyLine", "Arc", "Circle", "Spline",
    "Hotspot", "Drawing", "Picture", "Detail", "Worksheet", "Elevation",
    "InteriorElevation", "CutPlane", "ChangeMarker",
})
# Elements that live in a host's story.
HOSTED_TYPES = frozenset({"Door", "Window", "Skylight", "Opening"})
# The types SetDetailsOfElements moves to the front of its batch.
OPENING_TYPES = frozenset({"Door", "Window", "Skylight"})

# Fields that hold an attribute, by the attribute type a name resolves in.
ATTRIBUTE_FIELDS: dict[str, str] = {
    "buildingMaterialId": "BuildingMaterial", "compositeId": "Composite",
    "profileId": "Profile", "surfaceId": "Surface", "lineTypeId": "Line",
    "cutLineType": "Line", "uncutLineType": "Line", "overheadLineType": "Line",
    "sectionFillId": "Fill", "coverFillType": "Fill",
    "contourLineTypeId": "Line", "fillId": "Fill",
    # A curtain wall panel class's surfaces (ModifyCurtainWallClasses panelClasses).
    "outerSurfaceId": "Surface", "innerSurfaceId": "Surface", "edgeSurfaceId": "Surface",
    # A curtain wall's floor plan line types (ModifyCurtainWalls).
    "frameCutLineTypeId": "Line", "panelCutLineTypeId": "Line",
    "belowViewLineTypeId": "Line", "aboveViewLineTypeId": "Line",
}
# Fields that hold an attribute index rather than an AttributeId.
INDEX_ATTRIBUTE_FIELDS: dict[str, str] = {"lineTypeIndex": "Line"}
# {overridden, attributeId} surfaces; a name is shorthand for an override.
SURFACE_OVERRIDES = frozenset({"referenceMaterial", "oppositeMaterial", "sideMaterial",
                               "topMaterial", "bottomMaterial"})
# {overridden, penIndex} pens on walls, beams, slabs and columns (a morph's are
# plain integers).
PEN_OVERRIDES = frozenset({"cutFillPen", "cutFillBackgroundPen"})

# The field whose z decides the home story, per command.
ABSOLUTE_Z_FIELDS: dict[str, str] = {
    "ModifySlabs": "zCoordinate", "ModifyColumns": "zCoordinate",
    "ModifyRoofs": "level", "ModifyObjects": "coordinates",
    "ModifyLamps": "coordinates", "ModifyTexts": "coordinate",
    "ModifyCurtainWalls": "zCoordinate",
}

# Fields that set a height above the home story: with keep_elevation they would
# undo the move back.
RELATIVE_Z_FIELDS: dict[str, frozenset[str]] = {
    "ModifyBeams": frozenset({"level"}), "ModifyMeshes": frozenset({"level"}),
    "ModifyMorphs": frozenset({"level"}), "ModifyWalls": frozenset({"bottomOffset"}),
    "ModifyColumns": frozenset({"bottomOffset"}), "ModifyRailings": frozenset({"bottomOffset"}),
}

_NOT_SETTABLE = frozenset({"elementId", "panelId", "floorIndex"})

CURTAIN_WALL_CLASSES = "ModifyCurtainWallClasses"
# A curtain wall's own settings (Tapir 3.0.0 brought its frames, borders and relation to
# zones): sent when a curtain wall's change names no class list.
CURTAIN_WALLS = "ModifyCurtainWalls"
# The class lists it takes, with the word for their classes, and the fields of a class
# item that pick its class rather than change it.
CLASS_LISTS: dict[str, str] = {"frameClasses": "frame", "panelClasses": "panel"}
# The panel classes it adds (Tapir 3.2.0), and every field it takes.
ADDED_CLASSES = "addPanelClasses"
CLASS_FIELDS = frozenset({*CLASS_LISTS, ADDED_CLASSES})
_CLASS_PICKS = frozenset({"classIndex", "className", "newClassName", "copyOfClassIndex",
                          "copyOfClassName"})
_CURTAIN_WALL_OTHER = ("a curtain wall's frameClasses, panelClasses and addPanelClasses go "
                       "through ModifyCurtainWallClasses and its other settings through "
                       "ModifyCurtainWalls, one command per element in a call: send the "
                       "classes and the other settings in two calls")
# Every Modify command, in the order a commit sends them.
MODIFY_COMMANDS: tuple[str, ...] = (*dict.fromkeys(TYPE_COMMANDS.values()), CURTAIN_WALLS)


def command_for(element_type: str, typed: dict) -> str | None:
    """The Modify command an element's typed fields go out with: a curtain wall's class
    lists by ModifyCurtainWallClasses, its other settings by ModifyCurtainWalls."""
    command = TYPE_COMMANDS.get(element_type)
    if command == CURTAIN_WALL_CLASSES and not set(typed) & CLASS_FIELDS:
        return CURTAIN_WALLS
    return command

_DISCARDED = ("Archicad discards this field (Tapir's own definition says so), so "
              "it would answer success and change nothing")
_PLACEMENT_DISCARDED = ("Archicad discards this field and keeps the library part's own value: "
                        "up to Tapir 3.1.0 the change answers success all the same, from 3.2.0 "
                        "it fails while the element's other fields land")
_STORY_NOT_FLOOR = "give the story as 'story', not floorIndex"
# linkToSettings: its homeStoryDifference counts from the story shown at the moment, and
# newCreationMode only tells Archicad how to place a new element.
_STORY_NOT_LINK = ("give the story as 'story', not linkToSettings: its homeStoryDifference "
                   "counts from the story Archicad shows at the moment")
# Tapir 3.1.0 takes these, writes them every way the API has, finds them unchanged and fails
# the element's whole change (its definitions say so, field by field).
_NOT_KEPT = ("Archicad keeps no value written to this field through its API (Tapir's own "
             "definition says so), and Tapir then fails the element's whole change")
_LINK_COMMANDS = ("ModifyBeams", "ModifyColumns", "ModifyCurtainWalls", "ModifyLamps",
                  "ModifyMeshes", "ModifyMorphs", "ModifyObjects", "ModifyRoofs",
                  "ModifySlabs", "ModifyStairs", "ModifyWalls")
_REFUSED: dict[tuple[str, str], str] = {
    **{(command, field): _PLACEMENT_DISCARDED for command in ("ModifyObjects", "ModifyLamps")
       for field in ("offset", "useFixedAngle")},
    ("ModifyLamps", "lightColor"): _DISCARDED,
    ("ModifyMeshes", "floorIndex"): _STORY_NOT_FLOOR,
    ("ModifyTexts", "floorIndex"): _STORY_NOT_FLOOR,
    ("ModifyRailings", "floorIndex"): _STORY_NOT_FLOOR,
    **{(command, "linkToSettings"): _STORY_NOT_LINK for command in _LINK_COMMANDS},
    ("ModifyBeams", "junctionSequence"): _NOT_KEPT,
    ("ModifyWalls", "connectionPriority"): _NOT_KEPT,
    ("ModifyHatches", "areaTextContent"): _NOT_KEPT,
    ("ModifyHatches", "areaTextLayerId"): _NOT_KEPT,
    ("ModifyHatches", "areaTextLeaderPoints"): _NOT_KEPT,
    ("ModifyCurtainWalls", "boundaryFramePosition"): _NOT_KEPT,
    ("ModifyCurtainWalls", "junctionPlacement"): _NOT_KEPT,
    # Of the junction and the accessory it keeps only the junction's libraryPartIndex.
    ("ModifyCurtainWalls", "accessoryType"): _NOT_KEPT,
}

# Fields Tapir writes in a change of their own and refuses beside any other field of the
# command (Tapir 3.1.0's definitions): each group goes without the command's other fields.
_OWN_CHANGE: dict[str, tuple[frozenset[str], ...]] = {
    "ModifyCurtainWalls": (
        frozenset({"segment"}),
        frozenset({"segmentDefaults", "cornerFrameClass", "boundaryFrameClass",
                   "junctionType"})),
    "ModifyCurtainWallPanels": (
        frozenset({"centroid", "isHidden", "isDefaultSubElement", "className"}),),
}


def _own_change_refusal(command: str, field: str, fields: dict) -> str | None:
    """Why `field` cannot share a change with the element's other fields, or None. Story,
    layer, draw order and ID go out with another command, so they never count."""
    others = set(fields) - COMMON_FIELDS - {"elementId", ID_KEYS.get(command)}
    for group in _OWN_CHANGE.get(command, ()):
        beside = others - group
        if field in group and beside:
            return (f"{command} takes {field} in a change of its own, not with "
                    f"{', '.join(sorted(beside))}: send them in two calls")
        if field not in group and others & group:
            return (f"{command} takes {', '.join(sorted(others & group))} in a change of its "
                    f"own, not with {field}: send them in two calls")
    return None

# Fields Tapir ignores unless the outline is sent with them.
_NEEDS_OUTLINE: dict[tuple[str, str], str] = {
    ("ModifySlabs", "polygonArcs"): "polygonOutline",
    ("ModifyWalls", "polygonArcs"): "polygonOutline",
    ("ModifyRoofs", "polygonArcs"): "polygonOutline",
    ("ModifyRoofs", "holes"): "polygonOutline",
    ("ModifyMeshes", "polygonArcs"): "polygonCoordinates",
    ("ModifyMeshes", "holes"): "polygonCoordinates",
    ("ModifyDetailMarkers", "polygonArcs"): "clipPolygon",
    ("ModifyHatches", "arcs"): "coordinates",
    ("ModifyHatches", "holes"): "coordinates",
    ("ModifyPolylines", "arcs"): "coordinates",
}
# Of those, the ones Tapir refuses rather than ignores (live 07.12.2026, Tapir 2.2.0).
_REFUSED_WITHOUT_OUTLINE = frozenset({("ModifyWalls", "polygonArcs")})
_POSITIVE_ONLY: dict[str, frozenset[str]] = {
    "ModifyMeshes": frozenset({"contourPen", "levelPen", "lineTypeIndex"}),
}

# Where a field's current value is read when the name differs.
_READ_KEYS: dict[tuple[str, str], str] = {
    ("ModifyWalls", "thickness"): "begThickness",
    ("ModifyRoofs", "level"): "zCoordinate",
    ("ModifyRoofs", "polygonOutline"): "pivotPolygonOutline",
    ("ModifyObjects", "coordinates"): "origin",
    ("ModifyLamps", "coordinates"): "origin",
    ("ModifyMorphs", "translation"): "origin",
    ("ModifySections", "reference_id"): "idStr",
    ("ModifyDetailMarkers", "reference_id"): "detailIdStr",
    ("ModifyDetailMarkers", "name"): "detailName",
}
_NO_READ = frozenset({
    # Read under other names or in another shape (cornerFrameInfo, boundaryFrameInfo and
    # junctionInfo give the library part flat, linkData gives the marker's GUIDs, a segment is
    # an element of its own). Tapir reads each back itself and fails what was not kept.
    ("ModifyCurtainWalls", "cornerFrameClass"), ("ModifyCurtainWalls", "boundaryFrameClass"),
    ("ModifyCurtainWalls", "junctionType"), ("ModifyCurtainWalls", "segment"),
    ("ModifyDetailMarkers", "markerReference"),
    # Read as referenceLine and per segment, not in the frame the write takes.
    ("ModifyCurtainWalls", "coordinates"), ("ModifyCurtainWalls", "cells"),
    ("ModifyWindows", "reveal"), ("ModifyWindows", "revealDepthOffset"),
    ("ModifyDoors", "reveal"), ("ModifyDoors", "revealDepthOffset"),
    ("ModifyMorphs", "rotationDegreesZ"),
    # A stair's parts are its sub-elements, so GetDetailsOfElements on the stair has none
    # of these, nor its locks.
    ("ModifyStairs", "treads"), ("ModifyStairs", "risers"), ("ModifyStairs", "structures"),
    ("ModifyStairs", "treadDepthLocked"), ("ModifyStairs", "totalHeightLocked"),
    # The details give lineTypeId only, and ModifyRadialDimensions' customText is not in
    # RadialDimensionDetails (its textContent shows it).
    ("ModifyPolylines", "lineTypeIndex"), ("ModifyRadialDimensions", "customText"),
})

# List fields whose items change single parts, and the key that picks a part by its place in
# the list GetDetailsOfElements returns (without it, the item's own place picks it).
_PICKED_PARTS: dict[tuple[str, str], str] = {
    ("ModifyBeams", "segments"): "segmentIndex",
    ("ModifyColumns", "segments"): "segmentIndex",
    ("ModifyRailings", "segments"): "index",
    ("ModifyRailings", "nodes"): "index",
}

# Partial values completed from the current read, and the key they come from.
_COMPLETE_FROM: dict[tuple[str, str], str] = {
    ("ModifyObjects", "coordinates"): "origin",
    ("ModifyLamps", "coordinates"): "origin",
    ("ModifyObjects", "dimensions"): "dimensions",
    ("ModifyLamps", "dimensions"): "dimensions",
    ("ModifyWalls", "begCoordinate"): "begCoordinate",
    ("ModifyWalls", "endCoordinate"): "endCoordinate",
    ("ModifyBeams", "begCoordinate"): "begCoordinate",
    ("ModifyBeams", "endCoordinate"): "endCoordinate",
    ("ModifyColumns", "origin"): "origin",
    ("ModifyWalls", "visibility"): "visibility",
    ("ModifyObjects", "visibility"): "visibility",
    ("ModifyLamps", "visibility"): "visibility",
    ("ModifyBeams", "coverFill"): "coverFill",
    ("ModifyColumns", "coverFill"): "coverFill",
    ("ModifySlabs", "floorFill"): "floorFill",
}

# Geometry lists the readback does not compare (closing points and arcs make
# an equal polygon read back different).
_LIST_FIELDS = frozenset({"polygonOutline", "polygonArcs", "polygonCoordinates",
                          "holes", "sublines", "body", "levels", "runs",
                          "textureProjectionCoords", "clipPolygon"})

# Polygon lists a readback leaves out, per command: `coordinates` is a point list on a
# hatch or polyline but a point on an object, so the name alone cannot say.
_POLYGON_FIELDS: frozenset[tuple[str, str]] = frozenset({
    ("ModifyHatches", "coordinates"), ("ModifyHatches", "arcs"), ("ModifyHatches", "holes"),
    ("ModifyPolylines", "coordinates"), ("ModifyPolylines", "arcs"),
})

# Style fields that make ModifyTexts / ModifyLabels rebuild the content.
_RUN_STYLE = frozenset({"penIndex", "fontIndex", "bold", "italic", "underline",
                        "height", "effectStrikeout", "effectSuperscript",
                        "effectSubscript", "effectProtected"})
_CROSS_SECTION = {
    "ModifyBeams": frozenset({"width", "height", "isWidthAndHeightLinked",
                              "buildingMaterialId", "profileId", "circleBased"}),
    "ModifyColumns": frozenset({"width", "depth", "isWidthAndHeightLinked",
                                "buildingMaterialId", "profileId", "circleBased"}),
}

# What Archicad solves a stair again for ("it may adjust the step values").
_STAIR_SOLVED = frozenset({"flightWidth", "totalHeight", "stepNum", "riserHeight", "treadDepth"})

_GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                   r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


@lru_cache(maxsize=None)
def _item_schema(command: str) -> dict:
    schema = build_registry()[command].input_schema
    item = schema["properties"][LIST_KEYS[command]]["items"]
    if command == "ModifyMeshes":
        item = item["properties"]["meshData"]
    item = copy.deepcopy(item)
    id_key = ID_KEYS.get(command, "elementId")
    item.get("properties", {}).pop(id_key, None)
    if "required" in item:
        item["required"] = [r for r in item["required"] if r != id_key]
    for alias, wire in _ALIASES.get(command, {}).items():
        item["properties"][alias] = item["properties"].pop(wire)
    return item


def item_schema(command: str) -> dict:
    """The schema of one element's fields, without elementId (panelId); for ModifyMeshes
    the meshData schema, so flat fields validate the same way for every command."""
    return copy.deepcopy(_item_schema(command))


def allowed_fields(command: str) -> frozenset[str]:
    return frozenset(_item_schema(command).get("properties", {})) - _NOT_SETTABLE


def class_fields(field: str) -> frozenset[str]:
    """The fields a class item of a curtain wall's `field` (frameClasses, panelClasses,
    addPanelClasses) sets, without those that pick, name or copy its class."""
    item = _item_schema(CURTAIN_WALL_CLASSES)["properties"][field]["items"]
    return frozenset(item["properties"]) - _CLASS_PICKS


def class_label(item: dict) -> str:
    """A curtain wall class as the reports name it: its index and name, "4 (Mullion 60)"."""
    return f"{item.get('classIndex')} ({item.get('className')})"


def class_read(item: dict) -> dict:
    """A class as GetDetailsOfElements lists it, with the panelType Tapir takes for the
    hasLibraryPart it reads."""
    out = copy.deepcopy(item)
    if isinstance(out.get("hasLibraryPart"), bool):
        out["panelType"] = "LibraryPart" if out["hasLibraryPart"] else "Generic"
    return out


# The longest name Tapir gives a new panel class.
CLASS_NAME_MAX = 254


def class_refusal(item: dict) -> str | None:
    """Why Tapir would refuse a panel class item, as far as the item itself says, or None.
    It would fail the curtain wall's whole class change over it."""
    name = item.get("libraryPartName")
    part = name is not None or "libraryPartIndex" in item
    if name is not None and "libraryPartIndex" in item:
        return "give libraryPartName or libraryPartIndex, not both"
    if part and item.get("panelType") == "Generic":
        return "a Generic panel class takes no library part"
    if name is not None and not name.strip():
        return "libraryPartName is empty"
    if len(item.get("newClassName", "")) > CLASS_NAME_MAX:
        return f"newClassName takes at most {CLASS_NAME_MAX} characters"
    return None


def wire_item(command: str, item: dict) -> dict:
    """One element's fields under the names the command takes."""
    aliases = _ALIASES.get(command, {})
    return {aliases.get(name, name): value for name, value in item.items()}


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


# Elements whose thickness counts only for a Basic structure: a Composite or
# Profile one takes its thickness from the attribute (Tapir documents it from
# 1.7.0; ModifySlabs answered success on a Composite slab and changed nothing,
# live 19.10.2026).
_STRUCTURED = {"ModifyWalls": "wall", "ModifySlabs": "slab", "ModifyRoofs": "roof"}


def _structure(fields: dict, details: dict) -> str | None:
    """The structure the element will have once the change lands. A lone
    building material, composite or profile implies its structure, as Tapir's
    ParseStructureSelection does."""
    if "structureType" in fields:
        return fields["structureType"]
    for key, structure in (("buildingMaterialId", "Basic"), ("compositeId", "Composite"),
                           ("profileId", "Profile")):
        if key in fields:
            return structure
    return details.get("structureType")


def _carries(value, path: str) -> bool:
    """Whether `value` holds `path` (SUBFIELD_SINCE): "a.b" a key below a key, "[]"
    any item of a list."""
    if not path:
        return True
    if path.startswith("[]"):
        rest = path[2:].lstrip(".")
        return isinstance(value, list) and any(_carries(item, rest) for item in value)
    key, _, rest = path.partition(".")
    if "[]" in key:
        key, _, tail = key.partition("[]")
        rest = "[]" + (f".{tail}" if tail else "") + (f".{rest}" if rest else "")
    return isinstance(value, dict) and key in value and _carries(value[key], rest)


def refusal(command: str, field: str, fields: dict, entry: dict,
            tapir: tuple[int, int, int]) -> str | None:
    """Why `field` cannot be sent for this element, or None.

    `fields` is the element's whole change (for the fields that need a partner),
    `entry` its GetDetailsOfElements item, `tapir` the installed version.
    """
    details = entry.get("details") or {}
    if field == "elementId" or field == ID_KEYS.get(command):
        return f"the element is addressed by 'guid'; leave {field} out"
    if command == CURTAIN_WALL_CLASSES and field not in CLASS_FIELDS:
        return _CURTAIN_WALL_OTHER
    since = COMMAND_SINCE.get(command)
    if since is not None and tapir < since:
        return (f"{command} arrived in Tapir {'.'.join(map(str, since))}, and this Archicad "
                f"has {'.'.join(map(str, tapir))}; install_tapir updates it")
    if (command, field) in _REFUSED:
        return _REFUSED[(command, field)]
    since = FIELD_SINCE.get((command, field))
    if since is not None and tapir < since:
        return (f"{command} takes {field} from Tapir {'.'.join(map(str, since))}, and this "
                f"Archicad has {'.'.join(map(str, tapir))}; install_tapir updates it")
    value = fields.get(field)
    for table in (SUBFIELD_SINCE, SUBFIELD_SINCE_3_1):
        subfields, since = table.get((command, field), ((), None))
        newer = [path for path in subfields if _carries(value, path)]
        if newer and tapir < since:
            return (f"{command} takes {', '.join(f'{field}.{p}' for p in newer)} from Tapir "
                    f"{'.'.join(map(str, since))}, and this Archicad has "
                    f"{'.'.join(map(str, tapir))}; install_tapir updates it")
    since = (VALUE_SINCE.get((command, field, value))
             if isinstance(value, str) or _number(value) else None)
    if since is not None and tapir < since:
        return (f"{command} takes {field} {value} from Tapir {'.'.join(map(str, since))}, "
                f"and this Archicad has {'.'.join(map(str, tapir))}; install_tapir updates it")
    mixed = _own_change_refusal(command, field, fields)
    if mixed is not None:
        return mixed
    cut = _CUT_NEEDS_SLANT.get(command)
    if cut is not None and field in ("begCut", "endCut") and isinstance(value, dict) \
            and value.get("cutType") == cut[0] and "slantAngle" not in fields \
            and not fields.get("isSlanted", details.get("isSlanted", True)):
        return (f"Archicad keeps a {cut[0]} cut only on a slanted element; on {cut[1]} it "
                f"makes the cut {cut[2]} and the cut it had is lost, though the change is "
                "reported as failed. Set isSlanted true in the same change, or give "
                "another cut")
    if (command, field) == ("ModifyCurtainWallPanels", "classIndex"):
        if _number(fields.get(field)) and fields[field] < 1:
            return ("classIndex takes a panel class, 1 or more: 0 is a deleted panel and -1 a "
                    "customized one")
        if details.get("classIndex") == 0:
            return "this panel is deleted; assigning a class would bring it back"
    if command == "ModifyRoofs" and details.get("roofClass") == "SinglePlane":
        return "ModifyRoofs changes multi-plane roofs only; this is a single-plane roof"
    if (command, field) == ("ModifyMorphs", "rotationDegreesZ") \
            and tapir < MORPH_ROTATION_FIXED_IN:
        return ("Tapir before 1.7.3 turns the morph about the Y axis and around the "
                "project origin with rotationDegreesZ (it mixes the x and z rows of the "
                "transformation, Tapir #1142); send xAxis, yAxis and zAxis instead")
    partner = _NEEDS_OUTLINE.get((command, field))
    if partner is not None and partner not in fields \
            and not (command == "ModifyMeshes" and tapir >= MESH_PARTS_FIXED_IN):
        if (command, field) in _REFUSED_WITHOUT_OUTLINE:
            return (f"Tapir refuses {field} without {partner} in the same change: its "
                    "indices refer to the outline's points")
        return f"Tapir ignores {field} unless {partner} is sent too"
    if field in _POSITIVE_ONLY.get(command, ()) and _number(fields.get(field)) \
            and fields[field] <= 0:
        return f"Tapir ignores a {field} of 0 or less"
    if field == "dimensions" and command in ("ModifyObjects", "ModifyLamps") \
            and tapir < DIMENSIONS_FIXED_IN and details.get("useFixSize") is False:
        return ("Tapir before 1.6.0 scales 'dimensions' wrongly on an object whose "
                "useFixSize is off (Tapir #719); update Tapir to 1.6.0 or later")
    if ABSOLUTE_Z_FIELDS.get(command) == field and "story" in fields:
        return (f"give either 'story' or '{field}': Tapir takes the story from the "
                f"absolute z in {field}, so the two would fight")
    if field == "thickness" and command in _STRUCTURED:
        structure = _structure(fields, details)
        if structure not in (None, "Basic"):
            return (f"thickness applies only to a Basic {_STRUCTURED[command]}; this one "
                    f"is {structure}, so Archicad keeps the thickness the {structure.lower()} "
                    "gives and still answers success (seen live 19.10.2026). Change the "
                    "composite, or make it Basic with structureType or buildingMaterialId")
    if fields.get("keep_elevation") is True and field in RELATIVE_Z_FIELDS.get(command, ()):
        return (f"give either keep_elevation or '{field}': {field} sets the height above "
                "the new story, so the element would not stay at its height")
    return None


def _merge(base, over):
    if not (isinstance(base, dict) and isinstance(over, dict)):
        return copy.deepcopy(over)
    out = copy.deepcopy(base)
    for key, value in over.items():
        out[key] = _merge(out[key], value) if key in out else copy.deepcopy(value)
    return out


def complete(command: str, field: str, value, entry: dict):
    """`value` with what it leaves out taken from the current read, for the
    fields Tapir would otherwise zero or refuse. Other fields come back as given."""
    if not isinstance(value, dict):
        return value
    if command == "ModifyMorphs" and field == "translation":
        return {"x": 0, "y": 0, "z": 0, **value}
    if command == "ModifyTexts" and field == "coordinate":
        base = current_value(command, field, entry)
    else:
        key = _COMPLETE_FROM.get((command, field))
        base = None if key is None else (entry.get("details") or {}).get(key)
    if not isinstance(base, dict):
        return value
    return _merge(base, value)


def picked_parts(command: str, field: str, items) -> dict | None:
    """The items of a field that changes single parts, by the part each picks ("segment 0"),
    or None for any other field. A read's items pick by place."""
    pick = _PICKED_PARTS.get((command, field))
    if pick is None or not isinstance(items, list):
        return None
    parts: dict[str, dict] = {}
    for place, item in enumerate(items):
        if isinstance(item, dict):
            label = f"{field.removesuffix('s')} {item.get(pick, place)}"
            given = {key: value for key, value in item.items() if key != pick}
            parts[label] = _merge(parts.get(label, {}), given)
    return parts


def _shows(read, sent) -> bool:
    """Whether a read has every key sent, so that comparing the two means something. The
    items of a list inside a part pick parts of their own, which no read shows by place."""
    if isinstance(sent, dict):
        return isinstance(read, dict) and all(
            key in read and _shows(read[key], value) for key, value in sent.items())
    return not (isinstance(sent, list) and any(isinstance(item, dict) for item in sent))


def current_value(command: str, field: str, entry: dict):
    """The field's current value in the frame the write takes, or None when no
    read holds it."""
    details = entry.get("details") or {}
    if (command, field) in _NO_READ:
        return None
    if command == "ModifyTexts" and field == "coordinate":
        position = details.get("position")
        if not isinstance(position, dict):
            return None
        return {"x": position.get("x"), "y": position.get("y"),
                "z": details.get("zCoordinate")}
    if command == CURTAIN_WALL_CLASSES:
        # By class, so a read compares on the classes and fields that were sent; a class
        # that was added is known by its name.
        added = field == ADDED_CLASSES
        classes = details.get("panelClasses" if added else field)
        if not isinstance(classes, list):
            return None
        return {c.get("className") if added else class_label(c): class_read(c)
                for c in classes if isinstance(c, dict)}
    if (command, field) in _PICKED_PARTS:
        return copy.deepcopy(picked_parts(command, field, details.get(field)))
    if command == "ModifyRoofs" and field == "levels":
        levels = details.get("levels")
        if not isinstance(levels, list):
            return None
        return [{"levelHeight": level.get("height"), "levelAngle": level.get("angle")}
                for level in levels]
    return copy.deepcopy(details.get(_READ_KEYS.get((command, field), field)))


def labelled(command: str, field: str, value, entry: dict):
    """A current value with the name that says what it means, for the dry run: a panel's
    class index with its class name ("1 (Glass)"), since no read lists the class names."""
    if (command, field) == ("ModifyCurtainWallPanels", "classIndex") \
            and isinstance(value, int) and not isinstance(value, bool):
        name = (entry.get("details") or {}).get("className")
        if name:
            return f"{value} ({name})"
    return value


def expected_read(command: str, field: str, sent, entry: dict):
    """What current_value should show once the write has landed."""
    if command == "ModifyMorphs" and field == "translation":
        origin = current_value(command, field, entry) or {}
        return {axis: (origin.get(axis) or 0) + (sent.get(axis) or 0) for axis in "xyz"}
    if command == "ModifyTexts" and field == "coordinate" and isinstance(sent, dict):
        # The z only picks the story; the read shows that story's level.
        return {axis: sent[axis] for axis in ("x", "y") if axis in sent}
    parts = picked_parts(command, field, sent)
    return sent if parts is None else parts


def compared(command: str, field: str, sent=None, entry: dict | None = None) -> bool:
    """Whether a readback compares this field (False: geometry lists, no read, a part of
    which the read does not show every key sent)."""
    parts = picked_parts(command, field, sent)
    if parts is not None:
        return _shows(current_value(command, field, entry or {}), parts)
    return (field not in _LIST_FIELDS and (command, field) not in _NO_READ
            and (command, field) not in _POLYGON_FIELDS)


def absolute_z(command: str, field: str, value) -> float | None:
    """The absolute z an absolute-z field sets, else None."""
    if ABSOLUTE_Z_FIELDS.get(command) != field:
        return None
    z = value.get("z") if isinstance(value, dict) else value
    return float(z) if _number(z) else None


def home_story(z: float, stories: list[dict]) -> int:
    """The story Tapir homes an element on for an absolute z: the highest story
    whose level is at or below z, story 0 when none is (CommandBase.cpp)."""
    home = 0
    for story in sorted(stories, key=lambda s: s["index"]):
        if story["level"] > z:
            break
        home = story["index"]
    return home


MORPH_AXES_REVERSED = (
    "Tapir before 3.2.0 turns a morph the opposite way from the xAxis, yAxis and zAxis given "
    "(it takes them as the rows of the rotation, not as the directions of the morph's axes): "
    "send the inverse rotation, or update Tapir with install_tapir")


def side_effects(command: str, fields: dict, entry: dict,
                 tapir: tuple[int, int, int] = (0, 0, 0)) -> list[str]:
    """Warnings for what a field changes besides itself, on the installed Tapir."""
    details = entry.get("details") or {}
    out = []
    if command == "ModifySlabs":
        if "polygonOutline" in fields and "holes" not in fields:
            out.append("a new polygonOutline without holes removes the holes")
        if "polygonOutline" in fields or "holes" in fields:
            out.append("a new outline or holes resets the edge angles to vertical and "
                       "the per-edge surfaces to the side surface")
    if command == "ModifyMeshes" and "polygonCoordinates" in fields \
            and "holes" not in fields and tapir < MESH_PARTS_FIXED_IN:
        out.append("new polygonCoordinates without holes removes the holes")
    # Only a linked top is unlinked: a top already at relativeTopStory 0 keeps nothing
    # to lose, and saying so for it is noise (live 23.10.2026, twelve walls).
    if command in ("ModifyWalls", "ModifyColumns") and "height" in fields \
            and details.get("relativeTopStory") != 0:
        out.append("height unlinks the top from its story (relativeTopStory becomes 0)")
    if command == "ModifyWalls" and "thickness" in fields \
            and details.get("geometryType") == "Trapezoid":
        out.append("thickness on a Trapezoid wall changes only the start thickness")
    if command == "ModifyBeams" and "holes" in fields:
        out.append("holes replace all of the beam's holes")
    if command in _CROSS_SECTION:
        if "slantAngle" in fields and "isSlanted" not in fields:
            out.append("slantAngle also sets isSlanted")
        if _CROSS_SECTION[command] & set(fields):
            out.append("cross-section fields apply to every segment")
    if command == "ModifyMorphs" and "body" in fields:
        out.append("body replaces the morph's whole geometry")
    if command == "ModifyMorphs" and set(MORPH_AXES) & set(fields) \
            and tapir < MORPH_AXES_FIXED_IN:
        out.append(MORPH_AXES_REVERSED)
    if command == "ModifyRoofs":
        if "polygonOutline" in fields:
            out.append("polygonOutline replaces the pivot polygon and makes the "
                       "overhang an offset")
        elif "eavesOverhang" in fields:
            out.append("eavesOverhang makes the overhang an offset")
    if command in ("ModifyObjects", "ModifyLamps") and "useFixSize" in fields:
        out.append("changing useFixSize changes how the stored size is read: the "
                   "object may change size")
    if command in ("ModifyTexts", "ModifyLabels"):
        style = fields.get("style")
        if "text" in fields or "runs" in fields or (
                isinstance(style, dict) and _RUN_STYLE & set(style)):
            out.append("rebuilds the content as one paragraph: word wrap turns off "
                       "and the style applies to every run")
    if command == "ModifyStairs" and _STAIR_SOLVED & set(fields):
        out.append("Archicad solves the stair again within its baseline, so it may adjust "
                   "the step values: what it did not take comes back under not_applied")
    if command == "ModifyRailings" and "height" in fields:
        out.append("height applies to every segment of the railing")
    if command == "ModifyCurtainWallPanels" and "classIndex" in fields \
            and details.get("classIndex") == -1:
        out.append("the panel's own settings are replaced by those of class "
                   f"{fields['classIndex']}")
    if command == "ModifyCurtainWallPanels" and fields.get("isHidden") is True:
        out.append("isHidden true deletes the panel from its curtain wall and leaves its cell "
                   "empty; isHidden false brings it back")
    if command == CURTAIN_WALL_CLASSES:
        for name, word in CLASS_LISTS.items():
            if name in fields:
                out.append(f"every {word} of a changed {word} class in this curtain wall takes "
                           f"the new values; a {word} customized apart from its class keeps "
                           "its own")
        # Live 29.12.2026 (AC 29, Tapir 3.2.0); Tapir's definition says it of Archicad 30.
        if any(isinstance(item, dict) and item.get("panelType") == "Generic"
               for name in ("panelClasses", ADDED_CLASSES) for item in fields.get(name) or []):
            out.append("Archicad 29 and 30 keep no Generic panel class: the curtain wall's "
                       "whole class change then fails and it is put back as it was")
    if command == "ModifyHatches":
        for pen, colour, side in _HATCH_PEN_COLOURS:
            rgb = details.get(colour)
            if pen in fields and colour not in fields and isinstance(rgb, dict):
                out.append(f"switches off the hatch's RGB {side} colour ({_rgb(rgb)}); "
                           f"give {colour} to keep it")
    return out


# A hatch's fill pens and the RGB colours over them: ModifyHatches switches the colour off
# when the pen is sent without it (the bundled schema says so), and HatchDetails shows
# the colour only while it overrides the pen.
_HATCH_PEN_COLOURS = (("fillPenIndex", "foregroundColor", "foreground"),
                      ("fillBackgroundPenIndex", "backgroundColor", "background"))


def _rgb(colour: dict) -> str:
    """A ColorRGB as 'red, green, blue', each 0 to 1."""
    return ", ".join(f"{colour[k]:g}" if _number(colour.get(k)) else str(colour.get(k))
                     for k in ("red", "green", "blue"))


def summarize(value):
    """A long value (polygon, holes, sublines, body) as its size, for reports."""
    if isinstance(value, list) and (len(value) >= 4 or len(json.dumps(value)) > 200):
        points = all(isinstance(v, dict) and v and set(v) <= {"x", "y", "z"}
                     for v in value)
        return f"{len(value)} {'points' if points else 'items'}"
    if isinstance(value, dict) and len(json.dumps(value)) > 200:
        return f"an object of {len(value)} fields"
    return value


def values_match(expected, actual, tol: float = 1e-6) -> bool:
    """Whether a read shows what was sent: numbers within tol, GUIDs in any
    case, objects on the keys that were sent."""
    if isinstance(expected, bool) or isinstance(actual, bool):
        return type(expected) is type(actual) and expected == actual
    if _number(expected) and _number(actual):
        return abs(expected - actual) <= tol
    if isinstance(expected, str) and isinstance(actual, str):
        if _GUID.match(expected) and _GUID.match(actual):
            return expected.lower() == actual.lower()
        return expected == actual
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            key in actual and values_match(value, actual[key], tol)
            for key, value in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and len(expected) == len(actual) and all(
            values_match(e, a, tol) for e, a in zip(expected, actual))
    return expected == actual
