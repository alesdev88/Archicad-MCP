"""delete_elements / move_elements against a project with more than one database.

Verified live 28.09.2026 (AC 29/5101, Tapir 1.5.10, a Teamwork project): with a
Layout window active, DeleteElements on 12 reserved floor-plan labels answered
success and deleted nothing, and the tool reported {"deleted": 12}. Archicad
changes only elements in the database of the active window; FilterElements
IsEditable had said 0 of 12 beforehand. With the floor plan active the same
call deleted them.

The fake below behaves that way: every Tapir element command acts on the
active window's database only, and DeleteElements answers success whatever it
did. The official GetTypesOfElements answers 7203 "Element not supported" for
a label, as it did live for every label on 28.09.2026, so it cannot say
whether one exists; Tapir GetDetailsOfElements can.

From the floor plan the reads reach every database. Live on MCP-Test,
19.10.2026: IsEditable passed layout and section Texts, GetDetailsOfElements
found them, MoveElements answered success for them and moved nothing, and
DeleteElements left them. GetAllElements listed only the floor plan's. The fake
does the same; from any other window it sees only the active database.

Why a locked element is locked comes from reads IsEditable does not make: the
details' hotlinkId and layerIndex, the layer table (recorded on MCP-Test) and
the built-in property General_Locked.
"""
import pytest
from multiconn_archicad.errors import StandardAPIError

from archicad_mcp.connection import ArchicadConnection
from archicad_mcp.core.editability import (
    ELEMENT_LOCK_REASON,
    HOTLINK_REASON,
    layer_locked_reason,
)
from archicad_mcp.core.mutate import delete_elements, move_elements
from tests.conftest import FakeCore
from tests.fixtures import api_replays
from tests.fixtures.modify_elements import layers_answer, load

BAD_ID = -2130313112
LAYER = 33          # "Structural - Bearing" in the recorded layer list
LOCKED_LAYER = 2    # "Interior - Partition", locked in this fake


class Project:
    def __init__(self, floor_plan=(), layout=(), section=(), window="FloorPlan",
                 locked=(), teamwork=False, mine=None, hidden=(),
                 details_take_fields=True, hotlinked=(), on_locked_layer=(),
                 element_locked=(), sub_objects=(), containing=False):
        self.databases = {"FloorPlan": set(floor_plan), "Layout": set(layout),
                          "Section": set(section)}
        self.window = window
        # Zone stamps, stair parts: Tapir 1.7.3 GetAllElements leaves them out
        # unless the IncludeSubElemObjects filter is given (#1471).
        self.sub_objects = set(sub_objects)
        self.containing = containing                 # Tapir 1.7.3 GetContainingDatabases
        self.hotlinked = set(hotlinked)              # inside a hotlinked module
        self.on_locked_layer = set(on_locked_layer)
        self.element_locked = set(element_locked)    # Edit > Locking
        # Not editable: for a reason the reads can name, or (`locked`) not.
        self.locked = set(locked).union(hotlinked, on_locked_layer, element_locked)
        self.hidden = set(hidden)          # on a layer hidden in the active view
        self.details_take_fields = details_take_fields  # Tapir 1.5.9+
        self.teamwork = teamwork
        self.mine = set(mine) if mine is not None else self.everywhere()
        self.survivors: set[str] = set()   # reported deleted, still there
        # Deleted with their host, and named in deletedDependentElements (Tapir 2.1.0).
        self.dependents: dict[str, list[str]] = {}
        self.delete_result = {"success": True}
        self.delete_raises = None
        self.move_errors: dict[str, dict] = {}
        self.move_results = None           # override the executionResults list
        self.moved: list[str] = []

    @property
    def active(self) -> set[str]:
        return self.databases[self.window]

    def everywhere(self) -> set[str]:
        return set().union(*self.databases.values())

    def _editable(self, guid):
        return (guid in self.reach() and guid not in self.locked
                and guid not in self.hidden
                and (not self.teamwork or guid in self.mine))

    def filter_elements(self, p):
        tests = {"IsEditable": self._editable,
                 "IsVisibleByLayer": lambda g: g in self.active and g not in self.hidden,
                 "InMyWorkspace": lambda g: g in self.active and g in self.mine}
        [name] = p["filters"]
        return {"elements": [e for e in p["elements"]
                             if tests[name](e["elementId"]["guid"])]}

    def listing(self, p):
        listed = self.active if "IncludeSubElemObjects" in (p or {}).get("filters", []) \
            else self.active - self.sub_objects
        return {"elements": [{"elementId": {"guid": g}} for g in sorted(listed)]}

    def containing_databases(self, p):
        out = []
        for e in p["elements"]:
            guid = e["elementId"]["guid"]
            kind = next((k for k, members in self.databases.items() if guid in members), None)
            out.append({"databaseId": {"guid": f"db-{kind}"}, "windowType": kind, "name": ""}
                       if kind else {"error": {"code": -1, "message": "not found"}})
        return {"databases": out}

    def types(self, p):
        return {"typesOfElements": [
            {"error": {"code": 7203, "message": "Element not supported"}}
            for _ in p["elements"]]}

    def reach(self) -> set[str]:
        """What the reads find: from the floor plan, every database."""
        return self.everywhere() if self.window == "FloorPlan" else self.active

    def _detail(self, guid, fields):
        item = {"type": "Label", "floorIndex": 0,
                "layerIndex": LOCKED_LAYER if guid in self.on_locked_layer else LAYER}
        if guid in self.hotlinked:
            item["hotlinkId"] = {"guid": "HOTLINK-1"}
        return item if fields is None else {k: v for k, v in item.items() if k in fields}

    def details(self, p):
        if "fields" in p and not self.details_take_fields:
            raise StandardAPIError(message="Invalid parameters", code=None)
        return {"detailsOfElements": [
            self._detail(e["elementId"]["guid"], p.get("fields"))
            if e["elementId"]["guid"] in self.reach()
            else {"error": {"code": BAD_ID,
                            "message": "Failed to get the details of element"}}
            for e in p["elements"]]}

    def property_values(self, p):
        return {"propertyValuesForElements": [
            {"propertyValues": [
                {"propertyValue": {"type": "boolean", "status": "normal",
                                   "value": e["elementId"]["guid"] in self.element_locked}}
                if prop["propertyId"]["guid"] == "pid-General_Locked"
                else {"error": {"code": 1, "message": "n/a"}}
                for prop in p["properties"]]}
            for e in p["elements"]]}

    def delete(self, p):
        gone = []
        for e in p["elements"]:
            guid = e["elementId"]["guid"]
            if guid not in self.survivors:
                self.active.discard(guid)
                for dependent in self.dependents.get(guid, ()):
                    self.active.discard(dependent)
                    gone.append(dependent)
        if self.delete_raises is not None:
            raise self.delete_raises
        if not gone:
            return self.delete_result
        return {**self.delete_result,
                "deletedDependentElements": [{"elementId": {"guid": g}} for g in gone]}

    def move(self, p):
        results = []
        for item in p["elementsWithMoveVectors"]:
            guid = item["elementId"]["guid"]
            if guid in self.move_errors:
                results.append({"success": False, "error": self.move_errors[guid]})
            elif guid not in self.active:
                results.append({"success": True})     # and nothing moves
            else:
                self.moved.append(guid)
                results.append({"success": True})
        return {"executionResults": self.move_results
                if self.move_results is not None else results}

    def connect(self) -> ArchicadConnection:
        official = dict(api_replays.OFFICIAL)
        official["API.GetTypesOfElements"] = self.types
        official["API.GetPropertyValuesOfElements"] = self.property_values
        tapir = dict(api_replays.TAPIR)
        tapir.update({
            "GetAllElements": self.listing,
            "GetAttributesByType": load("layers_by_type.json"),
            "GetLayers": layers_answer(locked={LOCKED_LAYER}),
            "FilterElements": self.filter_elements,
            "GetDetailsOfElements": self.details,
            "DeleteElements": self.delete,
            "MoveElements": self.move,
            "GetCurrentWindowType": lambda p: {"currentWindowType": self.window},
            **({"GetContainingDatabases": self.containing_databases} if self.containing else {}),
            "GetProjectInfo": {**api_replays.TAPIR["GetProjectInfo"],
                               "isTeamwork": self.teamwork},
        })
        self.core = FakeCore(official=official, tapir=tapir)
        return ArchicadConnection(19723, core=self.core)

    def sent(self, command: str) -> list[dict]:
        return [params for name, params in self.core.calls if name == command]


LABELS = [f"label-{i}" for i in range(12)]
VECTOR = {"x": 1.0, "y": 0.0, "z": 0.0}


def _only_group(result: dict, key: str) -> dict:
    [group] = result[key]
    return group


# ---------- delete ----------

def test_delete_from_a_layout_deletes_nothing_and_says_why():
    # The live case: reserved floor-plan labels, Layout window active.
    project = Project(floor_plan=LABELS, window="Layout", teamwork=True)
    out = delete_elements(project.connect(), LABELS, confirm=True)
    assert out["requested"] == 12
    assert out["deleted"] == 0
    group = _only_group(out, "not_deleted")
    assert group["count"] == 12 and group["guids"] == LABELS
    assert "Layout" in group["reason"] and "floor plan" in group["reason"]
    assert out["active_window"] == "Layout"
    assert project.sent("DeleteElements") == []
    assert project.databases["FloorPlan"] == set(LABELS)


def test_delete_with_the_floor_plan_active_reports_what_is_gone():
    project = Project(floor_plan=LABELS, teamwork=True)
    out = delete_elements(project.connect(), LABELS, confirm=True)
    assert out == {"requested": 12, "deleted": 12}
    assert project.databases["FloorPlan"] == set()


def test_delete_counts_only_elements_that_are_gone_afterwards():
    # Archicad answers success for the batch; the count must come from a read.
    project = Project(floor_plan=["a", "b", "c"])
    project.survivors = {"b"}
    out = delete_elements(project.connect(), ["a", "b", "c"], confirm=True)
    assert out["deleted"] == 2
    group = _only_group(out, "not_deleted")
    assert group["guids"] == ["b"]
    assert "still" in group["reason"]


def test_delete_passes_on_archicads_refusal():
    project = Project(floor_plan=["a", "b"])
    project.survivors = {"a", "b"}
    project.delete_result = {"success": False,
                             "error": {"code": 6001, "message": "denied"}}
    out = delete_elements(project.connect(), ["a", "b"], confirm=True)
    assert out["deleted"] == 0
    group = _only_group(out, "not_deleted")
    assert group["count"] == 2 and "denied" in group["reason"]


def test_delete_skips_an_unreserved_teamwork_element():
    project = Project(floor_plan=["a", "b"], teamwork=True, mine={"a"})
    out = delete_elements(project.connect(), ["a", "b"], confirm=True)
    assert out["deleted"] == 1
    group = _only_group(out, "not_deleted")
    assert group["guids"] == ["b"]
    assert "not reserved" in group["reason"] and "reserve_elements" in group["reason"]
    [params] = project.sent("DeleteElements")
    assert params == {"elements": [{"elementId": {"guid": "a"}}]}


def test_delete_skips_an_element_inside_a_hotlink():
    project = Project(floor_plan=["a", "b"], hotlinked={"b"})
    out = delete_elements(project.connect(), ["a", "b"], confirm=True)
    assert out["deleted"] == 1
    group = _only_group(out, "not_deleted")
    assert group["guids"] == ["b"] and group["reason"] == HOTLINK_REASON
    assert out["active_window"] == "FloorPlan"


def test_delete_names_an_element_on_a_hidden_layer():
    # Live 28.09.2026: labels on a layer the working view kept off were not
    # editable until the layer was turned on.
    project = Project(floor_plan=["a", "b"], hidden={"b"}, teamwork=True)
    out = delete_elements(project.connect(), ["a", "b"], confirm=True)
    assert out["deleted"] == 1
    group = _only_group(out, "not_deleted")
    assert group["guids"] == ["b"] and "hidden layer" in group["reason"]


def test_delete_works_with_a_tapir_that_predates_the_fields_filter():
    project = Project(floor_plan=["a", "b"], locked={"b"}, details_take_fields=False)
    out = delete_elements(project.connect(), ["a", "b"], confirm=True)
    assert out["deleted"] == 1
    assert "hotlinked module" in _only_group(out, "not_deleted")["reason"]


def test_delete_names_an_unknown_guid_as_not_found():
    project = Project(floor_plan=["a"])
    out = delete_elements(project.connect(), ["a", "nope"], confirm=True)
    assert out["deleted"] == 1
    group = _only_group(out, "not_deleted")
    assert group["guids"] == ["nope"] and "does not exist" in group["reason"]


def test_delete_counts_each_guid_once():
    project = Project(floor_plan=["a"])
    out = delete_elements(project.connect(), ["a", "a"], confirm=True)
    assert out == {"requested": 1, "deleted": 1}
    [params] = project.sent("DeleteElements")
    assert params == {"elements": [{"elementId": {"guid": "a"}}]}


def test_delete_names_what_archicad_deleted_with_the_elements():
    # Live on MCP-Test, 03.12.2026, Tapir 2.1.0: a wall deleted with its door answered
    # deletedDependentElements with the door, and the tool said only deleted: 1.
    project = Project(floor_plan=["wall", "door", "window"])
    project.dependents = {"wall": ["door", "window"]}
    out = delete_elements(project.connect(), ["wall"], confirm=True)
    assert out == {"requested": 1, "deleted": 1,
                   "also_deleted": {"count": 2, "guids": ["door", "window"]}}
    assert project.databases["FloorPlan"] == set()


def test_delete_caps_what_went_along():
    hosts = {"wall": [f"door-{i}" for i in range(60)]}
    project = Project(floor_plan=["wall", *hosts["wall"]])
    project.dependents = hosts
    out = delete_elements(project.connect(), ["wall"], confirm=True)
    assert out["also_deleted"]["count"] == 60
    assert out["also_deleted"]["guids"] == hosts["wall"][:50]
    assert out["also_deleted"]["not_shown"] == 10


def test_delete_ignores_a_dependent_entry_without_a_guid():
    project = Project(floor_plan=["wall"])
    project.delete_result = {"executionResults": [{"success": True}],
                             "deletedDependentElements": [{"elementId": {}}, "door"]}
    out = delete_elements(project.connect(), ["wall"], confirm=True)
    assert out == {"requested": 1, "deleted": 1}


def test_delete_lists_at_most_the_report_cap_per_reason():
    guids = [f"gone-{i}" for i in range(60)]
    out = delete_elements(Project().connect(), guids, confirm=True)
    group = _only_group(out, "not_deleted")
    assert group["count"] == 60
    assert group["guids"] == guids[:50] and group["not_shown"] == 10


def test_delete_passes_on_tapirs_per_element_refusal():
    # Tapir 1.7.1 answers DeleteElements per element; live on 19.10.2026 an
    # element it could not delete came back "Failed to delete the element."
    project = Project(floor_plan=["a", "b"])
    project.survivors = {"b"}
    project.delete_result = {"executionResults": [
        {"success": True},
        {"success": False, "error": {"code": -2130313215,
                                     "message": "Failed to delete the element."}}]}
    out = delete_elements(project.connect(), ["a", "b"], confirm=True)
    assert out["deleted"] == 1
    group = _only_group(out, "not_deleted")
    assert group["guids"] == ["b"]
    assert group["reason"] == "Archicad refused the deletion: Failed to delete the element."


def test_delete_still_reports_what_went_when_the_command_errors():
    # A transport error after Archicad acted: the read says what happened.
    project = Project(floor_plan=["a", "b"])
    project.delete_raises = StandardAPIError(message="timed out", code=None)
    out = delete_elements(project.connect(), ["a", "b"], confirm=True)
    assert out["deleted"] == 2
    assert out["stopped"] == {"code": None, "message": "timed out"}


def test_delete_refuses_without_confirm_and_touches_nothing():
    project = Project(floor_plan=["a"])
    out = delete_elements(project.connect(), ["a"])
    assert "confirm=true" in out["error"]
    assert project.core.calls == []


def test_delete_from_the_floor_plan_does_not_send_a_layout_text():
    # Live 19.10.2026: from the floor plan, IsEditable passed a layout Text
    # and DeleteElements left it, answering "Failed to delete the element."
    project = Project(floor_plan=["a"], layout=["text"])
    out = delete_elements(project.connect(), ["a", "text"], confirm=True)
    assert out["deleted"] == 1
    group = _only_group(out, "not_deleted")
    assert group["guids"] == ["text"]
    assert group["reason"].startswith("in another view's database")
    assert out["active_window"] == "FloorPlan"
    [params] = project.sent("DeleteElements")
    assert params == {"elements": [{"elementId": {"guid": "a"}}]}
    assert project.databases["Layout"] == {"text"}


# ---------- move ----------

def test_move_from_a_layout_moves_nothing_and_says_why():
    project = Project(floor_plan=["a", "b"], window="Layout")
    out = move_elements(project.connect(), ["a", "b"], VECTOR, confirm=True)
    assert out["requested"] == 2 and out["moved"] == 0
    group = _only_group(out, "not_moved")
    assert group["count"] == 2 and "Layout" in group["reason"]
    assert out["active_window"] == "Layout"
    assert project.sent("MoveElements") == []


def test_move_counts_archicads_per_element_results():
    project = Project(floor_plan=["a", "b"])
    project.move_errors = {"b": {"code": -2130313112, "message": "Failed to move"}}
    out = move_elements(project.connect(), ["a", "b"], VECTOR, confirm=True)
    assert out["moved"] == 1
    group = _only_group(out, "not_moved")
    assert group["guids"] == ["b"] and "Failed to move" in group["reason"]
    [params] = project.sent("MoveElements")
    assert params["elementsWithMoveVectors"] == [
        {"elementId": {"guid": "a"}, "moveVector": VECTOR},
        {"elementId": {"guid": "b"}, "moveVector": VECTOR}]


def test_move_does_not_count_an_element_archicad_gave_no_result_for():
    project = Project(floor_plan=["a", "b"])
    project.move_results = [{"success": True}]
    out = move_elements(project.connect(), ["a", "b"], VECTOR, confirm=True)
    assert out["moved"] == 1
    assert _only_group(out, "not_moved")["guids"] == ["b"]


def test_move_with_everything_editable():
    project = Project(floor_plan=["a", "b"])
    out = move_elements(project.connect(), ["a", "b", "a"], VECTOR, confirm=True)
    assert out == {"requested": 2, "moved": 2}
    assert project.moved == ["a", "b"]


def test_move_from_the_floor_plan_does_not_send_a_section_text():
    # Live 19.10.2026: from the floor plan, MoveElements answered success for
    # a layout Text and a section Text and moved neither, so counting its
    # results reported them moved.
    project = Project(floor_plan=["a"], section=["text"])
    out = move_elements(project.connect(), ["a", "text"], VECTOR, confirm=True)
    assert out["moved"] == 1
    group = _only_group(out, "not_moved")
    assert group["guids"] == ["text"]
    assert group["reason"].startswith("in another view's database")
    assert out["active_window"] == "FloorPlan"
    assert project.moved == ["a"]


def test_the_database_check_is_one_listing_of_the_active_database():
    project = Project(floor_plan=["a", "b"], section=["text"])
    move_elements(project.connect(), ["a", "b", "text"], VECTOR, confirm=True)
    assert len(project.sent("GetAllElements")) == 1
    assert project.sent("GetDetailsOfElements") == []


def test_the_floor_plan_asks_where_the_elements_are_instead_of_listing():
    # Tapir 1.7.3 GetContainingDatabases names each element's database directly.
    project = Project(floor_plan=["a", "b"], section=["text"], layout=["t2"], containing=True)
    out = move_elements(project.connect(), ["a", "b", "text", "t2"], VECTOR, confirm=True)
    assert out["moved"] == 2 and project.moved == ["a", "b"]
    group = _only_group(out, "not_moved")
    assert group["guids"] == ["text", "t2"]
    assert group["reason"].startswith("in another view's database")
    assert project.sent("GetAllElements") == []
    [params] = project.sent("GetContainingDatabases")
    assert len(params["elements"]) == 4


def test_a_zone_stamp_is_not_taken_for_another_views_element():
    # Tapir 1.7.3 GetAllElements leaves sub-element objects out by default.
    for containing in (True, False):
        project = Project(floor_plan=["a", "stamp"], sub_objects=["stamp"],
                          containing=containing)
        out = move_elements(project.connect(), ["a", "stamp"], VECTOR, confirm=True)
        assert out == {"requested": 2, "moved": 2}, containing


def test_another_view_active_still_checks_against_its_listing():
    # GetContainingDatabases cannot say which section is active, so a section
    # window keeps the listing of its own database.
    project = Project(floor_plan=["a"], section=["text"], window="Section", containing=True)
    out = move_elements(project.connect(), ["text"], VECTOR, confirm=True)
    assert out == {"requested": 1, "moved": 1}
    assert project.sent("GetContainingDatabases") == []
    assert project.sent("GetAllElements") == [{"filters": ["IncludeSubElemObjects"]}]


def test_an_empty_listing_refuses_nothing():
    # The active database holds the editable elements, so an empty answer is
    # a failed read, not proof that every element is elsewhere.
    project = Project(floor_plan=["a"])
    conn = project.connect()
    project.core.tapir_responses["GetAllElements"] = {"elements": []}
    out = move_elements(conn, ["a"], VECTOR, confirm=True)
    assert out == {"requested": 1, "moved": 1}


def test_lowercase_guids_are_matched_against_the_listing():
    project = Project(floor_plan=["A1"])
    conn = project.connect()
    project.core.tapir_responses["FilterElements"] = lambda p: {"elements": p["elements"]}
    project.core.tapir_responses["MoveElements"] = lambda p: {"executionResults": [
        {"success": True} for _ in p["elementsWithMoveVectors"]]}
    out = move_elements(conn, ["a1"], VECTOR, confirm=True)
    assert out == {"requested": 1, "moved": 1}


def test_move_refuses_without_confirm_and_touches_nothing():
    project = Project(floor_plan=["a"])
    out = move_elements(project.connect(), ["a"], VECTOR)
    assert "confirm=true" in out["error"]
    assert project.core.calls == []


# ---------- why a locked element is locked ----------

def test_delete_names_an_element_lock():
    project = Project(floor_plan=["a", "b"], element_locked={"b"})
    out = delete_elements(project.connect(), ["a", "b"], confirm=True)
    group = _only_group(out, "not_deleted")
    assert group["guids"] == ["b"] and group["reason"] == ELEMENT_LOCK_REASON


def _reasons(out: dict, key: str) -> dict[str, str]:
    return {g: group["reason"] for group in out[key] for g in group["guids"]}


def test_the_element_lock_is_read_only_where_nothing_else_explains_the_lock():
    # General_Locked is a property read, the read class that has crashed
    # Archicad: only the locked elements without a hotlink or a locked layer.
    project = Project(floor_plan=["a", "h", "l", "e"], hotlinked={"h"},
                      on_locked_layer={"l"}, element_locked={"e"})
    out = move_elements(project.connect(), ["a", "h", "l", "e"], VECTOR, confirm=True)
    assert _reasons(out, "not_moved") == {
        "h": HOTLINK_REASON, "l": layer_locked_reason("Interior - Partition"),
        "e": ELEMENT_LOCK_REASON}
    [read] = project.sent("API.GetPropertyValuesOfElements")
    assert read["elements"] == [{"elementId": {"guid": "e"}}]


def test_no_lock_is_read_without_a_locked_element():
    project = Project(floor_plan=["a", "b"], layout=["c"], hidden={"b"},
                      teamwork=True, mine={"a", "b"})
    delete_elements(project.connect(), ["a", "b", "c", "nope"], confirm=True)
    for command in ("GetLayers", "API.GetPropertyValuesOfElements"):
        assert project.sent(command) == []
    assert all(p["fields"] == ["type"] for p in project.sent("GetDetailsOfElements"))


def test_without_getlayers_the_other_locks_are_still_named():
    project = Project(floor_plan=["h", "l", "e"], hotlinked={"h"},
                      on_locked_layer={"l"}, element_locked={"e"})
    conn = project.connect()
    del project.core.tapir_responses["GetLayers"]
    out = delete_elements(conn, ["h", "l", "e"], confirm=True)
    reasons = _reasons(out, "not_deleted")
    assert reasons["h"] == HOTLINK_REASON and reasons["e"] == ELEMENT_LOCK_REASON
    assert reasons["l"].startswith("not editable: it is inside a hotlinked module")


@pytest.mark.parametrize("window", ["FloorPlan", None])
def test_reasons_leave_the_window_out_when_it_is_not_the_suspect(window):
    # On the floor plan, or when the window type cannot be read, the reason is
    # the plain Teamwork / hotlink one.
    project = Project(floor_plan=["a"], locked={"a"})
    conn = project.connect()
    if window is None:
        del project.core.tapir_responses["GetCurrentWindowType"]
    out = delete_elements(conn, ["a"], confirm=True)
    reason = _only_group(out, "not_deleted")["reason"]
    assert reason.startswith("not editable: it is inside a hotlinked module")
    assert out.get("active_window") == window


def test_a_stopped_read_after_the_delete_leaves_it_unconfirmed():
    # Tapir 3.0.0: the person can stop GetDetailsOfElements, which then answers part of
    # its list with cancelled true; the delete has happened, what went is unknown.
    project = Project(floor_plan=["a", "b"])
    conn = project.connect()
    deleted = []

    def details(params):
        if deleted:
            return {"detailsOfElements": [], "cancelled": True}
        return project.details(params)
    original = conn._core.tapir_responses["DeleteElements"]

    def delete(params):
        deleted.append(True)
        return original(params)
    conn._core.tapir_responses["GetDetailsOfElements"] = details
    conn._core.tapir_responses["DeleteElements"] = delete
    out = delete_elements(conn, ["a", "b"], confirm=True)
    assert out["deleted"] == 0 and "stopped" in out
    assert "unconfirmed" in _only_group(out, "not_deleted")["reason"]
