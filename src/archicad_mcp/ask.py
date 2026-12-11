"""Ask the person in a form (MCP elicitation) from inside a synchronous tool.

Tools here are plain functions that FastMCP runs in a worker thread, so they
reach the request's event loop through anyio. Every ask degrades the same way:
no request context, the setting off, or a client that declared no forms all
answer UNAVAILABLE, and a write then commits exactly as it did before forms.
"""
from __future__ import annotations

import sys
import weakref
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from archicad_mcp.core.project import scrub_credentials

DECLINED_NOTE = ("The person did not accept the form, so nothing was changed. "
                 "Do not repeat this call unless they ask for it.")
FAILED_NOTE = ("The confirmation form could not be shown or its answer could not "
               "be read, so nothing was changed. If this client cannot show forms, "
               "turn off 'Confirm changes in forms' (or 'Ask in forms', --no-forms) "
               "and retry.")
FORM_SENTENCE = (" If confirmation forms are on, confirm=true first asks the person "
                 "in a form; if they decline, stop and do not retry unless they ask.")


class Outcome(StrEnum):
    ACCEPTED = "accepted"
    DECLINED = "declined"
    CANCELLED = "cancelled"
    UNAVAILABLE = "unavailable"
    FAILED = "failed"


@dataclass(frozen=True)
class Answer:
    outcome: Outcome
    choice: str | None = None

    @property
    def proceeds(self) -> bool:
        """True when a write may commit: accepted, or no form could be shown."""
        return self.outcome in (Outcome.ACCEPTED, Outcome.UNAVAILABLE)


Message = str | Callable[[], str]
ConfirmStep = Callable[[Message], Answer]

_STATE: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _context():
    # The cores import this module, and so does the run_script child, which
    # serves no MCP and so has no context: FastMCP is imported only where it
    # is already loaded, never by the child.
    if "fastmcp" not in sys.modules:
        return None
    from fastmcp.server.dependencies import get_context
    try:
        return get_context()
    except RuntimeError:
        return None


def declares_forms(capabilities) -> bool:
    """True when a client's capabilities include form elicitation.

    An empty elicitation capability means form mode (clients from before URL
    mode send it so); one that names only url does not.
    """
    elicitation = getattr(capabilities, "elicitation", None)
    return elicitation is not None and (getattr(elicitation, "form", None) is not None
                                        or getattr(elicitation, "url", None) is None)


def _declared_forms(session) -> bool:
    params = getattr(session, "client_params", None)
    return declares_forms(getattr(params, "capabilities", None))


def forms_available() -> bool:
    """A tool call is running, the setting is on and the client declared forms."""
    ctx = _context()
    return (ctx is not None
            and bool(getattr(ctx.fastmcp, "archicad_forms", False))
            and _declared_forms(ctx.session))


def confirmations_available() -> bool:
    """Forms are available and the person turned on confirmation forms."""
    ctx = _context()
    return (ctx is not None
            and bool(getattr(ctx.fastmcp, "archicad_confirm_forms", False))
            and forms_available())


def _ask(message: Message, options: Sequence[str] | None, *,
         confirmation: bool = False) -> Answer:
    if not (confirmations_available() if confirmation else forms_available()):
        return Answer(Outcome.UNAVAILABLE)
    import anyio.from_thread
    ctx = _context()
    try:
        text = scrub_credentials(message() if callable(message) else message)
        choices = None if options is None else [scrub_credentials(o) for o in options]
        result = anyio.from_thread.run(ctx.elicit, text, choices)
        action = getattr(result, "action", None)
        if action == "decline":
            return Answer(Outcome.DECLINED)
        if action == "cancel":
            return Answer(Outcome.CANCELLED)
        if action != "accept":
            return Answer(Outcome.FAILED)
        if choices is None:
            return Answer(Outcome.ACCEPTED)
        picked = getattr(result, "data", None)
        if picked not in choices:
            return Answer(Outcome.FAILED)
        return Answer(Outcome.ACCEPTED, picked)
    except Exception:  # noqa: BLE001 - any failure to show or read a form
        return Answer(Outcome.FAILED)


def confirm(message: Message) -> Answer:
    """Show a form with no fields; accepting it is the confirmation.

    Only when confirmation forms are on as well as forms; else UNAVAILABLE.
    """
    return _ask(message, None, confirmation=True)


def choose(message: str, options: Sequence[str]) -> Answer:
    """Show a single-choice form; the picked option is Answer.choice."""
    return _ask(message, list(options))


def session_state() -> dict | None:
    """A dict that lives as long as the client session, or None outside a call."""
    ctx = _context()
    if ctx is None:
        return None
    return _STATE.setdefault(ctx.session, {})


def declined_reply(answer: Answer) -> dict:
    note = FAILED_NOTE if answer.outcome is Outcome.FAILED else DECLINED_NOTE
    return {"declined": True, "note": note}


def mark(result: dict, answer: Answer) -> dict:
    """result, flagged when the person confirmed it in a form."""
    if answer.outcome is Outcome.ACCEPTED:
        return {**result, "confirmed_in_form": True}
    return result

