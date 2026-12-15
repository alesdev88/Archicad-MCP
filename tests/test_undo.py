"""undo_last_change: Archicad's Edit > Undo (or Redo) through Tapir 3.0.0's
GetAppCommands and ExecuteAppCommand.

Live 15.12.2026 (MCP-Test, Archicad 29 5101, Tapir 3.0.0): Edit > Undo is command 769
and Edit > Redo 770, developer and product 0, in the category '02 Edit'; the text
editor's own Undo and Redo are 1025 and 1026 ('03 Edit Text'). The Undo text names the
step, e.g. 'Undo ModifyHatches / Ground Floor'; with nothing to redo, Redo is 'Redo' and
not enabled. ExecuteAppCommand given a text runs only while the menu still says it
(AppCommandCommands.cpp at the 3.0.0 tag); two columns created one after the other were
both 'Undo Create Column / Ground Floor', so that guard cannot tell them apart.
"""

from archicad_mcp.ask import Answer, Outcome
from archicad_mcp.connection import ArchicadConnection
from archicad_mcp.core.undo import REDO, UNDO, undo_last_change
from tests.conftest import FakeCore

TAPIR_ON = {"API.GetProductInfo": {"version": 29, "buildNumber": 5101},
            "API.IsAddOnCommandAvailable": {"available": True}}
TEXT_UNDO = {"commandId": 1025, "developerId": 0, "productId": 0}


def _item(cid, text, enabled=True):
    return {"appCommandId": cid, "text": text, "category": "02 Edit",
            "isEnabled": enabled, "isChecked": False, "opensDialog": False}


class Menu:
    """Edit > Undo and Redo, moved on by ExecuteAppCommand as Archicad would."""

    def __init__(self, undo=("Undo CreateColumns / Ground Floor",), redo=(),
                 language="en", refuse=None):
        self.undo, self.redo = list(undo), list(redo)
        self.language, self.refuse = language, refuse
        self.ran = []

    def _text(self, word, stack):
        local = {"Undo": "Rückgängig", "Redo": "Wiederholen"}[word] \
            if self.language == "de" else word
        return local + (stack[-1][len(word):] if stack else "")

    def items(self):
        return [_item(TEXT_UNDO, "Undo"),
                _item(UNDO, self._text("Undo", self.undo), bool(self.undo)),
                _item(REDO, self._text("Redo", self.redo), bool(self.redo)),
                _item({"commandId": 862, "developerId": 0, "productId": 0},
                      "Undo All Crops", False)]

    def get(self, params):
        text = (params or {}).get("text")
        items = self.items()
        if text:
            items = [i for i in items if text.lower() in i["text"].lower()]
        return {"appCommands": items}

    def execute(self, params):
        cid, text = params["appCommandId"], params.get("text")
        current = next(i for i in self.items() if i["appCommandId"] == cid)
        if self.refuse:
            return {"success": False, "error": {"code": -2130312312, "message": self.refuse}}
        if text is not None and text != current["text"]:
            return {"success": False, "error": {
                "code": -2130312312,
                "message": f"The command's menu text is '{current['text']}' now, not '{text}'."}}
        self.ran.append(current["text"])
        if cid == UNDO:
            self.redo.append("Redo" + self.undo.pop()[len("Undo"):])
        elif cid == REDO:
            self.undo.append("Undo" + self.redo.pop()[len("Redo"):])
        return {"success": True}


def _conn(menu: Menu) -> ArchicadConnection:
    return ArchicadConnection(19723, core=FakeCore(official=TAPIR_ON, tapir={
        "GetAppCommands": menu.get, "ExecuteAppCommand": menu.execute,
        "GetProjectInfo": {"projectName": "MCP-Test", "isUntitled": False,
                           "isTeamwork": False}}))


def _yes(message):
    _yes.messages.append(message() if callable(message) else message)
    return Answer(Outcome.ACCEPTED)


def test_without_confirm_it_names_the_step_and_runs_nothing():
    menu = Menu()
    out = undo_last_change(_conn(menu), confirm=False)
    assert out["dry_run"] is True and out["menu_text"] == "Undo CreateColumns / Ground Floor"
    assert "confirm=true" in out["note"] and menu.ran == []


def test_confirmed_it_runs_edit_undo_guarded_by_the_text_it_read():
    menu = Menu(undo=("Undo CreateWalls / Ground Floor", "Undo CreateColumns / Ground Floor"))
    _yes.messages = []
    out = undo_last_change(_conn(menu), confirm=True, ask=_yes)
    assert menu.ran == ["Undo CreateColumns / Ground Floor"]
    assert out["done"] is True and out["ran"] == "Undo CreateColumns / Ground Floor"
    assert out["undo_now"] == "Undo CreateWalls / Ground Floor"
    assert out["redo_now"] == "Redo CreateColumns / Ground Floor"
    assert out["confirmed_in_form"] is True
    assert "Undo CreateColumns / Ground Floor" in _yes.messages[0]
    assert "MCP-Test" in _yes.messages[0]


def test_it_never_runs_the_text_editors_undo():
    menu = Menu()
    undo_last_change(_conn(menu), confirm=True)
    executed = [i for i in menu.items() if i["text"] in menu.ran]
    assert all(i["appCommandId"] == UNDO for i in executed)


def test_redo_takes_back_the_last_undo():
    menu = Menu(undo=(), redo=("Redo CreateColumns / Ground Floor",))
    out = undo_last_change(_conn(menu), confirm=True, redo=True)
    assert out["ran"] == "Redo CreateColumns / Ground Floor"
    assert out["undo_now"] == "Undo CreateColumns / Ground Floor" and out["redo_now"] is None


def test_nothing_to_undo_runs_nothing():
    menu = Menu(undo=())
    out = undo_last_change(_conn(menu), confirm=True)
    assert out["done"] is False and "nothing to undo" in out["note"] and menu.ran == []


def test_a_step_made_in_between_is_not_taken_back():
    menu = Menu()
    conn = _conn(menu)

    def someone_else_first(message):
        menu.undo.append("Undo Move / Ground Floor")
        return Answer(Outcome.ACCEPTED)

    out = undo_last_change(conn, confirm=True, ask=someone_else_first)
    assert menu.ran == [] and "Undo Move / Ground Floor" in out["error"]
    assert "nothing was undone" in out["error"]


def test_a_refused_command_is_reported():
    menu = Menu(refuse="A dialog is open in Archicad; it would run 'Undo' only after "
                       "someone closes it.")
    out = undo_last_change(_conn(menu), confirm=True)
    assert "dialog is open" in out["error"] and menu.ran == []


def test_a_declined_form_runs_nothing():
    menu = Menu()
    out = undo_last_change(_conn(menu), confirm=True,
                           ask=lambda m: Answer(Outcome.DECLINED))
    assert out["declined"] is True and menu.ran == []


def test_the_menu_is_found_by_its_id_in_another_language():
    menu = Menu(language="de")
    out = undo_last_change(_conn(menu), confirm=True)
    assert out["ran"] == "Rückgängig CreateColumns / Ground Floor"


def test_a_menu_without_edit_undo_is_an_error():
    def no_undo(params):
        return {"appCommands": [_item(TEXT_UNDO, "Undo")]}
    conn = ArchicadConnection(19723, core=FakeCore(official=TAPIR_ON, tapir={
        "GetAppCommands": no_undo}))
    assert "Edit > Undo" in undo_last_change(conn, confirm=False)["error"]


async def test_the_tool_is_gated_on_the_tapir_that_has_execute_app_command(monkeypatch):
    import json

    from fastmcp import Client

    import archicad_mcp.server as server_mod
    from archicad_mcp.server import build_server

    core = FakeCore(official={"API.GetProductInfo": {"version": 29, "buildNumber": 5101},
                              "API.IsAddOnCommandAvailable":
                                  lambda p: {"available": p["addOnCommandId"]["commandName"]
                                             not in ("ExecuteAppCommand", "GetAppCommands")}},
                    tapir={"GetAddOnVersion": {"version": "2.2.0"}})
    monkeypatch.setattr(server_mod, "get_connection",
                        lambda port: ArchicadConnection(19723, core=core))
    async with Client(build_server(mode="full")) as client:
        result = await client.call_tool("undo_last_change", {})
    payload = json.loads(result.content[0].text)
    assert "3.0.0" in payload["error"] and "2.2.0" in payload["error"]


def test_the_dry_runs_menu_text_guards_the_confirmed_call():
    menu = Menu()
    conn = _conn(menu)
    seen = undo_last_change(conn, confirm=False)["menu_text"]
    menu.undo.append("Undo Move / Ground Floor")
    out = undo_last_change(conn, confirm=True, menu_text=seen)
    assert menu.ran == [] and "Undo Move / Ground Floor" in out["error"]
    assert out["menu_text"] == "Undo Move / Ground Floor"


def test_the_dry_runs_menu_text_runs_when_unchanged():
    menu = Menu()
    conn = _conn(menu)
    seen = undo_last_change(conn, confirm=False)["menu_text"]
    assert undo_last_change(conn, confirm=True, menu_text=seen)["ran"] == seen
