"""The `ac` object a script sees.

Reads go straight to Archicad. Writes never do: property writes are planned
(checked and turned into finished payloads) and write-classified commands are
schema-checked where a schema exists (Tapir commands only), and both are
appended to a Recorder. The server turns the recording into a changeset that
apply_changeset sends later, so nothing a script does through `ac` can change
the model before the user has seen the preview.
"""
from __future__ import annotations

import functools
import threading
from dataclasses import dataclass, field

from multiconn_archicad.errors import APIErrorBase

from archicad_mcp.connection import (
    ArchicadConnection,
    ArchicadUnavailableError,
    CommandStopped,
)
from archicad_mcp.core.element_data import plan_property_writes
from archicad_mcp.core.query import find_elements
from archicad_mcp.extract import (
    MAX_PROPERTY_FETCH_ELEMENTS,
    PROPERTY_FETCH_CHUNK,
    PropertyFetchTooWideError,
    element_payload,
    fetch_property_values,
)
from archicad_mcp.gateway.execute import _dispatch, _validate, describe_api_command
from archicad_mcp.gateway.registry import CommandInfo


class ArchicadError(Exception):
    """Archicad or Tapir refused a call made from a script. `code` may be None."""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message if code is None else f"{message} (code {code})")
        self.message = message
        self.code = code


def _translated(method):
    # Scripts catch one exception type for every refusal, instead of learning
    # multiconn's error hierarchy. A read the person stopped stops the script: every
    # later call raises ScriptStopped too, and the runner keeps no plan.
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except APIErrorBase as exc:
            raise ArchicadError(exc.message, getattr(exc, "code", None)) from None
        except ArchicadUnavailableError as exc:
            raise ArchicadError(str(exc)) from None
        except CommandStopped as exc:
            self._progress.stop()
            raise ScriptStopped(f"{exc} The script is stopped with it; nothing it planned "
                                "is kept.") from None
    return wrapper


@dataclass
class Recorder:
    """Planned operations, in the order the script asked for them."""
    operations: list[dict] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)

    def add_writes(self, planned: list[dict]) -> None:
        if not planned:
            return
        # Consecutive set_props calls become one operation, so apply sends them
        # in as few batches as possible.
        if self.operations and self.operations[-1]["kind"] == "props":
            self.operations[-1]["writes"].extend(planned)
        else:
            self.operations.append({"kind": "props", "writes": list(planned)})

    def add_command(self, name: str, params: dict | None) -> int:
        self.operations.append({"kind": "command", "name": name, "params": params})
        return sum(1 for op in self.operations if op["kind"] == "command")


class ScriptStopped(Exception):
    """The person pressed Stop in the Tapir Palette while the script ran."""


SHOW_PROGRESS = "ShowScriptProgress"
DEFAULT_TEXT = "Claude: running a script"
STOPPED = ("the person pressed Stop in the Tapir Palette, so the script was ended at its "
           "next call; nothing it planned is kept")
# How often the palette is asked whether Stop was pressed. Tapir forgets a Stop that no
# ShowScriptProgress has answered within a second, for a script it did not start
# (TapirPaletteProgress.cpp at 3.0.0: StopGrace, then ForceScriptStop clears it), so
# the asks come from a thread of their own, well inside that second, whatever the
# script is doing between its calls.
POLL_INTERVAL = 0.3
_JOIN_TIMEOUT = 2.0


class PaletteProgress:
    """The script's progress in the Tapir Palette, and its Stop button (Tapir 3.0.0's
    ShowScriptProgress: a spinner with the text over the Run button, a red Stop button,
    stopRequested once it is clicked).

    Started at the script's first ac call, so a script that never calls ac never
    reaches Archicad. A thread then asks every POLL_INTERVAL seconds, showing the
    current text, and remembers a Stop; the next ac call raises ScriptStopped, and so
    does every later one. A read the person stops counts as a Stop too (stop()).
    Without the command, or once the palette refuses an ask, nothing more is asked;
    end() still puts the palette back if anything was shown."""

    def __init__(self, conn: ArchicadConnection, interval: float = POLL_INTERVAL,
                 threaded: bool = True):
        self._conn = conn
        self._interval = interval
        self._threaded = threaded
        self.text = DEFAULT_TEXT
        self.stopped = False
        self._on: bool | None = None   # None: not asked yet
        self._asked = False            # an ask got through: end() has something to end
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._thread: threading.Thread | None = None

    def _ask(self, params: dict) -> dict:
        with self._lock:
            try:
                answer = self._conn.tapir(SHOW_PROGRESS, params)
            except (APIErrorBase, ArchicadUnavailableError):
                self._on = False  # a progress display must never fail the script
                return {}
            self._asked = True
        return answer if isinstance(answer, dict) else {}

    def poll_once(self) -> None:
        """One ask: show the text, and note a Stop."""
        if self.stopped or not self._on:
            return
        if self._ask({"text": self.text}).get("stopRequested") is True:
            self.stopped = True

    def _poll(self) -> None:
        while not self._done.wait(self._interval):
            self.poll_once()
            if self.stopped or not self._on:
                return

    def _start(self) -> None:
        try:
            self._on = self._conn.tapir_command_available(SHOW_PROGRESS)
        except (APIErrorBase, ArchicadUnavailableError):
            self._on = False
        if not self._on:
            return
        self.poll_once()
        if self._threaded and not self.stopped:
            self._thread = threading.Thread(target=self._poll, name="palette-progress",
                                            daemon=True)
            self._thread.start()

    def check(self, text: str | None = None) -> None:
        """Before an ac call: start on the first, take a new text, and raise
        ScriptStopped once the person pressed Stop."""
        if text is not None:
            self.text = text
        if self._on is None:
            self._start()
        if self.stopped:
            raise ScriptStopped(STOPPED)

    def stop(self) -> None:
        """The person stopped a read the script ran: the script is stopped too."""
        self.stopped = True

    def end(self) -> None:
        self._done.set()
        if self._thread is not None:
            self._thread.join(_JOIN_TIMEOUT)
        if self._asked:
            self._asked = False
            with self._lock:
                try:
                    self._conn.tapir(SHOW_PROGRESS, {"end": True})
                except (APIErrorBase, ArchicadUnavailableError):
                    pass


class _NoProgress:
    stopped = False

    def check(self, text: str | None = None) -> None:
        pass

    def stop(self) -> None:
        self.stopped = True

    def end(self) -> None:
        pass


def _checked(method):
    """Ask the palette for a Stop before the call."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        self._progress.check()
        return method(self, *args, **kwargs)
    return wrapper


def _change(item) -> dict:
    if isinstance(item, dict):
        return {"guid": item["guid"], "property": item["property"],
                "value": item["value"]}
    guid, prop, value = item
    return {"guid": guid, "property": prop, "value": value}


class ScriptAPI:
    ArchicadError = ArchicadError
    ScriptStopped = ScriptStopped

    def __init__(self, conn: ArchicadConnection, registry: dict[str, CommandInfo],
                 recorder: Recorder, progress: PaletteProgress | None = None):
        self._conn = conn
        self._registry = registry
        self._recorder = recorder
        self._progress = progress if progress is not None else _NoProgress()

    def progress(self, text: str) -> None:
        """Show text in the Tapir Palette (Tapir 3.0.0) and end the script there if the
        person pressed Stop; nothing on an older Tapir or with the palette closed."""
        self._progress.check(str(text))

    @property
    def port(self) -> int:
        return self._conn.port

    @_checked
    @_translated
    def find(self, groups: list[dict], selection_only: bool = False) -> list[str]:
        result = find_elements(self._conn, groups, selection_only)
        if "error" in result:
            raise ValueError(result["error"])
        return result["guids"]

    @_checked
    @_translated
    def props(self, guids, names) -> dict[str, dict[str, object]]:
        return fetch_property_values(self._conn, list(guids), list(names),
                                     tapir_fallback=True)

    @_checked
    @_translated
    def details(self, guids) -> dict[str, dict]:
        guids = list(guids)
        # Same ceiling as property reads: the element-count limit is about how
        # much one read asks of Archicad, and a script is no exception.
        if len(guids) > MAX_PROPERTY_FETCH_ELEMENTS:
            raise PropertyFetchTooWideError(
                f"Refusing to read element details across {len(guids)} elements "
                f"(limit {MAX_PROPERTY_FETCH_ELEMENTS}). Read in scoped chunks, or "
                "raise ARCHICAD_MCP_MAX_PROPERTY_ELEMENTS if you accept the risk.")
        out: dict[str, dict] = {}
        for start in range(0, len(guids), PROPERTY_FETCH_CHUNK):
            chunk = guids[start:start + PROPERTY_FETCH_CHUNK]
            response = self._conn.tapir("GetDetailsOfElements",
                                        {"elements": element_payload(chunk)})
            for guid, item in zip(chunk, response.get("detailsOfElements", [])):
                out[guid] = item
        return out

    @_checked
    @_translated
    def cmd(self, name: str, params: dict | None = None):
        info = self._registry.get(name)
        if info is None:
            raise ValueError(describe_api_command(self._registry, name)["error"])
        error = _validate(info, params)
        if error is not None:
            raise ValueError(error["error"])
        if info.access == "read":
            return _dispatch(self._conn, info, params)
        # Tapir commands were validated above, so a malformed payload fails
        # in the preview rather than halfway through apply_changeset. Official
        # commands have no schema here and are checked only by Archicad.
        return {"recorded": self._recorder.add_command(name, params)}

    @_checked
    @_translated
    def set_props(self, changes) -> dict:
        planned, skipped = plan_property_writes(self._conn, [_change(c) for c in changes])
        self._recorder.add_writes(planned)
        self._recorder.skipped.extend(skipped)
        return {"planned": len(planned), "skipped": len(skipped)}
