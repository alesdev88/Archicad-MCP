# Typed Tapir property values and five new modify_elements types: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fill Tapir-read property cells from `GetTypedPropertyValuesOfElements` (keeping the text read where it is still needed), and let `modify_elements` change hatches, polylines, angle and radial dimensions, pictures and curtain wall panels.

**Architecture:** Part 1 changes `extract._fill_from_tapir` to split each chunk's gaps between a typed call and the existing text call, and `criteria._unwrap` to unwrap the official multi-choice shape. Part 2 adds rows to the per-command tables in `core/modify_fields.py`, with two special cases: panels (`panelId`, owner editability) and pictures (replacement, `replace_pictures` opt-in, new GUID read-back).

**Tech Stack:** Python 3.12+, uv, pytest, jsonschema, the bundled Tapir 2.0.2 definitions.

**Spec:** `docs/superpowers/specs/2026-12-01-typed-values-and-modify-types-design.md` (read it first; it carries the reasons).

Work in `/Users/alesd/Developer/Archicad MCP/.claude/worktrees/chore+tapir-2.0.2`, branch `chore/tapir-2.0.2`. Run everything with `uv run` from there. The offline suite is `uv run pytest -q` (2808 passed, 1 skipped at the start).

## Global Constraints

- The typed read is used only when `conn.tapir_command_available("GetTypedPropertyValuesOfElements")`; Tapir 2.0.0 keeps the text read alone.
- Guid-valued definitions (`propertyValueType == "Guid"`) always go to the text read.
- The official read stays first; only `notRead` cells are filled; an id outside the definitions is never sent; writes stay on the official read.
- Each element is sent at most once per Tapir command per chunk.
- Every Tapir-filled cell carries `"via": "tapir"`.
- `replace_pictures` defaults to false. Without it a commit never sends `ModifyPictures`.
- Pictures and curtain wall panels refuse `story`, `layer`, `draw_order` and `id`.
- A panel's `classIndex` must be 1 or more, and a panel whose current `classIndex` is 0 is refused.
- `ModifyChangeMarkers` and `databaseId` stay out.
- Live checks only on the MCP-Test project. Never run anything against port 19724 (`29_ELEA_TEMPLATE`) or any other project.
- Warnings and refusals in the voice of the existing ones in `core/modify_fields.py` and `extract.py`: plain sentences, what happens and what to do.

## Review Focus

1. **One picture in a batch answers an error:** only answered pictures enter `replaced`; the failed one is reported under `failed` and keeps its GUID. Test in Task 5.
2. **A short or malformed typed answer:** cells without an answer stay for `_mark_silent`, never a half-built cell. Test in Task 2.
3. **A panel whose curtain wall is locked or in another view's database:** the panel is skipped with the owner's reason, naming the owner. Test in Task 4.
4. **`arcs` sent without `coordinates`** on a hatch or a polyline: refused, as Tapir ignores it. Test in Task 3.
5. **A picture addressed by a lower-case GUID:** its replacement is still read back and listed under the caller's GUID. Test in Task 5.

---

### Task 0: Commit the Tapir 2.0.2 sync

**Files:** everything `git status -s` lists now (the sync of 01.12.2026), plus the spec and this plan.

- [ ] **Step 1: Check the suite and the tree**

Run: `uv run pytest -q`
Expected: `2808 passed, 1 skipped`

Run: `git status -s`
Expected: only the sync's files (definitions, pin, registry, create, server, docs, tests), the spec and this plan; no caches or `.DS_Store`.

- [ ] **Step 2: Commit**

```bash
git add -A
git commit -m "feat: Tapir 2.0.2 definitions, pin and four new create_elements types

Tapir 2.0.2 writes exclusive bounds the draft-4 way; the registry rewrites them, so a
0.2 m wall is no longer refused. GetPolygonVertexIdsOfElements first shipped in 2.0.2.
Adds the design and plan for typed Tapir values and five new modify_elements types.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 1: Multi-choice values unwrap in both shapes

**Files:**
- Modify: `src/archicad_mcp/criteria.py` (`_unwrap`)
- Test: `tests/test_criteria.py`

**Interfaces:**
- Produces: `criteria._unwrap(value)` turns `{"enumValueId": {"displayValue": x}}` and `{"enumValueId": {"nonLocalizedValue": x}}` into `x`, at any list depth, as well as the bare forms it handles today.

- [ ] **Step 1: Write the failing test** (beside `test_cell_unwraps_enum_ids_to_strings`)

```python
def test_cell_unwraps_the_wrapped_multi_choice_shape():
    # The official schema and Tapir's EnumValueIds both wrap each chosen option.
    multi = Cell.from_api({"type": "multiEnum", "status": "normal", "value": [
        {"enumValueId": {"type": "nonLocalizedValue", "nonLocalizedValue": "A"}},
        {"enumValueId": {"type": "displayValue", "displayValue": "B"}}]})
    assert multi.value == ["A", "B"]
    single = Cell.from_api({"type": "singleEnum", "status": "normal",
                            "value": {"type": "displayValue", "displayValue": "On"}})
    assert single.value == "On"
```

- [ ] **Step 2: Run it:** `uv run pytest tests/test_criteria.py -k wrapped -v`; expected FAIL (the list keeps the dicts).
- [ ] **Step 3: Implement** in `_unwrap`: a dict whose only meaningful key is `enumValueId` unwraps its inner dict the same way; keep the docstring's one line and add the wrapped form to it.
- [ ] **Step 4: Run** `uv run pytest tests/test_criteria.py -q`; expected PASS.
- [ ] **Step 5: Commit** `fix: rules read a wrapped multi-choice value as its option names` (with the Co-Authored-By line).

---

### Task 2: The fallback reads typed values where it can

**Files:**
- Modify: `src/archicad_mcp/extract.py` (`_fill_from_tapir`, new `_typed_cell`, new `TYPED_VALUES` constant)
- Test: `tests/test_property_fallback.py`

**Interfaces:**
- Consumes: `tapir_cell(raw, definition)` (unchanged, the text path).
- Produces: `extract.TYPED_VALUES = "GetTypedPropertyValuesOfElements"`; `extract._typed_cell(raw: object) -> dict | None`: the cell for one typed item, or None when the item is not usable (None leaves the gap for `_mark_silent`).

`_typed_cell` rules: an item with `"error"` gives `{"status": "notEvaluated", "via": "tapir"}`. An item whose `propertyValue` is a dict with a string `status` gives that dict plus `"via": "tapir"`, but for `status == "normal"` only when it also has a string `type` and a `value` key. Anything else gives None.

`_fill_from_tapir` after the unknown-id guard: `typed_names` = the sent names whose definition is not Guid-valued, when `conn.tapir_command_available(TYPED_VALUES)`; otherwise none. `text_names` = the rest. Send the typed call with `{"elements": ..., "properties": [{"propertyId": ids[n]} ...]}` (no other keys) for the elements with a gap on a typed name, and the text call as today for the elements with a gap on a text name. A row error names Tapir's message as today, for that call's names only. A call that raises leaves its own gaps to `_mark_silent`. `report["tapir_elements"]` counts each distinct element sent once, whichever calls carried it.

- [ ] **Step 1: Extend the fake.** `_fake(..., typed=False, typed_values=None)`: `API.IsAddOnCommandAvailable` becomes a callable answering `tapir and (name != "GetTypedPropertyValuesOfElements" or typed)`; with `typed`, Tapir answers `GetTypedPropertyValuesOfElements` with `typed_values` (default: a boolean `True` for `pid-General_Locked` and the string `"A-WALL"` for `pid-X/Layer`, in the PropertyValueDetails shape). Add a third definition, `pid-X/Owner`, Guid-valued. `tapir_calls` stays the text call; add `typed_calls(core)`. Existing tests must pass unchanged.

- [ ] **Step 2: Write the failing tests**

```python
def test_a_typed_cell_is_used_as_it_comes():
    core = _fake(typed=True)
    cells = fetch_property_cells(_conn(core), ["label-1", "w-1"], NAMES, tapir_fallback=True)
    assert cells["label-1"]["General_Locked"] == {
        "type": "boolean", "status": "normal", "value": True, "via": "tapir"}
    assert cells["w-1"]["X/Layer"]["value"] == "A-WALL"
    assert tapir_calls(core) == []
    [sent] = typed_calls(core)
    assert set(sent) == {"elements", "properties"}

def test_an_option_set_keeps_its_id():
    value = {"type": "singleEnum", "status": "normal",
             "value": {"type": "nonLocalizedValue", "nonLocalizedValue": "EI60"}}
    ...  # typed_values answering `value` for X/Layer; the cell's value is that EnumValueId

def test_a_guid_property_goes_to_the_text_read_in_the_same_chunk():
    # names General_Locked and X/Owner on label-1: one typed call with General_Locked,
    # one text call with X/Owner; both cells filled, each element sent once per call.

def test_without_the_typed_command_the_text_read_answers_alone():
    core = _fake(typed=False)  # Tapir 2.0.0
    ...  # typed_calls(core) == [], tapir_calls(core) has one call, cells as today

def test_a_raising_typed_call_leaves_only_its_gaps_silent():
    # typed raises TapirCommandError; the Guid cell from the text read is filled,
    # the typed gaps carry NOT_READ_TAPIR_SILENT

@pytest.mark.parametrize("answer", [
    {"propertyValuesForElements": []},                                        # short rows
    {"propertyValuesForElements": [{"propertyValues": []}]},                  # short values
    {"propertyValuesForElements": [{"propertyValues": [{"propertyValue": "x"}]}]},
    {"propertyValuesForElements": [{"propertyValues": [
        {"propertyValue": {"status": "normal", "type": "string"}}]}]},       # no value
])
def test_an_unusable_typed_answer_leaves_the_gap_silent(answer): ...

def test_a_typed_error_item_is_not_evaluated():
    # {"error": {...}} for one property -> {"status": "notEvaluated", "via": "tapir"}

def test_the_report_counts_an_element_once_across_both_calls(): ...
```

Write each `...` out in full with the fixtures above; each asserts the exact cell dicts.

- [ ] **Step 3: Run:** `uv run pytest tests/test_property_fallback.py -q`; expected: the new tests FAIL, the old ones PASS.
- [ ] **Step 4: Implement** `TYPED_VALUES`, `_typed_cell` and the split in `_fill_from_tapir`. Keep the docstring's contract and add the split to it. Add a comment above the typed call: it takes no `includeAvailability` or `useSIUnits`, and it answers values in SI units with options as EnumValueId.
- [ ] **Step 5: Run** `uv run pytest -q`; expected all PASS.
- [ ] **Step 6: Commit** `feat: the Tapir fallback reads typed values from Tapir 2.0.1`.

---

### Task 3: Hatches, polylines, angle and radial dimensions in modify_elements

**Files:**
- Modify: `src/archicad_mcp/core/modify_fields.py` (tables, docstring, `compared`)
- Modify: `tests/fixtures/modify_elements/details_schema.json` (HATCH-1 completed from `HatchDetails` with `fillPenIndex` 1; add POLYLINE-1 with `linePenIndex` 1, ANGLE-1 with `smallArc` false, RADIAL-1 with `prefix` "R", from `PolylineDetails`, `AngleDimensionDetails`, `RadialDimensionDetails`; all on story 0, layer 44; update `_source`)
- Modify: `tests/fixtures/modify_project.py` (`LIST_KEYS` gets the four commands)
- Test: `tests/test_modify_elements.py`, `tests/test_modify_commit.py`

**Interfaces:**
- Produces: `TYPE_COMMANDS["Hatch"] = "ModifyHatches"`, `["PolyLine"] = "ModifyPolylines"`, `["AngleDimension"] = "ModifyAngleDimensions"`, `["RadialDimension"] = "ModifyRadialDimensions"`; their `LIST_KEYS` (`hatchesWithDetails`, `polylinesWithDetails`, `angleDimensionsWithDetails`, `radialDimensionsWithDetails`); `_POLYGON_FIELDS: frozenset[tuple[str, str]]`, the per-command polygon lists `compared()` skips.

Table rows:
- `ATTRIBUTE_FIELDS`: `"contourLineTypeId": "Line"`, `"fillId": "Fill"`.
- `_NEEDS_OUTLINE`: `("ModifyHatches", "arcs"): "coordinates"`, `("ModifyPolylines", "arcs"): "coordinates"`.
- `_POLYGON_FIELDS`: hatches `coordinates`, `arcs`, `holes`; polylines `coordinates`, `arcs`.
- `_NO_READ`: `("ModifyPolylines", "lineTypeIndex")` (the details give `lineTypeId` only), `("ModifyRadialDimensions", "customText")` (not in `RadialDimensionDetails`).

- [ ] **Step 1: Read Tapir 2.0.2's source** for the four commands (`gh api repos/ENZYME-APD/tapir-archicad-automation/contents/archicad-addon/Sources?ref=2.0.2`, then the files that define `ModifyHatchesCommand`, `ModifyPolylinesCommand`, `ModifyAngleDimensionsCommand`, `ModifyRadialDimensionsCommand`). Settle: whether `holes` is taken without `coordinates` (if not, add `("ModifyHatches", "holes"): "coordinates"` to `_NEEDS_OUTLINE`); any field the command ignores or rewrites. Add one docstring line per fact, citing the file, as the 1.5.9 facts are cited.

- [ ] **Step 2: Write the failing tests** (`HATCH`, `POLYLINE`, `ANGLE`, `RADIAL` = the fixture GUIDs)

```python
def test_layer_only_change_on_a_type_without_a_command():
    # HATCH-1 has a command now, so the command-less case moves to the curtain wall.
    out = _dry(ModifyProject(), [{"guid": "CW-1", "layer": "Shell - General"}])
    assert _planned(out, "CW-1")["changes"]["layer"]["new"] == "Shell - General"
    out = _dry(ModifyProject(), [{"guid": "CW-1", "thickness": 0.2}])
    assert "only story, layer, draw_order and id" in _reason(out, "CW-1")

@pytest.mark.parametrize("guid, field, value, current", [
    ("HATCH-1", "fillPenIndex", 5, 1), ("POLYLINE-1", "linePenIndex", 3, 1),
    ("ANGLE-1", "smallArc", True, False), ("RADIAL-1", "prefix", "R=", "R"),
])
def test_the_new_2d_types_plan_with_current_and_new(guid, field, value, current):
    out = _dry(ModifyProject(), [{"guid": guid, field: value}])
    assert _planned(out, guid)["changes"][field] == {"current": current, "new": value}

def test_hatch_attribute_names_resolve():
    # fillId "Background" -> {"guid": "1D87AE9A-..."}, contourLineTypeId "Dashed"

def test_arcs_without_coordinates_are_refused():   # Review Focus 4
    out = _dry(ModifyProject(), [{"guid": "HATCH-1", "arcs": [...]},
                                 {"guid": "POLYLINE-1", "arcs": [...]}])
    assert "Tapir ignores arcs unless coordinates is sent too" in _reason(out, "HATCH-1")
    assert "Tapir ignores arcs unless coordinates is sent too" in _reason(out, "POLYLINE-1")

def test_a_dimension_line_cannot_be_moved():
    out = _dry(ModifyProject(), [{"guid": "ANGLE-1", "firstLine": {...}}])
    assert "ModifyAngleDimensions has no field 'firstLine'" in _reason(out, "ANGLE-1")
```

and in `tests/test_modify_commit.py`:

```python
def test_a_hatch_polygon_is_sent_and_left_unverified():
    # coordinates sent; out["modified"] == 1; "coordinates" in out["unverified"]

def test_each_2d_command_reads_back(): # one change per new type, modified == 4
```

- [ ] **Step 3: Run** both files; expected: new tests FAIL.
- [ ] **Step 4: Implement** the table rows and `compared()` checking `_POLYGON_FIELDS`.
- [ ] **Step 5: Run** `uv run pytest -q`; expected all PASS.
- [ ] **Step 6: Commit** `feat: modify_elements changes hatches, polylines and angle and radial dimensions`.

---

### Task 4: Curtain wall panels in modify_elements

**Files:**
- Modify: `src/archicad_mcp/core/modify_fields.py`, `src/archicad_mcp/core/modify.py` (`_plan_common`, `plan_changes`), `src/archicad_mcp/core/modify_commit.py` (`_modify_item`), `src/archicad_mcp/core/editability.py` (new `hierarchical_owners`)
- Modify: `tests/fixtures/modify_elements/details_schema.json` (PANEL-1 classIndex 1 className "Glass", PANEL-0 classIndex 0, PANEL-C classIndex -1, all owned by CW-1); `tests/fixtures/modify_project.py` (`owners` dict, a `GetHierarchicalElementOwners` handler, a `ModifyCurtainWallPanels` handler reading `panelsWithDetails[].panelId`)
- Test: `tests/test_modify_elements.py`, `tests/test_modify_commit.py`

**Interfaces:**
- Produces: `TYPE_COMMANDS["CurtainWallPanel"] = "ModifyCurtainWallPanels"`, `LIST_KEYS["ModifyCurtainWallPanels"] = "panelsWithDetails"`; `ID_KEYS: dict[str, str] = {"ModifyCurtainWallPanels": "panelId"}` (the id key a command takes, `"elementId"` when absent; `_item_schema` pops it, `_NOT_SETTABLE` gains `"panelId"`); `NO_COMMON_FIELDS: dict[str, str]` (element type -> why story, layer, draw order and id are refused; Task 5 adds Picture); `editability.hierarchical_owners(conn, guids: list[str]) -> dict[str, str]`: panel GUID -> its root owner's GUID, from `GetHierarchicalElementOwners` with `ownerMode "root"`, only for items answered `ChildElement`; `{}` without the command.

Behaviour:
- `refusal`: `classIndex` below 1 -> "classIndex takes a panel class, 1 or more: 0 is a deleted panel and -1 a customized one"; a panel whose current `details.classIndex` is 0 -> "this panel is deleted; assigning a class would bring it back".
- `side_effects`: current `classIndex` -1 -> "the panel's own settings are replaced by those of class N".
- The dry run's current `classIndex` shows as `"<index> (<className>)"`.
- `_plan_common`: any of story, layer, draw_order, id on a type in `NO_COMMON_FIELDS` -> skip with its reason. Panel reason: "a curtain wall panel belongs to its curtain wall: its story, layer, draw order and ID are the curtain wall's".
- `plan_changes`: `owners = hierarchical_owners(conn, [panel GUIDs])`. Run `classify`, `add_elsewhere` and `lock_reasons` on each element's judged GUID (its owner for a panel, read with `_read_details` when not in `entries`); a panel takes its owner's kind or lock reason, prefixed "its curtain wall <owner GUID>: ". A panel with no owner is skipped: "the curtain wall this panel belongs to could not be found".
- `_modify_item` sends `ID_KEYS.get(command, "elementId")`.

- [ ] **Step 1: Write the failing tests**

```python
def test_a_panel_class_plans_with_the_class_name():
    out = _dry(ModifyProject(), [{"guid": "PANEL-1", "classIndex": 2}])
    assert _planned(out, "PANEL-1")["changes"]["classIndex"] == {"current": "1 (Glass)", "new": 2}

@pytest.mark.parametrize("value", [0, -1])
def test_a_panel_class_below_one_is_refused(value): ...   # reason names "1 or more"

def test_a_deleted_panel_is_refused(): ...                # PANEL-0
def test_a_customized_panel_warns(): ...                  # PANEL-C, warning text above
@pytest.mark.parametrize("field, value", [("layer", "Shell - General"), ("story", 1),
                                          ("draw_order", 2), ("id", "P1")])
def test_a_panel_refuses_the_common_fields(field, value): ...

def test_a_panel_takes_its_curtain_walls_lock():          # Review Focus 3
    project = ModifyProject(); project.not_editable = {"CW-1"}
    out = _dry(project, [{"guid": "PANEL-1", "classIndex": 2}])
    assert _reason(out, "PANEL-1").startswith("its curtain wall CW-1: ")

def test_a_panel_without_an_owner_is_skipped(): ...
```

and `test_a_panel_class_is_sent_as_panel_id_and_read_back` in `tests/test_modify_commit.py` (`sent("ModifyCurtainWallPanels") == [{"panelsWithDetails": [{"panelId": {"guid": "PANEL-1"}, "classIndex": 2}]}]`, `modified == 1`).

- [ ] **Step 2: Run**; expected FAIL.
- [ ] **Step 3: Implement** as described.
- [ ] **Step 4: Run** `uv run pytest -q`; expected all PASS.
- [ ] **Step 5: Commit** `feat: modify_elements assigns curtain wall panel classes`.

---

### Task 5: Pictures in modify_elements, with replace_pictures

**Files:**
- Modify: `src/archicad_mcp/core/modify_fields.py`, `src/archicad_mcp/core/modify.py` (`plan_changes`, `modify_elements`), `src/archicad_mcp/core/modify_commit.py` (`_Run.send`, `commit`), `src/archicad_mcp/server.py` (`modify_elements` tool: parameter and description)
- Modify: `tests/fixtures/modify_elements/details_schema.json` (PICTURE-1, PICTURE-2 from `PictureDetails`); `tests/fixtures/modify_project.py` (a `ModifyPictures` handler that moves the entry to a new GUID `"<old>-NEW"` and answers `{"elements": [...]}`, honouring `fail`)
- Test: `tests/test_modify_elements.py`, `tests/test_modify_commit.py`, `tests/test_server.py` or wherever tool signatures are tested

**Interfaces:**
- Consumes: `NO_COMMON_FIELDS` (Task 4).
- Produces: `TYPE_COMMANDS["Picture"] = "ModifyPictures"`, `LIST_KEYS["ModifyPictures"] = "picturesWithDetails"`; `ELEMENT_ANSWERS = frozenset({"ModifyPictures"})` (commands answering `elements`, not `executionResults`); `PICTURE_REPLACED` (the shared sentence); `plan_changes(conn, changes, records=None, replace_pictures: bool = False)`; `modify_elements(conn, changes, dry_run=True, records=None, replace_pictures: bool = False)`; `_Run.replaced: dict[str, str]` (old GUID -> new GUID).

Copy (exact):
- `PICTURE_REPLACED = "is replaced by a new picture with a new GUID, because Archicad cannot change a picture in place: its labels, dimensions, properties and classifications are lost"`
- Dry-run warning: `PICTURE_REPLACED + "; replace_pictures=true is given, so the commit replaces it"` or `PICTURE_REPLACED + "; without replace_pictures=true the commit skips it"`.
- Commit skip: `"not sent: it " + PICTURE_REPLACED + ". Pass replace_pictures=true to replace it"`.
- `NO_COMMON_FIELDS["Picture"] = "Archicad cannot change a picture in place, so its story, layer, draw order and ID cannot be set (SetDetailsOfElements refuses a picture)"`.

Behaviour:
- `modify_elements` with `dry_run=False` and `replace_pictures=False` moves every planned picture with a `ModifyPictures` command into `plan.skipped` before `commit`.
- `_Run.send` for a command in `ELEMENT_ANSWERS`: an item with `elementId` is success and records `replaced[p.guid]` when its GUID differs (any case); an item with `error` is a failure as today.
- `commit` reads back `run.replaced.get(g, g)` for each sent GUID and judges each element against the read under its new GUID; `result["replaced"] = [{"guid": old, "new_guid": new}, ...]`, not capped.

- [ ] **Step 1: Write the failing tests**

```python
def test_a_picture_change_warns_that_it_is_replaced():
    out = _dry(ModifyProject(), [{"guid": "PICTURE-1", "width": 2.0}])
    [w] = _warnings(out, "PICTURE-1")
    assert w == PICTURE_REPLACED + "; without replace_pictures=true the commit skips it"

@pytest.mark.parametrize("field, value", [("layer", "Shell - General"), ("story", 1),
                                          ("draw_order", 2), ("id", "P1")])
def test_a_picture_refuses_the_common_fields(field, value): ...
```

and in `tests/test_modify_commit.py` (import `PICTURE_REPLACED` from `archicad_mcp.core.modify_fields`; give the module the same `_reason(out, guid)` helper `tests/test_modify_elements.py` has, since commit results group `skipped` the same way):

```python
def test_a_picture_is_not_replaced_without_the_opt_in():
    project = ModifyProject()
    out = _commit(project, [{"guid": "PICTURE-1", "width": 2.0}, {"guid": SLAB_B, "thickness": 0.25}])
    assert "ModifyPictures" not in project.command_names()
    assert out["modified"] == 1 and "Pass replace_pictures=true" in _reason(out, "PICTURE-1")

def test_a_replaced_picture_is_read_back_under_its_new_guid():
    out = modify_elements(project.connect(), [{"guid": "PICTURE-1", "width": 2.0}],
                          dry_run=False, replace_pictures=True)
    assert out["modified"] == 1
    assert out["replaced"] == [{"guid": "PICTURE-1", "new_guid": "PICTURE-1-NEW"}]

def test_a_failed_picture_is_not_listed_as_replaced():          # Review Focus 1
    project.fail = {("ModifyPictures", "PICTURE-2"): {"code": 1, "message": "no"}}
    # PICTURE-1 replaced, PICTURE-2 under failed, replaced lists PICTURE-1 only

def test_a_lower_case_picture_guid_reads_back_its_replacement(): # Review Focus 5
```

plus a server test that `modify_elements` takes `replace_pictures` and passes it on.

- [ ] **Step 2: Run**; expected FAIL.
- [ ] **Step 3: Implement** as described. The tool description gains: the five new types; that a picture is replaced by a new one with a new GUID, losing its labels, dimensions, properties and classifications; that a commit replaces pictures only with `replace_pictures=true`; and that the result's `replaced` lists the new GUIDs.
- [ ] **Step 4: Run** `uv run pytest -q`; expected all PASS.
- [ ] **Step 5: Commit** `feat: modify_elements changes pictures, replacing them only on request`.

---

### Task 6: Docs

**Files:**
- Modify: `docs/tools.md` (the `modify_elements` section: the five types, panels, pictures and `replace_pictures`), `docs/element-data.md` and `docs/query.md` (the fallback paragraphs: typed values from Tapir 2.0.1, the text read for 2.0.0 and Guid-valued properties; multi-choice values compare as option names)

- [ ] **Step 1: Edit** the three files; keep the house style (plain sentences, what happens and on which Tapir).
- [ ] **Step 2: Run** `uv run pytest -q` and `uv run python scripts/check_release_version.py`; expected all PASS and the versions agree.
- [ ] **Step 3: Commit** `docs: typed Tapir values and the new modify_elements types`.

---

### Task 7: Live check on MCP-Test

Only when Aleš confirms MCP-Test is open, with no dialog, on a known port. Never on 19724.

**Files:**
- Modify: `docs/known-issues.md` (the "Tapir 2.0.2" section gets the results and a "Not run" list)
- Scripts in the session scratchpad; each tracks every GUID it creates, replacements included, and deletes them all at the end; the model ends with no elements (count with Tapir `GetAllElements`) and unsaved.

- [ ] **Step 1: Typed values:** a hatch and a wall; read General_Locked, the layer and a multi-choice property through `fetch_property_cells(..., tapir_fallback=True)`; compare the official multi-choice cell's shape (wrapped or bare); send the typed command an unknown property id and note whether it fails the call or one item (add the finding as a comment in `_fill_from_tapir`).
- [ ] **Step 2: Modify:** one hatch, polyline, angle dimension, radial dimension (on a circle), picture and curtain wall; dry run then commit one change each through `modify_elements`; the picture with and without `replace_pictures`; one panel class change; try `SetDetailsOfElements` on a picture with each common field alone (a field that works is noted, and Task 5's refusal narrowed in a follow-up commit).
- [ ] **Step 3: Record** the results in `docs/known-issues.md`; commit `docs: the live check of the typed values and the new modify types`.
