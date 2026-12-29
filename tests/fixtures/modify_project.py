"""A fake Archicad + Tapir for the modify_elements tests.

Element details, layers, stories and the group answers are the ones recorded
on MCP-Test (tests/fixtures/modify_elements), plus schema-derived details for
the types MCP-Test does not have. Editability follows the rules core.editability
reads: Archicad changes only elements of the active window's database, and
FilterElements IsEditable is false for a hidden layer, an unreserved Teamwork
element and whatever `not_editable` names (hotlinks, locked layers).
"""
from __future__ import annotations

import copy

from multiconn_archicad.errors import TapirCommandError

from archicad_mcp.connection import ArchicadConnection
from archicad_mcp.gateway.registry import build_registry
from tests.conftest import FakeCore
from tests.fixtures import api_replays
from tests.fixtures.modify_elements import all_details, layers_answer, load

BAD_ID = -2130313115

# The top-level array of each Modify command, as the bundled definitions name it.
LIST_KEYS = {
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
    "ModifyCurtainWallPanels": "panelsWithDetails",
    "ModifyCurtainWallClasses": "curtainWallsWithClasses",
    "ModifyCurtainWalls": "curtainWallsWithDetails",
}
# The key an item names its element by, where it is not elementId.
ID_KEYS = {"ModifyCurtainWallPanels": "panelId"}


class ModifyProject:
    def __init__(self, window: str = "FloorPlan", version: str = "1.7.1",
                 tapir: bool = True):
        self.elements: dict[str, dict] = all_details()
        self.window = window
        self.version = version
        self.tapir = tapir
        self.not_editable: set[str] = set()
        self.hidden: set[str] = set()
        self.teamwork = False
        self.mine: set[str] | None = None
        self.locked_property: set[str] = set()
        self.locked_layers: set[int] = set()
        self.groups: dict[str, str] = {}
        self.suspend = False
        self.suspend_history: list[bool] = []
        self.missing_commands: set[str] = set()
        # Write behaviour.
        self.ignore_draw: set[str] = set()          # draw order steps that do nothing
        self.fail_setdetails: dict[str, dict] = {}  # GUID -> error
        self.fail: dict[tuple[str, str], dict] = {}  # (command, GUID) -> error
        self.partial: set[str] = set()              # applied, then answered failure
        self.raise_on: set[str] = set()             # commands that raise
        self.raise_after: set[str] = set()          # commands that act, then raise
        self.mate_changes: dict[str, dict] = {}     # group mate -> entry keys a Modify sets
        self.dead_after: str | None = None          # this command, and every call after it, raises
        self._dead = False
        self.suspend_fail: set[bool] = set()        # SetSuspendGroupsMode answers failure for these
        # SetGDLParametersOfElements (a placement's leaves): every write sent, and the
        # error it answers each element with when set.
        self.parameter_writes: list[dict] = []
        self.parameter_error: dict | None = None
        # ModifyCurtainWallClasses: (GUID, list, classIndex) of the classes whose change
        # Archicad answers success for and does not keep.
        self.unkept_classes: set[tuple[str, str, int]] = set()
        # The loaded library parts: index -> (document name, file name).
        self.library: dict[int, tuple[str, str]] = {
            11: ("Built-in CW Panel", "Built-in CW Panel.gsm"),
            12: ("Curtain Wall Panel - Door", "CW Panel Door 29.gsm")}
        # Elements FilterElements IsEditable passes but the details read does not
        # find: floor-plan labels seen from a Layout (28.09.2026). Seen from the
        # floor plan, layout Drawings and section-only Objects are found by the
        # details read too (19.10.2026), so that case is not this one.
        self.other_database: set[str] = set()
        # Elements of another view's database seen from the floor plan: IsEditable
        # passes them and the details read finds them, but Tapir GetAllElements of
        # the active database does not list them (write test on MCP-Test,
        # 19.10.2026, where MoveElements answered success and moved nothing).
        self.elsewhere: set[str] = set()
        # GetHierarchicalElementOwners: element -> its root owner (a ChildElement);
        # every other element is answered as a SingleElement owning itself.
        self.owners: dict[str, str] = {"PANEL-1": "CW-1", "PANEL-0": "CW-1",
                                       "PANEL-C": "CW-1"}
        self.stories = load("stories.json")
        self.attributes: dict[str, list[dict]] = {
            "Composite": [
                {"index": 1, "name": "Generic", "guid": "A8836EE9-5C72-492B-A7F6-30EFED26B3EE"},
                {"index": 5, "name": "Slab 250", "guid": "C0000000-0000-0000-0000-000000000250"}],
            "Surface": [
                {"index": 7, "name": "Paint - White", "guid": "5A000000-0000-0000-0000-000000000007"},
                {"index": 12, "name": "Glass - Blue", "guid": "5A000000-0000-0000-0000-000000000012"}],
            "Line": [
                {"index": 1, "name": "Solid Line", "guid": "28A7C677-9234-418F-9E4D-D10C22581DF6"},
                {"index": 4, "name": "Dashed", "guid": "11111111-0000-0000-0000-000000000004"}],
            "BuildingMaterial": [{"index": 2, "name": "Concrete", "guid": "B0000000-0000-0000-0000-0000000C0C0E"}],
            "Fill": [{"index": 3, "name": "Background", "guid": "1D87AE9A-3C74-4A1A-BE7C-56B7651F0F3C"}],
            "Profile": [],
        }
        self.core: FakeCore | None = None

    # ---------- helpers for tests ----------

    def attribute_guid(self, attribute_type: str, name: str) -> str:
        [guid] = [a["guid"] for a in self.attributes[attribute_type] if a["name"] == name]
        return guid

    def sent(self, command: str) -> list[dict]:
        return [params for name, params in self.core.calls if name == command]

    def command_names(self) -> list[str]:
        return [name for name, _ in self.core.calls]

    def set_part(self, guid: str, name: str, part_guid: str) -> None:
        """Make the element an instance of the library part `name`, whose main GUID is
        `part_guid`: libPart as GetDetailsOfElements reports it (Tapir 1.7.2 gives both
        unIDs as main GUIDs, in the form GetAvailableLibraryParts lists them)."""
        self.elements[guid]["details"]["libPart"] = {
            "name": name, "parentUnID": {"guid": "F938E33A-329D-4A36-BE3E-85E126820996"},
            "ownUnID": {"guid": part_guid}}

    # ---------- state rules ----------

    def _in_database(self, guid: str) -> bool:
        return (self.window == "FloorPlan" and guid in self.elements
                and guid not in self.other_database)

    def _mine(self, guid: str) -> bool:
        return not self.teamwork or self.mine is None or guid in self.mine

    def _editable(self, guid: str) -> bool:
        if guid in self.other_database:
            return True
        return (self._in_database(guid) and guid not in self.not_editable
                and guid not in self.hidden and self._mine(guid))

    # ---------- read handlers ----------

    def filter_elements(self, p):
        tests = {"IsEditable": self._editable,
                 "IsVisibleByLayer": lambda g: self._in_database(g) and g not in self.hidden,
                 "InMyWorkspace": lambda g: self._in_database(g) and self._mine(g)}
        [name] = p["filters"]
        return {"elements": [e for e in p["elements"] if tests[name](e["elementId"]["guid"])]}

    def details(self, p):
        fields = p.get("fields")
        out = []
        for e in p["elements"]:
            guid = e["elementId"]["guid"]
            if not self._in_database(guid):
                out.append({"error": {"code": BAD_ID,
                                      "message": "Failed to get the details of element"}})
                continue
            entry = copy.deepcopy(self.elements[guid])
            if fields is not None:
                entry = {k: v for k, v in entry.items() if k in fields}
            out.append(entry)
        return {"detailsOfElements": out}

    def attributes_by_type(self, p):
        kind = p["attributeType"]
        if kind == "Layer":
            return load("layers_by_type.json")
        return {"attributes": [{"attributeId": {"guid": a["guid"]}, "index": a["index"],
                                "name": a["name"]} for a in self.attributes.get(kind, [])]}

    def groups_of(self, p):
        return {"groupGuids": [
            {"groupId": {"guid": self.groups[e["elementId"]["guid"]]}}
            if e["elementId"]["guid"] in self.groups
            else copy.deepcopy(load("groups.json")["ungrouped"])
            for e in p["elements"]]}

    def elements_of_groups(self, p):
        return {"elementsOfGroups": [
            {"elements": [{"elementId": {"guid": g}} for g, group in self.groups.items()
                          if group == item["groupId"]["guid"]]}
            for item in p["groups"]]}

    def hierarchical_owners(self, p):
        out = []
        for e in p["elements"]:
            guid = e["elementId"]["guid"]
            if guid in self.owners:
                out.append({"ownerElementId": {"guid": self.owners[guid]},
                            "hierarchicalElementType": "ChildElement"})
            else:
                out.append({"ownerElementId": {"guid": guid},
                            "hierarchicalElementType": "SingleElement"})
        return {"owners": out}

    def command_available(self, p):
        name = p["addOnCommandId"]["commandName"]
        return {"available": self.tapir and name not in self.missing_commands}

    def property_ids(self, p):
        return {"properties": [{"propertyId": {"guid": "pid-" + (q.get("nonLocalizedName") or "")}}
                               for q in p["properties"]]}

    def property_values(self, p):
        return {"propertyValuesForElements": [
            {"propertyValues": [{"propertyValue": {
                "type": "boolean", "status": "normal",
                "value": e["elementId"]["guid"] in self.locked_property}}
                for _ in p["properties"]]}
            for e in p["elements"]]}

    def _tapir_handlers(self) -> dict:
        return {
            "GetAddOnVersion": lambda p: {"version": self.version},
            "GetDetailsOfElements": self.details,
            "GetAllElements": lambda p: {"elements": [
                {"elementId": {"guid": g}} for g in self.elements
                if self._in_database(g) and g not in self.elsewhere]},
            "FilterElements": self.filter_elements,
            "GetCurrentWindowType": lambda p: {"currentWindowType": self.window},
            "GetProjectInfo": lambda p: {**api_replays.TAPIR["GetProjectInfo"],
                                         "isTeamwork": self.teamwork},
            "GetStories": lambda p: copy.deepcopy(self.stories),
            "GetAttributesByType": self.attributes_by_type,
            "GetLayers": layers_answer(locked=self.locked_layers),
            "GetGroupsOfElements": self.groups_of,
            "GetElementsOfGroups": self.elements_of_groups,
            "GetSuspendGroupsMode": lambda p: {"suspendGroups": self.suspend},
            "GetHierarchicalElementOwners": self.hierarchical_owners,
            "GetAvailableLibraryParts": self.library_parts,
        }

    def connect(self) -> ArchicadConnection:
        official = dict(api_replays.OFFICIAL)
        official.update({
            "API.IsAddOnCommandAvailable": self.command_available,
            "API.GetPropertyIds": self.property_ids,
            "API.GetPropertyValuesOfElements": self.property_values,
        })
        tapir = dict(api_replays.TAPIR)
        tapir.update(self._tapir_handlers())
        tapir.update(self._write_handlers())
        official = {name: self._mortal(name, h) for name, h in official.items()}
        tapir = {name: self._mortal(name, h) for name, h in tapir.items()}
        self.core = FakeCore(official=official, tapir=tapir)
        return ArchicadConnection(19723, core=self.core)

    def _mortal(self, name: str, handler):
        """The handler, raising once the connection has died (dead_after)."""
        def call(p):
            if name == self.dead_after:
                self._dead = True
            if self._dead:
                raise TapirCommandError(message="Invalid program status (ongoing user input)",
                                        code=4001)
            return handler(p) if callable(handler) else handler
        return call

    # ---------- write handlers ----------

    def _raise_if(self, command: str, after: bool = False) -> None:
        if command in (self.raise_after if after else self.raise_on):
            raise TapirCommandError(message=f"{command} timed out", code=None)

    def _level(self, index) -> float:
        return {s["index"]: float(s["level"]) for s in self.stories["stories"]}.get(index, 0.0)

    def _shift_absolute(self, entry: dict, dz: float) -> None:
        details = entry.get("details", {})
        if "zCoordinate" in details:
            details["zCoordinate"] += dz
        origin = details.get("origin")
        if isinstance(origin, dict) and "z" in origin:
            origin["z"] += dz

    def set_details(self, p):
        self._raise_if("SetDetailsOfElements")
        items = p["elementsWithDetails"]

        def needs_host(item):
            # Tapir's pre-scan (ElementCommands.cpp): doors, windows and
            # skylights without a draw order of 1 to 7 run first.
            entry = self.elements.get(item["elementId"]["guid"], {})
            order = item["details"].get("drawIndex", -1)
            return entry.get("type") in ("Door", "Window", "Skylight") and not 0 < order <= 7

        ordered = [i for i in items if needs_host(i)] + [i for i in items if not needs_host(i)]
        results = []
        for item in ordered:
            guid = item["elementId"]["guid"]
            if guid in self.fail_setdetails:
                results.append({"success": False, "error": self.fail_setdetails[guid]})
                continue
            entry, details = self.elements[guid], item["details"]
            if "floorIndex" in details:
                # Keeps the height above the story, so it moves with the story.
                shift = self._level(details["floorIndex"]) - self._level(entry["floorIndex"])
                if entry["type"] == "Railing" and tuple(
                        map(int, self.version.split("."))) < (3, 2, 0):
                    shift *= 2        # its bottomOffset moved as well (Tapir #4518)
                entry["floorIndex"] = details["floorIndex"]
                self._shift_absolute(entry, shift)
            if "layerIndex" in details:
                entry["layerIndex"] = details["layerIndex"]
            if "id" in details:                  # Tapir 1.7.3 (#906)
                entry["id"] = details["id"]
            if "drawIndex" in details and guid not in self.ignore_draw:
                entry["drawIndex"] = details["drawIndex"] or entry["drawIndex"]
            results.append({"success": True})
        return {"executionResults": results}

    # Where a written field shows in the details, where the name differs.
    _WRITE_KEYS = {("ModifyWalls", "thickness"): "begThickness",
                   ("ModifyObjects", "coordinates"): "origin",
                   ("ModifyLamps", "coordinates"): "origin",
                   ("ModifySections", "id"): "idStr",
                   ("ModifyDetailMarkers", "id"): "detailIdStr",
                   ("ModifyDetailMarkers", "name"): "detailName"}

    def _apply(self, command: str, guid: str, fields: dict) -> None:
        details = self.elements[guid]["details"]
        for name, value in fields.items():
            details[self._WRITE_KEYS.get((command, name), name)] = copy.deepcopy(value)
        group = self.groups.get(guid)
        for mate, patch in self.mate_changes.items():
            if mate != guid and self.groups.get(mate) == group:
                self.elements[mate].update(copy.deepcopy(patch))

    def modify(self, command: str, list_key: str):
        id_key = ID_KEYS.get(command, "elementId")

        def handler(p):
            self._raise_if(command)
            results = []
            for item in p[list_key]:
                guid = item[id_key]["guid"]
                fields = item.get("meshData") if "meshData" in item else \
                    {k: v for k, v in item.items() if k != id_key}
                if (command, guid) in self.fail:
                    results.append({"success": False, "error": self.fail[(command, guid)]})
                    continue
                self._apply(command, guid, fields)
                if guid in self.partial:
                    results.append({"success": False,
                                    "error": {"code": 2, "message": "second step failed"}})
                else:
                    results.append({"success": True})
            return {"executionResults": results}
        return handler

    def modify_pictures(self, p):
        """ModifyPictures as Archicad answers it (live 01.12.2026, Tapir 2.0.2): it cannot
        change a picture in place, so every item it takes is replaced by a new picture
        under a new GUID, the old GUID no longer reads, and the answer is `elements`, one
        elementId or error per item."""
        self._raise_if("ModifyPictures")
        out = []
        for item in p["picturesWithDetails"]:
            guid = item["elementId"]["guid"]
            if ("ModifyPictures", guid) in self.fail:
                out.append({"error": self.fail[("ModifyPictures", guid)]})
                continue
            self._apply("ModifyPictures", guid,
                        {k: v for k, v in item.items() if k != "elementId"})
            new = f"{guid}-NEW"
            self.elements[new] = self.elements.pop(guid)
            out.append({"elementId": {"guid": new}})
        self._raise_if("ModifyPictures", after=True)
        return {"elements": out}

    def modify_classes(self, p):
        """ModifyCurtainWallClasses as its definition describes it (Tapir 2.2.0): each item
        picks a class of the curtain wall by classIndex or className, and only the given
        fields change (a frameContour key by key). From 3.2.0 a panel class takes a panel
        type and a library part, read back as hasLibraryPart and the part's document name,
        and addPanelClasses adds copies numbered after the existing classes. Every item is
        checked before any is written (ApplyCurtainWallPanelClassFields), so one that is
        refused fails the curtain wall's whole change."""
        self._raise_if("ModifyCurtainWallClasses")
        results = []
        for item in p["curtainWallsWithClasses"]:
            guid = item["elementId"]["guid"]
            if ("ModifyCurtainWallClasses", guid) in self.fail:
                results.append({"success": False,
                                "error": self.fail[("ModifyCurtainWallClasses", guid)]})
                continue
            refused = next((r for name in ("panelClasses", "addPanelClasses")
                            for r in map(self._class_refusal, item.get(name, [])) if r), None)
            if refused is not None:
                results.append({"success": False, "error": {"code": 3, "message": refused}})
                continue
            details = self.elements[guid]["details"]
            for name in ("frameClasses", "panelClasses"):
                for change in item.get(name, []):
                    [kept] = [c for c in details[name]
                              if c["classIndex"] == change.get("classIndex", c["classIndex"])
                              and c["className"] == change.get("className", c["className"])]
                    if (guid, name, kept["classIndex"]) in self.unkept_classes:
                        continue
                    for key, value in change.items():
                        if key == "frameContour":
                            kept[key].update(value)
                        elif key not in ("classIndex", "className"):
                            self._set_class_field(kept, key, value)
            added = []
            for new in item.get("addPanelClasses", []):
                index = len(details["panelClasses"]) + 1
                if (guid, "addPanelClasses", index) in self.unkept_classes:
                    continue
                source = details["panelClasses"][new.get("copyOfClassIndex", 1) - 1]
                made = {**copy.deepcopy(source), "classIndex": index,
                        "className": new["newClassName"]}
                for key, value in new.items():
                    if key not in ("newClassName", "copyOfClassIndex", "copyOfClassName"):
                        self._set_class_field(made, key, value)
                details["panelClasses"].append(made)
                added.append({"classIndex": index, "className": made["className"]})
            results.append({"success": True, **({"addedPanelClasses": added} if added else {})})
        self._raise_if("ModifyCurtainWallClasses", after=True)
        return {"executionResults": results}

    def library_parts(self, p):
        self._raise_if("GetAvailableLibraryParts")
        return {"skippedCount": 0, "libraryParts": [
            {"index": n, "documentName": document, "fileName": file, "typeId": "Object",
             "guid": f"lib-{n}"} for n, (document, file) in self.library.items()]}

    def _library_index(self, name: str) -> int | None:
        """FindLibPartIndexByFileOrDocumentName: the exact file or document name, with or
        without .gsm."""
        wanted = {name, name if name.endswith(".gsm") else f"{name}.gsm"}
        return next((n for n, names in sorted(self.library.items()) if wanted & set(names)), None)

    def _class_refusal(self, item: dict) -> str | None:
        name, index = item.get("libraryPartName"), item.get("libraryPartIndex")
        if name is not None and index is not None:
            return "give libraryPartName or libraryPartIndex, not both."
        if item.get("panelType") == "Generic" and (name is not None or index is not None):
            return "a Generic panel class takes no library part."
        if name is not None and self._library_index(name) is None:
            return f"no loaded library part is named '{name}'."
        if index is not None and index not in self.library:
            return f"libraryPartIndex {index} is not a loaded library part."
        if len(item.get("newClassName", "")) >= 255:
            return "newClassName is longer than 254 characters."
        return None

    def _set_class_field(self, kept: dict, key: str, value) -> None:
        if key == "panelType":
            kept["hasLibraryPart"] = value == "LibraryPart"
            if value == "Generic":
                kept.pop("libraryPartIndex", None)
                kept.pop("libraryPartName", None)
        elif key in ("libraryPartName", "libraryPartIndex"):
            index = self._library_index(value) if key == "libraryPartName" else value
            kept.update(hasLibraryPart=True, libraryPartIndex=index,
                        libraryPartName=self.library[index][0])
        else:
            kept[key] = copy.deepcopy(value)

    def move(self, p):
        self._raise_if("MoveElements")
        results = []
        for item in p["elementsWithMoveVectors"]:
            guid = item["elementId"]["guid"]
            if ("MoveElements", guid) in self.fail:
                results.append({"success": False, "error": self.fail[("MoveElements", guid)]})
                continue
            self._shift_absolute(self.elements[guid], item["moveVector"]["z"])
            results.append({"success": True})
        return {"executionResults": results}

    def set_suspend(self, p):
        # Tapir answers a refusal as executionResult success false, without
        # raising (ElementGroupingCommands.cpp).
        self._raise_if("SetSuspendGroupsMode")
        if p["suspendGroups"] in self.suspend_fail:
            return {"executionResult": {"success": False,
                                        "error": {"code": 3, "message": "not now"}}}
        self.suspend = p["suspendGroups"]
        self.suspend_history.append(self.suspend)
        return {"executionResult": {"success": True}}

    def set_parameters(self, p):
        self._raise_if("SetGDLParametersOfElements")
        self.parameter_writes.append(copy.deepcopy(p))
        entries = p["elementsWithGDLParameters"]
        if self.parameter_error is not None:
            return {"executionResults": [{"success": False, "error": self.parameter_error}
                                         for _ in entries]}
        return {"executionResults": [{"success": True} for _ in entries]}

    def execute_commands(self, p):
        """ExecuteCommands as Tapir 2.2.0 answers it (live 07.12.2026, MCP-Test): the
        commands run in order, as one undo step, through the handlers they reach on their
        own (not recorded as calls of their own). The first that fails (an execution result
        with success false, or an `elements` item with an error) stops the batch, Archicad
        rolls back everything the batch did, and the answers up to and including the
        failing one come back with `failure`. A command the schema's enum does not list is
        refused before anything runs, with rolledBack false."""
        self._raise_if("ExecuteCommands")
        schema = build_registry()["ExecuteCommands"].input_schema
        runnable = schema["properties"]["commands"]["items"]["properties"]["command"]["enum"]
        for index, item in enumerate(p["commands"]):
            if item["command"] not in runnable:
                return {"success": False, "results": [], "rolledBack": False, "failure": {
                    "commandIndex": index, "command": item["command"],
                    "message": f"'{item['command']}' cannot run in a batch"}}
        before = copy.deepcopy(self.elements), self.suspend
        results = []
        for index, item in enumerate(p["commands"]):
            command = item["command"]
            answer = self.core.tapir_responses[command](item.get("parameters"))
            results.append({"command": command, "response": answer})
            errors = [r.get("error") or {} for r in answer.get("executionResults", [])
                      if not r.get("success")]
            errors += [e["error"] for e in answer.get("elements", []) if "error" in e]
            if errors:
                self.elements, self.suspend = before
                return {"success": False, "results": results, "rolledBack": True, "failure": {
                    "commandIndex": index, "command": command,
                    "message": f"'{command}' failed ({errors[0].get('message')}), so Archicad "
                               "rolled back everything the batch did."}}
        self._raise_if("ExecuteCommands", after=True)
        return {"success": True, "results": results}

    def _write_handlers(self) -> dict:
        handlers = {"SetDetailsOfElements": self.set_details, "MoveElements": self.move,
                    "SetSuspendGroupsMode": self.set_suspend,
                    "SetGDLParametersOfElements": self.set_parameters,
                    "ExecuteCommands": self.execute_commands}
        for command, list_key in LIST_KEYS.items():
            handlers[command] = self.modify(command, list_key)
        handlers["ModifyPictures"] = self.modify_pictures
        handlers["ModifyCurtainWallClasses"] = self.modify_classes
        return handlers


