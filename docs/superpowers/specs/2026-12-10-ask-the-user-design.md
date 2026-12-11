# Ask the User: Design

**Date:** 2026-12-10
**Status:** Approved by Aleš, 10.12.2026.
**Repo:** https://github.com/alesdev88/Archicad-MCP.git

## Purpose

Let the server stop mid tool call and ask the person at the keyboard, through
MCP elicitation (a form the client shows), in three places:

1. **Confirmations.** A confirm-gated tool shows what it is about to do and
   commits only when the person accepts.
2. **Project picker.** With several Archicad projects open and no port given,
   the person picks the project instead of the call failing.
3. **Save first.** Before the first element property read of a session on
   Archicad 29, the person is offered a save, because that read can crash
   Archicad and take unsaved work with it.

## Why

Today `confirm=true` is passed by the model. The person's only check is the
client's generic approval prompt for a destructive tool, which shows the
arguments (GUIDs, a command name), not what the call will do. A form that says
"Delete 14 elements in MCP-Test, 3 skipped as locked" puts the decision with
the person and shows them what they are deciding.

The picker removes a real risk: MCP-Test runs beside real projects, and its
port moves. Today a call without a port fails and the model picks a port
itself; a wrong pick writes into a real project.

The save prompt turns the README's "save before reading properties" warning
into something the server does, instead of something the model has to
remember.

## Goals

- The nine confirm-gated tools ask the person before they commit, in every
  client that shows forms.
- A call that reaches several open projects without a port asks which one.
- The first element property read per project per session on Archicad 29
  offers to save first.
- Clients that cannot show forms behave exactly as today.

## Non-goals

- Forms on the `dry_run` tools (set data, modify, create, favourites,
  attributes, definitions, classifications, IFC export, schedule edits). They
  are the everyday edit loop; the client's approval prompt still covers them.
  (Decided by Aleš, 10.12.2026.)
- Detecting unsaved changes. Archicad has no query for them (the gateway's own
  command notes say so), so the save prompt asks once per session, not "only
  when there is something to lose".
- MCP skills and tasks. Both need protocol 2026-07-28 and so FastMCP 4; this
  pins `fastmcp>=3.0,<4` and stays on 3.4.4.
- URL-mode elicitation. Nothing here needs a browser.

## Anti-goals

- **A form the model can talk its way past.** When the client shows forms and
  the setting is on, no argument skips the form. Only the person or the
  setting can.
- **Failing open on a write.** If a form was expected and something went wrong
  (the request errored, the answer was malformed), the write does not happen.
- **Leaking identity in verdicts mode.** The picker shows project names to the
  person in the form. They never appear in a tool result in verdicts mode.
- **Nagging.** One save prompt per project per session, one pick per session,
  no confirmation form on a dry run. (The save prompt can come up during a
  dry run, because dry runs read properties too; see Save first.)

## Constraints

- **Stack:** FastMCP 3.4.4 on `mcp` 1.28.1, protocol 2025-11-25. Elicitation
  (form mode) is in that protocol and in FastMCP's `Context.elicit`.
- **Tools are synchronous.** FastMCP runs them in a worker thread. A spike on
  10.12.2026 confirmed that from inside that thread `get_context()` returns
  the request's context, `anyio.from_thread.run(ctx.elicit, ...)` shows the
  form and returns the answer, an enum choice works, and a client without the
  capability is detected through
  `ctx.session.client_params.capabilities.elicitation is None`.
- **Clients.** Claude Code declares form elicitation on stdio. ChatGPT and
  older clients may not; they get today's behaviour. `claude -p` declares
  forms but cancels them, so unattended runs need the setting below. Whether
  the Claude Desktop extension shows forms is unverified; the live check
  covers Claude Code, and Desktop is checked if time allows.
- **Form schemas are flat:** strings, numbers, booleans and enums only. The
  message text carries the detail.
- **HTTP transport** serves several sessions from one process. Anything
  remembered (the pick, the save answer) is per client session, never global.
- **The scripting child** (`run_script`) runs in its own process with no MCP
  context. It cannot ask. `apply_changeset`, which runs in the server, can.
- **Claude Code's own approval prompt** for a destructive tool still appears
  before the form. Two prompts for one delete is accepted: the first approves
  calling the tool, the second approves what it found it would do.

## Approaches

1. **A shared ask helper, called by each tool between its plan and its commit
   (picked).** The form shows exactly the plan that will be committed, with
   no second pass over Archicad. The same helper serves the picker (in
   `get_connection`) and the save prompt (in the property read path), both of
   which sit deep inside calls a wrapper cannot see. Cost: each of the nine
   core functions gains an ask step.
2. **A wrapper around the nine tools.** On `confirm=true` it would run the
   tool's dry run, ask, then call again to commit. The tool code stays
   untouched, but Archicad is read twice, so what the person approves can
   differ from what lands, and `move_elements` and `delete_elements` have no
   dry run to reuse. The picker and save prompt would still need approach 1.
3. **Rewrite the tools as async with a `Context` parameter.** Rejected: the
   spike showed the sync tools can already ask, and the rewrite would touch
   every tool and the whole connection layer for nothing.

Approach 1 was Claude's call; Aleš left the how to Claude (10.12.2026).

## Design

### The ask helper

A small module (suggested `archicad_mcp/ask.py`) with two calls usable from
any synchronous code running inside a tool call:

- `confirm(message) -> Answer` shows a form with no fields (accept, decline,
  cancel).
- `choose(message, options) -> Answer` shows a single-choice enum and returns
  the chosen option.

`Answer` is one of: **accepted** (with the choice, for `choose`),
**declined**, **cancelled**, or **unavailable**. Unavailable means no form can
be shown: no request context (CLI, tests calling cores directly), the client
did not declare elicitation, or the setting is off. An exception while asking
is reported as **failed**, which callers treat like declined for writes and
like unavailable for the picker (it falls back to today's error).

### The setting

A boolean, on by default:

- extension field `ask_in_forms`, title "Ask in forms", in `manifest.json`
  `user_config`, passed as `ARCHICAD_MCP_FORMS`;
- CLI `--no-forms` for `claude mcp add` and unattended runs (`claude -p`).

Off makes every ask **unavailable**, which is exactly today's behaviour.

### Confirmation forms

The flow of a confirm-gated tool becomes:

- `confirm=false`: unchanged (report, refuse, or dry run, as today).
- `confirm=true`: the tool works out its plan as today (refusals, what it
  would write, sha256 checks). Then:
  - **unavailable:** commit, as today;
  - **accepted:** commit;
  - **declined, cancelled, failed:** commit nothing and return
    `{"declined": true, "note": ...}` saying the person declined in the form,
    nothing changed, and the call should not be repeated unless the person
    asks. A failed form says so instead of "declined".

When a form was shown and accepted, the result carries
`"confirmed_in_form": true`, so the transcript shows who decided.

| Tool | Ask after | The form says |
|---|---|---|
| `delete_elements` | refusals worked out | how many elements will be deleted (by type when it is known without a property read), how many are skipped and why, that doors, windows and openings hosted in them are deleted too, the project |
| `move_elements` | refusals worked out | how many move, the vector in metres, how many are skipped and why, the project |
| `save_project` | project info read | the project, local file or Teamwork local copy (nothing sent) |
| `reserve_elements` | what would be reserved is known | how many elements or which sets, who holds the rest |
| `release_elements` | what would be released is known | how many elements or which sets |
| `install_tapir` | the plan is checked (sha256) | the Tapir version, the Archicad version and Add-Ons folder, whether it replaces one, that Archicad needs a restart |
| `update_extension` | the release is checked | installed and new version, that Claude Desktop's install dialog opens next |
| `execute_write_api_command` | schema validated | the command name, its group, the parameters (compact JSON, cut to a few hundred characters) |
| `apply_changeset` | the changeset is loaded and checked | how many changes of each kind, the project |

`apply_changeset` exists only when scripts are on. It was not on the list Aleš
picked from (Claude's survey missed it) and is included as Claude's call,
because it is the same kind of gate; flagged for Aleš.

Tool descriptions of the nine gain one sentence: in clients that show forms,
`confirm=true` asks the person, and a declined form means stop.

The ask is wired in by the tool layer (`server.py` passes an ask step into
the core function), not hard-coded in the cores. Internal callers such as
`deploy_gdl_object`'s delete probe (`gdl/tools.py`), which calls the core
`delete_elements(..., confirm=True)` itself, must never show a form.
`reserve_elements` and `release_elements` commit elements and object sets in
one call: they ask once, before either commit. (From review.)

**Claude Desktop.** Whether the Desktop extension shows forms is unknown, and
its logs do not record what the client declares. The server logs to stderr,
once per session, whether the client declared forms. A live check in the
Claude Desktop extension is a gate before merge. If Desktop declares forms
but does not show them, "Ask in forms" ships off by default in
`manifest.json` (the CLI default stays on). (Claude's call, after review.)

### Project picker

In `get_connection(None)`, at the point that today raises "Multiple Archicad
instances running", and only when no default port was set (`--port`):

- `choose` among the instances with a project open, labelled
  `<project name> (Archicad <version>, port <port>)`; an untitled project as
  `Untitled (Archicad <version>, port <port>)`.
- **accepted:** connect to that port and remember the port and the project's
  identity (`core/project.project_identity`) for this client session. Later
  calls without a port use it silently only while the same project answers
  there. If it stops answering, or a different project now answers on that
  port (MCP-Test closed and a real project opened, in the same Archicad or a
  new one that took the port), the next call asks again. Without Tapir there
  is no identity: the port alone is remembered and the option label says the
  project name is unknown because Tapir is missing. (Claude's call, after
  review.)
- **declined or cancelled:** the tool returns an error saying no project was
  chosen.
- **unavailable or failed:** today's error, unchanged.

An explicit `port` argument always wins and does not change the remembered
pick. `list_instances` marks the remembered instance (full mode only).

### Save first

Before the first element property read of a client session against a given
project, on Archicad 29 only (the only version the crash is recorded on; 30 is
untested and not asked about):

- `choose` with the options **Save, then read**, **Read without saving**,
  **Cancel**. The message names the project, says the read has crashed
  Archicad 29 before and unsaved work would be lost, and for Teamwork that a
  save keeps the local copy and sends nothing.
- An untitled project cannot be saved from here: the message says so and the
  options are **Read without saving** and **Cancel**.
- "The same project" is the port plus the project's identity
  (`core/project.project_identity`: name, Teamwork flag, scrubbed location).
  An answer given for MCP-Test does not carry over to another project opened
  later on the same port. Without Tapir there is no identity and the port
  alone is used. (Claude's call, after review.)
- **Save, then read:** save as `save_project(confirm=true)` does, without a
  second form. If the save fails, the read does not run and the tool returns
  the save error.
- **Read without saving**, or a successful save: remembered for this session
  and port; no more prompts there.
- **Cancel or decline:** the read does not run; the tool returns an error
  saying the person cancelled before the property read. Not remembered, so
  the next read asks again.
- **unavailable or failed:** read as today.
- A successful `save_project` call earlier in the session counts as saved.

The hook sits at the lowest point where element property values are requested
(official `GetPropertyValuesOfElements` and Tapir's), so every tool that reads
them is covered, including `execute_read_api_command` with that command.
Property definition reads and attribute property reads do not trigger it:
they are not on the crash path (`core/definitions.py`,
`core/definition_edit.py` and `schemes/validate.py` already say so).

Built-in property reads do trigger it: the `General_Locked` lock checks in the
plans of move, delete, set and modify (and on every element in
`modify_elements`' dry run) and the Element ID read after `create_elements`.
`docs/known-issues.md` treats all of these as able to crash Archicad, and the
prompt comes once per project per session, so the cost is one extra prompt.
(Claude's call, after review.)

Three cases need the prompt earlier than the read itself (Claude's calls,
after review):

- **Reads after a write.** A tool whose first property read can come after it
  has written (`create_elements` reads Element IDs after creating,
  `apply_changeset` reads back what it wrote, and any others found while
  building) asks before it writes. A Cancel must never hide writes that
  already landed and invite the model to repeat them.
- **`run_script`.** Its reads run in the child process, which cannot ask. On
  Archicad 29 it asks once, in the server, before the child starts, under the
  same per-project memory. It asks even for a script that reads no
  properties; that is accepted, because the bulk tool is the biggest exposure
  to the crash.
- **Locked elements in move and delete.** The save prompt, when it comes,
  comes before the confirmation form, never after the person accepted.

## Tests

Through FastMCP's in-memory `Client` with an `elicitation_handler`, as the
spike did, against the existing Archicad fakes:

- each of the nine tools: accept commits; decline and cancel commit nothing
  and say so; no handler (no capability) commits as today; setting off
  commits as today without a form; a handler that raises commits nothing;
- `confirm=false` never shows a form;
- `deploy_gdl_object`'s internal delete never shows a form; reserve and
  release ask once for elements and sets together;
- picker: several projects ask, the choice is used and remembered, an
  explicit port wins, a vanished pick asks again, a different project on the
  remembered port asks again, no capability keeps today's error, verdicts
  mode results never carry project names;
- save prompt: asked once per session and project, a different project on
  the same port asks again, save failure stops the read, untitled offers no
  save, cancel asks again next time, Archicad 30 never asks, no capability
  reads as today, definition reads never ask, `create_elements` and
  `apply_changeset` ask before writing, `run_script` asks before the child
  starts.

Then the usual gates (`uv lock --check`, `uv run pytest`, `uv build`, ruff
with no new findings) and two live checks against MCP-Test:

- **Claude Code:** one accepted and one declined delete of a throwaway
  element, a picker with two projects open, and the save prompt on a fresh
  session.
- **Claude Desktop extension** (a gate before merge): install a dev bundle,
  read the stderr line saying whether forms were declared, and if they were,
  run one declined delete.

## Docs

README "Safe by default", `docs/tools.md` for the nine tools,
`docs/known-issues.md` (the save prompt next to the crash), `docs/install.md`
(the setting and `--no-forms` for `claude -p`), `manifest.json` and its test.

## Left to the builder

Exact wording of every form, module and function names, where the per-session
memory lives (keyed on the session object), how element types are summarised
for the delete form, and the exact hook point in the property read path, as
long as the behaviour above holds.

## Change after the live check (11.12.2026)

The owner tried the forms in Claude Code. The project picker and the save offer
stay: each comes up at most once per session and guards against writing into
the wrong project or losing unsaved work. The confirmation form before every
confirm-gated change did not stay: Claude Code already asks once to approve the
tool call, so a delete got two prompts. Confirmations now have their own switch,
`confirm_in_forms` (`--confirm-forms`, `ARCHICAD_MCP_CONFIRM_FORMS`), off by
default, and it only takes effect while "Ask in forms" is on.
