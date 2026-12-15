"""Doors and windows created with their new wall, as one undo step (Tapir 3.0.0).

A wall item of create_elements may carry `openings`: door and window items as
create_elements takes them for those types, each with "kind" "door" or "window" and
without ownerWallId. The walls and their openings then go as one ExecuteCommands call:
CreateWalls, then CreateDoors, then CreateWindows, each opening's ownerWallId a resultOf
reference to its wall in the CreateWalls answer ({"resultOf": {"commandIndex": 0,
"path": "elements[<n>].elementId"}}, the form ExecuteCommands' BatchCommand definition
gives). One Undo takes them all back, and when any command fails Archicad rolls back
all of it, so a wall never stays without the openings it was sent with.

Tapir 3.0.0's ExecuteCommands is the first that runs CreateDoors and CreateWindows, and
only while the floor plan is the current database (its definition says so). An opening
that cannot be sent (its schema, an unknown favourite or library part) holds back its
wall and the wall's other openings: the call is all or nothing for each wall. A learned
`placement` sets a door's leaves with a write of its own after the create, which cannot
go in the same step, so openings take none.
"""
from __future__ import annotations

from dataclasses import dataclass

import jsonschema

from archicad_mcp.connection import ArchicadConnection
from archicad_mcp.tapir_requirements import _key, installed_version

UNDO_NAME = "create_elements"
EXECUTE = "ExecuteCommands"
OPENINGS_SINCE = (3, 0, 0)
WALLS = "CreateWalls"
# kind -> the create_elements type it is checked as.
KINDS = ("door", "window")
# Stands in for the wall while an opening is checked against its schema.
_PLACEHOLDER = {"guid": "00000000-0000-0000-0000-000000000000"}
_PROBLEMS_PER_OPENING = 3


@dataclass
class Opening:
    wall: int        # the index of its wall item
    position: int    # its index in that wall's openings
    kind: str
    item: dict       # without kind


def split(items: list[dict]) -> tuple[list[dict], list[Opening], list[dict]]:
    """(the wall items without `openings`, the openings, problems with their shape)."""
    walls, openings, problems = [], [], []
    for index, item in enumerate(items):
        if not isinstance(item, dict) or "openings" not in item:
            walls.append(item)
            continue
        item = dict(item)
        given = item.pop("openings")
        walls.append(item)
        if not isinstance(given, list):
            problems.append({"index": index, "path": "openings",
                             "message": "openings must be a list of door and window items"})
            continue
        for position, opening in enumerate(given):
            where = {"index": index, "opening": position}
            if not isinstance(opening, dict):
                problems.append({**where, "path": f"openings/{position}",
                                 "message": "an opening must be an object"})
                continue
            opening = dict(opening)
            kind = opening.pop("kind", None)
            if kind not in KINDS:
                problems.append({**where, "path": f"openings/{position}/kind",
                                 "message": "kind must be 'door' or 'window'"})
                continue
            if "ownerWallId" in opening:
                problems.append({**where, "path": f"openings/{position}/ownerWallId",
                                 "message": "an opening goes in the wall it is listed under; "
                                            "leave ownerWallId out"})
                continue
            if "placement" in opening:
                problems.append({**where, "path": f"openings/{position}/placement",
                                 "message": "a placement writes the leaves after the create, "
                                            "which cannot go in the same undo step; create "
                                            "this one with element_type '" + kind + "' after "
                                            "the wall"})
                continue
            openings.append(Opening(index, position, kind, opening))
    return walls, openings, problems


def refusal(conn: ArchicadConnection, window: str | None, database: object) -> str | None:
    """Why walls with openings cannot be sent at all, or None."""
    from archicad_mcp.core.modify_commit import batch_commands
    if database is not None:
        return ("openings go in with their wall only into the floor plan, and database "
                "names another. Nothing was sent.")
    version = installed_version(conn)
    if version is None or _key(version) < OPENINGS_SINCE:
        return (f"openings go in with their wall in one undo step from Tapir "
                f"{'.'.join(map(str, OPENINGS_SINCE))} ({EXECUTE} creates doors and windows "
                f"from it), and this Archicad has {version or 'a Tapir of unknown version'}. "
                "Nothing was sent. install_tapir updates it, or create the walls first and "
                "then the doors and windows with their ownerWallId.")
    if not conn.tapir_command_available(EXECUTE):
        return f"the installed Tapir does not answer for {EXECUTE}. Nothing was sent."
    runnable = batch_commands()
    missing = [c for c in (WALLS, "CreateDoors", "CreateWindows") if c not in runnable]
    if missing:
        return f"{EXECUTE} cannot run {', '.join(missing)}. Nothing was sent."
    if window != "FloorPlan":
        return (f"{EXECUTE} creates doors and windows only while the floor plan is the "
                f"current window, and the current window is {window or 'unknown'}. Switch "
                "to the floor plan and send it again. Nothing was sent.")
    return None


def _specs():
    from archicad_mcp.core.create import CREATE_TYPES
    return {kind: CREATE_TYPES[kind] for kind in KINDS}


def problems(openings: list[Opening]) -> list[dict]:
    """Schema problems of each opening, checked as its own type's item with a stand-in
    for ownerWallId."""
    from archicad_mcp.core.create import _item_schema
    validators = {kind: jsonschema.validators.validator_for(s := _item_schema(spec))(s)
                  for kind, spec in _specs().items()}
    found = []
    for o in openings:
        item = {**o.item, "ownerWallId": _PLACEHOLDER}
        errors = sorted(validators[o.kind].iter_errors(item),
                        key=jsonschema.exceptions.relevance)
        for error in errors[:_PROBLEMS_PER_OPENING]:
            path = "/".join(str(p) for p in error.absolute_path)
            found.append({"index": o.wall, "opening": o.position,
                          "path": f"openings/{o.position}" + (f"/{path}" if path else ""),
                          "message": error.message})
    return found


def _length(wall: dict) -> float | None:
    """A straight wall item's length; None for an arc, a polygonal wall or no
    coordinates."""
    beg, end = wall.get("begCoordinate"), wall.get("endCoordinate")
    if wall.get("arcAngle") or wall.get("geometryType") == "Polygonal" \
            or not isinstance(beg, dict) or not isinstance(end, dict):
        return None
    try:
        return ((end["x"] - beg["x"]) ** 2 + (end["y"] - beg["y"]) ** 2) ** 0.5
    except (KeyError, TypeError):
        return None


def wall_skips(conn: ArchicadConnection, openings: list[Opening], library,
               skipped: dict[int, str], walls: list[dict]) -> tuple[dict[int, str], list[str]]:
    """Walls held back because one of their openings cannot be sent, and warnings.

    An opening whose centre lies off its straight wall holds the wall back too: live
    15.12.2026 (MCP-Test, Archicad 29, Tapir 3.0.0) Archicad created a door at
    centerOffset 40 on a 4 m wall and answered success."""
    from archicad_mcp.core.create import _favorite_skips, _library_part_checks
    skips: dict[int, str] = {}
    warnings: list[str] = []
    for o in openings:
        offset, length = o.item.get("centerOffset"), _length(walls[o.wall])
        if o.wall in skipped or length is None or isinstance(offset, bool) \
                or not isinstance(offset, (int, float)):
            continue
        if not 0 <= offset <= length:
            skips.setdefault(o.wall, f"its {o.kind} (openings item {o.position}) has its "
                                     f"centre at centerOffset {offset:g}, off the wall, "
                                     f"which is {length:.2f} m long; Archicad would place "
                                     "it there all the same")
    for kind, spec in _specs().items():
        mine = [o for o in openings if o.kind == kind and o.wall not in skipped
                and o.wall not in skips]
        items = [o.item for o in mine]
        reasons = dict(_favorite_skips(conn, kind, spec, items))
        library_skips, library_warnings = _library_part_checks(library, items, {})
        reasons.update(library_skips)
        warnings += [f"{kind.capitalize()}s in walls: {w}" for w in library_warnings]
        for i, reason in sorted(reasons.items()):
            o = mine[i]
            skips.setdefault(o.wall, f"its {kind} (openings item {o.position}) cannot be "
                                     f"sent: {reason}; the wall goes only with all its "
                                     "openings")
    return skips, warnings


def commands(walls_payload: dict, ready: list[int],
             openings: list[Opening]) -> tuple[list[dict], list[list[Opening]]]:
    """The ExecuteCommands commands, and for each command after the walls the openings
    it creates, in its item order."""
    position = {index: n for n, index in enumerate(ready)}
    out = [{"command": WALLS, "parameters": walls_payload}]
    carried: list[list[Opening]] = [[]]
    for kind, spec in _specs().items():
        mine = [o for o in openings if o.kind == kind and o.wall in position]
        if not mine:
            continue
        items = [{**o.item, "ownerWallId": {"resultOf": {
            "commandIndex": 0, "path": f"elements[{position[o.wall]}].elementId"}}}
            for o in mine]
        out.append({"command": spec.command, "parameters": {spec.payload_key: items}})
        carried.append(mine)
    return out, carried


def _guid(entry) -> str | None:
    element = entry.get("elementId") if isinstance(entry, dict) else None
    guid = element.get("guid") if isinstance(element, dict) else None
    return guid if isinstance(guid, str) and guid else None


def commit(conn: ArchicadConnection, walls_payload: dict, ready: list[int],
           openings: list[Opening]) -> dict:
    """Send the walls and their openings as one ExecuteCommands call."""
    sent, carried = commands(walls_payload, ready, openings)
    step = {"undo_name": UNDO_NAME, "commands": [c["command"] for c in sent]}
    response = conn.tapir(EXECUTE, {"commands": sent, "undoName": UNDO_NAME})
    response = response if isinstance(response, dict) else {}
    results = [r.get("response") if isinstance(r, dict) else None
               for r in response.get("results") or []]
    if response.get("success") is not True:
        failure = response.get("failure") if isinstance(response.get("failure"), dict) else {}
        return {"dry_run": False, "created": 0, "elements": [], "openings_created": 0,
                "one_undo_step": step, "rolled_back": response.get("rolledBack") is not False,
                "failed": [_failure(failure, results, ready, carried)],
                "note": "Archicad created nothing it kept: the whole step was rolled back."}
    def entries(n: int) -> list:
        answer = results[n] if n < len(results) else None
        return (answer.get("elements") if isinstance(answer, dict) else None) or []

    wall_of = dict(zip(ready, [_guid(e) for e in entries(0)]))
    wall_guids = [wall_of[i] for i in ready if wall_of.get(i)]
    created_openings = []
    for n, mine in enumerate(carried[1:], start=1):
        answered = entries(n)
        for i, o in enumerate(mine):
            created_openings.append({
                "index": o.wall, "opening": o.position, "kind": o.kind,
                "wall": wall_of.get(o.wall),
                "guid": _guid(answered[i]) if i < len(answered) else None})
    return {"dry_run": False, "created": len(wall_guids), "elements": wall_guids,
            "openings_created": len([o for o in created_openings if o["guid"]]),
            "openings": created_openings, "one_undo_step": step}


def _failure(failure: dict, results: list, ready: list[int],
             carried: list[list[Opening]]) -> dict:
    """What failed, with the wall item and opening it was when the answer says."""
    index = failure.get("commandIndex")
    out = {"command": failure.get("command"), "message": failure.get("message",
                                                                   "the step failed")}
    if not (isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(
            carried) and index < len(results)):
        return out
    entries = (results[index] or {}).get("elements") or []
    for i, entry in enumerate(entries):
        error = entry.get("error") if isinstance(entry, dict) else None
        if not error:
            continue
        out["message"] = error.get("message", out["message"])
        if index == 0 and i < len(ready):
            out["index"] = ready[i]
        elif index > 0 and i < len(carried[index]):
            o = carried[index][i]
            out.update({"index": o.wall, "opening": o.position, "kind": o.kind})
        break
    return out
