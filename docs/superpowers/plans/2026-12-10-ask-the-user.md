# Ask the User Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The server asks the person in an MCP form before a confirm-gated tool commits, when several Archicad projects are open and no port was given, and before the first element property read per project per session on Archicad 29.

**Architecture:** One small module (`ask.py`) shows forms from inside the synchronous tools through `anyio.from_thread.run(ctx.elicit, ...)` and keeps per-session memory keyed on the MCP session. The nine confirm-gated cores take an optional `ask` step that the tool layer passes in and internal callers leave out. The picker sits in `connection.get_connection(None)`; the save prompt sits in `ArchicadConnection` itself, in front of every element property value command, with explicit calls before writing where a tool reads after it writes.

**Tech Stack:** Python 3.14, FastMCP 3.4.4 (`mcp` 1.28.1, protocol 2025-11-25), anyio, pytest with pytest-asyncio (`asyncio_mode = "auto"`), FastMCP's in-memory `Client` with `elicitation_handler`.

**Spec:** `docs/superpowers/specs/2026-12-10-ask-the-user-design.md` (approved 10.12.2026). Read it with this plan.

## Global Constraints

- `fastmcp>=3.0,<4` stays as pinned. No new dependencies.
- Tools stay synchronous. No tool gains a `Context` parameter.
- Form schemas are flat: a form with no fields (`confirm`) or one string enum (`choose`).
- A client that does not declare forms, a server built with forms off, and a call with no MCP request context behave exactly as today and make no extra Archicad calls.
- Anything remembered (the pick, the save answers) lives per MCP session (`ctx.session`), never in module-level state shared across sessions.
- Form messages and options never carry a project location or a credential; they go through `scrub_credentials` before they are sent.
- In verdicts mode no project name appears in any tool result, including picker errors.
- The save prompt runs on Archicad 29 only (`conn.archicad_version() == 29`).
- The setting: manifest field `ask_in_forms` ("Ask in forms", boolean, default true), env `ARCHICAD_MCP_FORMS`, CLI `--no-forms`. Off means every ask is unavailable.
- Gates before merge: `uv lock --check`, `uv run pytest`, `uv build`, `uvx ruff check src tests` with no findings beyond main's.

## Review Focus

1. **A client that declares forms but cancels them all (`claude -p`).** Every confirm-gated write then refuses. Expected: `--no-forms` (or the manifest switch) restores today's commits. Test in Task 2: `test_delete_with_forms_off_never_asks`.
2. **Clients without forms must see zero change**, including the call sequence Archicad receives (existing tests count `FakeCore.calls`). Expected: no `GetProductInfo` or `GetProjectInfo` added by the hook or by form messages. Tests in Task 2 (`test_delete_without_forms_deletes_as_today`) and Task 7 (`test_without_forms_reads_as_today_with_no_extra_calls`).
3. **The picked project replaced on the same port** (MCP-Test closed, a real project opened on its port). Expected: the next call without a port asks again, never writes silently. Test in Task 6: `test_a_different_project_on_the_picked_port_asks_again`.
4. **A save-prompt Cancel after writes have landed.** Expected: impossible; once a connection has sent a write command, a later property read on it reads without asking. Test in Task 7: `test_no_prompt_after_a_write_on_the_same_connection`.
5. **Two sessions on one HTTP server.** Expected: one session's pick or save answer never applies to another. Tests in Task 1 (`test_session_state_is_per_session`) and Task 6 (`test_a_new_session_asks_again`).

---

## Shared vocabulary (defined in Task 1, used everywhere)

```python
# src/archicad_mcp/ask.py
class Outcome(StrEnum):
    ACCEPTED = "accepted"; DECLINED = "declined"; CANCELLED = "cancelled"
    UNAVAILABLE = "unavailable"; FAILED = "failed"

@dataclass(frozen=True)
class Answer:
    outcome: Outcome
    choice: str | None = None
    @property
    def proceeds(self) -> bool: ...   # True for ACCEPTED and UNAVAILABLE: a write may commit

Message = str | Callable[[], str]        # a callable is built only when a form will be shown
ConfirmStep = Callable[[Message], Answer]

def forms_available() -> bool
def confirm(message: Message) -> Answer
def choose(message: str, options: Sequence[str]) -> Answer
def session_state() -> dict | None
def declined_reply(answer: Answer) -> dict
def mark(result: dict, answer: Answer) -> dict
FORM_SENTENCE: str
DECLINED_NOTE: str
FAILED_NOTE: str
class FormsNotice(Middleware)
```

Every confirm-gated core follows one pattern once its plan is known and something would actually be committed:

```python
answer = ask(lambda: <message>) if ask is not None else Answer(Outcome.UNAVAILABLE)
if not answer.proceeds:
    return declined_reply(answer)
... commit as today ...
return mark(result, answer)
```

If the plan has nothing to commit (every element refused, nothing to reserve), the core does not ask.

---

### Task 1: The ask helper, the setting and the forms notice

**Files:**
- Create: `src/archicad_mcp/ask.py`
- Create: `tests/form_fakes.py`
- Create: `tests/test_ask.py`
- Modify: `src/archicad_mcp/server.py` (`build_server` signature and body near line 116; `main` near line 1596; new `resolve_forms` beside `resolve_flag` near line 1571)
- Modify: `src/archicad_mcp/core/project.py` (add `project_label`)

**Interfaces:**
- Produces: everything in "Shared vocabulary"; `build_server(..., forms: bool = True)` setting `mcp.archicad_forms = forms` and adding `FormsNotice()`; `resolve_forms(raw: str | None) -> bool`; `project_label(conn: ArchicadConnection) -> str`; test helper `Forms`.

- [ ] **Step 1: Write the test helper `tests/form_fakes.py`**

`class Forms`: an async elicitation handler built from a script of answers, recording what it was shown.
- `Forms(*answers)`: each answer is `"accept"`, `"decline"`, `"cancel"`, `"raise"`, or `pick(text)`; answers are consumed in order and the last one repeats.
- `pick(text)` accepts the first enum option containing `text`.
- `shown: list[Shown]`, `Shown(message: str, options: list[str] | None)`, options read from the enum in `params.requestedSchema` (`None` for a form with no fields).
- `"accept"` returns `{}` for a form with no fields; `"decline"` and `"cancel"` return `ElicitResult(action=...)` from `fastmcp.client.elicitation`; `"raise"` raises `RuntimeError`.

- [ ] **Step 2: Write the failing tests in `tests/test_ask.py`**

Build a small server per test: `FastMCP("t")`, `mcp.archicad_forms = True`, sync tools `do_confirm() -> str` returning `ask.confirm("Go?").outcome.value` and `do_choose() -> dict` returning `{"outcome": ..., "choice": ...}` from `ask.choose("Which?", ["A", "B"])`. Drive it with `Client(mcp, elicitation_handler=forms)`.

```python
async def test_confirm_accepted(): ...            # "accepted"; forms.shown == [Shown("Go?", None)]
async def test_confirm_declined(): ...            # "declined"
async def test_confirm_cancelled(): ...           # "cancelled"
async def test_confirm_unavailable_without_a_handler(): ...   # Client(mcp) -> "unavailable"
async def test_confirm_unavailable_with_the_setting_off(): ... # archicad_forms False -> "unavailable", forms.shown == []
async def test_confirm_failed_when_the_handler_raises(): ...  # "failed"
def test_confirm_unavailable_outside_a_tool_call():          # ask.confirm("x").outcome is Outcome.UNAVAILABLE
async def test_a_message_callable_is_not_built_without_forms(): ... # callable that raises AssertionError; Client(mcp) -> "unavailable"
async def test_choose_returns_the_picked_option(): ...        # pick("B") -> {"outcome": "accepted", "choice": "B"}; shown options ["A", "B"]
async def test_messages_and_options_are_scrubbed(): ...       # message with "teamwork://u@x.com:eyJabcdefgh.eyJx.sig@host/p": shown message has no "eyJ" and no "u@x.com"
async def test_session_state_is_per_session(): ...            # tool stores session_state()["n"]; a second `async with Client(mcp)` on the same server sees no "n"
def test_session_state_is_none_outside_a_tool_call(): ...
def test_declined_reply_and_mark():
    assert ask.declined_reply(Answer(Outcome.DECLINED)) == {"declined": True, "note": ask.DECLINED_NOTE}
    assert ask.declined_reply(Answer(Outcome.CANCELLED)) == {"declined": True, "note": ask.DECLINED_NOTE}
    assert ask.declined_reply(Answer(Outcome.FAILED)) == {"declined": True, "note": ask.FAILED_NOTE}
    assert ask.mark({"x": 1}, Answer(Outcome.ACCEPTED)) == {"x": 1, "confirmed_in_form": True}
    assert ask.mark({"x": 1}, Answer(Outcome.UNAVAILABLE)) == {"x": 1}
async def test_forms_notice_says_whether_the_client_declared_forms(capsys): ...
    # build_server(mode="full"); with a handler stderr contains "declared forms: yes"; without, "declared forms: no"; both lines name "Ask in forms: on"
def test_resolve_forms():
    # None, "", " ", "true", "1", "yes" -> True; "false", "0", "no", "off", "FALSE" -> False
def test_build_server_carries_the_setting():
    # build_server(mode="full").archicad_forms is True; build_server(mode="full", forms=False).archicad_forms is False
def test_project_label(): ...
    # Tapir answers projectName "MCP-Test", GetProductInfo version 29, port 19724 -> "MCP-Test (Archicad 29, port 19724)"
    # no Tapir -> "the project on port 19724"; GetProjectInfo raising TapirCommandError -> "the project on port 19724"
```

- [ ] **Step 3: Run them to see them fail**

Run: `uv run pytest tests/test_ask.py -q`
Expected: FAIL, `ModuleNotFoundError: archicad_mcp.ask`.

- [ ] **Step 4: Implement `src/archicad_mcp/ask.py`**

- `_context() -> Context | None`: `fastmcp.server.dependencies.get_context()`, `None` on `RuntimeError`.
- `forms_available()`: a context exists, `getattr(ctx.fastmcp, "archicad_forms", False)` is true, and `ctx.session.client_params.capabilities.elicitation` is not `None` (a declared `url`-only capability does not count; an empty one means forms).
- `confirm` and `choose`: return `UNAVAILABLE` unless `forms_available()`; build a callable message only then; scrub message and options with `core.project.scrub_credentials`; call `anyio.from_thread.run(ctx.elicit, message, None)` for confirm and `anyio.from_thread.run(ctx.elicit, message, list(options))` for choose; map `AcceptedElicitation` / `DeclinedElicitation` / `CancelledElicitation` to the outcomes, the accepted choice to `Answer.choice`; any exception, or a choice not among the options, to `FAILED`.
- `session_state()`: a `weakref.WeakKeyDictionary` from `ctx.session` to a plain `dict`; `None` without a context.
- `declined_reply`, `mark` as tested. Copy:
  - `DECLINED_NOTE = "The person did not accept the form, so nothing was changed. Do not repeat this call unless they ask for it."`
  - `FAILED_NOTE = "The confirmation form could not be shown or its answer could not be read, so nothing was changed. If this client cannot show forms, turn off 'Ask in forms' (--no-forms) and retry."`
  - `FORM_SENTENCE = " In clients that show forms, confirm=true first asks the person in a form; if they decline, stop and do not retry unless they ask."`
- `FormsNotice(Middleware).on_initialize`: after `call_next`, print one line to stderr, `archicad-mcp: client <name> declared forms: yes|no; Ask in forms: on|off`, reading `context.message.params.capabilities` and `.clientInfo`, and the setting from `context.fastmcp_context.fastmcp` (or the server the middleware was built with; pass it in the constructor if the context does not carry it). If FastMCP 3.4.4 does not route `initialize` through middleware, log the same line on the first `forms_available()` call per session instead, and say so in the commit message.

Implement `project_label(conn)` in `core/project.py`: `"<name> (Archicad <version>, port <port>)"` from `project_identity(conn)["name"]` and `conn.archicad_version()`; `"the project on port <port>"` without Tapir, without a name, or on `APIErrorBase` / `ArchicadUnavailableError`. Never the location.

In `server.py`: `build_server(..., forms: bool = True)` sets `mcp.archicad_forms = forms` and `mcp.add_middleware(FormsNotice(...))`; `resolve_forms(raw)`; `main()` gains `--no-forms` (`dest="forms"`, `action="store_false"`, default `resolve_forms(os.environ.get("ARCHICAD_MCP_FORMS"))`, help "show no forms; confirm-gated tools commit on confirm=true as before (use for claude -p)") and passes `forms=args.forms`.

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_ask.py -q` then `uv run pytest -q`
Expected: all pass; the full suite still shows 3076 passed plus the new tests.

- [ ] **Step 6: Commit**

```bash
git add src/archicad_mcp/ask.py src/archicad_mcp/core/project.py src/archicad_mcp/server.py tests/form_fakes.py tests/test_ask.py
git commit -m "feat: an ask helper that shows MCP forms from the synchronous tools"
```

---

### Task 2: Forms on delete_elements and move_elements

**Files:**
- Modify: `src/archicad_mcp/core/mutate.py` (`move_elements`, `delete_elements`)
- Modify: `src/archicad_mcp/server.py` (tools at lines ~727 and ~856: pass `ask=ask.confirm`, append `FORM_SENTENCE` to both descriptions)
- Test: `tests/test_confirm_forms.py` (new)

**Interfaces:**
- Consumes: Task 1's `ConfirmStep`, `Answer`, `declined_reply`, `mark`, `project_label`.
- Produces: `move_elements(conn, guids, vector, confirm=False, ask: ConfirmStep | None = None) -> dict`; `delete_elements(conn, guids, confirm=False, ask: ConfirmStep | None = None) -> dict`. `gdl/tools.py`'s probe keeps calling `delete_elements(conn, [guid], confirm=True)` with no `ask`.

- [ ] **Step 1: Write the failing tests**

Reuse the `Project` fake from `tests/test_mutate.py` (import it; `tests/__init__.py` exists) and drive the tools through `Client(build_server(mode="full"), elicitation_handler=forms)` with `server.get_connection` monkeypatched to the fake's connection, as `tests/test_teamwork.py:264` does. Give the fake a Tapir `GetProjectInfo` answering `projectName "MCP-Test"`.

```python
async def test_delete_accepted_in_the_form_deletes_and_says_so():
    # result["deleted"] == 1, result["confirmed_in_form"] is True
    # forms.shown[0].message contains "Delete 1 element" and "MCP-Test"
async def test_delete_declined_in_the_form_deletes_nothing():
    # result == {"declined": True, "note": ask.DECLINED_NOTE}; "DeleteElements" not in the core's calls
async def test_delete_cancelled_in_the_form_deletes_nothing(): ...
async def test_delete_when_the_form_fails_deletes_nothing():
    # Forms("raise") -> result == {"declined": True, "note": ask.FAILED_NOTE}
async def test_delete_without_forms_deletes_as_today():
    # Client without a handler: deleted == 1, no "confirmed_in_form", and the core's calls equal
    # those of mutate.delete_elements(conn, guids, confirm=True) called directly with no ask (today's sequence)
async def test_delete_with_forms_off_never_asks():
    # build_server(mode="full", forms=False) with Forms("decline"): deleted == 1, forms.shown == []
async def test_delete_without_confirm_never_asks():
    # confirm=False: today's refusal error, forms.shown == []
async def test_delete_with_nothing_to_send_never_asks():
    # every GUID refused (unknown GUIDs): forms.shown == [], today's not_deleted report
async def test_delete_form_names_what_is_skipped_and_what_goes_along():
    # one hidden-layer element beside one deletable: message contains "1 skipped" and the reason text, and "doors, windows and openings"
async def test_move_accepted_in_the_form_moves(): ...
    # message contains "Move 1 element", "x 1.5", "MCP-Test"; result["moved"] == 1, confirmed_in_form True
async def test_move_declined_in_the_form_moves_nothing(): ...
    # "MoveElements" not in calls
def test_core_delete_without_an_ask_step_never_asks(monkeypatch):
    # monkeypatch ask.confirm to raise AssertionError; mutate.delete_elements(conn, [g], confirm=True) deletes
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_confirm_forms.py -q`
Expected: FAIL (`TypeError: ... unexpected keyword argument 'ask'` for the core test, forms never shown for the tool tests).

- [ ] **Step 3: Implement**

In `mutate.py`, after `refusals(...)` and computing `send`, and only when `send` is not empty, apply the shared pattern. Messages:
- delete: `"Delete {n} element(s) in {project_label}? Doors, windows and openings hosted in them are deleted too. This cannot be undone from here."` followed, when anything is skipped, by `"{k} skipped: {reason} ({count}); ..."` from `_group(reasons)` (reasons and counts only, no GUIDs).
- move: `"Move {n} element(s) in {project_label} by x {x}, y {y}, z {z} m?"` plus the same skipped line.
The declined reply is returned as is. The committed result goes through `mark`.

In `server.py`, pass `ask=ask.confirm` from both tools and append `ask.FORM_SENTENCE` to both descriptions.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_confirm_forms.py tests/test_mutate.py tests/test_gdl_deploy.py tests/test_tool_annotations.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/archicad_mcp/core/mutate.py src/archicad_mcp/server.py tests/test_confirm_forms.py
git commit -m "feat: delete and move ask the person in a form before they commit"
```

---

### Task 3: Forms on save_project, reserve_elements, release_elements and execute_write_api_command

**Files:**
- Modify: `src/archicad_mcp/core/save.py` (`save_project`)
- Modify: `src/archicad_mcp/core/teamwork.py` (`reserve_elements`, `release_elements`)
- Modify: `src/archicad_mcp/gateway/execute.py` (`execute_write_api_command`)
- Modify: `src/archicad_mcp/server.py` (the four tools: pass `ask=ask.confirm`, append `FORM_SENTENCE`)
- Test: `tests/test_confirm_forms.py`

**Interfaces:**
- Consumes: Task 1.
- Produces: `save_project(conn, confirm, show_identity, ask: ConfirmStep | None = None)`; `reserve_elements(conn, guids, confirm=False, object_sets=None, ask: ConfirmStep | None = None)`; `release_elements(...)` the same; `execute_write_api_command(registry, connect, name, params=None, confirm=False, ask: ConfirmStep | None = None)`.

- [ ] **Step 1: Write the failing tests**

Reuse the fakes in `tests/test_save_project.py`, `tests/test_teamwork.py` (its `ws` fixture), `tests/test_teamwork_object_sets.py` and `tests/test_gateway.py` (`core` fixture).

```python
async def test_save_accepted_in_the_form_saves(): ...
    # message contains "Save MCP-Test" and, for a local file, "File > Save"; result["saved"] is True, confirmed_in_form True
async def test_save_declined_saves_nothing(): ...         # "SaveProject" not in calls
async def test_save_teamwork_form_says_nothing_is_sent(): ...  # message contains "nothing is sent"
async def test_save_of_an_untitled_project_never_asks(): ...   # today's UNTITLED error, forms.shown == []
async def test_reserve_accepted_reserves(): ...           # message contains "Reserve 2 element(s)" and the project label
async def test_reserve_declined_reserves_nothing(): ...   # "ReserveElements" not in calls
async def test_reserve_elements_and_sets_ask_once():
    # guids and object_sets=["layers"]: len(forms.shown) == 1; message names "LayerSettingsDialog"; both commit after accept
async def test_release_elements_and_sets_ask_once(): ...  # message carries the set release note (changes are sent first)
async def test_reserve_with_nothing_to_reserve_never_asks(): ...  # all already mine: forms.shown == []
async def test_write_command_accepted_runs(): ...
    # message contains the command name, its group, and the parameters as compact JSON
async def test_write_command_declined_does_not_run(): ...  # the command is not in calls
async def test_write_command_form_cuts_long_parameters():
    # params JSON over 300 characters: the message holds at most 300 characters of it, ending in "…"
async def test_write_command_with_a_schema_error_never_asks(): ...
# Parametrized over save, reserve, release and the write command:
async def test_without_forms_each_commits_as_today(tool): ...   # no handler: commits, no "confirmed_in_form"
async def test_with_forms_off_each_commits_without_asking(tool): ...  # forms=False + Forms("decline"): commits, forms.shown == []
async def test_a_failed_form_commits_nothing(tool): ...          # Forms("raise"): {"declined": True, "note": ask.FAILED_NOTE}
async def test_a_cancelled_form_commits_nothing(tool): ...
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_confirm_forms.py -q`
Expected: the new tests FAIL.

- [ ] **Step 3: Implement**

- `save.py`: ask after the untitled check, before `SaveProject`. Message: `"Save {project_label} to its own file (File > Save)?"`, plus `" This saves your local copy only; nothing is sent to the Teamwork server."` on Teamwork. The form names the project even in verdicts mode; the result keeps today's `show_identity` rule.
- `teamwork.py`: with `confirm` and an `ask`, first call the same function with `confirm=False` and no `ask` to get the preview. Return the preview's error if it has one. Ask only when the preview would act on something (`would_attempt` / `would_release` not empty, or a set entry with outcome `would_reserve` / `would_release`). One form for elements and sets together. Then commit as today and `mark`. Messages: `"Reserve {n} element(s) and the sets {names} in {label}? Teammates cannot edit them until you release them."` (with `"{k} are held by others."` when the preview names holders); `"Release {n} element(s) and the sets {names} in {label}?"` plus `_SET_RELEASE_NOTE` when sets are released. Leave out the parts that are empty. The preview and the commit read Teamwork state twice; that is accepted, because the commit path re-reads it today anyway.
- `execute.py`: after `_validate`, open the connection once (`conn = connect()`), ask, then `_dispatch(conn, ...)` and `mark`. Message: `"Run the Archicad command {name} ({info.group}) in {label}?\nParameters: {json}"`, the JSON compact (`separators=(",", ":")`) and cut to 300 characters with a trailing `"…"`.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_confirm_forms.py tests/test_save_project.py tests/test_teamwork.py tests/test_teamwork_object_sets.py tests/test_gateway.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/archicad_mcp/core/save.py src/archicad_mcp/core/teamwork.py src/archicad_mcp/gateway/execute.py src/archicad_mcp/server.py tests/test_confirm_forms.py
git commit -m "feat: save, reserve, release and write commands ask in a form before they commit"
```

---

### Task 4: Forms on install_tapir and update_extension

**Files:**
- Modify: `src/archicad_mcp/server.py` (`install_tapir` near line 1265, `update_extension` near line 1291)
- Modify: `src/archicad_mcp/extension_update.py` (`run`)
- Test: `tests/test_confirm_forms.py`

**Interfaces:**
- Consumes: Task 1; `tapir_install.run.run(..., confirm_rows=...)` (exists; the CLI uses it); `tapir_install.release.load_pinned()`.
- Produces: `extension_update.run(confirm=False, *, ask: ConfirmStep | None = None, prefix=None, client=None, platform=None, folder=None)`.

- [ ] **Step 1: Write the failing tests**

```python
def test_install_tapir_form_lists_each_install(monkeypatch):
    # Patch tapir_install.run.run to call confirm_rows with two rows (Archicad 28 install, Archicad 29 replace)
    # and record what it returns. Call the tool function with confirm=True and a stub ask returning ACCEPTED:
    # message contains the pinned Tapir version, "Archicad 28", "Archicad 29", "replaces", "restart"; both rows returned; confirmed_in_form True
def test_install_tapir_declined_installs_nothing(monkeypatch):
    # stub ask DECLINED: confirm_rows returns []; result == {"declined": True, "note": ask.DECLINED_NOTE}
def test_install_tapir_dry_run_never_asks(monkeypatch): ...
def test_update_extension_asks_before_downloading(tmp_path):
    # reuse tests/test_extension_update.py's _github and _runtime; stub ask DECLINED:
    # result is the declined reply and the bundle URL was never requested
def test_update_extension_accepted_downloads_and_opens(tmp_path, opened): ...
    # message contains installed and new versions and "install dialog"; result confirmed_in_form True
def test_update_extension_with_nothing_to_update_never_asks(tmp_path): ...
# For both tools, stub ask answers UNAVAILABLE -> acts as today; FAILED -> declined reply with ask.FAILED_NOTE.
def test_unavailable_acts_as_today(tool, ...): ...
def test_failed_acts_on_nothing(tool, ...): ...
```

For the tool-level tests, get the registered tool function from `build_server(mode="full")` the way `tests/test_tapir_tool.py` does, and monkeypatch `archicad_mcp.ask.confirm` with the stub.

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_confirm_forms.py -q -k "tapir or extension"`
Expected: FAIL.

- [ ] **Step 3: Implement**

- `install_tapir`: when `confirm`, pass `confirm_rows` built in the tool. It asks once with `"Install Tapir {load_pinned().version}?"` and one line per row whose action is `install` or `replace`: `"Archicad {v}: {add_ons} ({'replaces the Tapir there' if replace else 'new install'})"`, then `"Archicad needs a restart to load it."`. On `answer.proceeds` it returns `rows`; otherwise `[]`, and the tool returns `declined_reply(answer)` instead of the report. Accepted results go through `mark`.
- `extension_update.run`: ask after `bundle_file` and `size_mb` are known and before `_fetch_bundle`. Message: `"Update the Archicad MCP extension from {installed} to {latest} ({size_mb} MB)? Claude Desktop then shows its install dialog; nothing is installed until you accept it there."`. A declined answer returns `declined_reply(answer)` (the `finally` still closes the client). `update_extension` passes `ask=ask.confirm`.
- Append `FORM_SENTENCE` to both descriptions.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_confirm_forms.py tests/test_extension_update.py tests/test_tapir_tool.py tests/test_tapir_install.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/archicad_mcp/server.py src/archicad_mcp/extension_update.py tests/test_confirm_forms.py
git commit -m "feat: install_tapir and update_extension ask in a form before they act"
```

---

### Task 5: Form on apply_changeset

**Files:**
- Modify: `src/archicad_mcp/scripting/apply.py` (`apply_changeset`)
- Modify: `src/archicad_mcp/scripting/tools.py` (`apply_changeset` tool: pass `ask=ask.confirm`; append `FORM_SENTENCE` to `APPLY_DESCRIPTION`)
- Test: `tests/test_scripting_tools.py`

**Interfaces:**
- Consumes: Task 1; `Changeset.property_writes`, `Changeset.command_counts`.
- Produces: `apply_changeset(store, changeset_id, confirm, registry, probe, connect, ask: ConfirmStep | None = None)`.

- [ ] **Step 1: Write the failing tests** (with the `wired` fixture in `tests/test_scripting_tools.py`)

```python
async def test_apply_accepted_in_the_form_applies():
    # message contains the changeset's count of property values and "MCP-Test"; result applied > 0, confirmed_in_form True
async def test_apply_declined_writes_nothing_and_keeps_the_changeset():
    # declined reply; no write in calls; a second apply_changeset with an accepting form then applies it
async def test_apply_with_a_changed_project_never_asks(): ...   # today's identity error, forms.shown == []
async def test_apply_without_forms_applies_as_today(): ...       # no handler: applied, no "confirmed_in_form"
async def test_apply_when_the_form_fails_writes_nothing(): ...   # Forms("raise"): FAILED_NOTE, changeset still there
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_scripting_tools.py -q -k apply`
Expected: the new tests FAIL.

- [ ] **Step 3: Implement**

Ask after the identity check and before `store.take`, so a declined changeset stays usable. Message: `"Apply changeset {changeset_id} to {label}? {n} property value(s) on {m} element(s){; commands: Name ×k, ...}."`. `mark` the report.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_scripting_tools.py tests/test_scripting_changesets.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/archicad_mcp/scripting/apply.py src/archicad_mcp/scripting/tools.py tests/test_scripting_tools.py
git commit -m "feat: apply_changeset asks in a form before it writes"
```

---

### Task 6: Project picker

**Files:**
- Create: `src/archicad_mcp/picker.py`
- Modify: `src/archicad_mcp/connection.py` (`get_connection`, lines 262-288)
- Modify: `src/archicad_mcp/server.py` (`list_instances`: mark the pick in full mode)
- Test: `tests/test_picker.py` (new)

**Interfaces:**
- Consumes: Task 1's `ask.choose`, `ask.forms_available`, `ask.session_state`; `core.project.project_identity`.
- Produces: `picker.pick(with_project: list[InstanceInfo]) -> int | None` (raises `ArchicadUnavailableError(NO_PROJECT_CHOSEN)` on decline or cancel); `picker.picked_port() -> int | None`; `picker.option_label(info: InstanceInfo) -> str`; `picker.NO_PROJECT_CHOSEN`.

- [ ] **Step 1: Write the failing tests**

Fakes: monkeypatch `archicad_mcp.connection.discover_instances` and `archicad_mcp.server.discover_instances` to read a mutable list of `InstanceInfo`; `archicad_mcp.connection.probe_port` to answer from the same list; `archicad_mcp.connection.CoreCommands` to `lambda port: cores[int(port)]` (a `Port` converts with `int`), each core a `FakeCore` with `GetProductInfo` version 29, Tapir available and `GetProjectInfo` naming its project. Two projects: "Real" on 19723 and "MCP-Test" on 19724. Drive `get_project_info` (full mode) or `get_model_summary` (both modes) with no port.

```python
async def test_several_projects_ask_and_the_choice_is_used():
    # options == ["Real (Archicad 29, port 19723)", "MCP-Test (Archicad 29, port 19724)"]; pick("MCP-Test"): the result is MCP-Test's
async def test_the_pick_is_remembered_for_the_session(): ...       # a second call: len(forms.shown) == 1
async def test_a_new_session_asks_again(): ...                     # a second `async with Client(...)` on the same server asks
async def test_an_explicit_port_wins_and_keeps_the_pick(): ...     # port=19723 answers Real without a form; the next call without port answers MCP-Test
async def test_a_vanished_pick_asks_again():
    # after picking MCP-Test, only Real is listed: a form with options ["Real (...)"] whose message says the earlier pick no longer answers
async def test_a_different_project_on_the_picked_port_asks_again():
    # 19724's GetProjectInfo now names "Real copy": asks again
async def test_declining_the_pick_is_an_error_without_names():
    # verdicts mode, get_model_summary, Forms("decline"): result == {"error": picker.NO_PROJECT_CHOSEN}; "MCP-Test" and "Real" not in json.dumps(result)
async def test_without_forms_several_projects_keep_todays_error(): ...  # "Multiple Archicad instances running" error
async def test_a_failed_pick_keeps_todays_error(): ...                  # Forms("raise")
async def test_one_project_never_asks(): ...                             # only MCP-Test open, no memo: forms.shown == []
async def test_list_instances_marks_the_pick_in_full_mode_only(): ...   # the picked instance has "picked": True; no such key in verdicts mode
def test_option_labels():
    # untitled (Tapir, empty name) -> "Untitled (Archicad 29, port 19723)"
    # no Tapir -> "Project name unknown, Tapir is missing (Archicad 29, port 19723)"
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_picker.py -q`
Expected: FAIL, `ModuleNotFoundError: archicad_mcp.picker`.

- [ ] **Step 3: Implement**

`get_connection(None)`: right after `with_project` is computed, call `picker.pick(with_project)` (import inside the function; `picker` imports `core.project`, which imports `connection`). When it returns a port, `_require_usable` that instance and return `ArchicadConnection(port)`; when it returns `None`, carry on exactly as today. `get_connection(port)` with a port is unchanged and never touches the memory.

`pick` keeps `session_state()["pick"] = {"port": int, "identity": tuple | None, "label": str}` and works like this:

```
if not forms_available(): return None
memo = state.get("pick")
if memo:
    if memo port is among with_project and _identity_at(memo port) == memo identity: return memo port
    lost = memo; drop it
if not with_project or (len(with_project) == 1 and not lost): return None
answer = choose(message, [option_label(i) for i in with_project])
ACCEPTED -> remember the chosen port with _identity_at(port) and its label; return port
DECLINED / CANCELLED -> raise ArchicadUnavailableError(NO_PROJECT_CHOSEN)
UNAVAILABLE / FAILED -> return None
```

`_identity_at(port)`: `project_identity(ArchicadConnection(port))` as a tuple `(name, is_teamwork, location)`, `None` without Tapir, and a private sentinel that never compares equal on `APIErrorBase` or `ArchicadUnavailableError`.

Messages: `"Several Archicad projects are open. Which one should this conversation work in?"`; when `lost`: `"The project picked earlier ({lost label}) no longer answers on port {port}. Which project should this conversation work in?"`.
`NO_PROJECT_CHOSEN = "No project was chosen in the form, so nothing was read or changed. Call again to choose, or pass port (list_instances lists them)."`

`list_instances` in full mode sets `"picked": True` on the instance whose port is `picker.picked_port()`.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_picker.py tests/test_connection.py tests/test_tier1_tools.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/archicad_mcp/picker.py src/archicad_mcp/connection.py src/archicad_mcp/server.py tests/test_picker.py
git commit -m "feat: pick the project in a form when several are open and no port is given"
```

---

### Task 7: Save first, before property reads on Archicad 29

**Files:**
- Create: `src/archicad_mcp/save_first.py`
- Modify: `src/archicad_mcp/connection.py` (`ArchicadConnection.__init__`, `official`, `tapir`)
- Modify: `src/archicad_mcp/server.py` (`_HANDLED_ERRORS`; `save_project` tool remembers a successful save; `create_elements` tool asks before writing)
- Modify: `src/archicad_mcp/scripting/tools.py` (`execute_script` asks before the child starts)
- Modify: `src/archicad_mcp/scripting/apply.py` (asks before the confirmation form)
- Test: `tests/test_save_first.py` (new)

**Interfaces:**
- Consumes: Task 1; `core.save.save_project`; `gateway.registry.classify_access`; `core.project.project_identity`.
- Produces: `save_first.ensure(conn: ArchicadConnection) -> None`; `save_first.remember_saved(conn) -> None`; `save_first.PropertyReadStopped(Exception)`; option constants `SAVE_THEN_READ = "Save, then read"`, `READ_WITHOUT_SAVING = "Read without saving"`, `CANCEL = "Cancel"`; `save_first.PROPERTY_VALUE_READS = frozenset({"GetPropertyValuesOfElements", "GetTypedPropertyValuesOfElements"})` (bare names; the official command is `API.GetPropertyValuesOfElements`); `ArchicadConnection.save_checked: bool` and `ArchicadConnection.wrote: bool`, both `False` at construction.

- [ ] **Step 1: Write the failing tests**

Drive reads through `execute_read_api_command` with `API.GetPropertyValuesOfElements` and valid parameters (one element, one property id), with `server.get_connection` patched to an `ArchicadConnection(19724, core=FakeCore(...))` whose `GetProductInfo` says version 29, Tapir available, `GetProjectInfo` naming "MCP-Test" at a local path, and `SaveProject` answering `{}`.

```python
async def test_first_property_read_on_archicad_29_offers_a_save():
    # options == [SAVE_THEN_READ, READ_WITHOUT_SAVING, CANCEL]; message names "MCP-Test" and says the read has crashed Archicad 29
async def test_save_then_read_saves_before_reading():
    # in core.calls "SaveProject" comes before "API.GetPropertyValuesOfElements"
async def test_the_answer_is_remembered_for_the_session_and_project(): ...  # second read: len(forms.shown) == 1
async def test_a_different_project_on_the_same_port_asks_again(): ...       # GetProjectInfo now names another project
async def test_a_failed_save_stops_the_read():
    # SaveProject raises TapirCommandError: result["error"] mentions the save; no property read in calls
async def test_untitled_offers_no_save(): ...       # isUntitled: options == [READ_WITHOUT_SAVING, CANCEL]
async def test_without_tapir_offers_no_save(): ...  # options == [READ_WITHOUT_SAVING, CANCEL]; message says to save in Archicad first
async def test_cancel_stops_the_read_and_asks_again_next_time(): ...
async def test_archicad_30_never_asks(): ...
async def test_without_forms_reads_as_today_with_no_extra_calls():
    # Client without a handler: "API.GetProductInfo" and "GetProjectInfo" not in core.calls
async def test_definition_reads_never_ask(): ...    # API.GetPropertyDefinitions (or search_definitions): forms.shown == []
async def test_teamwork_message_says_nothing_is_sent_and_has_no_location():
    # isTeamwork with a token-bearing teamwork:// location: message contains "nothing is sent"; no "eyJ", no host or path
async def test_a_successful_save_project_counts_as_saved():
    # save_project(confirm=True) accepted, then a read: only the save confirmation form was shown
async def test_save_prompt_comes_before_the_delete_form():
    # delete on Archicad 29 whose lock check reads General_Locked: shown[0] has the save options, shown[1] is the delete confirmation
async def test_create_elements_asks_before_writing():
    # dry_run=False, Forms("cancel") on the save prompt: no create command in calls, result is the cancel error
async def test_apply_changeset_asks_before_writing(): ...  # cancel: nothing written, the changeset is still there
async def test_run_script_asks_before_the_child_starts(monkeypatch):
    # cancel: child.run_child never called; a script on Archicad 30 starts without a form
async def test_no_prompt_after_a_write_on_the_same_connection():
    # a test server tool (archicad_forms True) sends conn.tapir("DeleteElements", ...) then conn.official("API.GetPropertyValuesOfElements", ...): forms.shown == []
def test_property_reads_and_writes_are_classified():
    # classify_access("API.GetPropertyValuesOfElements") == "read", ("GetProjectInfo") == "read",
    # ("API.GetProductInfo") == "read", ("API.IsAddOnCommandAvailable") == "read",
    # ("DeleteElements") == "write", ("SaveProject") == "write"
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_save_first.py -q`
Expected: FAIL, `ModuleNotFoundError: archicad_mcp.save_first`.

- [ ] **Step 3: Implement the hook in `ArchicadConnection`**

`official` and `tapir` call `self._before_command(command)` before posting:
- bare name (`command.split(".")[-1]`) in `PROPERTY_VALUE_READS` and neither `save_checked` nor `wrote`: `save_first.ensure(self)` (import inside the method);
- otherwise, `classify_access(command) == "write"`: set `self.wrote = True` before sending (a failed write may still have acted).

`tapir()` checks `tapir_available()` first as today; the hook runs after that check.

- [ ] **Step 4: Implement `save_first.ensure(conn)`**

```
if conn.save_checked: return
if not forms_available(): return                  # no Archicad call
if conn.archicad_version() != 29: conn.save_checked = True; return
read Tapir GetProjectInfo when Tapir is available: name, isUntitled, isTeamwork, identity (project_identity's fields)
key = (conn.port, identity tuple or None)
answers = session_state().setdefault("saved_or_skipped", set())
if key in answers: conn.save_checked = True; return
options = [SAVE_THEN_READ, READ_WITHOUT_SAVING, CANCEL], without SAVE_THEN_READ when untitled or without Tapir
answer = choose(message, options)
SAVE_THEN_READ: result = core.save.save_project(conn, True, False); "error" in result -> raise PropertyReadStopped(SAVE_FAILED + result["error"]); else remember key
READ_WITHOUT_SAVING: remember key
CANCEL chosen, DECLINED, CANCELLED: raise PropertyReadStopped(CANCELLED_READ)
UNAVAILABLE, FAILED: read as today, remember nothing
conn.save_checked = True
```

Message: `"{label} is about to have element property values read. On Archicad 29 this read has crashed Archicad before, and unsaved work would be lost. Save first?"`, plus `" Saving keeps your Teamwork local copy; nothing is sent."` on Teamwork, `" This project has never been saved; use File > Save As in Archicad to save it."` when untitled, `" Saving from here needs the Tapir add-on; use File > Save in Archicad if there is unsaved work."` without Tapir.
`CANCELLED_READ = "The property read was cancelled in the form, so nothing was read. Save in Archicad, or call again and choose to read."`
`SAVE_FAILED = "The save before the property read failed, so nothing was read: "`.

`remember_saved(conn)`: adds the key for `conn` (port plus identity) to the session's answers; no-op without a session.

`PropertyReadStopped` is not a subclass of `ArchicadUnavailableError` or `APIErrorBase`, so the `except` clauses that swallow those cannot hide it. Add it to `server._HANDLED_ERRORS`; `_tool_error` returns `{"error": str(exc)}` for it.

- [ ] **Step 5: Ask before writes that are followed by reads**

- `create_elements` tool: when `dry_run` is false, `save_first.ensure(conn)` before calling the core.
- `apply.py`: `save_first.ensure(conn)` right after the identity check and before the Task 5 form.
- `execute_script`: on the resolved connection, `save_first.ensure(conn)` before `child.run_child` (the child has no request context and never asks).
- `save_project` tool: after a result with `saved` true, `save_first.remember_saved(conn)`.
- Audit the other write tools for a property value read after their first write: `create_swept_beam`, `create_road_marking`, `create_road_arrow`, `apply_favorites`, `set_element_data`, `modify_elements`, `deploy_gdl_object`, `learn_library_part`. Follow each from the tool to the first write command and check whether `fetch_property_cells`, `fetch_property_values`, `read_back_properties` or `editability.refusals` can run before it. Where a read comes only after a write, add `save_first.ensure(conn)` in the tool before it commits, with a test in `tests/test_save_first.py` like `test_create_elements_asks_before_writing`. List the audit's findings in the commit message. A path the audit misses reads without asking, because of `conn.wrote`; it never asks after a write.

- [ ] **Step 6: Run the tests**

Run: `uv run pytest tests/test_save_first.py -q` then `uv run pytest -q`
Expected: all pass.

- [ ] **Step 7: Commit**

```bash
git add src/archicad_mcp/save_first.py src/archicad_mcp/connection.py src/archicad_mcp/server.py src/archicad_mcp/scripting tests/test_save_first.py
git commit -m "feat: offer a save before the first property read per project on Archicad 29"
```

---

### Task 8: Manifest switch and docs

**Files:**
- Modify: `manifest.json` (`user_config.ask_in_forms`; `server.mcp_config.env.ARCHICAD_MCP_FORMS`)
- Modify: `tests/test_manifest.py`
- Modify: `README.md` ("Safe by default", line 85), `docs/tools.md` (the nine tools), `docs/known-issues.md` (the crash section near lines 7-45), `docs/install.md` (the setting; `--no-forms` for `claude -p` and other unattended runs)

- [ ] **Step 1: Write the failing test**

```python
def test_manifest_declares_the_ask_in_forms_switch():
    raw = json.loads(MANIFEST.read_text())
    field = raw["user_config"]["ask_in_forms"]
    assert field["type"] == "boolean" and field["default"] is True and field["title"] == "Ask in forms"
    assert raw["server"]["mcp_config"]["env"]["ARCHICAD_MCP_FORMS"] == "${user_config.ask_in_forms}"
```

- [ ] **Step 2: Run it to see it fail**

Run: `uv run pytest tests/test_manifest.py -q`
Expected: FAIL with `KeyError: 'ask_in_forms'`.

- [ ] **Step 3: Add the field and write the docs**

Field description: "Ask you in a form before a confirm-gated tool commits, when several Archicad projects are open, and before the first property read on Archicad 29. Turn off for clients that cannot show forms." Docs say what each form shows, that declining means nothing changed, that the save prompt comes once per project per session and why, and that `claude -p` needs `--no-forms`. Keep the repo's plain style.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_manifest.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add manifest.json tests/test_manifest.py README.md docs/tools.md docs/known-issues.md docs/install.md
git commit -m "docs: the Ask in forms switch and what the forms do"
```

---

### Task 9: Gates and live checks

- [ ] **Step 1: Run the gates**

Run: `uv lock --check && uv run pytest -q && uv build && uvx ruff check src tests`
Expected: lock unchanged, all tests pass, wheel and sdist built, and no ruff findings beyond main's. For main's count, run the same ruff command in a temporary `git worktree add` of `origin/main` (never `git stash`: the stash is shared with other sessions), then remove that worktree.

- [ ] **Step 2: Live check in Claude Code against MCP-Test**

Ask Aleš before adding a dev server entry to Claude Code (it changes his Claude Code config). Find MCP-Test's port by project name (it moves) and assert the name before every write. Check: one accepted and one declined delete of a throwaway element; the picker with MCP-Test and a second project open; the save prompt on a fresh session. Record each in the handoff note.

- [ ] **Step 3: Live check in the Claude Desktop extension (merge gate)**

Build a dev bundle with `scripts/build_bundle.py`, install it, and read the `declared forms` line in `~/Library/Logs/Claude/mcp-server-*.log`. If forms were declared, run one declined delete on MCP-Test. If Desktop declares forms but does not show them, set `ask_in_forms` to `default: false` in `manifest.json`, change the manifest test to match, and say so in the docs.

- [ ] **Step 4: Commit any fix-ups, then hand over for the branch decision**

Use superpowers:finishing-a-development-branch.
