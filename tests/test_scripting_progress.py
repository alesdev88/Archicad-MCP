"""run_script's progress in the Tapir Palette and its Stop button (Tapir 3.0.0's
ShowScriptProgress: it answers shown and stopRequested, and end puts the palette back).

Tapir forgets a Stop that no ShowScriptProgress answered within a second, for a script
it did not start (TapirPaletteProgress.cpp at 3.0.0), so a thread asks every 0.3 s.
Most tests here run without the thread and call poll_once() where it would have asked.
"""
import threading
import time

from archicad_mcp.connection import ArchicadConnection
from archicad_mcp.gateway.registry import build_registry
from archicad_mcp.scripting.api import (
    DEFAULT_TEXT,
    PaletteProgress,
    Recorder,
    ScriptAPI,
)
from archicad_mcp.scripting.execute import execute
from archicad_mcp.scripting.runner import run
from tests.conftest import FakeCore
from tests.fixtures import api_replays


class Palette:
    """ShowScriptProgress, as Tapir answers it; `press()` clicks Stop."""

    def __init__(self, registered=True):
        self.asks: list[dict] = []
        self.registered = registered
        self.pressed = threading.Event()

    def press(self):
        self.pressed.set()

    def __call__(self, params):
        self.asks.append(params)
        return {"shown": True,
                "stopRequested": self.pressed.is_set() and not params.get("end")}


def _conn(palette: Palette, **tapir_extra) -> ArchicadConnection:
    official = dict(api_replays.OFFICIAL)
    official["API.IsAddOnCommandAvailable"] = lambda p: {
        "available": palette.registered
        or p["addOnCommandId"]["commandName"] != "ShowScriptProgress"}
    tapir = dict(api_replays.TAPIR)
    tapir["ShowScriptProgress"] = palette
    tapir.update(tapir_extra)
    return ArchicadConnection(19723, core=FakeCore(official=official, tapir=tapir))


def _ac(palette: Palette, **tapir_extra):
    conn = _conn(palette, **tapir_extra)
    progress = PaletteProgress(conn, threaded=False)
    recorder = Recorder()
    return ScriptAPI(conn, build_registry(), recorder, progress), progress, recorder


def test_the_palette_shows_the_script_and_is_put_back_at_the_end():
    palette = Palette()
    ac, progress, _ = _ac(palette)
    outcome = execute("result = ac.cmd('GetProjectInfo')['projectName']", ac)
    progress.end()
    assert outcome.error is None and outcome.result == "Test House"
    assert palette.asks == [{"text": DEFAULT_TEXT}, {"end": True}]


def test_a_script_without_ac_calls_never_reaches_archicad():
    palette = Palette()
    ac, progress, _ = _ac(palette)
    execute("result = sum(range(10))", ac)
    progress.end()
    assert palette.asks == [] and ac._conn._core.calls == []


def test_a_stop_noted_between_calls_ends_the_script_at_its_next_call():
    palette = Palette()
    ac, progress, recorder = _ac(palette)
    ac.cmd("DeleteElements", {"elements": []})
    palette.press()
    progress.poll_once()           # the thread's ask, while the script does Python work
    outcome = execute("ac.cmd('DeleteElements', {'elements': []})", ac)
    assert outcome.error.startswith("ScriptStopped: the person pressed Stop")
    assert len(recorder.operations) == 1


def test_the_runner_keeps_no_plan_once_stop_was_pressed_even_without_another_call():
    palette = Palette()
    conn = _conn(palette)

    class Pressed(PaletteProgress):
        """Stop is pressed while the script computes after its last call."""
        def check(self, text=None):
            super().check(text)
            palette.press()
            self.poll_once()

    progress = Pressed(conn, threaded=False)
    code = ("ac.cmd('DeleteElements', {'elements': []})\n"
            "result = 'finished without another call'\n")
    reply = run(code, conn, progress=progress)
    assert reply["error"].startswith("ScriptStopped") and reply["operations"] == []
    assert palette.asks[-1] == {"end": True}


def test_a_stop_the_script_catches_still_stops_every_later_call():
    palette = Palette()
    ac, progress, _ = _ac(palette)
    palette.press()
    outcome = execute("try:\n    ac.progress('x')\nexcept ac.ScriptStopped:\n"
                      "    pass\nresult = ac.cmd('GetProjectInfo')\n", ac)
    assert outcome.error.startswith("ScriptStopped") and progress.stopped is True


def test_a_read_the_person_stops_stops_the_script():
    palette = Palette()
    stopped_read = {"detailsOfElements": [], "cancelled": True}
    ac, progress, _ = _ac(palette, GetDetailsOfElements=stopped_read)
    outcome = execute("try:\n    ac.details(['w-1'])\nexcept Exception:\n    pass\n"
                      "ac.cmd('DeleteElements', {'elements': []})\n", ac)
    assert outcome.error.startswith("ScriptStopped") and progress.stopped is True


def test_a_script_sets_the_text_the_palette_shows():
    palette = Palette()
    ac, progress, _ = _ac(palette)
    execute("ac.progress('Numbering doors')", ac)
    assert palette.asks == [{"text": "Numbering doors"}]
    progress.poll_once()
    assert palette.asks[-1] == {"text": "Numbering doors"}


def test_an_older_tapir_shows_nothing_and_asks_nothing():
    palette = Palette(registered=False)
    ac, progress, _ = _ac(palette)
    outcome = execute("ac.progress('x')\nresult = ac.cmd('GetProjectInfo')['projectName']", ac)
    progress.end()
    assert outcome.result == "Test House" and palette.asks == []


def test_a_refused_ask_never_fails_the_script_and_the_palette_is_still_put_back():
    from multiconn_archicad.errors import TapirCommandError
    palette = Palette()
    ac, progress, _ = _ac(palette)
    ac.cmd("GetProjectInfo")                    # the first ask got through
    calls = []

    def refused(params):
        calls.append(params)
        if not params.get("end"):
            raise TapirCommandError(message="The Tapir Palette is busy.", code=-1)
        return {"shown": False, "stopRequested": False}
    ac._conn._core.tapir_responses["ShowScriptProgress"] = refused
    progress.poll_once()
    outcome = execute("result = ac.cmd('GetProjectInfo')['projectName']", ac)
    progress.end()
    assert outcome.error is None and outcome.result == "Test House"
    assert calls[-1] == {"end": True}


def test_the_thread_catches_a_stop_pressed_during_pure_python_work():
    palette = Palette()
    conn = _conn(palette)
    progress = PaletteProgress(conn, interval=0.02)
    ac = ScriptAPI(conn, build_registry(), Recorder(), progress)
    ac.cmd("GetProjectInfo")                    # starts the thread
    palette.press()
    deadline = time.monotonic() + 2
    while not progress.stopped and time.monotonic() < deadline:
        time.sleep(0.01)                        # the script computing, no ac call
    progress.end()
    assert progress.stopped is True
    assert palette.asks[-1] == {"end": True}


def test_a_killed_script_leaves_the_palette_to_the_server_to_put_back(monkeypatch):
    import subprocess

    import archicad_mcp.scripting.child as child_mod
    cleared = []
    monkeypatch.setattr(child_mod, "clear_palette", cleared.append)

    def run_and_time_out(args, *, timeout, **kwargs):
        raise subprocess.TimeoutExpired(args, timeout)
    monkeypatch.setattr(child_mod.subprocess, "run", run_and_time_out)
    child_mod.run_child("while True:\n    pass", 19743, 1)
    assert cleared == [19743]
