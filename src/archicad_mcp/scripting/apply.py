"""Send a stored changeset, exactly as it was previewed, and check the result."""
from __future__ import annotations

from multiconn_archicad.errors import APIErrorBase

from archicad_mcp import save_first
from archicad_mcp.ask import Answer, ConfirmStep, Outcome, declined_reply, mark
from archicad_mcp.connection import ArchicadUnavailableError
from archicad_mcp.core.element_data import (
    REPORT_CAP,
    cap_list,
    error_fields,
    group_failures,
    read_back_properties,
    send_property_writes,
)
from archicad_mcp.core.project import project_identity, project_label
from archicad_mcp.gateway.execute import _dispatch
from archicad_mcp.scripting.changesets import ChangesetError, ChangesetStore, summarize

# Failed elements shown per recorded command; the count covers the rest.
COMMAND_SAMPLE = 5


def _command_outcome(name: str, response) -> dict:
    """A recorded command's entry, counting the elements it refused.

    Many write commands answer with one executionResults entry per element and
    still succeed as a call, so a refusal there would otherwise read as ok.
    Like a property batch, per-element refusals do not stop the run.
    """
    results = response.get("executionResults") if isinstance(response, dict) else None
    if not isinstance(results, list):
        return {"name": name, "ok": True}
    bad = [r for r in results if isinstance(r, dict) and r.get("success") is False]
    entry = {"name": name, "ok": not bad, "failed": len(bad)}
    if bad:
        entry["sample"] = bad[:COMMAND_SAMPLE]
    return entry


def _report(applied: int, failed: list[dict], mismatched: list[dict],
            commands: list[dict], stopped: dict | None = None) -> dict:
    shown_mismatched, mismatched_rest = cap_list(mismatched, REPORT_CAP)
    result = {"applied": applied, "failed": group_failures(failed),
              "mismatched": shown_mismatched, "commands": commands}
    if mismatched_rest:
        result["mismatched_not_shown"] = mismatched_rest
    if stopped is not None:
        result["stopped"] = stopped
    return result


def _identity_change(recorded: dict, current: dict | None) -> str | None:
    """Why the open project is not the recorded one, or None when it is."""
    if current is None:
        return "its identity could not be read"
    for key in ("name", "is_teamwork", "location"):
        if current.get(key) != recorded.get(key):
            return (f"{key} was {recorded.get(key)!r} when planned and is "
                    f"{current.get(key)!r} now")
    return None


def _form_message(changeset_id: str, cs, conn) -> str:
    writes = cs.property_writes()
    elements = len({w["guid"] for w in writes})
    text = (f"Apply changeset {changeset_id} to {project_label(conn)}? "
            f"{len(writes)} property value(s) on {elements} element(s)")
    counts = cs.command_counts()
    if counts:
        text += "; commands: " + ", ".join(f"{n} ×{k}" for n, k in counts.items())
    return text + "."


def apply_changeset(store: ChangesetStore, changeset_id: str, confirm: bool,
                    registry: dict, probe, connect,
                    ask: ConfirmStep | None = None) -> dict:
    try:
        cs = store.lookup(changeset_id)
    except ChangesetError as exc:
        return {"error": str(exc)}
    if not confirm:
        return {"error": "This changeset changes the project and was not confirmed. "
                         "Re-send with confirm=true to apply it.",
                "changeset": summarize(cs)}
    info = probe(cs.port)
    if info is None or not info.project_open:
        return {"error": f"No Archicad with an open project answers on port "
                         f"{cs.port}. Nothing was written."}
    if info.status_error:
        # Busy: the probe never got as far as the project name.
        return {"error": f"Archicad on port {cs.port} answered, then "
                         f"{info.status_error}. Nothing was written. Retry once "
                         "it is free."}
    # Checked by name because that is what the API offers. Without Tapir both
    # names are None and the check cannot tell projects apart.
    if info.project_name != cs.project:
        return {"error": f"Port {cs.port} now has project {info.project_name!r} "
                         f"open, but this changeset was planned against "
                         f"{cs.project!r}. Nothing was written."}
    conn = connect(cs.port)
    if cs.identity is not None:
        # A scratch copy and the live Teamwork project can share a name, so
        # when Tapir gave an identity at plan time the whole of it must match.
        try:
            current = project_identity(conn)
        except (APIErrorBase, ArchicadUnavailableError):
            current = None
        change = _identity_change(cs.identity, current)
        if change is not None:
            return {"error": f"The project open on port {cs.port} is not the one "
                             f"this changeset was planned against: {change}. "
                             "Nothing was written."}
    # The readback after the writes is a property read, and the hook never
    # asks once something is written: offer the save first, before the form.
    save_first.ensure(conn)
    answer = (ask(lambda: _form_message(changeset_id, cs, conn))
              if ask is not None else Answer(Outcome.UNAVAILABLE))
    if not answer.proceeds:
        # Not taken: a declined or failed form leaves the changeset usable.
        return declined_reply(answer)
    try:
        # Single use from here on, whatever happens: a half-applied changeset
        # must not be re-sent blindly. Taken under the store's lock, so two
        # concurrent applies cannot both get past this point.
        store.take(changeset_id)
    except ChangesetError as exc:
        return {"error": str(exc)}
    def _done(*args, **kwargs) -> dict:
        return mark(_report(*args, **kwargs), answer)

    applied = 0
    failed: list[dict] = []
    mismatched: list[dict] = []
    commands: list[dict] = []
    for op in cs.operations:
        if op["kind"] == "props":
            count, refused, error = send_property_writes(conn, op["writes"])
            applied += count
            failed.extend(refused)
            # Every write in a batch that was sent is either applied or
            # refused, so this is exactly the writes that reached Archicad.
            sent = op["writes"][:count + len(refused)]
            stopped_at = "property writes"
            try:
                mismatched.extend(read_back_properties(conn, sent, refused))
            except (APIErrorBase, ArchicadUnavailableError) as exc:
                if error is None:
                    error, stopped_at = exc, "readback"
            if error is not None:
                return _done(applied, failed, mismatched, commands,
                               stopped={"at": stopped_at, **error_fields(error)})
            continue
        # Check registry before attempting dispatch.
        name = op["name"]
        if name not in registry:
            message = "command is not in this server's registry"
            commands.append({"name": name, "ok": False, "code": None,
                             "message": message})
            return _done(applied, failed, mismatched, commands,
                           stopped={"at": name, "code": None, "message": message})
        try:
            response = _dispatch(conn, registry[name], op["params"])
        except (APIErrorBase, ArchicadUnavailableError) as exc:
            # Later operations may depend on this one, so nothing after it runs.
            fields = error_fields(exc)
            commands.append({"name": name, "ok": False, **fields})
            return _done(applied, failed, mismatched, commands,
                           stopped={"at": name, **fields})
        commands.append(_command_outcome(name, response))
    return _done(applied, failed, mismatched, commands)
