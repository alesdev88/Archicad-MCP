import pytest

from archicad_mcp.connection import (
    ArchicadConnection,
    ArchicadUnavailableError,
    get_connection,
    probe_port,
)
from tests.conftest import FakeCore

PRODUCT_INFO = {"version": 29, "buildNumber": 5003, "languageCode": "INT"}
TAPIR_ON = {"API.GetProductInfo": PRODUCT_INFO,
            "API.IsAddOnCommandAvailable": {"available": True}}
TAPIR_OFF = {"API.GetProductInfo": PRODUCT_INFO,
             "API.IsAddOnCommandAvailable": {"available": False}}


def test_probe_port_with_tapir():
    core = FakeCore(official=TAPIR_ON,
                    tapir={"GetProjectInfo": {"projectName": "Test House", "untitled": False,
                                              "teamwork": False},
                           "GetAddOnVersion": {"version": "1.8.2"}})
    info = probe_port(19723, core=core)
    assert info is not None
    assert info.version == 29 and info.tapir_available is True
    assert info.project_name == "Test House"
    assert info.tapir_version == "1.8.2"


def test_probe_port_without_tapir_still_reports_instance():
    info = probe_port(19723, core=FakeCore(official=TAPIR_OFF))
    assert info is not None
    assert info.tapir_available is False and info.project_name is None


def test_probe_port_no_listener_returns_none(monkeypatch):
    from multiconn_archicad.errors import APIConnectionError

    class DeadCore:
        def post_command(self, *a, **k):
            raise APIConnectionError(message="connection refused", code=None)

    assert probe_port(19723, core=DeadCore()) is None


def test_connection_official_and_tapir_roundtrip():
    core = FakeCore(official=TAPIR_ON, tapir={"GetStories": {"stories": []}})
    conn = ArchicadConnection(19723, core=core)
    assert conn.official("API.GetProductInfo")["version"] == 29
    assert conn.tapir("GetStories") == {"stories": []}


def test_tapir_call_without_addon_gives_actionable_error():
    conn = ArchicadConnection(19723, core=FakeCore(official=TAPIR_OFF))
    with pytest.raises(ArchicadUnavailableError, match="Tapir add-on"):
        conn.tapir("GetStories")


def test_get_connection_no_instances(monkeypatch):
    monkeypatch.setattr("archicad_mcp.connection.discover_instances", lambda **kw: [])
    with pytest.raises(ArchicadUnavailableError, match="Start Archicad"):
        get_connection(None)


def test_get_connection_multiple_instances(monkeypatch):
    from archicad_mcp.connection import InstanceInfo
    two = [InstanceInfo(19723, 29, 1, None, False, None),
           InstanceInfo(19724, 29, 1, None, False, None)]
    monkeypatch.setattr("archicad_mcp.connection.discover_instances", lambda **kw: two)
    with pytest.raises(ArchicadUnavailableError, match="19723"):
        get_connection(None)


def test_dead_archicad_is_not_reported_as_missing_tapir():
    """A transport failure means Archicad is gone, not that Tapir is absent."""
    from multiconn_archicad.errors import APIConnectionError

    class DeadCore:
        def post_command(self, *a, **k):
            raise APIConnectionError(message="Server disconnected", code=None)

    conn = ArchicadConnection(19723, core=DeadCore())
    with pytest.raises(ArchicadUnavailableError, match="not responding"):
        conn.tapir_available()
    with pytest.raises(ArchicadUnavailableError, match="not responding"):
        conn.tapir("GetStories")


def test_instance_with_no_open_project_is_reported_not_hidden():
    """Live-verified: Archicad refuses even GetProductInfo (code 4001) when no
    project is open. It must still be listed, with project_open=False."""
    from multiconn_archicad.errors import StandardAPIError

    class NoProjectCore:
        def post_command(self, *a, **k):
            raise StandardAPIError(message="Invalid program status (no open project)",
                                   code=4001)

    info = probe_port(19723, core=NoProjectCore())
    assert info is not None, "a project-less instance must still be discovered"
    assert info.project_open is False
    assert info.port == 19723
    # The raw refusal is kept: it is the only record of WHY the probe failed.
    assert info.status_error == "code 4001: Invalid program status (no open project)"


def test_discovery_survives_a_project_less_instance(monkeypatch):
    """One project-less instance must not break discovery of the healthy ones."""
    from archicad_mcp.connection import InstanceInfo, discover_instances

    def fake_probe(port, core=None, diagnose=True):
        if port == 19723:
            return InstanceInfo(19723, 0, 0, None, False, None, project_open=False)
        if port == 19724:
            return InstanceInfo(19724, 29, 4006, "Test", True, "1.5.3")
        return None

    monkeypatch.setattr("archicad_mcp.connection.probe_port", fake_probe)
    found = discover_instances()
    assert [i.port for i in found] == [19723, 19724]


def test_get_connection_prefers_the_instance_with_a_project(monkeypatch):
    from archicad_mcp.connection import InstanceInfo, get_connection
    two = [InstanceInfo(19723, 0, 0, None, False, None, project_open=False),
           InstanceInfo(19724, 29, 4006, "Test", True, "1.5.3")]
    monkeypatch.setattr("archicad_mcp.connection.discover_instances", lambda **kw: two)
    monkeypatch.setattr("archicad_mcp.connection.probe_port", lambda p, core=None: two[1])
    assert get_connection(None).port == 19724  # not an ambiguous-port error


def test_get_connection_on_project_less_port_is_actionable(monkeypatch):
    from archicad_mcp.connection import InstanceInfo, get_connection
    info = InstanceInfo(19723, 0, 0, None, False, None, project_open=False)
    monkeypatch.setattr("archicad_mcp.connection.probe_port", lambda p, core=None, diagnose=True: info)
    with pytest.raises(ArchicadUnavailableError, match="no project is open"):
        get_connection(19723)


def test_refused_probe_error_names_the_modal_dialog_cause(monkeypatch):
    """Live 2026-08-31 (AC 29.0/5101): with the Object Settings dialog open,
    Archicad refuses even GetProductInfo although a project IS open, with the
    same code 4001 as the no-project case. The probe cannot tell the two
    apart, so the error must name both causes and carry the raw refusal
    instead of flatly claiming that no project is open."""
    from multiconn_archicad.errors import StandardAPIError

    class DialogBlockedCore:
        def post_command(self, *a, **k):
            raise StandardAPIError(message="Invalid program status", code=4001)

    from archicad_mcp.connection import get_connection
    info = probe_port(19723, core=DialogBlockedCore())
    assert info is not None and info.project_open is False
    monkeypatch.setattr("archicad_mcp.connection.probe_port",
                        lambda p, core=None, diagnose=True: info)
    with pytest.raises(ArchicadUnavailableError) as excinfo:
        get_connection(19723)
    message = str(excinfo.value)
    assert "modal dialog" in message
    assert "no project is open" in message
    assert "close any open dialog" in message.lower()
    assert "code 4001: Invalid program status" in message


def test_probe_port_bounds_every_request_with_a_timeout():
    """The desktop app gives the server a few seconds to answer initialize.
    Discovery ran before the transport with httpx timeout=None, so one
    Archicad that accepted TCP but did not answer (mid-launch, opening a big
    project) stalled startup past that deadline (seen live 2026-09-09 with an
    idle Archicad 30 next to Archicad 29)."""
    from archicad_mcp.connection import PROBE_TIMEOUT, probe_port

    class RecordingCore:
        def __init__(self):
            self.timeouts = []

        def post_command(self, command, parameters=None, timeout=None):
            self.timeouts.append(timeout)
            if command == "API.GetProductInfo":
                return {"version": 29, "buildNumber": 4006}
            return {"available": False}

        def post_tapir_command(self, command, parameters=None, timeout=None):
            self.timeouts.append(timeout)
            return {}

    core = RecordingCore()
    assert probe_port(19723, core=core) is not None
    assert core.timeouts, "probe made no requests"
    assert all(t == PROBE_TIMEOUT for t in core.timeouts), core.timeouts
    assert 0 < PROBE_TIMEOUT <= 5


def test_probe_port_treats_a_timed_out_instance_as_absent():
    from multiconn_archicad.errors import CommandTimeoutError

    from archicad_mcp.connection import probe_port

    class HungCore:
        def post_command(self, *a, **k):
            raise CommandTimeoutError("timed out")

    assert probe_port(19723, core=HungCore()) is None


def _busy_after_product_info(params):
    """Archicad answered GetProductInfo, then hung on the Tapir probe (seen
    live 2026-12-03: a real project on 19723 was briefly busy)."""
    from multiconn_archicad.errors import CommandTimeoutError
    raise CommandTimeoutError("timed out")


BUSY = {"API.GetProductInfo": PRODUCT_INFO,
        "API.IsAddOnCommandAvailable": _busy_after_product_info}


def test_probe_port_reports_an_instance_that_times_out_on_the_tapir_probe():
    info = probe_port(19723, core=FakeCore(official=BUSY))
    assert info is not None, "it answered GetProductInfo, so it is there"
    assert info.port == 19723 and info.version == 29 and info.build == 5003
    # It answered GetProductInfo, which Archicad refuses (4001) without a
    # project, so it is not reported as project-less.
    assert info.project_open is True
    assert "timed out" in info.status_error
    assert "API.IsAddOnCommandAvailable" in info.status_error
    # A timeout says nothing about Tapir: no advice to (re)install it.
    assert info.tapir_hint is None and info.tools_needing_newer_tapir == []


def test_probe_port_treats_an_instance_lost_after_product_info_as_absent():
    from multiconn_archicad.errors import APIConnectionError

    def gone(params):
        raise APIConnectionError(message="Server disconnected", code=None)

    core = FakeCore(official={"API.GetProductInfo": PRODUCT_INFO,
                              "API.IsAddOnCommandAvailable": gone})
    assert probe_port(19723, core=core) is None


def test_discovery_survives_an_instance_that_times_out_on_the_tapir_probe(monkeypatch):
    """One busy instance must not break discovery of the others: the real
    project on 19723 was busy and MCP-Test on 19724 went unlisted."""
    from multiconn_archicad.errors import APIConnectionError

    from archicad_mcp.connection import discover_instances

    class DeadCore:
        def post_command(self, *a, **k):
            raise APIConnectionError(message="connection refused", code=None)

    def core_for(port):
        if port == 19723:
            return FakeCore(official=BUSY)
        if port == 19724:
            return FakeCore(official=TAPIR_ON,
                            tapir={"GetProjectInfo": {"projectName": "MCP-Test"},
                                   "GetAddOnVersion": {"version": "2.1.0"}})
        return DeadCore()

    monkeypatch.setattr("archicad_mcp.connection.CoreCommands", core_for)
    found = discover_instances(diagnose=False)
    assert [i.port for i in found] == [19723, 19724]
    assert found[0].status_error and found[1].project_name == "MCP-Test"


def test_get_connection_on_a_busy_port_says_it_timed_out(monkeypatch):
    monkeypatch.setattr("archicad_mcp.connection.CoreCommands",
                        lambda port: FakeCore(official=BUSY))
    with pytest.raises(ArchicadUnavailableError) as excinfo:
        get_connection(19723)
    message = str(excinfo.value)
    assert "19723" in message and "timed out" in message
    # Busy is not crashed, and not a missing project or add-on.
    for wrong in ("crashed", "Restart", "no project is open", "Tapir add-on"):
        assert wrong not in message


def test_get_connection_never_picks_another_instance_for_a_busy_one(monkeypatch):
    """A busy instance still holds a project: without a port, the call must
    ask which one, not quietly run against the other (it may be the real
    office project beside MCP-Test)."""
    from archicad_mcp.connection import InstanceInfo
    busy = probe_port(19723, core=FakeCore(official=BUSY))
    two = [busy, InstanceInfo(19724, 29, 5003, "MCP-Test", True, "2.1.0")]
    monkeypatch.setattr("archicad_mcp.connection.discover_instances", lambda **kw: two)
    with pytest.raises(ArchicadUnavailableError, match="Multiple Archicad instances"):
        get_connection(None)


def test_get_connection_with_only_a_busy_instance_says_it_timed_out(monkeypatch):
    busy = probe_port(19723, core=FakeCore(official=BUSY))
    monkeypatch.setattr("archicad_mcp.connection.discover_instances", lambda **kw: [busy])
    with pytest.raises(ArchicadUnavailableError, match="timed out"):
        get_connection(None)


@pytest.mark.usefixtures("mac_host")
def test_tapir_missing_message_names_the_asset():
    conn = ArchicadConnection(19723, core=FakeCore(official=TAPIR_OFF))
    with pytest.raises(ArchicadUnavailableError) as exc:
        conn.tapir("GetStories")
    text = str(exc.value)
    assert "Archicad 29 on port 19723" in text
    assert "TapirAddOn_AC29_Mac.zip" in text and "install-tapir --archicad 29" in text


def test_archicad_version_is_cached_and_survives_errors():
    core = FakeCore(official=TAPIR_ON)
    conn = ArchicadConnection(19723, core=core)
    assert conn.archicad_version() == 29 and conn.archicad_version() == 29
    assert [c for c, _ in core.calls].count("API.GetProductInfo") == 1
    assert ArchicadConnection(19723, core=FakeCore(official={})).archicad_version() is None


@pytest.mark.usefixtures("mac_host")
def test_probe_port_fills_hint_when_tapir_missing():
    info = probe_port(19723, core=FakeCore(official=TAPIR_OFF))
    assert info.tapir_hint and "install-tapir --archicad 29" in info.tapir_hint
    assert info.tools_needing_newer_tapir == []


def test_probe_port_gives_no_hint_when_tapir_is_there():
    core = FakeCore(official=TAPIR_ON,
                    tapir={"GetProjectInfo": {"projectName": "P"}, "GetAddOnVersion": {"version": "1.7.1"}})
    assert probe_port(19723, core=core).tapir_hint is None


def test_get_connection_does_not_build_diagnostics(monkeypatch):
    # Connecting for a tool call needs no install hint (a folder scan) and no
    # extra command probes; only list_instances and the banner want them.
    monkeypatch.setattr("archicad_mcp.connection.CoreCommands",
                        lambda port: FakeCore(official=TAPIR_OFF))

    def no_hint(*a, **k):
        raise AssertionError("install_hint called while connecting")

    monkeypatch.setattr("archicad_mcp.tapir_install.hint.install_hint", no_hint)
    conn = get_connection(19723)
    assert conn.port == 19723
