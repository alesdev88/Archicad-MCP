"""Offer a save before the first element property value read, on Archicad 29.

Reading element property values (the official GetPropertyValuesOfElements and
Tapir's two reads) has crashed Archicad 29 and lost the unsaved work with it
(docs/known-issues.md). Archicad cannot say whether there is unsaved work, so
the person is asked once per project per MCP session, before the first such
read. ArchicadConnection calls ensure() in front of those commands, so every
path that reads property values gets the offer.

A connection that has sent a write never asks: a Cancel then would hide writes
that already landed and invite the model to repeat them. Tools whose first read
can come after a write call ensure() themselves before writing. Without forms
nothing here calls Archicad.
"""
from __future__ import annotations

from multiconn_archicad.errors import APIErrorBase

from archicad_mcp.ask import Outcome, choose, forms_available, session_state
from archicad_mcp.connection import ArchicadConnection, ArchicadUnavailableError
from archicad_mcp.core.project import identity_of, project_identity, project_label
from archicad_mcp.core.save import save_project

# Bare names: the official command is API.GetPropertyValuesOfElements.
PROPERTY_VALUE_READS = frozenset({"GetPropertyValuesOfElements",
                                  "GetTypedPropertyValuesOfElements"})
# The only version the crash is recorded on; 30 is untested and not asked about.
CRASH_VERSION = 29

SAVE_THEN_READ = "Save, then read"
READ_WITHOUT_SAVING = "Read without saving"
CANCEL = "Cancel"

CANCELLED_READ = ("The property read was cancelled in the form, so nothing was read. "
                  "Save in Archicad, or call again and choose to read.")
SAVE_FAILED = "The save before the property read failed, so nothing was read: "
SAVE_UNCONFIRMED = ("The save before the property read could not be confirmed, so "
                    "nothing was read: ")

_ASK = ("{label} is about to have element property values read. On Archicad 29 this "
        "read has crashed Archicad before, and unsaved work would be lost. Save first?")
_TEAMWORK = " Saving keeps your Teamwork local copy; nothing is sent."
_UNTITLED = (" This project has never been saved; use File > Save As in Archicad to "
             "save it.")
_NO_TAPIR = (" Saving from here needs the Tapir add-on; use File > Save in Archicad if "
             "there is unsaved work.")
# Session state: (port, project identity) pairs saved or read without saving.
_ANSWERS = "saved_or_skipped"


class PropertyReadStopped(Exception):
    """The property read did not run: cancelled in the form, or the save before it
    failed or could not be confirmed.

    Deliberately not an ArchicadUnavailableError or APIErrorBase: the many except
    clauses that swallow those (a lock check left out, a readback skipped) must
    not turn a stopped read into a silent one.
    """


def _key(conn: ArchicadConnection, identity: dict | None) -> tuple:
    """The port plus the project's identity; the port alone without Tapir."""
    if identity is None:
        return (conn.port, None)
    return (conn.port, (identity["name"], identity["is_teamwork"], identity["location"]))


def remember_saved(conn: ArchicadConnection) -> None:
    """Count a save that succeeded as this session's answer for the project."""
    if not forms_available():
        return
    state = session_state()
    if state is None:
        return
    try:
        identity = project_identity(conn)
    except (APIErrorBase, ArchicadUnavailableError):
        return  # the save stands; the next read just asks
    state.setdefault(_ANSWERS, set()).add(_key(conn, identity))


def _message(conn: ArchicadConnection, info: dict | None, untitled: bool) -> str:
    text = _ASK.format(label=project_label(conn))
    if info is None:
        return text + _NO_TAPIR
    if untitled:
        return text + _UNTITLED
    return text + _TEAMWORK if info.get("isTeamwork") else text


def ensure(conn: ArchicadConnection) -> None:
    """Offer the save before this connection's first property value read.

    Returns when the read may go ahead; raises PropertyReadStopped when it must
    not. A form that cannot be shown or answered reads as before forms, and is
    asked again on the next call.
    """
    if not forms_available():
        return
    if conn.save_checked:
        return
    state = session_state()
    if state is None:
        return
    if conn.archicad_version() != CRASH_VERSION:
        conn.save_checked = True
        return
    try:
        info = conn.tapir("GetProjectInfo") if conn.tapir_available() else None
    except APIErrorBase:
        # Read as today when the project cannot be told apart. Nothing is
        # remembered, so the next connection asks if the info can be read then.
        conn.save_checked = True
        return
    key = _key(conn, identity_of(info) if info is not None else None)
    answers = state.setdefault(_ANSWERS, set())
    if key in answers:
        conn.save_checked = True
        return
    untitled = info is not None and bool(info.get("isUntitled"))
    can_save = info is not None and not untitled
    options = ([SAVE_THEN_READ] if can_save else []) + [READ_WITHOUT_SAVING, CANCEL]
    answer = choose(_message(conn, info, untitled), options)
    accepted = answer.outcome is Outcome.ACCEPTED
    if accepted and answer.choice == SAVE_THEN_READ:
        result = save_project(conn, True, False)
        if "error" in result:
            raise PropertyReadStopped(SAVE_FAILED + result["error"])
        if result.get("file_updated") is False:
            # Its own check says the save may not have happened.
            raise PropertyReadStopped(SAVE_UNCONFIRMED + result["note"])
        answers.add(key)
    elif accepted and answer.choice == READ_WITHOUT_SAVING:
        answers.add(key)
    elif answer.outcome in (Outcome.ACCEPTED, Outcome.DECLINED, Outcome.CANCELLED):
        raise PropertyReadStopped(CANCELLED_READ)
    conn.save_checked = True
