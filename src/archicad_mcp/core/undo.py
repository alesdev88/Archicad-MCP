"""Edit > Undo and Edit > Redo, through Tapir 3.0.0's GetAppCommands and
ExecuteAppCommand.

The menu items are found by their command ids, which do not depend on Archicad's
language (Tapir's definition says so). Live 15.12.2026 (MCP-Test, Archicad 29 5101,
Tapir 3.0.0): Edit > Undo is 769 and Edit > Redo 770, developer and product 0, in the
category '02 Edit'; 1025 and 1026 are the text editor's own Undo and Redo. The Undo
text names the step, e.g. 'Undo ModifyHatches / Ground Floor'.

ExecuteAppCommand is given a menu text, the one the caller saw in the dry run or else
the one read in this call, and runs the command only while the menu still says it
(AppCommandCommands.cpp at the 3.0.0 tag): a step of another name made in between is
not taken back. Steps of the same name cannot be told apart: live, two columns created
one after the other were both 'Undo Create Column / Ground Floor', and the guard let
the second one be undone. Archicad runs the command after Tapir answers, so the menu
read afterwards shows its result.
"""
from __future__ import annotations

from multiconn_archicad.errors import APIErrorBase

from archicad_mcp.ask import Answer, ConfirmStep, Outcome, declined_reply, mark
from archicad_mcp.connection import ArchicadConnection
from archicad_mcp.core.project import project_label

UNDO = {"commandId": 769, "developerId": 0, "productId": 0}
REDO = {"commandId": 770, "developerId": 0, "productId": 0}
# The English word narrows the list to a few items in one call; another language falls
# back to the whole list (about 1500 items in Archicad 29), matched by id all the same.
_WORD = {769: "Undo", 770: "Redo"}


def _menu_item(conn: ArchicadConnection, command: dict) -> dict | None:
    for params in ({"text": _WORD[command["commandId"]]}, {}):
        items = conn.tapir("GetAppCommands", params).get("appCommands") or []
        for item in items:
            if item.get("appCommandId") == command:
                return item
    return None


def _enabled_text(conn: ArchicadConnection, command: dict) -> str | None:
    item = _menu_item(conn, command)
    return item.get("text") if item and item.get("isEnabled") else None


def undo_last_change(conn: ArchicadConnection, confirm: bool, redo: bool = False,
                     menu_text: str | None = None, ask: ConfirmStep | None = None) -> dict:
    word = "redo" if redo else "undo"
    command = REDO if redo else UNDO
    item = _menu_item(conn, command)
    if item is None:
        return {"error": f"This Archicad's menus have no Edit > {word.capitalize()} "
                         f"(command {command['commandId']}) that GetAppCommands lists."}
    text = item.get("text", "")
    if not item.get("isEnabled"):
        return {"done": False, "menu_text": text,
                "note": f"There is nothing to {word}: Edit > {text} is not available now."}
    out: dict = {"dry_run": not confirm, "menu_text": text}
    if not confirm:
        out["note"] = (f"Nothing was {word}ne. Check that '{text}' is the step to take back, "
                       "then call again with confirm=true and this menu_text: it runs only "
                       "while the menu still says that, so a step of another name made in "
                       "between is not taken back (one of the same name cannot be told "
                       "apart).")
        return out
    if menu_text is not None and menu_text != text:
        return {"error": f"The menu says '{text}' now, not '{menu_text}': another step was "
                         f"made since, so nothing was {word}ne. Check the step again.",
                "menu_text": text}

    answer = ask(lambda: f"Run Edit > {text} in {project_label(conn)}?") \
        if ask is not None else Answer(Outcome.UNAVAILABLE)
    if not answer.proceeds:
        return declined_reply(answer)
    try:
        result = conn.tapir("ExecuteAppCommand", {"appCommandId": command, "text": text})
    except APIErrorBase as exc:
        return {"error": f"Archicad did not run Edit > {text}, so nothing was {word}ne: "
                         f"{exc.message}", "menu_text": text}
    if result.get("success") is not True:
        message = (result.get("error") or {}).get("message", "no reason given")
        return {"error": f"Archicad did not run Edit > {text}, so nothing was {word}ne: "
                         f"{message}", "menu_text": text}
    out.update({"done": True, "ran": text,
                "undo_now": _enabled_text(conn, UNDO), "redo_now": _enabled_text(conn, REDO)})
    return mark(out, answer)
