"""Pick the project in a form when several are open and a tool got no port.

The model used to choose a port itself, and a wrong pick can write into a real
project (a test project runs beside real ones and its port moves). The person
chooses instead, and the choice holds for the MCP session only while the same
project still answers on that port. A pick that stops holding is replaced only
by a new choice in a form, never by the one project left. Without forms nothing
here runs, so get_connection(None) behaves as it always did.
"""
from __future__ import annotations

from multiconn_archicad.errors import APIErrorBase, CommandTimeoutError

from archicad_mcp.ask import Outcome, choose, forms_available, session_state
from archicad_mcp.connection import (
    PROBE_TIMEOUT,
    ArchicadConnection,
    ArchicadUnavailableError,
    InstanceInfo,
)
from archicad_mcp.core.project import project_identity, scrub_credentials

NO_PROJECT_CHOSEN = ("No project was chosen in the form, so nothing was read or "
                     "changed. Call again to choose, or pass port (list_instances "
                     "lists them).")
# Names no project: it can reach a tool result in verdicts mode.
PICK_LOST = ("The project picked earlier in this conversation no longer answers or "
             "could not be confirmed, and the form to pick again could not be shown, "
             "so nothing was read or changed. Pass port (list_instances lists them).")
_ASK = "Several Archicad projects are open. Which one should this conversation work in?"
_ASK_ONE = "Which Archicad project should this conversation work in?"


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


def is_picked(info: InstanceInfo) -> bool:
    """True when info is this session's pick: its port, and the label it was picked by.

    The label carries the project name, so another project opened on the picked
    port is not marked. Nothing is read from Archicad for it.
    """
    state = session_state()
    memo = state.get("pick") if state is not None else None
    return (bool(memo) and memo["port"] == info.port
            and memo["label"] == scrub_credentials(option_label(info)))


def _message(memo: dict | None, here: dict[int, InstanceInfo]) -> str:
    if memo is None or (isinstance(memo["identity"], _Unknown) and memo["port"] in here):
        # Never picked, or picked when its identity could not be read: it may
        # still be there, so it is not called gone.
        return _ASK if len(here) > 1 else _ASK_ONE
    return (f"The project picked earlier ({memo['label']}) no longer answers on port "
            f"{memo['port']}. Which project should this conversation work in?")


def pick(with_project: list[InstanceInfo]) -> int | None:
    """The port the person chose, or None to carry on as without forms."""
    if not forms_available():
        return None
    state = session_state()
    if state is None:
        return None
    memo = state.get("pick")
    here = {i.port: i for i in with_project}
    # A busy instance answered the probe and timed out after: keep the pick
    # and let get_connection raise today's "probably busy" error, instead of
    # reading its identity and waiting on it.
    if memo and memo["port"] in here and (
            here[memo["port"]].status_error or _identity_at(memo["port"]) == memo["identity"]):
        return memo["port"]
    # With no project open get_connection raises for the instance it found; a
    # lost pick stays remembered, so the project opened next is not used silently.
    if not with_project or (len(with_project) == 1 and not memo):
        return None
    labels = {option_label(i): i for i in with_project}
    answer = choose(_message(memo, here), list(labels))
    if answer.outcome is Outcome.ACCEPTED:
        port = labels[answer.choice].port
        state["pick"] = {"port": port, "identity": _identity_at(port),
                         "label": answer.choice}
        return port
    if answer.outcome in (Outcome.DECLINED, Outcome.CANCELLED):
        raise ArchicadUnavailableError(NO_PROJECT_CHOSEN)
    if memo:
        # The form failed after a pick stopped holding: today's route would take
        # the one project left, which the person never chose.
        raise ArchicadUnavailableError(PICK_LOST)
    return None
