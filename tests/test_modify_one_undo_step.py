"""modify_elements with one_undo_step: the commit goes as one Tapir ExecuteCommands call
(Tapir 2.2.0), one undo step that Archicad rolls back whole when a command in it fails.

The fake runs the batch through the handlers the plain commit reaches and rolls the model
back as Archicad did live (07.12.2026, MCP-Test: a batch whose second command failed left
nothing of the first).
"""
import copy
import dataclasses

import pytest

from archicad_mcp.core import modify_commit
from archicad_mcp.core.modify import modify_elements
from archicad_mcp.gateway.registry import build_registry
from tests.fixtures.learned_parts import LEAVES, door_record, store
from tests.fixtures.modify_project import ModifyProject

SLAB = "05C7A02F-4251-6F40-8407-67893BEFF6AC"
OBJECT = "5349C8FC-A4BF-3548-A614-77BEB2CE4261"
MESH = "D4DB880C-8083-F749-B27F-0886B2D6044B"
SLAB_B = "SLAB-B"
EXECUTE = "ExecuteCommands"
WRITES = ("Modify", "SetDetails", "Move", "SetSuspend", "SetGDL")
CHANGES = [{"guid": SLAB_B, "layer": "Finish - Floor", "thickness": 0.25},
           {"guid": MESH, "level": 0.3},
           {"guid": SLAB, "story": 1, "keep_elevation": True},
           {"guid": "WALL-1", "height": 2.8}]
SENT_FOR_CHANGES = ["SetDetailsOfElements", "MoveElements", "ModifyWalls", "ModifySlabs",
                    "ModifyMeshes"]


def _project(**kw) -> ModifyProject:
    return ModifyProject(version="2.2.0", **kw)


def _commit(project, changes, **kw):
    return modify_elements(project.connect(), changes, dry_run=False, one_undo_step=True, **kw)


def _dry(project, changes, **kw):
    return modify_elements(project.connect(), changes, one_undo_step=True, **kw)


def _writes(project) -> list[tuple[str, dict]]:
    """The write commands sent on their own, outside ExecuteCommands."""
    return [(name, params) for name, params in project.core.calls if name.startswith(WRITES)]


def _by_guid(out, key) -> dict[str, str]:
    return {g: group["reason"] for group in out.get(key, []) for g in group["guids"]}


# ---------- one call, the same commands ----------

def test_the_commit_sends_the_plain_commits_commands_as_one_execute_commands_call():
    plain = _project()
    expected = modify_elements(plain.connect(), CHANGES, dry_run=False)
    project = _project()
    out = _commit(project, CHANGES)
    [step] = project.sent(EXECUTE)
    assert [(c["command"], c["parameters"]) for c in step["commands"]] == _writes(plain)
    assert [c["command"] for c in step["commands"]] == SENT_FOR_CHANGES
    assert step["undoName"] == "modify_elements" and "dryRun" not in step
    assert _writes(project) == []
    assert out == {**expected, "one_undo_step": {"undo_name": "modify_elements",
                                                 "commands": 5}}
    assert out["modified"] == 4
    assert project.elements == plain.elements


def test_batches_split_as_the_plain_commits_do(monkeypatch):
    monkeypatch.setattr(modify_commit, "PROPERTY_FETCH_CHUNK", 1)
    changes = [{"guid": SLAB_B, "layer": "Finish - Floor"},
               {"guid": SLAB, "layer": "Finish - Floor"}]
    plain = _project()
    modify_elements(plain.connect(), changes, dry_run=False)
    project = _project()
    out = _commit(project, changes)
    [step] = project.sent(EXECUTE)
    assert [(c["command"], c["parameters"]) for c in step["commands"]] == _writes(plain)
    assert len(step["commands"]) == 2
    assert out["modified"] == 2


def test_without_one_undo_step_nothing_changes():
    project = _project()
    assert "one_undo_step" not in modify_elements(project.connect(), CHANGES)
    out = modify_elements(project.connect(), CHANGES, dry_run=False)
    assert "one_undo_step" not in out and not project.sent(EXECUTE)
    assert [name for name, _ in _writes(project)] == SENT_FOR_CHANGES


# ---------- all or nothing ----------

def test_a_failed_command_rolls_back_the_whole_step():
    project = _project()
    project.fail = {("ModifySlabs", SLAB_B): {"code": 7, "message": "thickness refused"}}
    before = copy.deepcopy(project.elements)
    out = _commit(project, CHANGES)
    assert project.elements == before
    assert out["modified"] == 0 and out["rolled_back"] is True
    assert out["failure"] == {
        "command": "ModifySlabs",
        "message": "'ModifySlabs' failed (thickness refused), so Archicad rolled back "
                   "everything the batch did."}
    assert out["failed"] == [{"code": 7, "message": "thickness refused", "count": 1,
                              "sample": [{"guid": SLAB_B, "command": "ModifySlabs"}]}]
    reasons = _by_guid(out, "not_changed")
    assert set(reasons) == {SLAB, "WALL-1", MESH}
    assert set(reasons.values()) == {
        "not changed: ModifySlabs failed, so Archicad rolled back the whole undo step"}
    assert out["note"].startswith("Nothing changed: ModifySlabs failed, so Archicad rolled "
                                  "back the whole undo step.")
    assert not {"not_applied", "partly_applied", "unverified", "not_sent", "stopped"} & set(out)


def test_a_step_refused_before_anything_ran_names_the_refused_batch():
    project = _project()
    conn = project.connect()
    project.core.tapir_responses[EXECUTE] = lambda p: {
        "success": False, "results": [], "rolledBack": False,
        "failure": {"commandIndex": 2, "command": "ModifySlabs",
                    "message": "'ModifySlabs': thickness is less than the minimum of 0"}}
    out = modify_elements(conn, [{"guid": SLAB_B, "layer": "Finish - Floor", "thickness": 0.25},
                                 {"guid": "WALL-1", "height": 2.8}],
                          dry_run=False, one_undo_step=True)
    assert out["modified"] == 0 and out["rolled_back"] is False
    assert out["failed"] == [{
        "code": None, "message": "'ModifySlabs': thickness is less than the minimum of 0",
        "count": 1, "sample": [{"guid": SLAB_B, "command": "ModifySlabs"}]}]
    assert _by_guid(out, "not_changed") == {
        "WALL-1": "not changed: ExecuteCommands refused the step at ModifySlabs before "
                  "anything ran"}
    assert out["note"].startswith("Nothing changed")
    assert "not_applied" not in out and "partly_applied" not in out


def test_a_change_the_read_finds_after_a_rollback_is_reported():
    project = _project()
    conn = project.connect()

    def half_undone(p):
        project.set_details(p["commands"][0]["parameters"])
        return {"success": False, "rolledBack": True, "results": [
            {"command": "SetDetailsOfElements",
             "response": {"executionResults": [{"success": True}]}},
            {"command": "ModifyWalls", "response": {"executionResults": [
                {"success": False, "error": {"code": 1, "message": "no"}}]}}],
            "failure": {"commandIndex": 1, "command": "ModifyWalls",
                        "message": "'ModifyWalls' failed (no), so Archicad rolled back "
                                   "everything the batch did."}}
    project.core.tapir_responses[EXECUTE] = half_undone
    out = modify_elements(conn, [{"guid": SLAB_B, "layer": "Finish - Floor"},
                                 {"guid": "WALL-1", "height": 2.8}],
                          dry_run=False, one_undo_step=True)
    assert out["modified"] == 0
    assert out["partly_applied"] == {"count": 1, "guids": [SLAB_B]}
    assert not out["note"].startswith("Nothing changed") and "partly_applied" in out["note"]
    assert out["failed"][0]["sample"] == [{"guid": "WALL-1", "command": "ModifyWalls"}]


def test_a_step_that_raised_is_left_to_the_read():
    project = _project()
    project.raise_on = {EXECUTE}
    out = _commit(project, [{"guid": SLAB_B, "layer": "Finish - Floor", "thickness": 0.25},
                            {"guid": "WALL-1", "height": 2.8}])
    assert out["stopped"]["message"] == "ExecuteCommands timed out"
    reasons = _by_guid(out, "not_sent")
    assert reasons[SLAB_B] == (
        "the one undo step (ExecuteCommands, with SetDetailsOfElements in it) stopped before "
        "Archicad answered (ExecuteCommands timed out), and the read shows it did not land")
    assert "ModifyWalls in it" in reasons["WALL-1"]
    assert out["modified"] == 0
    assert not {"rolled_back", "not_applied", "partly_applied", "failed"} & set(out)


def test_a_step_that_landed_before_the_call_raised_reads_as_modified():
    project = _project()
    project.raise_after = {EXECUTE}
    out = _commit(project, [{"guid": SLAB_B, "layer": "Finish - Floor", "thickness": 0.25},
                            {"guid": "WALL-1", "height": 2.8}])
    assert out["modified"] == 2 and "stopped" in out and "not_sent" not in out


# ---------- what one undo step cannot carry ----------

def _blocked(out) -> dict[str, list[str]]:
    step = out["one_undo_step"]
    assert step["possible"] is False
    return {b["reason"]: b["guids"] for b in step["blocked_by"]}


def _nothing_sent(project, out):
    assert out["modified"] == 0
    assert out["error"] == ("nothing was sent: one_undo_step is set, and this call cannot go "
                            "as one undo step (one_undo_step says why)")
    assert not _writes(project) and not project.sent(EXECUTE)


def test_a_command_execute_commands_cannot_run_is_refused_before_anything_is_sent():
    project = _project()
    out = _commit(project, [{"guid": "BEAM-1", "width": 0.3},
                            {"guid": SLAB_B, "thickness": 0.25}])
    _nothing_sent(project, out)
    assert _blocked(out) == {
        "ExecuteCommands cannot run ModifyBeams: its schema does not list it": ["BEAM-1"]}
    assert out["one_undo_step"]["advice"] == (
        "Only a call whose every change can go in it goes as one undo step: split the call, "
        "sending the elements named here without one_undo_step and the rest with it, or "
        "drop one_undo_step.")
    assert project.elements[SLAB_B]["details"]["thickness"] == 0.2


def test_the_commands_a_step_runs_are_read_from_execute_commands_schema(monkeypatch):
    registry = build_registry()
    info = registry[EXECUTE]
    schema = copy.deepcopy(info.input_schema)
    schema["properties"]["commands"]["items"]["properties"]["command"]["enum"].remove(
        "ModifySlabs")
    patched = {**registry, EXECUTE: dataclasses.replace(info, input_schema=schema)}
    monkeypatch.setattr(modify_commit, "build_registry", lambda: patched)
    out = _dry(_project(), [{"guid": SLAB_B, "thickness": 0.25}])
    assert _blocked(out) == {
        "ExecuteCommands cannot run ModifySlabs: its schema does not list it": [SLAB_B]}


def test_moving_a_grouped_element_back_needs_suspend_groups_and_is_refused():
    project = _project()
    project.groups = {OBJECT: "GROUP-1"}
    out = _commit(project, [{"guid": OBJECT, "story": 1, "keep_elevation": True},
                            {"guid": SLAB_B, "thickness": 0.25}])
    _nothing_sent(project, out)
    [(reason, guids)] = _blocked(out).items()
    assert guids == [OBJECT]
    assert "SetSuspendGroupsMode" in reason and "Edit > Grouping > Suspend Groups" in reason
    assert project.suspend_history == []


def test_with_suspend_groups_on_a_grouped_element_moves_back_in_the_step():
    project = _project()
    project.groups = {OBJECT: "GROUP-1"}
    project.suspend = True
    out = _commit(project, [{"guid": OBJECT, "story": 1, "keep_elevation": True}])
    [step] = project.sent(EXECUTE)
    assert [c["command"] for c in step["commands"]] == ["SetDetailsOfElements",
                                                        "MoveElements"]
    assert out["modified"] == 1


DOOR_PART = "D0E2C4A6-1B3D-4F5A-8C7E-9A0B1C2D3E01"
TO_BEGIN_LEFT = {"hinge_near": {"x": 0.6, "y": 0.0}, "opens_toward": {"x": 1.0, "y": 2.0}}


def test_leaves_and_a_door_change_are_refused(tmp_path):
    project = _project()
    project.set_part("DOOR-1", "Door", DOOR_PART)
    project.elements["DOOR-1"]["details"]["centerOffset"] = 1.0
    project.elements["DOOR-1"]["details"]["refSide"] = False
    records = store(tmp_path, door_record(guid=DOOR_PART, leaves=2, leaf_states=LEAVES))
    out = modify_elements(project.connect(),
                          [{"guid": "DOOR-1", "placement": {**TO_BEGIN_LEFT,
                                                            "leaves": "left open"}}],
                          dry_run=False, records=records, one_undo_step=True)
    _nothing_sent(project, out)
    assert _blocked(out) == {
        "ExecuteCommands cannot run ModifyDoors: its schema does not list it": ["DOOR-1"],
        "its leaves are written after the read-back (SetGDLParametersOfElements), a write "
        "of its own that cannot go in the same undo step": ["DOOR-1"]}
    assert project.parameter_writes == []


def test_a_picture_replacement_is_refused():
    project = _project()
    out = _commit(project, [{"guid": "PICTURE-1", "width": 2.0},
                            {"guid": SLAB_B, "thickness": 0.25}], replace_pictures=True)
    _nothing_sent(project, out)
    assert _blocked(out) == {
        "a picture is replaced under a new GUID, not changed (ModifyPictures), and that is "
        "never sent in one undo step": ["PICTURE-1"]}
    assert "PICTURE-1" in project.elements


def test_a_picture_held_back_leaves_the_rest_to_go_as_one_step():
    project = _project()
    out = _commit(project, [{"guid": "PICTURE-1", "width": 2.0},
                            {"guid": SLAB_B, "thickness": 0.25}])
    [step] = project.sent(EXECUTE)
    assert [c["command"] for c in step["commands"]] == ["ModifySlabs"]
    assert out["modified"] == 1 and out["skipped"][0]["guids"] == ["PICTURE-1"]


@pytest.mark.parametrize("version, missing, reason", [
    ("2.1.0", set(), "one undo step needs Tapir's ExecuteCommands, which arrived in Tapir "
                     "2.2.0, and this Archicad has 2.1.0; install_tapir updates it"),
    ("2.2.0", {"ExecuteCommands"}, "one undo step needs Tapir's ExecuteCommands, and the "
                                   "installed Tapir does not answer for it"),
])
def test_a_tapir_without_execute_commands_is_refused(version, missing, reason):
    project = ModifyProject(version=version)
    project.missing_commands = missing
    out = _commit(project, [{"guid": SLAB_B, "thickness": 0.25},
                            {"guid": "WALL-1", "height": 2.8}])
    _nothing_sent(project, out)
    assert _blocked(out) == {reason: [SLAB_B, "WALL-1"]}


# ---------- the dry run ----------

def test_the_dry_run_says_the_call_can_go_as_one_undo_step():
    project = _project()
    out = _dry(project, CHANGES)
    assert out["one_undo_step"] == {"possible": True, "undo_name": "modify_elements",
                                    "commands": SENT_FOR_CHANGES}
    assert out["dry_run"] is True and out["planned_count"] == 4
    assert not _writes(project) and not project.sent(EXECUTE)


def test_the_dry_run_says_why_not():
    project = _project()
    out = _dry(project, [{"guid": "BEAM-1", "width": 0.3}, {"guid": SLAB_B, "thickness": 0.25}])
    assert _blocked(out) == {
        "ExecuteCommands cannot run ModifyBeams: its schema does not list it": ["BEAM-1"]}
    assert "split the call" in out["one_undo_step"]["advice"]
    assert out["planned_count"] == 2 and "error" not in out
    assert not _writes(project) and not project.sent(EXECUTE)


@pytest.mark.parametrize("replace, possible", [(False, True), (True, False)])
def test_the_dry_run_counts_a_picture_only_when_the_commit_would_replace_it(replace, possible):
    out = _dry(_project(), [{"guid": "PICTURE-1", "width": 2.0},
                            {"guid": SLAB_B, "thickness": 0.25}], replace_pictures=replace)
    assert out["one_undo_step"]["possible"] is possible
