"""apply_favorites: make existing elements match a favourite, dry run first.

The fake behaves as MCP-Test did live on 19.10.2026 (Archicad 29, Tapir
1.7.1): applying "Partition Wall" to a wall with ID TEST-A, layer 54, height
2.4 and an unlinked top gave it the favourite's own ID "SW - 001", layer 33,
height 3 linked to the story above, reference line Outside and a Composite
structure, and left its coordinates alone. A door given "Entrance Door" took
the library part and the ID and stayed in its wall. A favourite of another
type answers -2130313115, an unknown one -2130313113.
"""
from __future__ import annotations

import copy

from archicad_mcp.connection import ArchicadConnection
from archicad_mcp.core import favorites
from tests.conftest import FakeCore
from tests.fixtures import api_replays

WALL = "2E618D06-949F-4B46-A01F-CA890F434A32"
DOOR = "6EC1629B-B123-ED48-91E5-AFD7AA799560"
OTHER_VIEW = "85310DDD-74EF-6B4D-8545-CDEEDBC11996"
ELEMENT_ID_PROPERTY = {"guid": "7E221F33-829B-4FBC-A670-E74DABCE6289"}
COMPOSITE = "93A31D5D-E3A5-4595-8B4B-A38EFC073FEB"
MATERIAL = "F15E89D6-7E60-4F19-8E37-52D16F90D333"

FAVORITES = {
    "Wall": ["Structural Wall", "Partition Wall"],
    "Door": ["Internal Door", "Entrance Door"],
    "Slab": ["Ceiling"],
}

WALL_DETAILS = {
    "type": "Wall", "id": "TEST-A", "floorIndex": 0, "layerIndex": 54, "drawIndex": 7,
    "details": {"begCoordinate": {"x": 0, "y": 0}, "endCoordinate": {"x": 4, "y": 0},
                "structureType": "Basic", "height": 2.4, "relativeTopStory": 0,
                "referenceLineLocation": "Center", "begThickness": 0.25,
                "buildingMaterialId": {"guid": MATERIAL}},
}
DOOR_DETAILS = {
    "type": "Door", "id": "D-17", "floorIndex": 0, "layerIndex": 33, "drawIndex": 7,
    "details": {"libPart": {"name": "Internal Door", "ownUnID": {"guid": "A"},
                            "parentUnID": {"guid": "B"}},
                "width": 0.9, "height": 2.1, "sillHeight": 0, "centerOffset": 1},
}

# What each favourite sets, as the details read shows it afterwards.
APPLIED = {
    "Partition Wall": {"id": "SW - 001", "layerIndex": 33, "details": {
        "structureType": "Composite", "height": 3, "relativeTopStory": 1,
        "referenceLineLocation": "Outside", "begThickness": 0.1,
        "compositeId": {"guid": COMPOSITE}, "buildingMaterialId": None}},
    "Entrance Door": {"id": "DOO - 002", "details": {
        "libPart": {"name": "Entrance Door", "ownUnID": {"guid": "C"},
                    "parentUnID": {"guid": "D"}}, "width": 1.0}},
}

LAYERS = {33: "Structural - Bearing", 54: "Shell - General"}
ATTRIBUTES = {
    "Layer": [{"index": i, "name": n, "attributeId": {"guid": f"L-{i}"}}
              for i, n in LAYERS.items()],
    "Composite": [{"index": 5, "name": "Partition 100", "attributeId": {"guid": COMPOSITE}}],
    "BuildingMaterial": [{"index": 9, "name": "Concrete", "attributeId": {"guid": MATERIAL}}],
}


# Tapir 1.7.3 keepFields names, as the details read holds them
KEPT_AT_TOP = ("id", "layerIndex")
SETTINGS = {
    "Entrance Door": {"favorite": "Entrance Door", "elementType": "Door",
                      "folder": ["Doors", "External"],
                      "libPart": {"name": "Entrance Door", "ownUnID": {"guid": "C"},
                                  "parentUnID": {"guid": "D"}},
                      "parameters": [], "marker": {"libPart": {
                          "name": "Door Marker", "ownUnID": {"guid": "E"},
                          "parentUnID": {"guid": "F"}}, "parameters": []}},
    "Partition Wall": {"favorite": "Partition Wall", "elementType": "Wall", "folder": [],
                       "parameters": []},
}


# GetFavoriteDefaults, Tapir's main after 1.8.0 on Archicad 29: the settings plus the
# layer and the Element ID, which it leaves out when the favourite's is empty.
DEFAULTS = {
    "Partition Wall": {"favorite": "Partition Wall", "elementType": "Wall", "layerIndex": 33,
                       "elementId": "SW - 001", "folder": ["Walls"], "parameters": []},
    "Structural Wall": {"favorite": "Structural Wall", "elementType": "Wall", "layerIndex": 99,
                        "folder": [], "parameters": []},
    "Entrance Door": {**SETTINGS["Entrance Door"], "layerIndex": 54, "elementId": "DOO - 002"},
}


class Project:
    def __init__(self, elements=None, elsewhere=(), fail_apply=None, version=None,
                 defaults=None, moved=None):
        self.moved = moved or {}             # guid -> the story Archicad moves a stair to
        self.version = version               # GetAddOnVersion; None answers nothing
        self.defaults = defaults             # GetFavoriteDefaults; None answers nothing
        self.elements = copy.deepcopy(elements if elements is not None else
                                      {WALL: WALL_DETAILS, DOOR: DOOR_DETAILS})
        self.elsewhere = set(elsewhere)      # passes IsEditable, not in this database
        self.fail_apply = fail_apply or {}   # guid -> (code, message)
        self.core = FakeCore(official=self._official(), tapir=self._tapir())
        self.conn = ArchicadConnection(19723, core=self.core)

    def sent(self, command):
        return [p for name, p in self.core.calls if name == command]

    def _official(self):
        official = dict(api_replays.OFFICIAL)
        official["API.GetPropertyIds"] = lambda p: {"properties": [
            {"propertyId": ELEMENT_ID_PROPERTY} for _ in p["properties"]]}
        official["API.SetPropertyValuesOfElements"] = self._set_ids
        return official

    def _set_ids(self, params):
        for item in params["elementPropertyValues"]:
            self.elements[item["elementId"]["guid"].upper()]["id"] = \
                item["propertyValue"]["value"]
        return {"executionResults": [{"success": True}
                                     for _ in params["elementPropertyValues"]]}

    def _details(self, params):
        out = []
        for e in params["elements"]:
            entry = self.elements.get(e["elementId"]["guid"].upper())
            if entry is None:
                out.append({"error": {"code": -2130313112, "message": "Not found"}})
                continue
            fields = params.get("fields")
            out.append(copy.deepcopy({k: v for k, v in entry.items()
                                      if fields is None or k in fields}))
        return {"detailsOfElements": out}

    def _apply(self, params):
        results = []
        for item in params["favoritesToApply"]:
            guid = item["elementId"]["guid"].upper()
            name = item["favorite"]
            if guid in self.fail_apply:
                code, message = self.fail_apply[guid]
                results.append({"success": False, "error": {"code": code, "message": message}})
                continue
            kind = next((t for t, names in FAVORITES.items() if name in names), None)
            if kind is None:
                results.append({"success": False, "error": {
                    "code": -2130313113, "message": "Failed to get favorite"}})
                continue
            if kind != self.elements[guid]["type"]:
                results.append({"success": False, "error": {
                    "code": -2130313115, "message": "The Favorite's element type does "
                                                    "not match the target element's type."}})
                continue
            change = APPLIED.get(name, {})
            entry = self.elements[guid]
            before = copy.deepcopy(entry)
            for key, value in change.items():
                if key == "details":
                    for k, v in value.items():
                        if v is None:
                            entry["details"].pop(k, None)
                        else:
                            entry["details"][k] = copy.deepcopy(v)
                else:
                    entry[key] = value
            if guid in self.moved:   # Tapir 3.2.0 stops here, before keepFields
                story = entry["floorIndex"]
                entry["floorIndex"] = self.moved[guid]
                results.append({"success": False, "error": {"code": -2130313112, "message": (
                    "The favorite was applied, but Archicad moved the stair from story "
                    f"{story} to story {self.moved[guid]}.")}})
                continue
            for kept in params.get("keepFields", []):   # Tapir 1.7.3 copies them back
                source, target = (before, entry) if kept in KEPT_AT_TOP else \
                    (before["details"], entry["details"])
                if kept in source:
                    target[kept] = copy.deepcopy(source[kept])
            results.append({"success": True})
        return {"executionResults": results}

    def _set_details(self, params):
        for item in params["elementsWithDetails"]:
            self.elements[item["elementId"]["guid"].upper()].update(item["details"])
        return {"executionResults": [{"success": True}
                                     for _ in params["elementsWithDetails"]]}

    def _filter(self, params):
        return {"elements": [e for e in params["elements"]
                             if e["elementId"]["guid"].upper() in self.elements
                             or e["elementId"]["guid"].upper() in self.elsewhere]}

    def _tapir(self):
        return {
            "GetFavoritesByType": lambda p: {"favorites": FAVORITES.get(p["elementType"], [])},
            "GetDetailsOfElements": self._details,
            "FilterElements": self._filter,
            "GetAllElements": lambda p=None: {"elements": [
                {"elementId": {"guid": g}} for g in self.elements]},
            "GetCurrentWindowType": {"currentWindowType": "FloorPlan"},
            "ApplyFavoritesToElements": self._apply,
            "ApplyFavoritesToElementDefaults": lambda p: {"executionResults": [
                {"success": True} for _ in p["favorites"]]},
            "SetDetailsOfElements": self._set_details,
            "GetAttributesByType": lambda p: {"attributes": ATTRIBUTES.get(p["attributeType"], [])},
            "GetLayers": lambda p: {"layers": [{"index": i} for i in LAYERS]},
            **({"GetAddOnVersion": {"version": self.version},
                "GetFavoriteSettings": lambda p: {"favoriteSettings": [
                    SETTINGS.get(n, {"error": {"code": -1, "message": "no favorite"}})
                    for n in p["favorites"]]}} if self.version else {}),
            **({"GetFavoriteDefaults": lambda p: {"favoriteDefaults": [
                self.defaults.get(n, {"error": {"code": -1, "message": "no favorite"}})
                for n in p["favorites"]]}} if self.defaults is not None else {}),
        }


def run(project, guids=None, favorite=None, dry_run=True, **kwargs):
    return favorites.apply_favorites(project.conn, guids, favorite, dry_run=dry_run, **kwargs)


def warnings_of(result, guid):
    return [w["warning"] for w in result.get("warnings", []) if guid in w["guids"]]


# Listing and the dry run

def test_listing_for_guids():
    p = Project()
    result = run(p, [WALL, DOOR])
    assert result == {"favorites": {"Wall": FAVORITES["Wall"], "Door": FAVORITES["Door"]}}
    assert not p.sent("ApplyFavoritesToElements")


def test_listing_all_types():
    result = run(Project())
    assert result == {"favorites": FAVORITES}


def test_dry_run_plans_and_changes_nothing():
    p = Project()
    result = run(p, [WALL.lower()], "Partition Wall")
    assert result["dry_run"] is True
    assert result["favorite_type"] == "Wall"
    assert result["planned_count"] == 1
    assert result["planned"] == [{"guid": WALL, "type": "Wall", "id": "TEST-A",
                                  "layer": "Shell - General"}]
    assert result["keep"] == ["id"]
    assert result["applies"] == {"settings": True, "classifications": True,
                                 "categories": True, "properties": True}
    assert not p.sent("ApplyFavoritesToElements")


def test_type_mismatch_skipped():
    result = run(Project(), [WALL, DOOR], "Partition Wall")
    assert result["planned_count"] == 1
    assert result["skipped"] == [{
        "reason": "'Partition Wall' is not a Door favourite (it is a Wall favourite)",
        "count": 1, "guids": [DOOR]}]


def test_unknown_favourite_error():
    p = Project()
    result = run(p, [WALL], "Partition wall")
    assert "Partition Wall" in result["error"]
    assert not p.sent("ApplyFavoritesToElements")


def test_refused_elements_skipped():
    p = Project(elsewhere={OTHER_VIEW})
    result = run(p, [WALL, OTHER_VIEW], "Partition Wall")
    assert result["planned_count"] == 1
    assert result["skipped"][0]["guids"] == [OTHER_VIEW]
    assert "another view's database" in result["skipped"][0]["reason"]


def test_warnings_per_type():
    result = run(Project(), [WALL, DOOR], "Partition Wall", keep=[])
    wall = warnings_of(result, WALL)
    assert any("height and top link" in w and "reference line" in w for w in wall)
    assert any("layer" in w for w in wall)
    assert any("Element ID" in w for w in wall)
    door = warnings_of(run(Project(), [DOOR], "Entrance Door"), DOOR)
    assert any("library part" in w and "sill" in w for w in door)
    assert not any("Element ID" in w for w in door)


def test_bad_keep():
    result = run(Project(), [WALL], "Partition Wall", keep=["height"])
    assert "modify_elements" in result["error"]
    result = run(Project(version="1.7.3"), [WALL], "Partition Wall", keep=["colour"])
    assert "'colour'" in result["error"] and "'sillHeight'" in result["error"]


def test_sizes_and_top_links_are_kept_from_tapir_1_7_3():
    result = run(Project(version="1.7.2"), [WALL], "Partition Wall", keep=["height"])
    assert "1.7.3" in result["error"] and "modify_elements" in result["error"]


def test_on_1_7_3_tapir_keeps_the_fields_itself():
    p = Project(version="1.7.3")
    keep = ["id", "layer", "height", "topOffset", "relativeTopStory", "referenceLineLocation"]
    result = run(p, [WALL], "Partition Wall", dry_run=False, keep=keep)
    [sent] = p.sent("ApplyFavoritesToElements")
    assert sent["keepFields"] == ["id", "layerIndex", "height", "topOffset",
                                  "relativeTopStory", "referenceLineLocation"]
    assert not p.sent("API.SetPropertyValuesOfElements") and not p.sent("SetDetailsOfElements")
    changed = result["changed"][WALL]
    assert not {"id", "layer", "details.height", "details.relativeTopStory",
                "details.referenceLineLocation"} & set(changed)
    assert changed["details.structureType"] == {"current": "Basic", "new": "Composite"}


def test_warnings_leave_out_what_is_kept():
    p = Project(version="1.7.3")
    wall = warnings_of(run(p, [WALL], "Partition Wall",
                           keep=["id", "height", "topOffset", "relativeTopStory",
                                 "referenceLineLocation"]), WALL)
    assert any("structure" in w for w in wall)
    assert not any("height" in w or "reference line" in w for w in wall)
    door = warnings_of(run(p, [DOOR], "Entrance Door",
                           keep=["id", "width", "height", "sillHeight"]), DOOR)
    assert any("library part" in w for w in door)
    assert not any("sill" in w or "width" in w for w in door)


def test_a_kept_height_alone_says_the_top_link_moves_it():
    wall = warnings_of(run(Project(version="1.7.3"), [WALL], "Partition Wall",
                           keep=["id", "height"]), WALL)
    assert any("relativeTopStory" in w and "topOffset" in w for w in wall)


def test_the_dry_run_shows_what_the_favourite_holds():
    result = run(Project(version="1.7.3"), [DOOR], "Entrance Door")
    assert result["favorite_settings"] == {"folder": "Doors/External",
                                           "library_part": "Entrance Door",
                                           "marker": "Door Marker"}
    assert "favorite_settings" not in run(Project(), [DOOR], "Entrance Door")


NEW = "1.8.2"


def test_the_dry_run_shows_the_favourites_layer_and_element_id():
    result = run(Project(version=NEW, defaults=DEFAULTS), [WALL], "Partition Wall")
    assert result["favorite_settings"] == {"folder": "Walls", "layer": "Structural - Bearing",
                                           "element_id": "SW - 001"}


def test_the_warnings_name_the_layer_and_the_id_it_takes():
    wall = warnings_of(run(Project(version=NEW, defaults=DEFAULTS), [WALL], "Partition Wall",
                           keep=[]), WALL)
    assert "takes the favourite's layer 'Structural - Bearing'" in wall
    assert any("takes the favourite's Element ID 'SW - 001'" in w for w in wall)
    assert favorites._LAYER_WARNING not in wall and favorites._ID_WARNING not in wall


def test_an_element_already_on_the_favourites_layer_gets_no_layer_warning():
    on_it = {WALL: {**WALL_DETAILS, "layerIndex": 33}}
    wall = warnings_of(run(Project(on_it, version=NEW, defaults=DEFAULTS), [WALL],
                           "Partition Wall", keep=[]), WALL)
    assert not any("layer" in w for w in wall)
    assert any("Element ID" in w for w in wall)


def test_an_element_already_carrying_the_favourites_id_gets_no_id_warning():
    same = {WALL: {**WALL_DETAILS, "id": "SW - 001"}}
    wall = warnings_of(run(Project(same, version=NEW, defaults=DEFAULTS), [WALL],
                           "Partition Wall", keep=[]), WALL)
    assert not any("Element ID" in w for w in wall)
    assert any("layer" in w for w in wall)


def test_each_element_is_warned_on_its_own_layer():
    second = "3E618D06-949F-4B46-A01F-CA890F434A33"
    both = {WALL: WALL_DETAILS, second: {**WALL_DETAILS, "layerIndex": 33}}
    result = run(Project(both, version=NEW, defaults=DEFAULTS), [WALL, second], "Partition Wall")
    assert any("layer" in w for w in warnings_of(result, WALL))
    assert not any("layer" in w for w in warnings_of(result, second))


def test_a_favourite_with_no_id_keeps_the_generic_warning():
    # Tapir leaves elementId out when it is empty, and what that does is not known.
    result = run(Project(version=NEW, defaults=DEFAULTS), [WALL], "Structural Wall", keep=[])
    assert "element_id" not in result["favorite_settings"]
    assert favorites._ID_WARNING in warnings_of(result, WALL)


def test_a_layer_the_table_does_not_name_shows_by_its_index():
    result = run(Project(version=NEW, defaults=DEFAULTS), [WALL], "Structural Wall")
    assert result["favorite_settings"]["layer"] == 99
    assert "takes the favourite's layer '99'" in warnings_of(result, WALL)


def test_what_is_kept_is_not_warned_about_even_with_the_values_known():
    wall = warnings_of(run(Project(version=NEW, defaults=DEFAULTS), [WALL], "Partition Wall",
                           keep=["id", "layer"]), WALL)
    assert not any("layer" in w or "Element ID" in w for w in wall)


def test_a_door_that_keeps_its_own_part_still_gets_only_that_warning():
    # From Tapir 1.8.0 it keeps its layer and ID, so naming the favourite's would mislead.
    door = warnings_of(run(Project(version=NEW, defaults=DEFAULTS), [DOOR], "Entrance Door",
                           keep=[]), DOOR)
    assert door == [favorites._OWN_PART_WARNING]


def test_the_dry_run_falls_back_where_the_defaults_cannot_be_read():
    # Older Archicad: Tapir registers it and refuses it, so the fake's missing answer raises.
    p = Project(version=NEW)
    result = run(p, [DOOR], "Entrance Door")
    assert p.sent("GetFavoriteDefaults")
    assert result["favorite_settings"] == {"folder": "Doors/External",
                                           "library_part": "Entrance Door",
                                           "marker": "Door Marker"}


def test_the_dry_run_falls_back_when_the_defaults_miss_that_favourite():
    p = Project(version=NEW, defaults={})
    result = run(p, [DOOR], "Entrance Door")
    assert result["favorite_settings"]["marker"] == "Door Marker"
    assert "layer" not in result["favorite_settings"]


def test_the_generic_warnings_stay_without_the_defaults():
    wall = warnings_of(run(Project(version=NEW), [WALL], "Partition Wall", keep=[]), WALL)
    assert favorites._LAYER_WARNING in wall and favorites._ID_WARNING in wall


def test_to_defaults_dry_run():
    p = Project()
    result = run(p, None, "Partition Wall", to_defaults=True)
    assert result["dry_run"] is True and result["to_defaults"] is True
    assert result["tool"] == "Wall"
    assert not p.sent("ApplyFavoritesToElementDefaults")
    assert "error" in run(Project(), [WALL], "Partition Wall", to_defaults=True)


# The tool

async def _listed(mode):
    from fastmcp import Client

    from archicad_mcp.server import build_server
    async with Client(build_server(mode=mode)) as client:
        return {t.name: t for t in await client.list_tools()}


async def test_apply_favorites_registered():
    tool = (await _listed("full"))["apply_favorites"]
    assert tool.annotations.readOnlyHint is False
    assert tool.annotations.destructiveHint is True
    assert "apply_favorites" not in await _listed("verdicts")


def test_tool_needs_apply_command():
    from archicad_mcp.tapir_requirements import TOOL_COMMANDS
    assert TOOL_COMMANDS["apply_favorites"] == ("GetFavoritesByType",
                                                "ApplyFavoritesToElements",
                                                "GetDetailsOfElements")


def test_old_tapir_without_fields():
    """A Tapir before `fields` (1.5.9) refuses the parameter; reads retry without."""
    from multiconn_archicad.errors import TapirCommandError

    p = Project()
    full = p.core.tapir_responses["GetDetailsOfElements"]

    def old_details(params):
        if "fields" in params:
            raise TapirCommandError(message="additional property 'fields'", code=4002)
        return full(params)

    p.core.tapir_responses["GetDetailsOfElements"] = old_details
    result = run(p, [WALL], "Partition Wall", dry_run=False)
    assert result["applied"] == 1
    assert result["changed"][WALL]["details.height"] == {"current": 2.4, "new": 3}


def test_an_element_that_failed_after_the_favourite_went_on_is_read_and_restored():
    # Tapir 3.2.0 fails a stair Archicad moved to another story, before it writes back the
    # kept fields: the Element ID would stay the favourite's without a word.
    p = Project(version="3.2.0", moved={WALL: 1})
    result = run(p, [WALL], "Partition Wall", dry_run=False, keep=["id"])
    assert result["applied"] == 0
    assert "moved the stair" in result["failed"][0]["message"]
    assert p.elements[WALL]["id"] == "TEST-A" and result["restored"] == {"id": 1}
    changed = result["changed"][WALL]
    assert changed["story"] == {"current": 0, "new": 1}
    assert changed["details.height"] == {"current": 2.4, "new": 3}
    [note] = [n for n in result["notes"] if "under failed" in n]
    assert "may not have been applied" in note
    assert not any("were applied but are not read back" in n for n in result["notes"])


def test_an_element_the_favourite_never_reached_shows_no_change():
    p = Project(version="3.2.0", fail_apply={WALL: (-1, "no")})
    result = run(p, [WALL], "Partition Wall", dry_run=False, keep=["id"])
    assert result["applied"] == 0 and result["failed"][0]["message"] == "no"
    assert not {"changed", "restored", "not_restored", "unchanged"} & set(result)


def test_types_not_checked_live_get_a_general_warning():
    slab = {"type": "Slab", "id": "SL-1", "floorIndex": 0, "layerIndex": 33,
            "drawIndex": 7, "details": {"thickness": 0.2}}
    p = Project(elements={"5"*8 + "-0000-0000-0000-000000000005": slab})
    result = run(p, ["5"*8 + "-0000-0000-0000-000000000005"], "Ceiling")
    warnings = [w["warning"] for w in result["warnings"]]
    assert any("not checked live" in w and "commit reports" in w for w in warnings)


async def test_tool_keeps_id_by_default(monkeypatch):
    import json

    from fastmcp import Client

    import archicad_mcp.server as server_mod
    p = Project()
    monkeypatch.setattr(server_mod, "get_connection", lambda port: p.conn)
    async with Client(server_mod.build_server(mode="full")) as client:
        result = await client.call_tool("apply_favorites", {
            "guids": [WALL], "favorite": "Partition Wall"})
    assert json.loads(result.content[0].text)["keep"] == ["id"]


# The commit

def test_commit_reports_changes():
    p = Project()
    result = run(p, [WALL], "Partition Wall", dry_run=False, keep=[])
    assert result["dry_run"] is False
    assert result["applied"] == 1
    changed = result["changed"][WALL]
    assert changed["id"] == {"current": "TEST-A", "new": "SW - 001"}
    assert changed["layer"] == {"current": "Shell - General", "new": "Structural - Bearing"}
    assert changed["details.height"] == {"current": 2.4, "new": 3}
    assert changed["details.relativeTopStory"] == {"current": 0, "new": 1}
    assert changed["details.compositeId"] == {"current": None, "new": "Partition 100"}
    assert changed["details.buildingMaterialId"] == {"current": "Concrete", "new": None}
    assert "details.begCoordinate.x" not in changed
    sent = p.sent("ApplyFavoritesToElements")[0]
    assert sent == {"favoritesToApply": [{"elementId": {"guid": WALL},
                                          "favorite": "Partition Wall"}],
                    "applySettings": True, "applyClassifications": True,
                    "applyCategories": True, "applyProperties": True}


def test_keep_id_restores():
    p = Project()
    result = run(p, [WALL], "Partition Wall", dry_run=False)
    written = p.sent("API.SetPropertyValuesOfElements")[0]["elementPropertyValues"]
    assert written == [{"elementId": {"guid": WALL}, "propertyId": ELEMENT_ID_PROPERTY,
                        "propertyValue": {"type": "string", "status": "normal",
                                          "value": "TEST-A"}}]
    assert result["restored"] == {"id": 1}
    assert "id" not in result["changed"][WALL]
    assert p.elements[WALL]["id"] == "TEST-A"


def test_keep_empty_id():
    elements = {WALL: dict(copy.deepcopy(WALL_DETAILS), id="")}
    p = Project(elements=elements)
    run(p, [WALL], "Partition Wall", dry_run=False)
    written = p.sent("API.SetPropertyValuesOfElements")[0]["elementPropertyValues"]
    assert written[0]["propertyValue"]["value"] == ""
    assert p.elements[WALL]["id"] == ""


def test_keep_layer_restores():
    p = Project()
    result = run(p, [WALL], "Partition Wall", dry_run=False, keep=["id", "layer"])
    assert p.sent("SetDetailsOfElements")[0] == {"elementsWithDetails": [
        {"elementId": {"guid": WALL}, "details": {"layerIndex": 54}}]}
    assert result["restored"] == {"id": 1, "layer": 1}
    assert "layer" not in result["changed"][WALL]


def test_nothing_to_restore_sends_nothing():
    p = Project()
    run(p, [DOOR], "Internal Door", dry_run=False, keep=["id", "layer"])
    assert not p.sent("API.SetPropertyValuesOfElements")
    assert not p.sent("SetDetailsOfElements")


def test_a_failed_read_after_the_apply_keeps_the_report():
    """The apply landed but Archicad stopped answering: the caller still learns
    what was sent and each element's own ID and layer, to write them back."""
    from multiconn_archicad.errors import TapirCommandError

    p = Project()
    full = p.core.tapir_responses["GetDetailsOfElements"]

    def details(params):
        if p.sent("ApplyFavoritesToElements"):
            raise TapirCommandError(message="Invalid program status", code=4001)
        return full(params)

    p.core.tapir_responses["GetDetailsOfElements"] = details
    result = run(p, [WALL], "Partition Wall", dry_run=False)
    assert result["stopped"]["code"] == 4001
    assert result["unconfirmed"] == [WALL]
    assert result["before"] == {WALL: {"id": "TEST-A", "layer": "Shell - General"}}


def test_unchanged_reported():
    result = run(Project(), [DOOR], "Internal Door", dry_run=False)
    assert result["unchanged"] == [DOOR]
    assert result["applied"] == 1
    assert DOOR not in result.get("changed", {})


def test_failures_grouped():
    p = Project(fail_apply={
        WALL: (-2130312311, "Failed to apply favorite to element")})
    result = run(p, [WALL], "Partition Wall", dry_run=False)
    assert result["applied"] == 0
    failure = result["failed"][0]
    assert failure["code"] == -2130312311 and failure["count"] == 1
    assert "#812" in failure["message"]
    assert not p.sent("API.SetPropertyValuesOfElements")


def test_not_read_back_note():
    result = run(Project(), [DOOR], "Entrance Door", dry_run=False)
    assert any("not read back" in n for n in result["notes"])
    quiet = run(Project(), [DOOR], "Entrance Door", dry_run=False,
                classifications=False, categories=False, properties=False)
    assert "notes" not in quiet


def test_to_defaults_commit():
    p = Project()
    result = run(p, None, "Partition Wall", dry_run=False, to_defaults=True)
    assert p.sent("ApplyFavoritesToElementDefaults") == [{"favorites": ["Partition Wall"]}]
    assert result["applied"] is True and result["tool"] == "Wall"


def test_on_tapir_1_8_0_a_door_keeps_its_own_part_id_and_layer():
    # Live 03.11.2026 (AC 29, Tapir 1.8.0): a Door given Entrance Door and a
    # Window given Fixed 3 Pane Window took the width and kept their own part.
    door = warnings_of(run(Project(version="1.8.0"), [DOOR], "Entrance Door", keep=[]), DOOR)
    assert door == [favorites._OWN_PART_WARNING]
    assert "keeps its own library part" in door[0] and "ChangeLibraryPartOfElements" in door[0]
    old = warnings_of(run(Project(version="1.7.3"), [DOOR], "Entrance Door", keep=[]), DOOR)
    assert any("library part" in w and "takes" in w for w in old)
    assert favorites._LAYER_WARNING in old
