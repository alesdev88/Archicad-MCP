"""create_elements: a wall with its doors and windows, as one undo step (Tapir 3.0.0).

The fake ExecuteCommands below runs each command through the Plan's creators, fills a
resultOf reference from an earlier answer as Tapir's BatchCommand definition describes,
and stops at the first item that fails, answering as a rolled-back step does.
"""
import copy
import re

from archicad_mcp.core.create import create_elements
from tests.test_create_elements import WALL, Plan

DOOR = {"kind": "door", "centerOffset": 1.0}
WINDOW = {"kind": "window", "centerOffset": 3.0}


def _resolve(value, answers):
    if isinstance(value, dict):
        if set(value) == {"resultOf"}:
            ref = value["resultOf"]
            node = answers[ref["commandIndex"]]
            for part in re.findall(r"[^.\[\]]+|\[\d+\]", ref["path"]):
                node = node[int(part[1:-1])] if part.startswith("[") else node[part]
            return node
        return {k: _resolve(v, answers) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve(v, answers) for v in value]
    return value


def with_batch(plan: Plan, fail_at: tuple[str, int] | None = None):
    """plan's connection, with ExecuteCommands; fail_at fails that command's item."""
    conn = plan.connection()
    tapir = plan.core.tapir_responses
    plan.batches = []

    def execute(params):
        plan.batches.append(copy.deepcopy(params))
        answers, results = [], []
        for index, command in enumerate(params["commands"]):
            parameters = _resolve(command["parameters"], answers)
            [items] = parameters.values()
            response = {"elements": [{"elementId": {"guid": f"{command['command']}-{i}"}}
                                     for i in range(len(items))]}
            if fail_at and fail_at[0] == command["command"]:
                response["elements"][fail_at[1]] = {"error": {
                    "code": -2130313112, "message": "The door does not fit in the wall."}}
                results.append({"command": command["command"], "response": response})
                return {"success": False, "results": results, "rolledBack": True,
                        "failure": {"commandIndex": index, "command": command["command"],
                                    "message": "an item was not created"}}
            plan.created.append((command["command"], parameters))
            answers.append(response)
            results.append({"command": command["command"], "response": response})
        return {"success": True, "results": results}

    tapir["ExecuteCommands"] = execute
    return conn


def wall(*openings, **extra):
    return {**WALL, **extra, "openings": list(openings)}


def test_a_wall_with_a_door_and_a_window_goes_as_one_undo_step():
    plan = Plan()
    out = create_elements(with_batch(plan), "wall", [wall(DOOR, WINDOW)], dry_run=False)
    [batch] = plan.batches
    assert [c["command"] for c in batch["commands"]] == ["CreateWalls", "CreateDoors",
                                                         "CreateWindows"]
    assert batch["undoName"] == "create_elements"
    door = batch["commands"][1]["parameters"]["doorsData"][0]
    assert door["ownerWallId"] == {"resultOf": {"commandIndex": 0,
                                                "path": "elements[0].elementId"}}
    assert "kind" not in door and "openings" not in batch["commands"][0]["parameters"][
        "wallsData"][0]
    assert out["created"] == 1 and out["elements"] == ["CreateWalls-0"]
    assert out["openings_created"] == 2
    assert out["openings"][0] == {"index": 0, "opening": 0, "kind": "door",
                                  "wall": "CreateWalls-0", "guid": "CreateDoors-0"}
    assert out["one_undo_step"]["commands"] == ["CreateWalls", "CreateDoors", "CreateWindows"]
    # The door went into the wall the batch created.
    assert plan.sent("CreateDoors")[0]["doorsData"][0]["ownerWallId"] == {
        "guid": "CreateWalls-0"}
    assert "CreateWalls" not in [c for c, _ in plan.core.calls]  # only inside the step


def test_each_opening_refers_to_its_own_wall():
    plan = Plan()
    items = [wall(DOOR), {**WALL}, wall(WINDOW, DOOR)]
    create_elements(with_batch(plan), "wall", items, dry_run=False)
    doors = plan.batches[0]["commands"][1]["parameters"]["doorsData"]
    windows = plan.batches[0]["commands"][2]["parameters"]["windowsData"]
    assert [d["ownerWallId"]["resultOf"]["path"] for d in doors] == [
        "elements[0].elementId", "elements[2].elementId"]
    assert windows[0]["ownerWallId"]["resultOf"]["path"] == "elements[2].elementId"


def test_the_dry_run_shows_the_step_and_sends_nothing():
    plan = Plan()
    out = create_elements(with_batch(plan), "wall", [wall(DOOR)])
    assert out["dry_run"] is True and plan.batches == [] and plan.created == []
    assert out["command"] == "ExecuteCommands" and out["openings"] == 1
    assert [c["command"] for c in out["payload"]["commands"]] == ["CreateWalls",
                                                                  "CreateDoors"]


def test_a_failed_opening_rolls_back_the_wall_and_names_it():
    plan = Plan()
    out = create_elements(with_batch(plan, fail_at=("CreateDoors", 1)), "wall",
                          [wall(DOOR), wall(DOOR)], dry_run=False)
    assert out["created"] == 0 and out["elements"] == [] and out["rolled_back"] is True
    [failure] = out["failed"]
    assert failure == {"command": "CreateDoors", "message": "The door does not fit in the wall.",
                       "index": 1, "opening": 0, "kind": "door"}


def test_walls_without_openings_go_as_before():
    plan = Plan()
    conn = with_batch(plan)
    out = create_elements(conn, "wall", [WALL], dry_run=False)
    assert plan.batches == [] and len(plan.sent("CreateWalls")) == 1
    assert out["created"] == 1
    out = create_elements(conn, "wall", [{**WALL, "openings": []}], dry_run=False)
    assert plan.batches == [] and out["created"] == 1


def test_an_opening_with_its_own_wall_id_is_refused():
    plan = Plan()
    bad = {**DOOR, "ownerWallId": {"guid": "00000000-0000-4000-8000-0000000000a1"}}
    out = create_elements(with_batch(plan), "wall", [wall(bad)], dry_run=False)
    assert out["problems"][0]["path"] == "openings/0/ownerWallId" and plan.batches == []


def test_an_opening_needs_a_kind_and_its_schema():
    plan = Plan()
    out = create_elements(with_batch(plan), "wall",
                          [wall({"centerOffset": 1}), wall({**DOOR, "centerOffset": "x"})],
                          dry_run=False)
    paths = {(p["index"], p["path"]) for p in out["problems"]}
    assert (0, "openings/0/kind") in paths
    assert any(i == 1 and path.startswith("openings/0") for i, path in paths)
    assert plan.batches == []


def test_an_opening_with_a_placement_is_refused():
    plan = Plan()
    out = create_elements(with_batch(plan), "wall",
                          [wall({**DOOR, "placement": {"name": "Door 01"}})], dry_run=False)
    assert "undo step" in out["problems"][0]["message"] and plan.batches == []


def test_an_unknown_library_part_holds_back_its_wall_only():
    plan = Plan(library=["Door 01"])
    items = [wall({**DOOR, "libraryPartName": "Door 99"}), wall({**DOOR,
                                                                 "libraryPartName": "Door 01"})]
    out = create_elements(with_batch(plan), "wall", items, dry_run=False)
    assert out["skipped"][0]["index"] == 0 and "Door 99" in out["skipped"][0]["reason"]
    walls = plan.batches[0]["commands"][0]["parameters"]["wallsData"]
    assert len(walls) == 1 and out["created"] == 1
    doors = plan.batches[0]["commands"][1]["parameters"]["doorsData"]
    assert doors[0]["ownerWallId"]["resultOf"]["path"] == "elements[0].elementId"


def test_openings_need_the_floor_plan():
    plan = Plan(window="3DModel")
    out = create_elements(with_batch(plan), "wall", [wall(DOOR)], dry_run=False)
    assert "floor plan" in out["error"] and plan.batches == []


def test_openings_need_tapir_3_0_0():
    plan = Plan(tapir_version="2.2.0")
    out = create_elements(with_batch(plan), "wall", [wall(DOOR)], dry_run=False)
    assert "3.0.0" in out["error"] and "2.2.0" in out["error"] and plan.batches == []


def test_openings_do_not_go_into_another_database():
    plan = Plan()
    out = create_elements(with_batch(plan), "wall", [wall(DOOR)], dry_run=False,
                          database={"guid": "00000000-0000-4000-8000-0000000000c1"})
    assert "error" in out and plan.batches == []


def test_an_opening_off_its_straight_wall_holds_the_wall_back():
    # Live 15.12.2026: Archicad placed a door at centerOffset 40 on a 4 m wall.
    plan = Plan()
    items = [wall({**DOOR, "centerOffset": 40.0}), wall(DOOR)]
    out = create_elements(with_batch(plan), "wall", items, dry_run=False)
    assert out["skipped"][0]["index"] == 0 and "off the wall" in out["skipped"][0]["reason"]
    assert out["created"] == 1


def test_an_opening_on_an_arc_wall_is_not_measured():
    plan = Plan()
    out = create_elements(with_batch(plan), "wall",
                          [wall({**DOOR, "centerOffset": 5.5}, arcAngle=1.0)], dry_run=False)
    assert out["created"] == 1
