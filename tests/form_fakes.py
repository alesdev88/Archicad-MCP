"""A scripted elicitation handler for tests that drive forms."""
from __future__ import annotations

from dataclasses import dataclass

from fastmcp.client.elicitation import ElicitResult


@dataclass(frozen=True)
class Shown:
    message: str
    options: list[str] | None


@dataclass(frozen=True)
class _Pick:
    text: str


def pick(text: str) -> _Pick:
    """Accept the first option of an enum form that contains `text`."""
    return _Pick(text)


def _options(params) -> list[str] | None:
    schema = getattr(params, "requestedSchema", None) or {}
    value = (schema.get("properties") or {}).get("value") or {}
    options = value.get("enum")
    if options is None:
        options = [o.get("const") for o in value.get("oneOf", [])] or None
    if options is None and "const" in value:  # FastMCP turns one option into a const
        options = [value["const"]]
    return list(options) if options else None


class Forms:
    """Answers forms from a script, one answer each; the last one repeats."""

    def __init__(self, *answers):
        self.answers = list(answers) or ["accept"]
        self.shown: list[Shown] = []

    async def __call__(self, message, response_type, params, context):
        options = _options(params)
        self.shown.append(Shown(message, options))
        index = min(len(self.shown), len(self.answers)) - 1
        answer = self.answers[index]
        if answer == "accept":
            return {}
        if answer in ("decline", "cancel"):
            return ElicitResult(action=answer)
        if answer == "raise":
            raise RuntimeError("the form handler failed")
        if isinstance(answer, _Pick):
            return next(o for o in options or [] if answer.text in o)
        raise ValueError(f"unknown scripted answer {answer!r}")
