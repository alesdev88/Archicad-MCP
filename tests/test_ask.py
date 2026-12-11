from types import SimpleNamespace

import pytest
from fastmcp import Client, FastMCP
from mcp.types import (
    ClientCapabilities,
    ElicitationCapability,
    FormElicitationCapability,
    UrlElicitationCapability,
)
from multiconn_archicad.errors import TapirCommandError

from archicad_mcp import ask
from archicad_mcp.ask import Answer, Outcome
from archicad_mcp.connection import ArchicadConnection
from archicad_mcp.core.project import project_label
from archicad_mcp.forms_notice import FormsNotice
from archicad_mcp.server import build_server, resolve_forms
from tests.conftest import FakeCore
from tests.form_fakes import Forms, Shown, pick


def make_server(forms_on=True, confirm_on=True):
    mcp = FastMCP("t")
    mcp.archicad_forms = forms_on
    mcp.archicad_confirm_forms = confirm_on

    @mcp.tool
    def do_confirm() -> str:
        return ask.confirm("Go?").outcome.value

    @mcp.tool
    def do_choose() -> dict:
        answer = ask.choose("Which?", ["A", "B"])
        return {"outcome": answer.outcome.value, "choice": answer.choice}

    return mcp


async def run_confirm(mcp, handler=None):
    async with Client(mcp, elicitation_handler=handler) as client:
        return (await client.call_tool("do_confirm", {})).data


async def test_confirm_accepted():
    forms = Forms("accept")
    assert await run_confirm(make_server(), forms) == "accepted"
    assert forms.shown == [Shown("Go?", None)]


async def test_confirm_declined():
    assert await run_confirm(make_server(), Forms("decline")) == "declined"


async def test_confirm_cancelled():
    assert await run_confirm(make_server(), Forms("cancel")) == "cancelled"


async def test_confirm_unavailable_without_a_handler():
    assert await run_confirm(make_server()) == "unavailable"


async def test_confirm_unavailable_with_the_setting_off():
    forms = Forms("accept")
    assert await run_confirm(make_server(False), forms) == "unavailable"
    assert forms.shown == []


async def test_confirm_unavailable_with_confirmations_off_even_with_forms_available():
    forms = Forms("accept")
    assert await run_confirm(make_server(True, False), forms) == "unavailable"
    assert forms.shown == []


async def test_choose_still_asks_with_confirmations_off():
    forms = Forms(pick("B"))
    async with Client(make_server(True, False), elicitation_handler=forms) as client:
        data = (await client.call_tool("do_choose", {})).data
    assert data == {"outcome": "accepted", "choice": "B"}


async def test_confirm_failed_when_the_handler_raises():
    assert await run_confirm(make_server(), Forms("raise")) == "failed"


def test_confirm_unavailable_outside_a_tool_call():
    assert ask.confirm("x").outcome is Outcome.UNAVAILABLE


@pytest.mark.parametrize("forms_on, confirm_on", [(True, True), (True, False)])
async def test_a_message_callable_is_not_built_without_forms(forms_on, confirm_on):
    mcp = FastMCP("t")
    mcp.archicad_forms = forms_on
    mcp.archicad_confirm_forms = confirm_on

    def boom():
        raise AssertionError("built without a form")

    @mcp.tool
    def go() -> str:
        return ask.confirm(boom).outcome.value

    async with Client(mcp) as client:
        assert (await client.call_tool("go", {})).data == "unavailable"


async def test_choose_returns_the_picked_option():
    forms = Forms(pick("B"))
    async with Client(make_server(), elicitation_handler=forms) as client:
        data = (await client.call_tool("do_choose", {})).data
    assert data == {"outcome": "accepted", "choice": "B"}
    assert forms.shown == [Shown("Which?", ["A", "B"])]


async def test_messages_and_options_are_scrubbed():
    mcp = FastMCP("t")
    mcp.archicad_forms = True
    secret = "teamwork://u@x.com:eyJabcdefgh.eyJx.sig@host/p"

    @mcp.tool
    def go() -> str:
        return ask.choose(f"Open {secret}?", [secret, "B"]).outcome.value

    forms = Forms(pick("host"))
    async with Client(mcp, elicitation_handler=forms) as client:
        await client.call_tool("go", {})
    shown = forms.shown[0]
    for text in [shown.message, *shown.options]:
        assert "eyJ" not in text and "u@x.com" not in text


async def test_session_state_is_per_session():
    mcp = FastMCP("t")
    mcp.archicad_forms = True

    @mcp.tool
    def remember() -> bool:
        state = ask.session_state()
        seen = "n" in state
        state["n"] = 1
        return seen

    async with Client(mcp) as client:
        assert (await client.call_tool("remember", {})).data is False
        assert (await client.call_tool("remember", {})).data is True
    async with Client(mcp) as client:
        assert (await client.call_tool("remember", {})).data is False


def test_session_state_is_none_outside_a_tool_call():
    assert ask.session_state() is None


def test_declined_reply_and_mark():
    assert ask.declined_reply(Answer(Outcome.DECLINED)) == {"declined": True, "note": ask.DECLINED_NOTE}
    assert ask.declined_reply(Answer(Outcome.CANCELLED)) == {"declined": True, "note": ask.DECLINED_NOTE}
    assert ask.declined_reply(Answer(Outcome.FAILED)) == {"declined": True, "note": ask.FAILED_NOTE}
    assert ask.mark({"x": 1}, Answer(Outcome.ACCEPTED)) == {"x": 1, "confirmed_in_form": True}
    assert ask.mark({"x": 1}, Answer(Outcome.UNAVAILABLE)) == {"x": 1}


def test_proceeds():
    assert Answer(Outcome.ACCEPTED).proceeds and Answer(Outcome.UNAVAILABLE).proceeds
    assert not any(Answer(o).proceeds for o in
                   (Outcome.DECLINED, Outcome.CANCELLED, Outcome.FAILED))


@pytest.mark.parametrize("handler, expected", [(Forms("accept"), "yes"), (None, "no")])
async def test_forms_notice_says_whether_the_client_declared_forms(capsys, handler, expected):
    mcp = build_server(mode="full")
    async with Client(mcp, elicitation_handler=handler):
        pass
    err = capsys.readouterr().err
    assert f"declared forms: {expected}" in err
    assert "Ask in forms: on" in err
    assert "Confirm in forms: off" in err


async def test_forms_notice_says_when_confirmations_are_on(capsys):
    mcp = build_server(mode="full", confirm_forms=True)
    async with Client(mcp, elicitation_handler=Forms("accept")):
        pass
    assert "Ask in forms: on; Confirm in forms: on" in capsys.readouterr().err


FORM, URL = FormElicitationCapability(), UrlElicitationCapability()


@pytest.mark.parametrize("elicitation, expected", [
    (None, False),
    (ElicitationCapability(), True),  # an empty capability is form mode
    (ElicitationCapability(form=FORM), True),
    (ElicitationCapability(form=FORM, url=URL), True),
    (ElicitationCapability(url=URL), False),
])
def test_only_form_elicitation_counts_as_forms(elicitation, expected):
    session = SimpleNamespace(client_params=SimpleNamespace(
        capabilities=ClientCapabilities(elicitation=elicitation)))
    assert ask._declared_forms(session) is expected


async def _initialize(params):
    async def call_next(context):
        return "initialized"
    context = SimpleNamespace(message=SimpleNamespace(params=params), fastmcp_context=None)
    return await FormsNotice().on_initialize(context, call_next)


async def test_forms_notice_counts_a_url_only_client_as_without_forms(capsys):
    params = SimpleNamespace(clientInfo=SimpleNamespace(name="c"), capabilities=(
        ClientCapabilities(elicitation=ElicitationCapability(url=URL))))
    assert await _initialize(params) == "initialized"
    assert "client c declared forms: no" in capsys.readouterr().err


class _Malformed:
    @property
    def capabilities(self):
        raise RuntimeError("malformed initialize params")


@pytest.mark.parametrize("params", [None, SimpleNamespace(clientInfo=None), _Malformed()])
async def test_forms_notice_never_breaks_initialize(params):
    assert await _initialize(params) == "initialized"


@pytest.mark.parametrize("raw", [None, "", " ", "true", "1", "yes"])
def test_resolve_forms_on(raw):
    assert resolve_forms(raw) is True


@pytest.mark.parametrize("raw", ["false", "0", "no", "off", "FALSE"])
def test_resolve_forms_off(raw):
    assert resolve_forms(raw) is False


def test_build_server_carries_the_setting():
    assert build_server(mode="full").archicad_forms is True
    assert build_server(mode="full", forms=False).archicad_forms is False


def test_build_server_confirmations_are_off_by_default():
    assert build_server(mode="full").archicad_confirm_forms is False
    assert build_server(mode="full", confirm_forms=True).archicad_confirm_forms is True


def test_the_form_texts_name_the_confirmation_switch():
    assert ask.FORM_SENTENCE == (" If confirmation forms are on, confirm=true first asks "
                                 "the person in a form; if they decline, stop and do not "
                                 "retry unless they ask.")
    assert "turn off 'Confirm changes in forms' (or 'Ask in forms', --no-forms)" in ask.FAILED_NOTE


def _conn(tapir):
    official = {"API.IsAddOnCommandAvailable": {"available": tapir is not None},
                "API.GetProductInfo": {"version": 29}}
    return ArchicadConnection(19724, core=FakeCore(official=official, tapir=tapir or {}))


def test_project_label():
    conn = _conn({"GetProjectInfo": {"projectName": "MCP-Test", "projectLocation": "/x/y.pln"}})
    assert project_label(conn) == "MCP-Test (Archicad 29, port 19724)"
    assert project_label(_conn(None)) == "the project on port 19724"


def test_project_label_when_tapir_fails():
    def fail(_):
        raise TapirCommandError(message="boom", code=None)
    assert project_label(_conn({"GetProjectInfo": fail})) == "the project on port 19724"
