"""Pick the project in a form when several are open and a tool got no port.

The model used to choose a port itself, and a wrong pick can write into a real
project (a test project runs beside real ones and its port moves). The person
chooses instead, and the choice holds for the MCP session only while the same
project still answers on that port. Without forms nothing here runs, so
get_connection(None) behaves as it always did.
"""
from __future__ import annotations

from multiconn_archicad.errors import APIErrorBase, CommandTimeoutError

from archicad_mcp.ask import Outcome, choose, forms_available, session_state
from archicad_mcp.connection import (PROBE_TIMEOUT, ArchicadConnection, ArchicadUnavailableError,
                                     InstanceInfo)
from archicad_mcp.core.project import project_identity

NO_PROJECT_CHOSEN = ("No project was chosen in the form, so nothing was read or "
                     "changed. Call again to choose, or pass port (list_instances "
                     "lists them).")
_ASK = "Several Archicad projects are open. Which one should this conversation work in?"


class _Unknown:
    """An identity that could not be read: equal to nothing, itself included."""

    def __eq__(self, other):
        return False

    __hash__ = None


def option_label(info: InstanceInfo) -> str:
    if not info.tapir_available or info.project_name is None:
        name = "Project name unknown, Tapir is missing"
    else:
        name = info.project_name or "Untitled"
    return f"{name} (Archicad {info.version}, port {info.port})"


def _identity_at(port: int):
    try:
        identity = project_identity(ArchicadConnection(port, timeout=PROBE_TIMEOUT))
    except (APIErrorBase, ArchicadUnavailableError, CommandTimeoutError):
        return _Unknown()
    if identity is None:
        return None
    return (identity["name"], identity["is_teamwork"], identity["location"])


def picked_port() -> int | None:
    state = session_state()
    memo = state.get("pick") if state is not None else None
    return memo["port"] if memo else None


def pick(with_project: list[InstanceInfo]) -> int | None:
    """The port the person chose, or None to carry on as without forms."""
    if not forms_available():
        return None
    state = session_state()
    if state is None:
        return None
    lost = state.pop("pick", None)
    here = {i.port: i for i in with_project}
    if lost and lost["port"] in here:
        # A busy instance answered the probe and timed out after: keep the pick
        # and let get_connection raise today's "probably busy" error, instead
        # of reading its identity and waiting on it.
        if here[lost["port"]].status_error or _identity_at(lost["port"]) == lost["identity"]:
            state["pick"] = lost
            return lost["port"]
    if not with_project or (len(with_project) == 1 and not lost):
        return None
    message = _ASK if not lost else (
        f"The project picked earlier ({lost['label']}) no longer answers on port "
        f"{lost['port']}. Which project should this conversation work in?")
    labels = {option_label(i): i for i in with_project}
    answer = choose(message, list(labels))
    if answer.outcome is Outcome.ACCEPTED:
        port = labels[answer.choice].port
        state["pick"] = {"port": port, "identity": _identity_at(port),
                         "label": answer.choice}
        return port
    if answer.outcome in (Outcome.DECLINED, Outcome.CANCELLED):
        raise ArchicadUnavailableError(NO_PROJECT_CHOSEN)
    return None
