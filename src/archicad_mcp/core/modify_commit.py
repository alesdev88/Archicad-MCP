"""Send a modify_elements plan and report what Archicad actually did.

Order: SetDetailsOfElements (story, layer, draw order), then the
keep_elevation move, then the Modify commands, then a read of every sent
element. Up to Tapir 3.1.0 SetDetailsOfElements answers doors, windows and
skylights that need their host first (ElementCommands.cpp pre-scan), from 3.2.0 in
the order of the input, so each batch is sent in that order already and results
match by position on either. Draw order steps
answer success whether or not they moved anything, and Archicad discards some
fields silently, so success is not trusted: the readback decides `modified`.

A command can also stop the run (a dropped connection, Archicad answering
4001 while someone works in it). The report must survive that: each field is
judged only against the command that carried it, what landed before the stop
is reported as partly applied, and if even the readback fails the sent
elements are listed as unconfirmed rather than lost behind an error.

ModifyPictures answers `elements`, not executionResults: every picture it takes is
replaced by a new one under a new GUID. The readback reads the new GUID, and
`replaced` maps each planned GUID to it.

A placement's leaves go last, after the readback: SetGDLParametersOfElements for
each element whose other writes all went through. A refusal leaves the element as
it is and names it under placed_not_set; GDL parameters are not read back.

On request (one_undo_step) the same commands, payloads, order and batches go as one
Tapir ExecuteCommands call (Tapir 2.2.0), one undo step: each command's answer comes
back in `results` and is judged as its own call's would be. When a command fails,
Archicad rolls back everything the step did (live 07.12.2026), so the elements of the
failing batch are listed under failed, every other element under not_changed, and the
readback only looks for a change that should not be there. ExecuteCommands runs only the
commands its schema lists, and the Suspend Groups toggle around a grouped move and the
leaves need writes of their own, so undo_step_check refuses such a plan before anything
is sent.
"""
from __future__ import annotations

from multiconn_archicad.errors import APIErrorBase

from archicad_mcp.connection import COMMIT_ERRORS, ArchicadConnection, ArchicadUnavailableError
from archicad_mcp.core import modify_fields as mf
from archicad_mcp.core.element_data import (
    FAILURE_SAMPLE,
    cap_list,
    error_fields,
    group_failures,
)
from archicad_mcp.core.modify import (
    PICTURES,
    Plan,
    Planned,
    _grouped_warnings,
    _project,
    _read_details,
    _version_text,
)
from archicad_mcp.core.mutate import _group
from archicad_mcp.core.part_placement import write_leaf_state
from archicad_mcp.extract import PROPERTY_FETCH_CHUNK
from archicad_mcp.gateway.registry import build_registry

# A stopped readback is recorded like an API error, so the report survives.
_ERRORS = COMMIT_ERRORS
SET_DETAILS = "SetDetailsOfElements"
MOVE = "MoveElements"
SUSPEND = "SetSuspendGroupsMode"
EXECUTE = "ExecuteCommands"
UNDO_NAME = "modify_elements"
# Tapir 2.2.0 brought ExecuteCommands. A build of Tapir's main before it may register it
# with another schema, so the version is checked as well as the registration.
EXECUTE_SINCE = (2, 2, 0)
_COMMON = ("story", "layer", "draw_order", "id")
# The height a railing's story change must leave it at, as a report names it.
ELEVATION = "elevation"


def setdetails_order(planned: list[Planned]) -> list[Planned]:
    """The order Tapir runs a SetDetailsOfElements batch in: doors, windows and
    skylights without a draw order of 1 to 7 first, each part in its own order."""
    def needs_host(p: Planned) -> bool:
        return p.type in mf.OPENING_TYPES and not (
            p.draw_order is not None and 1 <= p.draw_order <= 7)
    return [p for p in planned if needs_host(p)] + [p for p in planned if not needs_host(p)]


def _setdetails_item(p: Planned) -> dict:
    details = {}
    if p.story is not None:
        details["floorIndex"] = p.story
    if p.layer is not None:
        details["layerIndex"] = p.layer
    if p.draw_order is not None:
        details["drawIndex"] = p.draw_order
    if p.element_id is not None:
        details["id"] = p.element_id
    return {"elementId": {"guid": p.guid}, "details": details}


def _modify_item(p: Planned) -> dict:
    element = {mf.ID_KEYS.get(p.command, "elementId"): {"guid": p.guid}}
    if p.command == "ModifyMeshes":
        return {**element, "meshData": p.item}
    return {**element, **mf.wire_item(p.command, p.item)}


def _command_of(p: Planned, name: str) -> str | None:
    """The command that carries a field of the plan."""
    if name in _COMMON:
        return SET_DETAILS
    if name == "keep_elevation":
        return MOVE
    if name == ELEVATION:
        return SET_DETAILS
    return p.command


def _has_common(p: Planned) -> bool:
    return (p.story is not None or p.layer is not None or p.draw_order is not None
            or p.element_id is not None)


def _moves_back(p: Planned) -> bool:
    return bool(p.keep_elevation and p.level_shift)


def _goes_with_story(p: Planned) -> bool:
    """Whether the read has to show a railing as far above its new story as it was above the
    old one (modify_fields.RAILING_STORY_FIXED_IN); not when the change sets its height."""
    return bool(p.type == "Railing" and p.level_shift and not p.keep_elevation
                and not set(p.item) & mf.RELATIVE_Z_FIELDS.get(p.command, frozenset()))


def batch_commands() -> frozenset[str]:
    """The commands ExecuteCommands runs, as its schema in the bundled definitions lists
    them."""
    info = build_registry().get(EXECUTE)
    try:
        names = info.input_schema["properties"]["commands"]["items"]["properties"][
            "command"]["enum"]
    except (AttributeError, KeyError, TypeError):
        return frozenset()
    return frozenset(names)


_STEP_ADVICE = ("Only a call whose every change can go in it goes as one undo step: split the "
                "call, sending the elements named here without one_undo_step and the rest "
                "with it, or drop one_undo_step.")
_PICTURE_STEP = ("a picture is replaced under a new GUID, not changed (ModifyPictures), and "
                 "that is never sent in one undo step")
_SUSPEND_STEP = ("keep_elevation moves a grouped element back to its height with Suspend "
                 f"Groups turned on around the move ({SUSPEND}), which cannot go in one undo "
                 "step; turn Suspend Groups on in Archicad first (Edit > Grouping > Suspend "
                 "Groups), or send it without one_undo_step")
_LEAVES_STEP = ("its leaves are written after the read-back (SetGDLParametersOfElements), a "
                "write of its own that cannot go in the same undo step")


def _execute_missing(conn: ArchicadConnection, tapir: tuple[int, int, int]) -> str | None:
    if tapir < EXECUTE_SINCE:
        return (f"one undo step needs Tapir's {EXECUTE}, which arrived in Tapir "
                f"{_version_text(EXECUTE_SINCE)}, and this Archicad has {_version_text(tapir)}; "
                "install_tapir updates it")
    if not conn.tapir_command_available(EXECUTE):
        return (f"one undo step needs Tapir's {EXECUTE}, and the installed Tapir does not "
                "answer for it")
    return None


def undo_step_check(conn: ArchicadConnection, plan: Plan, planned: list[Planned]) -> dict:
    """Whether a commit of `planned` can go as one ExecuteCommands call, one undo step.

    {"possible": True, "undo_name", "commands"} names the commands in sending order;
    {"possible": False, "blocked_by", "advice"} groups the elements by what the call cannot
    carry. Nothing planned is nothing to send, so it is possible."""
    if not planned:
        return {"possible": True, "undo_name": UNDO_NAME, "commands": []}
    blocked: dict[str, list[str]] = {}

    def block(reason: str, guids: list[str]) -> None:
        listed = blocked.setdefault(reason, [])
        listed += [g for g in guids if g not in listed]

    missing = _execute_missing(conn, plan.tapir)
    if missing is not None:
        block(missing, [p.guid for p in planned])
    needed: dict[str, list[str]] = {}
    for p in planned:
        if _has_common(p):
            needed.setdefault(SET_DETAILS, []).append(p.guid)
        if _moves_back(p):
            needed.setdefault(MOVE, []).append(p.guid)
        if p.command is not None:
            needed.setdefault(p.command, []).append(p.guid)
    order = [SET_DETAILS, MOVE, *mf.MODIFY_COMMANDS]
    commands = [c for c in order if c in needed]
    runnable = batch_commands()
    for command in commands:
        if command == PICTURES:
            block(_PICTURE_STEP, needed[command])
        elif command not in runnable:
            block(f"{EXECUTE} cannot run {command}: its schema does not list it",
                  needed[command])
    if plan.suspend_groups is False:
        block(_SUSPEND_STEP, [p.guid for p in planned
                              if _moves_back(p) and p.guid in plan.groups])
    block(_LEAVES_STEP, [p.guid for p in planned if p.leaves is not None])
    blocked = {reason: guids for reason, guids in blocked.items() if guids}
    if not blocked:
        return {"possible": True, "undo_name": UNDO_NAME, "commands": commands}
    groups = []
    for reason, guids in blocked.items():
        shown, rest = cap_list(guids)
        group = {"reason": reason, "count": len(guids), "guids": shown}
        if rest:
            group["not_shown"] = rest
        groups.append(group)
    return {"possible": False, "blocked_by": groups, "advice": _STEP_ADVICE}


class _Run:
    """The state of one commit: what was sent with which command, what failed,
    what stopped it. With `one_step` the batches are queued instead of sent, and
    flush() sends them as one ExecuteCommands call."""

    def __init__(self, conn: ArchicadConnection, one_step: bool = False):
        self.conn = conn
        self.sent: dict[str, Planned] = {}
        self.dispatched: dict[str, set[str]] = {}       # GUID -> commands sent for it
        self.failed: list[dict] = []
        self.failed_by: set[tuple[str, str]] = set()     # (GUID, command)
        self.unanswered: set[tuple[str, str]] = set()    # in a batch that raised
        self.not_sent: dict[str, str] = {}
        self.stopped: APIErrorBase | ArchicadUnavailableError | None = None
        self.suspend_left_on: str | None = None
        self.replaced: dict[str, str] = {}               # GUID -> the new element's GUID
        self.added_classes: dict[str, list[dict]] = {}   # curtain wall -> its new panel classes
        self.one_step = one_step
        self.queue: list[tuple[str, list[Planned], dict]] = []
        self.step: dict | None = None                    # the ExecuteCommands call, once sent
        self.rollback: dict | None = None                # its failure, when it failed
        self.not_changed: dict[str, str] = {}            # GUID -> why, after a rollback

    def failed_guid(self, guid: str) -> bool:
        return any(g == guid for g, _ in self.failed_by)

    def carrier(self, command: str) -> str:
        """The call a command went out in, as a report names it."""
        if self.one_step:
            return f"the one undo step ({EXECUTE}, with {command} in it)"
        return command

    def read_guid(self, guid: str) -> str:
        """The GUID the element reads under after the commit."""
        return self.replaced.get(guid, guid)

    def _answered(self, command: str, p: Planned, outcome) -> bool:
        """Whether one element's answer is a success; a new GUID in an `elements`
        answer (a replaced picture) is recorded."""
        if not isinstance(outcome, dict):
            return False
        if command not in mf.ELEMENT_ANSWERS:
            if outcome.get("success") is not True:
                return False
            if outcome.get("addedPanelClasses"):
                self.added_classes[p.guid] = outcome["addedPanelClasses"]
            return True
        element = outcome.get("elementId")
        new = element.get("guid") if isinstance(element, dict) else None
        if not isinstance(new, str) or not new:
            return False
        if new.upper() != p.guid.upper():
            self.replaced[p.guid] = new
        return True

    def send(self, command: str, batch: list[Planned], payload: dict) -> None:
        """One batch; per-element results in `batch` order. In one step it is queued."""
        for p in batch:
            self.sent[p.guid] = p
            self.dispatched.setdefault(p.guid, set()).add(command)
        if self.one_step:
            self.queue.append((command, batch, payload))
            return
        try:
            response = self.conn.tapir(command, payload)
        except _ERRORS as exc:
            # Archicad may have acted before the error; the readback says.
            self.stopped = exc
            self.unanswered.update((p.guid, command) for p in batch)
            return
        self.answer(command, batch, response)

    def answer(self, command: str, batch: list[Planned], response,
               missing: str = "Archicad returned no result for it") -> None:
        """Record each element's outcome from a command's answer; `missing` is the
        message for an element the answer has no result for."""
        key = "elements" if command in mf.ELEMENT_ANSWERS else "executionResults"
        results = (response.get(key) if isinstance(response, dict) else None) or []
        for i, p in enumerate(batch):
            outcome = results[i] if i < len(results) else None
            if self._answered(command, p, outcome):
                continue
            error = (outcome.get("error") or {}) if isinstance(outcome, dict) else {}
            self.failed.append({
                "guid": p.guid, "command": command, "code": error.get("code"),
                "message": error.get("message", missing)})
            self.failed_by.add((p.guid, command))

    def flush(self) -> None:
        """Send the queued batches as one ExecuteCommands call, one undo step; each
        command's answer in `results` is judged as its own call's would be."""
        queue, self.queue = self.queue, []
        if not queue:
            return
        self.step = {"undo_name": UNDO_NAME, "commands": len(queue)}
        try:
            response = self.conn.tapir(EXECUTE, {
                "commands": [{"command": command, "parameters": payload}
                             for command, _, payload in queue],
                "undoName": UNDO_NAME})
        except _ERRORS as exc:
            # Archicad may have run the step before the error; the readback says.
            self.stopped = exc
            for command, batch, _ in queue:
                self.unanswered.update((p.guid, command) for p in batch)
            return
        response = response if isinstance(response, dict) else {}
        results = [r if isinstance(r, dict) else {} for r in response.get("results") or []]
        if response.get("success") is True:
            for i, (command, batch, _) in enumerate(queue):
                self.answer(command, batch, results[i].get("response") if i < len(results)
                            else None)
            return
        self._rolled_back(queue, results, response)

    def _rolled_back(self, queue: list[tuple[str, list[Planned], dict]],
                     results: list[dict], response: dict) -> None:
        """A step that failed: Archicad rolled back all of it, or refused it before
        anything ran. The failing batch's elements go under failed (by their own
        answers, or all of them with Tapir's message when none failed on its own), the
        rest under not_changed."""
        failure = response.get("failure") if isinstance(response.get("failure"), dict) else {}
        index = failure.get("commandIndex")
        at = (queue[index] if isinstance(index, int) and not isinstance(index, bool)
              and 0 <= index < len(queue) else None)
        command = at[0] if at is not None else failure.get("command") or EXECUTE
        message = failure.get("message") or f"{command} failed"
        ran = response.get("rolledBack") is not False
        self.rollback = {"rolled_back": ran, "command": command, "message": message}
        if at is not None:
            batch = at[1]
            before = len(self.failed)
            self.answer(command, batch, results[index].get("response")
                        if index < len(results) else None, missing=message)
            if len(self.failed) == before:
                for p in batch:
                    self.failed.append({"guid": p.guid, "command": command, "code": None,
                                        "message": message})
                    self.failed_by.add((p.guid, command))
        why = (f"not changed: {command} failed, so Archicad rolled back the whole undo step"
               if ran else
               f"not changed: {EXECUTE} refused the step at {command} before anything ran")
        failed = {g for g, _ in self.failed_by}
        for guid in self.sent:
            if guid not in failed:
                self.not_changed[guid] = why

    def batches(self, command: str, planned: list[Planned], build) -> None:
        for start in range(0, len(planned), PROPERTY_FETCH_CHUNK):
            if self.stopped is not None:
                self.skip(planned[start:], self.stop_reason())
                return
            batch = planned[start:start + PROPERTY_FETCH_CHUNK]
            self.send(command, batch, build(batch))

    def skip(self, planned: list[Planned], reason: str) -> None:
        for p in planned:
            self.not_sent.setdefault(p.guid, reason)

    def stop_reason(self) -> str:
        return ("not sent: the run stopped at an earlier command "
                f"({error_fields(self.stopped)['message']})")


def _suspend(run: _Run, on: bool) -> str | None:
    """Set Suspend Groups; None when it took, else why not. Tapir answers a
    refusal as executionResult success false, without raising."""
    try:
        response = run.conn.tapir(SUSPEND, {"suspendGroups": on})
    except _ERRORS as exc:
        run.stopped = run.stopped or exc
        return error_fields(exc)["message"]
    result = (response or {}).get("executionResult") or {}
    if result.get("success") is False:
        return (result.get("error") or {}).get("message", "Archicad refused it")
    return None


def _move_back(run: _Run, plan: Plan) -> None:
    """Undo the story change's height shift for keep_elevation elements, with
    Suspend Groups on around it so the move does not drag a group along."""
    movers = [p for p in plan.planned if _moves_back(p)
              and SET_DETAILS in run.dispatched.get(p.guid, ())
              and (p.guid, SET_DETAILS) not in run.failed_by | run.unanswered]
    if not movers:
        return
    if run.stopped is not None:
        run.skip(movers, run.stop_reason())
        return
    suspend = plan.suspend_groups is False and any(p.guid in plan.groups for p in movers)
    if suspend:
        problem = _suspend(run, True)
        if problem is not None:
            run.skip(movers, f"not moved back to its height: Suspend Groups could not be "
                             f"turned on ({problem}), and the move would have dragged "
                             "the whole group")
            return
    payload = {"elementsWithMoveVectors": [
        {"elementId": {"guid": p.guid}, "moveVector": {"x": 0, "y": 0, "z": -p.level_shift}}
        for p in movers]}
    try:
        run.send(MOVE, movers, payload)
    finally:
        if suspend:
            problem = _suspend(run, False)
            if problem is not None:
                run.suspend_left_on = (
                    f"left on: turning it off again failed ({problem}); turn it off in "
                    "Archicad (Edit > Grouping > Suspend Groups)")


def _blocked(run: _Run, guid: str, command: str) -> str | None:
    """Why an element's Modify write must not follow, or None."""
    if (guid, SET_DETAILS) in run.failed_by | run.unanswered:
        return (f"its story, layer or draw order change failed, so its {command} "
                "fields were not sent")
    if (guid, MOVE) in run.failed_by | run.unanswered or guid in run.not_sent:
        return (f"its move back to the same height failed, so its {command} fields "
                "were not sent")
    return None


def _group_mates(conn: ArchicadConnection, plan: Plan) -> list[str]:
    groups = sorted(set(plan.groups.values()))
    if not groups or not conn.tapir_command_available("GetElementsOfGroups"):
        return []
    response = conn.tapir("GetElementsOfGroups",
                          {"groups": [{"groupId": {"guid": g}} for g in groups]})
    planned = {p.guid for p in plan.planned}
    mates = []
    for item in response.get("elementsOfGroups", []):
        for element in (item or {}).get("elements", []):
            guid = element.get("elementId", {}).get("guid")
            if guid and guid not in planned and guid not in mates:
                mates.append(guid)
    return mates


def _read_field(p: Planned, name: str, entry: dict):
    if name == "story":
        return entry.get("floorIndex")
    if name == "layer":
        return entry.get("layerIndex")
    if name == "draw_order":
        return entry.get("drawIndex")
    if name == "id":
        return entry.get("id") or ""
    return mf.current_value(p.command, name, entry)


def _absolute_height(entry: dict, levels: dict[int, float]) -> float | None:
    details = entry.get("details") or {}
    if isinstance(details.get("zCoordinate"), (int, float)):
        return float(details["zCoordinate"])
    origin = details.get("origin")
    if isinstance(origin, dict) and isinstance(origin.get("z"), (int, float)):
        return float(origin["z"])
    if isinstance(details.get("level"), (int, float)) and entry.get("floorIndex") in levels:
        return levels[entry["floorIndex"]] + float(details["level"])
    return None


def _same(a, b) -> bool:
    return mf.values_match(a, b) and mf.values_match(b, a)


class _Verdict:
    """The readback's findings across all sent elements."""

    def __init__(self):
        self.modified = 0
        self.not_applied: dict[str, list[dict]] = {}
        self.partly: list[str] = []
        self.unverified: dict[str, int] = {}

    def count_unverified(self, name: str) -> None:
        self.unverified[name] = self.unverified.get(name, 0) + 1


def _judge(run: _Run, p: Planned, read: dict, levels: dict[int, float],
           verdict: _Verdict) -> None:
    """Sort one sent element: modified, partly applied, or neither. After a rollback
    nothing counts as modified, and only a field that reads changed is reported."""
    sent = run.dispatched.get(p.guid, set())
    undone = run.rollback is not None
    checks = list(p.expected.items())
    # The height keep_elevation expects is the one the element had, so it would read
    # as landed after a rollback.
    if _moves_back(p) and not undone:
        checks.append(("keep_elevation", _absolute_height(p.entry, levels)))
    elif _goes_with_story(p) and not undone:
        height = _absolute_height(p.entry, levels)
        checks.append((ELEVATION, None if height is None else height + p.level_shift))
    landed = pending = False
    for name, expected in checks:
        command = _command_of(p, name)
        if command not in sent:
            pending = True
            continue
        if name in ("keep_elevation", ELEVATION):
            if expected is None:
                verdict.count_unverified(name)
                continue
            actual = _absolute_height(read, levels) if read else None
            before = None
        else:
            actual = _read_field(p, name, read)
            before = _read_field(p, name, p.entry)
        if mf.values_match(expected, actual):
            landed = landed or not mf.values_match(expected, before)
            continue
        pending = True
        if undone or (p.guid, command) in run.failed_by:
            continue                       # in `failed` or `not_changed` already
        if (p.guid, command) in run.unanswered:
            # A picture that no longer reads may have been replaced before the stop.
            found = ("the picture no longer reads under its GUID: Archicad may have "
                     "replaced it under a new GUID it did not report; find it before "
                     "retrying" if not read and command in mf.ELEMENT_ANSWERS
                     else "the read shows it did not land")
            run.not_sent.setdefault(p.guid, (
                f"{run.carrier(command)} stopped before Archicad answered "
                f"({error_fields(run.stopped)['message']}), and {found}"))
            continue
        # An object shows the read of the keys sent: a curtain wall's classes read whole.
        verdict.not_applied.setdefault(name, []).append(
            {"guid": p.guid, "sent": expected,
             "read": mf.summarize(_project(actual, expected))})
    if not undone:
        for name in p.item:
            if name not in p.expected and p.command in sent:
                verdict.count_unverified(name)
        if p.draw_order == 0 and SET_DETAILS in sent:
            verdict.count_unverified("draw_order")
    if pending or undone or run.failed_guid(p.guid) or p.guid in run.not_sent:
        if landed:
            verdict.partly.append(p.guid)
    else:
        verdict.modified += 1


def _write_leaves(run: _Run, plan: Plan) -> tuple[list[dict], int]:
    """(the elements whose leaves were not set, how many were). Only an element whose
    other writes all went through gets its leaves, and nothing follows a refusal."""
    unset, written = [], 0
    for p in plan.planned:
        if p.leaves is None:
            continue
        if run.stopped is not None:
            message = ("not written: the run stopped before the leaves "
                       f"({error_fields(run.stopped)['message']})")
        elif (p.guid not in run.sent or run.failed_guid(p.guid) or p.guid in run.not_sent
              or p.guid in run.not_changed):
            message = ("not written: the element's other changes did not all go through "
                       "(see failed and not_sent)")
        else:
            try:
                message = write_leaf_state(run.conn, p.guid, p.leaves["parameters"])
            except Exception as exc:  # whatever stops a write, the report still comes back
                message = f"the write stopped on {type(exc).__name__}: {exc}"
            if message is None:
                written += 1
                continue
        unset.append({"guid": p.guid, "leaves": p.leaves["state"],
                      "parameters": p.leaves["parameters"], "message": message})
    return unset, written


def _rollback_note(rollback: dict, read: bool, changed: bool) -> str:
    """The failed step in plain words."""
    command = rollback["command"]
    if changed:
        return (f"{command} failed and Archicad answered that it rolled back the whole undo "
                "step, but the read shows changes on the elements under partly_applied: "
                "check them in Archicad before sending again.")
    what = (f"{command} failed, so Archicad rolled back the whole undo step"
            if rollback["rolled_back"]
            else f"{EXECUTE} refused the step at {command} before anything ran")
    if not read:
        return (f"Nothing changed, as Archicad answered: {what}. The read after it failed, "
                "so that is not confirmed.")
    return (f"Nothing changed: {what}. failure and failed say why; not_changed lists the "
            "other elements. Fix or leave out the failed elements and send again.")


def _added_classes(run: _Run, after: dict[str, dict] | None) -> list[dict]:
    """The panel classes each curtain wall got, with the classIndex a panel or a cell takes to
    use them: as the read after the commit shows them, also when the answer was lost, or as
    Tapir answered when that read failed."""
    if after is None:
        return [{"guid": guid, "classes": classes}
                for guid, classes in run.added_classes.items() if run.rollback is None]
    out = []
    for guid, p in run.sent.items():
        names = p.expected.get(mf.ADDED_CLASSES)
        if not names:
            continue
        read = mf.current_value(p.command, mf.ADDED_CLASSES, after.get(guid, {})) or {}
        classes = [{"classIndex": read[name].get("classIndex"), "className": name}
                   for name in names if name in read]
        if classes:
            out.append({"guid": guid, "classes": classes})
    return out


def commit(conn: ArchicadConnection, plan: Plan, one_undo_step: bool = False) -> dict:
    """Send the plan and read it back. With `one_undo_step` the commands go as one
    ExecuteCommands call; undo_step_check must have passed the plan."""
    run = _Run(conn, one_step=one_undo_step)
    mates = _group_mates(conn, plan)
    mates_before = _read_details(conn, mates) if mates else {}

    common = [p for p in plan.planned if _has_common(p)]
    run.batches(SET_DETAILS, setdetails_order(common),
                lambda batch: {"elementsWithDetails": [_setdetails_item(p) for p in batch]})
    _move_back(run, plan)
    for command in mf.MODIFY_COMMANDS:
        ready = []
        for p in (p for p in plan.planned if p.command == command):
            reason = _blocked(run, p.guid, command)
            if reason is None:
                ready.append(p)
            else:
                run.skip([p], reason)
        if ready:
            run.batches(command, ready,
                        lambda batch, c=command: {mf.LIST_KEYS[c]: [_modify_item(p)
                                                                    for p in batch]})
    run.flush()

    result: dict = {"dry_run": False, "requested": plan.requested, "modified": 0}
    if run.rollback is not None:
        result["rolled_back"] = run.rollback["rolled_back"]
        result["failure"] = {"command": run.rollback["command"],
                             "message": run.rollback["message"]}
    if run.replaced:
        # Never capped: the caller needs every new GUID to address the picture again.
        result["replaced"] = [{"guid": old, "new_guid": new} for old, new in run.replaced.items()]
    levels = {s["index"]: float(s["level"]) for s in plan.stories}
    try:
        after = (_read_details(conn, [run.read_guid(g) for g in run.sent])
                 if run.sent else {})
        mates_after = _read_details(conn, mates) if mates else {}
    except _ERRORS as exc:
        run.stopped = run.stopped or exc
        shown, rest = cap_list(list(run.sent))
        result["unconfirmed"] = {
            "count": len(run.sent), "guids": shown,
            "note": ("the read after the commit failed, so what landed is unknown; "
                     "run a dry run before retrying, since a story change may already "
                     "have moved these elements")}
        if rest:
            result["unconfirmed"]["not_shown"] = rest
        after = mates_after = None
    added = _added_classes(run, after)
    if added:
        result["added_panel_classes"] = added
    unset, leaves_written = _write_leaves(run, plan)

    verdict = _Verdict()
    if after is not None:
        for guid, p in run.sent.items():
            _judge(run, p, after.get(run.read_guid(guid), {}), levels, verdict)
        result["modified"] = verdict.modified
        if verdict.not_applied:
            result["not_applied"] = [
                {"field": name, "count": len(rows), "sample": rows[:FAILURE_SAMPLE]}
                for name, rows in sorted(verdict.not_applied.items(),
                                         key=lambda item: -len(item[1]))]
        if verdict.partly:
            shown, rest = cap_list(verdict.partly)
            result["partly_applied"] = {"count": len(verdict.partly), "guids": shown}
            if rest:
                result["partly_applied"]["not_shown"] = rest
        if leaves_written:
            verdict.unverified["leaves"] = leaves_written
        if verdict.unverified:
            result["unverified"] = dict(sorted(verdict.unverified.items()))
    if run.rollback is not None:
        result["note"] = _rollback_note(run.rollback, read=after is not None,
                                        changed=bool(verdict.partly))
    if run.failed:
        result["failed"] = group_failures(run.failed, detail_key="command")
    if run.not_changed:
        result["not_changed"] = _group(run.not_changed)
    if run.not_sent:
        result["not_sent"] = _group(run.not_sent)
    if unset:
        result["placed_not_set"] = unset
    if mates_after:
        changed = [g for g in mates
                   if not _same(mates_before.get(g, {}), mates_after.get(g, {}))]
        if changed:
            shown, rest = cap_list(changed)
            result["group_mates_changed"] = {"count": len(changed), "guids": shown}
            if rest:
                result["group_mates_changed"]["not_shown"] = rest
    if run.suspend_left_on is not None:
        result["suspend_groups"] = run.suspend_left_on
    if plan.skipped:
        result["skipped"] = _group(plan.skipped)
    if plan.warnings:
        result["warnings"] = _grouped_warnings(plan.warnings)
    if run.stopped is not None:
        result["stopped"] = error_fields(run.stopped)
    if run.step is not None:
        result["one_undo_step"] = run.step
    if plan.window is not None:
        result["active_window"] = plan.window
    return result
