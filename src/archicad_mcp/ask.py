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

import anyio.from_thread
from fastmcp.server.dependencies import get_context
from fastmcp.server.middleware import Middleware

from archicad_mcp.core.project import scrub_credentials

DECLINED_NOTE = ("The person did not accept the form, so nothing was changed. "
                 "Do not repeat this call unless they ask for it.")
FAILED_NOTE = ("The confirmation form could not be shown or its answer could not "
               "be read, so nothing was changed. If this client cannot show forms, "
               "turn off 'Ask in forms' (--no-forms) and retry.")
FORM_SENTENCE = (" In clients that show forms, confirm=true first asks the person "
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
    try:
        return get_context()
    except RuntimeError:
        return None


def _declared_forms(session) -> bool:
    params = getattr(session, "client_params", None)
    capabilities = getattr(params, "capabilities", None)
    return capabilities is not None and capabilities.elicitation is not None


def forms_available() -> bool:
    """A tool call is running, the setting is on and the client declared forms."""
    ctx = _context()
    return (ctx is not None
            and bool(getattr(ctx.fastmcp, "archicad_forms", False))
            and _declared_forms(ctx.session))


def _ask(message: Message, options: Sequence[str] | None) -> Answer:
    if not forms_available():
        return Answer(Outcome.UNAVAILABLE)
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
    """Show a form with no fields; accepting it is the confirmation."""
    return _ask(message, None)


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


class FormsNotice(Middleware):
    """Say on stderr, once per session, whether the client declared forms."""

    async def on_initialize(self, context, call_next):
        result = await call_next(context)
        params = context.message.params
        info = getattr(params, "clientInfo", None)
        name = getattr(info, "name", None) or "unknown"
        declared = params.capabilities.elicitation is not None
        server = getattr(context.fastmcp_context, "fastmcp", None)
        setting = getattr(server, "archicad_forms", False)
        print(f"archicad-mcp: client {name} declared forms: "
              f"{'yes' if declared else 'no'}; Ask in forms: "
              f"{'on' if setting else 'off'}", file=sys.stderr, flush=True)
        return result
