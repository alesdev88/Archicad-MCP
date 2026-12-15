"""Move and delete elements, reporting what Archicad did rather than what was asked.

Tapir DeleteElements answered one success for the whole batch (1.5.10; 1.7.1
answers per element), and ACAPI_Element_Delete passes over elements outside
the active window's database without an error. Seen live 28.09.2026: 12
floor-plan labels, a Layout window active, success, nothing deleted, and this
tool used to report {"deleted": 12}. MoveElements does the same from the floor
plan: success for a layout or section Text, which did not move (19.10.2026).
So both tools first leave out what Archicad would refuse (core.editability),
then delete counts the elements a read no longer finds and move counts
Archicad's per-element results.
"""
from __future__ import annotations

from multiconn_archicad.errors import APIErrorBase

from archicad_mcp.ask import Answer, ConfirmStep, Outcome, declined_reply, mark
from archicad_mcp.connection import (
    ArchicadConnection,
    ArchicadUnavailableError,
    CommandStopped,
)
from archicad_mcp.core.editability import present, refusals
from archicad_mcp.core.element_data import cap_list, error_fields
from archicad_mcp.core.project import project_label
from archicad_mcp.extract import element_payload


def _group(reasons: dict[str, str]) -> list[dict]:
    """Elements grouped by reason, largest group first, GUIDs capped per group."""
    groups: dict[str, list[str]] = {}
    for guid, reason in reasons.items():
        groups.setdefault(reason, []).append(guid)
    out = []
    for reason, guids in sorted(groups.items(), key=lambda item: -len(item[1])):
        shown, rest = cap_list(guids)
        group = {"reason": reason, "count": len(guids), "guids": shown}
        if rest:
            group["not_shown"] = rest
        out.append(group)
    return out


def _skipped_line(reasons: dict[str, str]) -> str:
    """What the form says is left out: reasons and counts, no GUIDs."""
    if not reasons:
        return ""
    groups = "; ".join(f"{g['reason']} ({g['count']})" for g in _group(reasons))
    return f" {len(reasons)} skipped: {groups}."


def _elements(count: int) -> str:
    return f"{count} element" + ("" if count == 1 else "s")


def _outcome(requested: int, key: str, count: int, reasons: dict[str, str],
             window: str | None,
             stopped: APIErrorBase | ArchicadUnavailableError | None = None) -> dict:
    result = {"requested": requested, key: count}
    if reasons:
        result[f"not_{key}"] = _group(reasons)
    if window is not None:
        result["active_window"] = window
    if stopped is not None:
        result["stopped"] = error_fields(stopped)
    return result


def _refused_deletions(response: dict, sent: list[str]) -> dict[str, str]:
    """guid -> Archicad's refusal, where Tapir answers per element (1.7.1 does)."""
    results = response.get("executionResults")
    if not isinstance(results, list):
        return {}
    out = {}
    for guid, outcome in zip(sent, results):
        if isinstance(outcome, dict) and outcome.get("success") is False:
            error = outcome.get("error") or {}
            out[guid] = f"Archicad refused the deletion: {error.get('message', error)}"
    return out


def _dependents(response: dict) -> list[str]:
    """The GUIDs Archicad deleted along with the elements sent because they belong to
    one of them: a wall's or slab's doors, windows and openings, a roof's skylights,
    the railings on a deleted edge. Tapir 2.1.0 names them in deletedDependentElements;
    an older one says nothing of them."""
    entries = response.get("deletedDependentElements")
    if not isinstance(entries, list):
        return []
    guids = []
    for entry in entries:
        element = entry.get("elementId") if isinstance(entry, dict) else None
        guid = element.get("guid") if isinstance(element, dict) else None
        if isinstance(guid, str) and guid:
            guids.append(guid)
    return list(dict.fromkeys(guids))


def _survivor_reason(response: dict,
                     stopped: APIErrorBase | ArchicadUnavailableError | None) -> str:
    if stopped is not None:
        return (f"the delete command failed ({error_fields(stopped)['message']}) "
                "and the element is still there")
    if response.get("success") is False:
        error = response.get("error") or {}
        return f"Archicad refused the deletion: {error.get('message', error)}"
    return ("Archicad reported it deleted, but it is still in the active "
            "window's database")


def _metres(value) -> str:
    """A vector component for the move form: numbers short, anything else as given."""
    return f"{value:g}" if isinstance(value, int | float) else f"{value}"


def move_elements(conn: ArchicadConnection, guids: list[str], vector: dict,
                  confirm: bool = False, ask: ConfirmStep | None = None) -> dict:
    guids = list(dict.fromkeys(guids))
    if not confirm:
        return {"error": f"Refusing to move {len(guids)} element(s) without "
                         "confirm=true. Review the GUIDs and vector, then retry "
                         "with confirm=true."}
    reasons, window = refusals(conn, guids)
    send = [g for g in guids if g not in reasons]
    moved = 0
    answer = Answer(Outcome.UNAVAILABLE)
    if send:
        if ask is not None:
            answer = ask(lambda: (
                f"Move {_elements(len(send))} in {project_label(conn)} by "
                f"x {_metres(vector.get('x', 0))}, y {_metres(vector.get('y', 0))}, "
                f"z {_metres(vector.get('z', 0))} m?{_skipped_line(reasons)}"))
            if not answer.proceeds:
                return declined_reply(answer)
        response = conn.tapir("MoveElements", {"elementsWithMoveVectors": [
            {"elementId": {"guid": g}, "moveVector": vector} for g in send]})
        results = (response or {}).get("executionResults", [])
        for i, guid in enumerate(send):
            outcome = results[i] if i < len(results) else None
            if isinstance(outcome, dict) and outcome.get("success") is True:
                moved += 1
            elif isinstance(outcome, dict) and outcome.get("success") is False:
                error = outcome.get("error") or {}
                reasons[guid] = f"Archicad refused the move: {error.get('message', error)}"
            else:
                reasons[guid] = "Archicad returned no result for it, so the move is unconfirmed"
    return mark(_outcome(len(guids), "moved", moved, reasons, window), answer)


def delete_elements(conn: ArchicadConnection, guids: list[str],
                    confirm: bool = False, ask: ConfirmStep | None = None) -> dict:
    guids = list(dict.fromkeys(guids))
    if not confirm:
        return {"error": f"Refusing to delete {len(guids)} element(s) without "
                         "confirm=true. Deletion is irreversible; retry with "
                         "confirm=true only if certain."}
    reasons, window = refusals(conn, guids)
    send = [g for g in guids if g not in reasons]
    deleted = 0
    stopped = None
    response: dict = {}
    answer = Answer(Outcome.UNAVAILABLE)
    if send:
        if ask is not None:
            answer = ask(lambda: (
                f"Delete {_elements(len(send))} in {project_label(conn)}? Any "
                "doors, windows and openings hosted in them are deleted too. This cannot "
                f"be undone from here.{_skipped_line(reasons)}"))
            if not answer.proceeds:
                return declined_reply(answer)
        try:
            response = conn.tapir("DeleteElements", {"elements": element_payload(send)})
        except (APIErrorBase, ArchicadUnavailableError) as exc:
            # Archicad may have acted before the error; the read says what went.
            response, stopped = {}, exc
        # Read from the database the delete acted on (see editability.present).
        try:
            remaining = present(conn, send)
            survivor = _survivor_reason(response or {}, stopped)
        except CommandStopped as exc:
            # The read after the delete was stopped: what went is unconfirmed.
            remaining, stopped = set(send), stopped or exc
            survivor = ("the read after the delete was stopped in Archicad, so whether it "
                        "was deleted is unconfirmed; read it again")
        refused = _refused_deletions(response or {}, send)
        for guid in send:
            if guid in remaining:
                reasons[guid] = refused.get(guid, survivor)
            else:
                deleted += 1
    result = mark(_outcome(len(guids), "deleted", deleted, reasons, window, stopped),
                  answer)
    along = _dependents(response or {})
    if along:
        shown, rest = cap_list(along)
        result["also_deleted"] = {"count": len(along), "guids": shown}
        if rest:
            result["also_deleted"]["not_shown"] = rest
    return result
