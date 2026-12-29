# Known issues

What is broken, what is unproven, and what has actually been verified against a
live Archicad. Everything here was found on **Archicad 29.0 build 4006** with
**Tapir 1.5.3** unless stated otherwise.

## Reading property values can crash Archicad

**This is the big one.** `GetPropertyValuesOfElements` crashed Archicad 29.0
build 4006 three times during development, with a `ComposeResult` abort that
takes unsaved work down with it.

It is **not** a volume problem. The third crash was a **single property on a
single element**: a user-defined property read on a freshly created slab.
Reading built-in properties (e.g. `ModelView_LayerName`) across thousands of real
elements worked fine. So the trigger appears to be *a specific
property/element combination*, most likely a property that is not applicable to
that element, which the API aborts on instead of returning a per-element error.

This is an Archicad-side fault. The server can trigger it but **cannot prevent
it**. Treat any `audit_delivery_readiness`, `run_rule`, `get_element_data`,
`set_element_data`, or `modify_elements` (its dry run too) against a model you
care about as capable of crashing it, and `move_elements` or `delete_elements`
when an element is refused as locked (see below). **Save first:** ask the
client to run `save_project` (it is confirm-gated, and on Teamwork it saves the
local copy without sending).

The server asks too, on Archicad 29 only. Before the first element property
value read of each project in a session, a form offers Save, then read, or Read
without saving, or Cancel. There is no save option for an untitled project or
without Tapir. Cancel stops the read and the form comes again next time. A save
that fails, or whose file on disk did not change, stops the read too. A
`save_project` that succeeded earlier counts as saved. `create_elements` (not a
dry run), `apply_changeset` and `deploy_gdl_object` with `keep=false` ask before
they write, because they read afterwards. `run_script` asks before its script
starts, because the script runs in a separate process that cannot show a form and
may read property values. Definition and attribute property reads never ask. It asks once per project per session because
Archicad cannot report unsaved changes: the server cannot tell whether a save is
still needed, and an edit after the form is not seen. With forms off nothing
asks.

`modify_elements` reads one built-in property, `General_Locked` (the element
lock), on every element it plans that is not inside a hotlinked module or on a
locked layer. `move_elements`, `delete_elements` and `set_element_data` read it
only on the elements `IsEditable` refused that neither of those explains, to
name the lock. On a 2D element or a sub-element the official API refuses the
read and Tapir 2.0.0 or newer answers it. Built-in properties are the read class
that has not crashed Archicad, and it read cleanly on slabs, objects and meshes
in MCP-Test on 19.10.2026, and on a label and a polyline through Tapir on
11.11.2026. Whether Tapir's read shares the fault is not known.

### The element ceiling is blast-radius control, not a fix

The server refuses a property fetch spanning more than
`ARCHICAD_MCP_MAX_PROPERTY_ELEMENTS` elements (default `5000`). This limits how
much work a crash can destroy. It does **not** make property reads safe. A
single-element read already crashed once.

Consequences:

- **`get_model_summary`** returns `by_type` only by default, which is cheap and
  safe. Pass `include_layer_story=true` for the per-layer/per-story breakdown;
  that reads a property across every element and is refused on very large models.
- **`audit_delivery_readiness`** scopes its property fetch to the element types
  its rules target (each rule's `applies_to`), so a typed audit (fire ratings on
  walls, say) reads only walls. An audit is refused only when a rule targets
  *all* elements and the model exceeds the ceiling. Scope the rule, or raise the
  env var.
- **`find_elements`** has to read values to evaluate a property comparison,
  because no command could filter by property server-side when it was built
  (probed across all 311 commands on 03.09.2026, AC 29/5101, Tapir 1.5.9). Tapir's
  `GetElementsByCriteria` (2.0.0) does now, but without the operators and
  classification tests `find_elements` has, and it reads the values inside Archicad
  too; see [Finding elements](query.md). It
  narrows by element type server-side, drops elements on story and
  classification before any property read, and pre-checks user-defined
  properties against their classification availability so a pair the
  definition does not cover is never sent to Archicad. That pre-check is aimed
  at the suspected trigger above and predicted availability correctly on 228
  of 228 custom definitions checked live, but it is bounding, not a fix: built-in
  properties have no such check. The result reports `property_reads` so the
  blast radius of a query is visible. See [Finding elements](query.md).

### The pre-check spike of 11.11.2026

A spike on MCP-Test (Archicad 29 build 5101, stock Tapir 2.0.0) asked whether Tapir's
`GetPropertyEditability` could pre-check built-in properties the way classification
availability pre-checks user-defined ones. One element of each type in the project (wall,
window, door, object, slab, mesh, label, polyline) was asked about all 1856 property
definitions (1646 built-in, 210 user-defined), and every pair was then read.

- **It is not a pre-check for built-in properties.** `visible` is true on every pair, so it
  says nothing. `editable` does not follow applicability either way: of the 220 built-in pairs
  it calls editable, 123 read a value, 87 are refused as unsupported and 10 are `notAvailable`
  (Column Top Offset on a wall, for one); of the pairs it calls not editable, 607 read a value.
- **For user-defined properties `editable` matched availability exactly:** 1121 pairs not
  editable and all `notAvailable`, 139 editable and all with a value or `userUndefined`. Every
  user-defined definition in MCP-Test is editable, so a read-only one is untested. It adds
  nothing over the classification pre-check `find_elements` already has.
- **The crash did not reproduce on build 5101.** All 11,136 pairs on the six model elements
  read without an abort, in calls of 100 properties on one element. So did the original
  trigger: each of the 210 user-defined properties read alone on a slab created a moment
  before, then all 210 in one call (185 `notAvailable`, 22 `userUndefined`, 3 values). This is
  one project and one build. It does not show the fault is fixed, and the advice above stands.
- **890 of the 1856 definitions are never readable through the official API.** They answer
  error 6702, "Property definition not supported", on every element, so it is a fact about the
  definition and not about the pair. General Parameters / Layer and the classification system
  properties are among them.
- **The official read refuses 2D elements one by one.** The label and the polyline answer
  error 7203, "Element not supported", for the whole element, without an abort.
- **Tapir's own `GetPropertyValuesOfElements` reads more.** It agreed with the official read
  on every pair both answered (a value where the official status is `normal` or
  `userUndefined`, the error "Not available or not evaluated property" where it is
  `notAvailable` or `notEvaluated`). It also returned a value on 787 of the pairs the official
  API refuses as unsupported, and on 265 pairs of the label and the polyline, Locked and Layer
  Name among them. It does not tell `userUndefined` from a value, and whether it shares the
  crash is unknown. Before the fallback a property in either gap read as not available:
  `find_elements` with `General_Locked equal false` matched neither label nor polyline. The
  server now uses Tapir's read as a fallback for the two gaps on Tapir 2.0.0 or newer
  ([the design of 11.11.2026](superpowers/specs/2026-11-11-tapir-property-read-fallback-design.md)),
  and reports a pair it cannot read as not read, with the reason. See the live check below.

The probe and its raw answers are kept outside the repository, with the project's notes.

### Property reads through Tapir: the live check of 11.11.2026

The fallback was run on MCP-Test (Archicad 29 build 5101, language INT, stock Tapir 2.0.0, 149
elements), saved before the first read and after the last cleanup. What was found:

- **Locks on 2D elements.** Nothing was locked. With one label and one polyline locked through
  Tapir's `LockElements`, `find_elements` with `General_Locked equal true` found exactly those
  two, over the two types and over all 149 elements, and `equal false` found the other label and
  polyline. Both cells came from Tapir as booleans. `move_elements` has no dry run: without
  `confirm` it refuses before reading anything. The check it runs before sending, `refusals`,
  named both as "locked with Edit > Locking". Both were unlocked after.
- **Lists.** Tapir filled 1148 integer list cells, 736 text list cells and 2 real list cells with
  values. Building Materials (All) on a wall came as `"51; 59"` and reads `[51, 59]`; Building
  Material ID came as `"EC-00; ST-00"` and reads `["EC-00", "ST-00"]`; a label's Font Size came
  as `"3"` and reads `[3.0]`. Another 473 text list cells and 188 integer list cells came from
  Tapir with status `normal` and no item.
- **General Parameters / Layer is an integer.** `GetAllProperties` declares it Integer, and Tapir
  answers a number (`"33"` on both walls), not a name. `get_element_data` gives the first wall's
  layer as Structural - Bearing; the name is in `ModelView_LayerName`.
- **Speed.** All 149 elements with General_Locked, General Parameters / Layer, Building Materials
  (All) and `ModelView_LayerName` (149 elements with a gap, in one chunk): about 0.11 s with the
  official read alone, with one run of 0.64 s, and 0.42 to 0.53 s with the fallback, which sent
  all 149 elements to Tapir. Every gap was filled; 4 Building Materials (All) cells, on the 2D
  elements, are `notAvailable`.
- **Over the chunk size.** A later run the same day added 251 polylines and 100 columns, not
  saved, which made 600 elements: each column brings a column segment, and the official API
  refuses that whole too. One fetch of the same four properties over all 600 (two chunks, of 500
  and 100; 355 elements refused whole, every element with a gap) took 0.16 to 0.17 s with the
  official read alone and 0.97, 0.63 and 0.58 s with the fallback, which sent all 600 to Tapir
  in two calls. Every gap was filled: 600 Layer cells, 355 lock and 355 layer-name cells, and
  for Building Materials (All) 345 values and 255 `notAvailable`, none unparsed. Asked apart,
  the version takes 0.02 to 0.04 s and the 1856 definitions 0.11 to 0.14 s, once per fetch.
  `find_elements` with `General_Locked equal false` over the 253 polylines found all 253 in
  0.42 s. The added elements were deleted and the project is back at 149 elements.
- **Sub-elements.** A stair and a curtain wall made for the check listed 115 sub-elements (20
  treads, 20 risers, 1 structure, 1 segment, 52 frames, 21 panels). The official API refuses a
  tread and a panel whole (7203), as it does a 2D element. Tapir read Locked, Layer Name, Element
  ID, General Parameters / Layer and Building Materials (All) on both, and `get_element_data`
  returns them. At the check, the not read reason for such an element named only 2D and
  annotation elements; since the review of 11.11.2026 it names sub-elements too. Both were
  deleted after.
- **Tapir's source at 2.0.0.** `GetPropertyValuesOfElements` reads each element with the C++ call
  `ACAPI_Element_GetPropertyValuesByGuid` and makes the text itself: `"<Undefined>"`, `"True"`
  and `"False"` are fixed English words in its code, integers and reals under `useSIUnits` are
  formatted by Tapir and joined with `"; "`, and text lists, enumerations and the rest go through
  `ACAPI_Property_GetPropertyValueString`. Availability is
  `ACAPI_Element_IsPropertyDefinitionAvailable`. It does not go through the official JSON
  command or its result composition, where the `ComposeResult` abort was seen, so it sits beside
  that path. Whether the C++ read shares the fault underneath is not known.

Not run: an Archicad in another language (only one Archicad, in INT, was running, and none was
started; Tapir's source hard-codes the English words `"True"`, `"False"` and `"<Undefined>"`,
but nothing was read on another language), a real list of more than one item, a length or angle
list with a value, and a multiple-choice enumeration with a value (none in MCP-Test). Nothing
larger than 600 elements was read through the fallback.

## Element coverage: the official API sees only model elements

The official `API.GetAllElements` returns **model elements only**. Everything 2D
(markers, labels, dimensions, section lines, viewpoints) is missing from it.
Measured on one live project, same instance, same moment:

| Command | Elements returned |
|---|---|
| official `API.GetAllElements` | 16221 |
| Tapir `GetAllElements` | 63122 |

So the official command saw 26% of the project. `query_elements` and
`get_model_summary` used to be built on it and answered `count: 0` for types
that existed in the hundreds. A silent `0` is the worst possible output there:
it reads as "verified absent" and gets acted on.

Enumeration now goes through Tapir (`GetAllElements`, `GetElementsByType`,
`GetSelectedElements`) and falls back to the official command only when the
add-on is missing. Both tools report which one they got:

- `coverage: "whole-plan"` with Tapir.
- `coverage: "model-elements-only"` plus a `coverage_note` without it. In that
  state `element_count` is **not** a project total and a `count` of 0 is not
  proof of absence.

Asking for a single type is now one Tapir request instead of enumerating the
plan and reading back every element's type, so a typed query no longer costs
16k+ property reads.

**The selection has the same gap.** The official `API.GetSelectedElements`
leaves out every selected element whose type the official API does not support:
markers (a CutPlane, say) and, verified live on AC 29/5101 with Tapir 1.5.10
(28.09.2026), a native MEP duct route, for which `API.GetTypesOfElements`
answers 7203 "Element not supported". `get_selection` returned `{"guids": []}`
with the route selected. `get_selection`, `set_selection`, `clear_selection` and
`find_elements(selection_only=true)` now read the selection through Tapir
`GetSelectedElements` whenever the running add-on has that command, and fall
back to the official one otherwise. `get_selection` and `find_elements` report
the same `coverage` field for it, with a `coverage_note` on the fallback. Before
the fix, `clear_selection` left such an element selected and `set_selection`
appended to it instead of replacing it.

**Tapir adds before it removes.** `ChangeSelectionOfElements` runs every add
first and every remove second (Tapir 1.7.1, ElementCommands.cpp,
`ChangeSelectionOfElementsCommand::Execute`). `set_selection` used to send the
whole current selection as the remove list, so an element that was already
selected and was asked for again ended up deselected. It now removes only what
is not in the new list, compared without case, and reads the selection back:
`selected` is the count Archicad really selected, `not_selected` lists the rest
(it answers success for section Objects, railing sub-elements and elevation
marker parts and leaves them unselected), and the result carries the same
`coverage` field as `get_selection`.

**Element types had the same gap, far wider than MEP.** Types were read with
the official `API.GetTypesOfElements` alone. It answers one item per requested
element, in request order, and names model elements only. Measured live on AC
29/5101 with Tapir 1.5.10 (28.09.2026), on the whole plan of a live project:

| Answer | Elements |
|---|---|
| typed | 27225 |
| 7203 "Element not supported" | 35902 |

The 7203 elements exist: every label, line, polyline, dimension and marker,
curtain wall panels and frames, stair and railing parts, beam and column
segments, and native MEP elements (a duct route and all 7 of its segments and
nodes). A GUID that is not in the project answers 7204 "Element not found"
instead. The extractor treated both errors alike, so:

- `get_model_summary` and `find_elements` put those 35902 elements in a `by_type`
  bucket keyed `""`, and `get_element_data` reported their type as `""`.
- `reserve_elements` / `release_elements` derive `not_found` from this read, so
  they called every one of them not found and never attempted it.

Now 7204 alone means not found. The 7203 elements are typed by Tapir
`GetDetailsOfElements` with `fields: ["type"]` (Tapir 1.5.7+), asked only about
those elements, which added 3.2 s on the 63k-element plan (typing the whole plan
through Tapir took 8.3 s). Tapir named all but 475 of them. The rest, native MEP
elements among them, are labelled `"Unknown"`, the same word Tapir uses; so is
every 7203 element when Tapir is missing or refuses the call. Tapir's
`GetElementsByType` refuses `"Unknown"` ("Invalid elementType"), so
`find_elements(element_types=["Unknown"])` matches it against the types read
back over the whole plan (475 elements, 6.3 s live). Verified live after the fix:
no `""` bucket in the summary, and the route counted as known while a made-up
GUID stayed not found.

A Tapir older than 1.5.7 has no `fields`; how it answers was not tried live. If
it refuses the call, those elements stay `"Unknown"` (unit-tested only). Also checked live and rejected as type or existence sources:
Tapir `GetMEPElements` returned an empty list with the route in the plan,
`FilterElements` refuses a call without filters, and `GetMEPRoutingElements`
answers for routes only.

## Classifications were read from the wrong key until 0.4.0

`API.GetClassificationsOfElements` returns each element's item under
`classificationItemId`, and omits that key when the element is unclassified in
the system. The extractor read a key named `classificationId` that never exists
at that level, so **every element looked unclassified**: `classification-required`
rules failed every element they looked at, and `query_elements(classification_system=…)`
returned nothing. Found by the 0.4.0 live probe (AC 29/5101, 03.09.2026), fixed
in the extractor and the recorded fixture. If an old audit reported every wall
as unclassified, that was this.

## Attribute types the official API accepts

`API.GetAttributesByType` on AC 29 build 5101 answers for Layer, Line, Fill,
Composite, Surface, LayerCombination, ZoneCategory, Profile, PenTable and
BuildingMaterial, and refuses MEPSystem and OperationProfile with error 4002
even though the schema lists them. `search_definitions` searches the ten that
work; `list_attributes` still offers its original six.

## Teamwork credentials are stripped from `get_project_info`

On a Teamwork project, Tapir's `GetProjectInfo.projectLocation` is a
`teamwork://user:<JWT refresh token>@host/path` URL. The token is a live
credential, and returning it verbatim put it in the model's context and in the
session transcript. The tool now drops the `user:token` segment and keeps the
host and project path, with a regex backstop that redacts any JWT-shaped string
surviving in another field.

## Teamwork credentials were not stripped from raw API answers

`get_project_info` was not the only way to read that location.
`execute_read_api_command("GetProjectInfo")` returned Tapir's answer verbatim,
token included (seen live on a BIMcloud project on 19.10.2026), and `run_script`
could return, print or raise it. Now the gateway scrubs every answer it gets
back, which also covers `ac.cmd` in scripts, and every tool's reply, errors
included, passes the same scrub on the way out. A URL's `user:token@` segment
is dropped wherever it sits, inside a traceback or printed text as well as in
a field of its own, and any JWT-shaped string becomes `[redacted-token]`. A
script that calls the connection directly still sees the raw answer, but what
it hands back is scrubbed. One side effect: any value holding a URL with a
user name in it, such as a property value, comes back without the user name.

## The gateway tools tolerate `params` sent as text

Some MCP clients collapse a nullable object field (`dict | None`) to an untyped
schema and then send the value as a JSON string, which made every parameterized
command unreachable with `Input should be a valid dictionary`. The server emits
a correct schema, so this is a client-side defect, but `params` is now accepted
as either an object or a JSON-encoded object. The parsed value still goes
through schema validation. A string that is not JSON gets an explicit error and
no command is sent.

## Elements in hotlinked modules cannot be written

Archicad refuses property writes to elements placed through a hotlinked module
with code 6001, `TeamWork permission denied`, even when the project is not a
Teamwork project. With Tapir, `set_element_data` and `run_script` detect these
elements before writing (Tapir `FilterElements` with `IsEditable`) and list
them under `skipped`. Seen live on 23.09.2026: 113 doors in two hotlinked
modules of a local copy of a large project. Edit them in the module's source
file. The reason says "inside a hotlinked module" when the element's details
carry a `hotlinkId` (Tapir 1.5.9 and newer).

## Archicad changes only the active window's database

Archicad acts on elements in the database of the active window and passes over
the rest without an error. Verified live on 28.09.2026 (AC 29/5101, Tapir
1.5.10, a Teamwork project): with a Layout window active, Tapir `DeleteElements`
on 12 reserved floor-plan labels answered success and deleted none of them, and
`delete_elements` reported `{"deleted": 12}`. Tapir `FilterElements` with
`IsEditable` had said 0 of 12 beforehand. With the floor plan active, the same
call deleted all 12.

Since then:

- `delete_elements` and `move_elements` run the same `IsEditable` check as
  `set_element_data` and send only the elements that pass and that the active
  window's database lists (see below). The rest come back
  under `not_deleted` / `not_moved`, grouped by reason, with `active_window`
  (Tapir `GetCurrentWindowType`). A reason from a window other than the floor
  plan names the window first, because from a Layout even a reserved element
  reads as not editable and "not reserved" alone is the wrong lead.
- `deleted` is what a read no longer finds (Tapir `GetDetailsOfElements`),
  never the requested count. `DeleteElements` answered one success for the
  whole batch on Tapir 1.5.10, so its answer alone proved nothing. Tapir 1.7.1
  answers per element, and a survivor carries Archicad's message.
- `moved` counts Tapir's per-element `executionResults`, which `MoveElements`
  does report. Positions are not read back: there is no single position read
  that covers every element type, and the pre-checks remove the cases seen to
  fail silently.
- `set_element_data` already counted per-element results and still does; its
  values are not read back either, because that is the property read that has
  crashed Archicad (see above). `apply_changeset` does read back.
- `deploy_gdl_object` checks the deletion of its preview probe and says so in
  `cleanup_failed` when the element is still there.

`IsEditable` does not say why, so the reason for a refused element is built
from further reads, in this order:

| Reason | Read |
|---|---|
| not found | Tapir `GetDetailsOfElements` with `fields: ["type"]` answers an error entry (a wrong GUID, deleted already, or, from a window other than the floor plan, in another window's database) |
| in another view's database | `IsEditable` passed it, but Tapir `GetAllElements` (the active window's database) does not list it |
| hidden layer | `FilterElements` with `IsVisibleByLayer` |
| not reserved | a Teamwork project, and `FilterElements` with `InMyWorkspace` |
| inside a hotlinked module | `GetDetailsOfElements` answers a `hotlinkId` |
| on a locked layer (named) | the element's `layerIndex` is a layer Tapir `GetLayers` answers `isLocked` for |
| locked with Edit > Locking | the built-in property `General_Locked` is true (a property read, see the crash above), read only when neither of the two above applies |
| locked | whatever is left: none of the three reads above names the lock, or they could not be made (a Tapir older than 1.5.9, no `GetLayers`) |

The lock reads are made only for the elements refused as locked, so a call
where nothing is locked reads no layers and no properties.

From the floor plan, the reads reach every database. Live on 19.10.2026, with
the floor plan active, `IsEditable` passed a Text in a layout database and a
Line in a section database as editable.

**Write test (MCP-Test, AC 29/5101, Tapir 1.7.1, 19.10.2026, floor plan
active)** with probe Texts the test created on the Sheet Index layout, in
Building Section and on the floor plan, and deleted again afterwards:

| Sent from the floor plan | Floor-plan Text | Layout and section Texts |
|---|---|---|
| `FilterElements` `IsEditable` | passed | passed |
| `GetDetailsOfElements` | found | found, with their real positions |
| Tapir `GetAllElements` (no `databases`) | listed | not listed |
| `MoveElements` by 1 cm | success, moved | **success, not moved** (read in their own windows) |
| `DeleteElements` | success, gone | "Failed to delete the element." per element, kept |
| `SetPropertyValuesOfElements` `General_ElementID` | 7203 "Element not supported" | 7203 "Element not supported" |

So `move_elements` counted the passed-over elements as moved. A delete of only
the layout Text, and a batch of a floor-plan Text with a layout Text, gave the
same answer: the floor-plan one deleted, the layout one kept. The same holds
read-only for what was already in MCP-Test: `GetDetailsOfElements` found all
8 layout Drawings and all 6 section-only Objects, and `GetAllElements` listed
none of them. No `FilterElements` filter separates them: `IsVisibleIn3D` drops
them, but it drops every floor-plan 2D element too.

All three tools therefore refuse the elements `IsEditable` passed that Tapir
`GetAllElements` of the active database does not list, as "in another view's
database", with the advice to open that view. GUIDs are compared without
case, and an empty or failed listing refuses nothing. Not known: whether a
property write from the floor plan lands on another database's element of a
type the official API supports. Texts are not supported at all, so the test
could not say. `modify_elements` makes the same check before planning.

The official `GetTypesOfElements` cannot answer "does it exist": live on
28.09.2026 it answered 7203 "Element not supported" for every label, existing
ones included.

**Run live (28.09.2026, read-only, floor plan active)** on the 12 GUIDs of the
report. By then 10 had been deleted from the floor plan and 2 kept and released
from the workspace. The 10 came back "not found" and the 2 "not reserved in
Teamwork", which is their actual state. `GetDetailsOfElements` with
`fields: ["type"]` answered `{"type": "Label"}` for a kept one and an error
entry for a deleted one. Not yet run live: the same check from a Layout. A
delete that goes through ran in the write test above.

## Writing enum properties is not supported

`singleEnum` and `multiEnum` properties need an `EnumValueId`, not a plain value.
`set_element_data` reports them as `skipped` with a reason rather than silently
failing. To set one, use `execute_write_api_command` with the enum's id.

## Editing definitions needs the new Tapir commands

`edit_property_definitions`, `edit_classifications` and `import_definitions`
need a Tapir add-on that has `UpdateClassificationItems`. Tapir 1.5.4 to 1.5.9
upstream accept `UpdatePropertyDefinitions`, but only for expressions and adding
enum values, and silently ignore the other fields. So the tools check for the new
command first and send nothing without it.

Verified live on AC 29 (2026-09-25, the MCP-Test project):

- **Removing an enum option** leaves every element that held it at
  `<Undefined>`. It does not fall back to the property's default. The tools
  cannot say how many elements are affected, because counting needs property
  value reads (see the crash above), so the dry run warns instead.
- **Importing with `replace`** keeps the property's GUID and updates the
  definition in place: description changed, availability kept, nothing created
  or removed. Element values survive it. The same has not been checked for
  classification systems, so `merge` is the safer policy there.
- **A Property Manager export holds both** the classification systems and the
  property groups, in one `BuildingInformation` file. Availability in it names
  classifications by system name, system version and item code, not by GUID.
- **Teamwork: not yet verified.** Archicad answers `APIERR_NOACCESSRIGHT` per
  item when the user lacks the right, and the tools pass that on in plain words.
  Which Teamwork right that is has not been checked on a real project.

## Tapir version matters

IFC commands (`GetIFCPropertiesOfElements`) only exist in newer Tapir releases.
**1.4.0 does not have them** and IFC rules skip. Verified working on **1.5.3**.

The server probes availability per command, so an older add-on degrades to
`skipped` instead of erroring mid-fetch. Note that `project_name` and
`tapir_version` in `list_instances` come from Tapir too. Without the add-on they
are `null` even though the instance is otherwise fine.

### Tapir 1.7.2 (live 21.10.2026, MCP-Test on Archicad 29 build 5101, MCP-Test_30 on Archicad 30)

- **Version labels.** Nine commands new in the 1.7.2 definitions are labelled
  1.7.1 (`SaveCurrentWindowAsImage`, `Get3DProjectionSettings`,
  `Set3DProjectionSettings` and six design option commands), but the 1.7.1
  release has none of them. `CORRECTED_VERSIONS` in `tapir_requirements.py`
  gates them on 1.7.2.
- **Electrical commands on Archicad 29.** `CreateElectricalPanels` and the other
  electrical commands are registered (`IsAddOnCommandAvailable` says true) but
  answer "This command requires Archicad 30 or newer." On Archicad 30
  (MCP-Test_30, build 3001) a panel, a circuit on it and a device on the
  circuit were created and deleted.
- **A circuit is not a placed element.** `GetAllElements` does not list it, so
  `delete_elements` refused the test circuit as "in another view's database",
  which is wrong. Deleting its panel removed it.
- **Doors take the Door tool's settings.** A door created by `libraryPartName`
  without `sillHeight` came in with the Door tool's 0.1 m sill. Send every size
  that matters, as with objects.
- **Referenced elements are checked as if they were changed.** A level
  dimension's, a label's or a dimension's parent element is skipped when
  Archicad would refuse to change it (not reserved in Teamwork, in a hotlinked
  module, on a locked or hidden layer), although the new element only refers to
  it. Whether Archicad accepts such a parent is unverified; a hotlinked site mesh
  is the case to try.
- **A part's insertion point is its own.** `Bed Double 01` at angle 0 is placed
  by its foot-left corner, with the pillows towards +Y. "Placed against the
  wall" by its insertion point, the bed ran through the wall; `capture_window`
  showed it, and a move of the bed's length fixed it.
- **A door or window placed by part name has GDL parameters that can be neither
  read nor written, and its tool passes the fault on** (live 22 and 23.10.2026,
  Archicad 29, MCP-Test). For `libraryPartName`, Tapir 1.7.2's `CreateDoors` and
  `CreateWindows` build the Door or Window tool's parameter list from the bare part
  (`ACAPI_LibraryPart_GetParams`) and create the opening from it; Archicad will not
  open that list, so `GetGDLParametersOfElements` answers "Failed to get parameters
  of element with guid ...!" and `SetGDLParametersOfElements` "Failed to change
  parameters of element with guid ...". The tool keeps the list, so every later
  opening from it, hand-placed ones included, has the same fault. A Double Window
  with identical details placed through the API from a favourite read all 714
  parameters and took writes; plain "Door" and "Window" placed from the favourites
  "Generic Door" and "Generic Window" read 811 and 658. One placement from a
  favourite, or the part picked again in the tool's settings, puts the tool right;
  openings already placed keep the fault. `create_elements` warns about doors and
  windows sent by `libraryPartName`, and a learned door or window shows no
  parameters, so a placement's `leaves` end in `placed_not_set`. Tapir's main after
  1.8.0 sets the part on the created opening only and leaves the tool alone, so on
  a Tapir newer than 1.8.0 the warnings stop. Tapir's change says it is untested in
  Archicad, so this still needs a live check before release.
- **"Double Window" draws at least 1.5 m wide** (live 22.10.2026). Sent 1.0, 1.2,
  1.5 and 2.0 m wide, its plan boxes were 1.5, 1.5, 1.5 and 2.0 m, while
  `GetDetailsOfElements` kept the width sent. A sketch's 1.2 m double window comes
  out 1.5 m with this part; learning does not measure opening widths, so only the
  look after placing shows it. "Window" at 1.0 m drew 1.0 m.
- **A part's GDL A and B may not be its drawn size** (live 22.10.2026). Chair 01's
  parameter script forces A = B, B winning: sent 2.0 x 1.5 it reads back A 1.5,
  B 1.5 and draws 2.0 x 2.0, its plan width following the A sent and its depth
  max(A, B) sent. Bed Double 01 clamps B to at least 1.2, and there the read-back
  is the drawn size. Learning fits each axis of a footprint against whichever of
  the read-back and the sent size its plan box follows, and keeps no footprint
  when an axis follows neither, so Chair 01 is placed by coordinates, not by
  `placement`.
- Verified on 1.7.2: doors and windows by `libraryPartName`, door and window
  width and sill changes through `modify_elements`, a Swept Beam grown from 3 to
  5 nodes (its arrays read back at 5), a Road Marking, a curtain wall, a grid
  element, a level dimension, `capture_window`, and the live suite (16 passed);
  on Archicad 30 also doors and windows by part name and `capture_window`.

## Attribute writes: what Tapir's create-or-overwrite commands do

Read in Tapir 1.7.1's `AttributeCommands.cpp` (2026-10-19), and the reason
`edit_attributes` plans the way it does:

- **Create or overwrite.** Without `overwriteExisting` an existing name answers
  "Already exists." per item; with it, the given GUID (or else the name) is
  overwritten, and a name that matches nothing is created. `edit_attributes`
  sends creates with it off, so a create can never replace an attribute.
- **What an overwrite drops.** Fields not sent keep their value, except: a
  composite's `useWith` is cleared and its skins and separators rebuilt from the
  request; a pen table or profile overwrite with `sourceAttributeId` replaces all
  pens or the geometry. A building material's `id`, `manufacturer` and
  `description` reach Archicad as null when not sent; AC 29 and AC 30 keep them
  (live 19.10.2026), and a `modify` resends them anyway. A `modify` refuses the
  source-copy fields.
- **Silent defaults.** A misspelt `lineType` makes the line Solid, a misspelt
  `subType` makes the fill Vector, an unknown `cutFillOrientation` becomes
  ProjectOrigin, an unknown building material or line type in a composite
  becomes index 0. All checked before sending.
- **Texture flags can only be switched on** before Tapir 3.2.0. Turning one off is refused there.
- **Archicad's own attributes** (index 1 of layers, lines and fills; the Solid
  and Empty fills; the last composite) refuse changes and deletes.
- **Deleting a layer deletes its elements**, in every view (DevKit). The tool
  deletes a layer only with the floor plan active and no floor-plan element on
  it, and says that other views are not counted.
- **Nothing is undoable** except `SetPropertyValuesOfAttributes`.
- **Property values of attributes.** Reading them did not crash Archicad 29 or
  30 (live 19.10.2026, a canary and a stock building material, available and
  unavailable properties): an unavailable property answers "Not available or
  not evaluated property" per item, which the dry run turns into a skip. Values
  read as display strings ("113.000" for a Real), so only String properties are
  compared. A write that answers `{}` (neither success nor error) is counted as
  not written. Writing was not tried live: a canary material has no available
  property until it is classified.
- **Seen live (19.10.2026, AC 29 and AC 30):** a Dashed line's `period` follows
  its dash items (period 3 read back as 2, their sum), so a period-only change
  is refused; new building materials start with cut surface and fill index 0
  (no attribute) and new layers with intersection group 0, so a create without
  them warns.

## Tapir 2.0.0: the live check of 09.11.2026

The work built ahead of the release, against Tapir's `main` at a7d4b075, compared with the
2.0.0 definitions and then run on MCP-Test (Archicad 29, stock Tapir 2.0.0). What was found:

- **Doors and windows by `libraryPartName`:** the part is set on the created opening and the
  Door tool keeps its own. Without `width` the opening takes the tool's width, not the part's
  own (Empty Door, 1.2 m of its own, came in at 0.9 m), and `create_elements` now says so.
- **Stairs:** `baseLineEdges` builds a landing. `baselinePosition` Left puts the stair to the
  right of the baseline's direction, Right to the left, Center across it. A positive
  `baselineOffset` moves the stair across the baseline by that much, so the baseline lies inside
  it, on Left and on Right alike. A non-zero offset still stops the stair checks.
- **New `create_elements` types:** shell, skylight, polyline railing, section, elevation and both
  markers each placed once.
- **`modify_elements`:** read-backs match on a stair, a railing, a section, an elevation and both
  markers.
- **`show_elements(in_3d=true)` from the floor plan:** shows exactly the elements. The selection
  reads empty while the 3D window is active and is there again on the plan, so the tool no longer
  reads it back.
- **`apply_favorites`:** the dry run's layer is the one the commit applies.
- **`edit_attributes` replace:** on throwaway building materials the dry run named the element the
  commit changed, and the replaced material is gone.
- **`library-parts-loaded`:** `GetMissingLibPartNames` answers for loaded parts (0 of 138 failing).
- **`GetGDLParametersOfLibraryParts` lists A and B**, so parts get an `own_size`.
- **`preview_library_parts`:** the right way up, the cross at the insertion point.
- **`learn_library_part`:** runs on Bed Double 01, Chair 01, Door and Window. Chair 01's plan does not
  follow its A and B, so `placement` refuses it. A bed placed by `placement` without `size` takes its
  own 1.8 x 2.0 m and the head points where asked.
- **`set_element_data`:** round trip of a GDL parameter on an object. **`gdl_check`:** answers on a
  sound part and refuses an unknown name.

Not run: `database` on `create_elements`, `show_elements(in_3d=true)` from a section, a
favourite that keeps a copy in `edit_attributes`, the one undo step, a library actually removed for
`library-parts-loaded`, `gdl_check` on a broken part, `link_workspace`, the `ifc-spatial-structure`
rule (it needs a real project), and a reservation dry run (it needs a Teamwork project).

## Tapir 2.0.2: the live check of 01.12.2026

The definitions synced from the 2.0.2 tag (2.0.1 and 2.0.2 added 47 commands), run on
MCP-Test (Archicad 29 build 5101, stock Tapir 2.0.2). The model held no elements. What was found:

- **Exclusive bounds:** from 2.0.2 Tapir's schemas say `"minimum": 0, "exclusiveMinimum": true`,
  the draft-4 way. The validators here read that `true` as the number 1, so before the fix the
  dry run refused a 0.2 m wall as "less than or equal to the minimum of True", and the gateway
  would have refused the same values. The registry now rewrites such bounds as
  `"exclusiveMinimum": 0`. Live: a 0.2 m wall passes the dry run and a 0 m wall is refused.
- **All 47 new commands** answer `IsAddOnCommandAvailable` on 2.0.2, and Tapir reports 2.0.2,
  so `create_elements` gives no out-of-date warning.
- **New `create_elements` types:** angle_dimension, radial_dimension, picture (from a file path)
  and change_marker (cloud only, linked to no Change) each placed once on the floor plan and read
  back with their own types, then deleted. A circle created with `CreateCircles` reads back as
  an `Arc`, and the radial dimension's host check accepted it.
- **`GetPolygonVertexIdsOfElements`** is labelled 2.0.1 in the 2.0.2 definitions, but the 2.0.1
  release does not have it, so the registry says 2.0.2.

Not run: a change marker that creates a Change (a Change stays in the project), a picture
from `imageData`, the new types in a section or worksheet, and the live suite's two snapshot
tests (they need elements in the model).

## Typed values and the new modify_elements types: the live check of 01.12.2026

The branch's code on MCP-Test (Archicad 29 build 5101, stock Tapir 2.0.2), on elements made
for the check and deleted after it; the model held no elements before or after, and was not
saved. What was found:

- **Typed fallback:** on a hatch (outside the official read) General_Locked, the layer name
  and the Element ID came back from `GetTypedPropertyValuesOfElements` as boolean and string
  cells, the shape the official read gives a wall. Across all 1856 definitions on one hatch
  the typed read answered 1827 and the text read answered one more: "Related Zone Category"
  (Integer), which the text read gives as `0` and the typed read refuses with "The property
  has no valid value for the element." Kept as it is: the typed answer is the truer one, so a
  rule on that property sees `notEvaluated` on a hatch instead of 0.
- **An unknown property id** fails the element's whole row in the typed command too, so the
  unknown-id guard stays.
- **Multi-choice:** MCP-Test has two multi-choice definitions, neither available on a wall,
  so the wrapped shape of a chosen value was not seen live; the unwrapping follows the
  official schema.
- **Hatches, polylines, angle and radial dimensions:** a fill pen, a line pen, `smallArc`
  and a prefix each read back as sent. The hatch's dry run warned that the pen switches off
  its red RGB foreground, and after the commit the hatch had no `foregroundColor`.
- **Radial dimension on a straight wall:** passes the dry run; Tapir refuses it at the
  commit ("only a curved wall has a radius") and no dimension is left.
- **Pictures:** without `replace_pictures` the commit skipped the picture with the reason;
  with it, the picture came back under a new GUID, 2 x 2 m from 1 x 1 m with only the width
  sent, on the same layer (48) and draw order (5), in no group; the same width again was
  skipped as "nothing to change". `SetDetailsOfElements` on a picture: layer, story and ID
  fail; a draw order answers success and changes nothing (5 stayed 5). So pictures refuse
  all four.
- **Curtain wall panels:** the owner lookup, the dry run ("2 (Distinct Panel)" to 1) and
  the refusals work. **Archicad did not apply any class change:** on a curtain wall from
  `CreateCurtainWalls` (25 panels of class 2, 5 of class 1), `ModifyCurtainWallPanels`
  answered "Archicad accepted the change but did not apply the panel class." for 1 to 2 and
  2 to 1, and the panels kept their class; a class outside 1 to 2 was refused by name.
  `modify_elements` reports these under `failed`. Whether a hand-drawn curtain wall or
  Archicad 30 behaves differently was not tried. **Fixed in Tapir 3.2.0** (below).

Not run: a curtain wall drawn by hand, Archicad 30, a multi-choice value that is set, a
picture or panel in Teamwork.

## Tapir 2.1.0: the sync of 03.12.2026

The definitions synced from the 2.1.0 tag (released 03.12.2026). 2.1.0 adds no command and
removes none: 836 Tapir commands as in 2.0.2, and the gateway still reaches 910 (396 reads,
514 writes). No command's since-label changed. 28 command schemas and 10 shared definitions
changed; none breaks a call the MCP's own tools send. What matters here:

- **Picked up from the schemas, no code:** `create_elements` and `modify_elements` take a
  beam's `begCut` and `endCut` (horizontal, vertical or custom-angle end cuts, read back as
  `BeamDetails`); `modify_elements` takes a section's `mainCoordinates` (every point of a
  staggered line) and moves the ends of a staggered line with `startCoordinate` and
  `endCoordinate`; a roof's `angle` in `create_elements` may be 0 or negative (-89 to 89
  degrees); `Coordinate3D` no longer requires `z`.
- **Gated on the installed Tapir:** an older Tapir checks an item against its own schema and
  refuses the whole change, so `modify_elements` refuses `begCut`, `endCut` and
  `mainCoordinates` before 2.1.0 (`FIELD_SINCE`), and `create_elements` sends
  `level_dimension` into another `database` (a floor plan, worksheet or detail) only from 2.1.0
  (`DATABASE_SINCE`), where the 2D types took it from the release after 1.8.0.
- **`DeleteElements`** now answers `deletedDependentElements`: the railings, doors, windows,
  openings and skylights Archicad deleted with their host. `delete_elements` lists them under
  `also_deleted` (count and GUIDs, capped like its other lists).
- **Corrected by Tapir:** a witness point on a polygon edge takes the `vertexId` of the edge's
  start point as `nodeId`, not the `edgeId` (Tapir #633); new `vertexIndex` and `contourIndex`
  let Tapir look the IDs up. The MCP's tools do not build such witness points.
- **Form:** two shared definitions (`TypeSpecificSettings`,
  `NavigatorItemIdOrDatabaseIdAndWindowType`) went from `oneOf` to `anyOf`, and several
  commands inline the item schemas they referenced. Nothing here reads those forms.

Live check, 03.12.2026: the branch's code on MCP-Test (Archicad 29 build 5101, stock Tapir
2.1.0), on elements made for the check and deleted after it. The model held a wall and a window
of its own before and after, and was not saved. An add-on installed while Archicad runs loads
only after a restart: until MCP-Test was reopened it answered 2.0.2 with 2.1.0 on disk.

- **Commands:** all 836 stock commands answer `IsAddOnCommandAvailable`; only the local fork's
  `GetStairBoundaries` does not, as expected.
- **Beam end cuts:** a beam created with `begCut` Vertical and `endCut` Custom 0.785398 reads
  both back as sent. `modify_elements` changed `begCut` to Custom -0.5. A Horizontal `endCut` on
  a level beam did not hold: Archicad kept Vertical, Tapir failed the item ("Archicad did not keep
  the given end cut of the beam") and the tool reported it under `failed` with the beam
  `partly_applied`. On the same beam slanted (`isSlanted`, `slantAngle` 0.3) a Horizontal end
  cut held.
- **Staggered section:** `create_elements` made a four-point section from `mainCoordinates`;
  `modify_elements` moved every point with `mainCoordinates` and slid the start along the first
  segment with `startCoordinate`, both read back. Three points for a four-point line came back
  under `failed` with Tapir's reason. The depth read 2.1 after the create and 2.2 after the move
  by (1, 1); not looked into.
- **Level dimension in a database:** one created with `database` set to a new worksheet's
  `databaseId` read back as a LevelDimension, and the floor plan's `GetAllElements` did not list
  it. `DeleteNavigatorItems` removed the worksheet with it.
- **`deletedDependentElements`:** deleting a wall with a door answered
  `deletedDependentElements` with the door, while `delete_elements` still reported only
  `{"requested": 1, "deleted": 1}`. It now lists them under `also_deleted`: live, a wall with
  two doors gave `deleted: 1` and both doors' GUIDs there.
- **Roof angle:** single-plane roofs at -0.3 and 0 rad were created and read back with those
  angles. One at 1.6 rad passed the dry run (the schema states the -89 to 89 degree limit only in
  the description) and Tapir refused it per item; the others of the call were still created.
- **Sub-elements:** Tapir `GetAllElements` lists a beam's `BeamSegment`, which goes with the
  beam. A count against a baseline sees it as one more element while the beam exists.
- **Live suite:** 16 passed, 4 skipped (no slab, no label or polyline, not Teamwork, no linked
  GDL workspace).

Not run: a level dimension into a section's database (Tapir refuses it), `witnessPointCoordinates`
and `vertexIndex` (no MCP tool sends them), the renamed Project Map folders (Archicad 30).

## Tapir 2.2.0: the sync of 07.12.2026

The definitions synced from the 2.2.0 tag (released 07.12.2026). 842 Tapir commands, six of
them new (`ExecuteCommands`, `GetAddOnStartupStatistics`, `GetElementTable`, `GetModelSummary`,
`GetPropertyValueSummary`, `ModifyCurtainWallClasses`), none removed; the gateway reaches 916
(400 reads, 516 writes). The six are labelled 2.2.0 and absent from 2.1.0, so no label needs
correcting. Nine old since-labels moved (1.0.9 to 1.1.1 and 1.1.9 to 1.2.0, such as
`CreatePropertyDefinitions` and `GetRevisionIssues`), all below the 1.5.9 the tools need. 92
input and 12 output schemas changed, most of them by new bounds. What matters here:

- **Exclusive bounds in a new form:** Tapir now writes "more than 0" as `"minimum": 0, "not":
  {"enum": [0]}` (123 places) instead of draft 4's `"exclusiveMinimum": true`. It validates the
  same, but a refusal read "0 should not be valid under {'enum': [0.0]}". The registry rewrites
  it to `exclusiveMinimum`, so a refusal names the minimum again.
- **New bounds:** RGB colours 0 to 1; sizes, heights, thicknesses, text heights and most angles
  0 or more. The dry run refuses values outside them before anything is sent.
- **Picked up from the schemas, no code:** `create_elements` takes `drawIndex` (the Display Order
  level, 1 to 14) on 25 types, a column's `begCut` and `endCut`, a polygonal wall
  (`geometryType` Polygonal with `polygonOutline` and `polygonArcs`) and a witness point's
  `coordinate3D`; `modify_elements` takes the column cuts and a polygonal wall's new outline. On
  an older Tapir `create_elements` warns, as before, that items are checked against newer
  definitions.
- **Gated on the installed Tapir:** `modify_elements` refuses a column's `begCut` and `endCut`
  and a wall's `polygonOutline` and `polygonArcs` before 2.2.0 (`FIELD_SINCE`), and
  `geometryType` Polygonal, a new value of an old field (`VALUE_SINCE`).
- **Changed upstream, not used here:** `GetLastValidEmbeddedLibraryPartName` now requires
  `name`. No MCP tool calls it.
- **Attribute enums:** a line type's `lineType`, a fill's `subType` and a building material's
  `cutFillOrientation` are now enums in Tapir's schemas, with the values `edit_attributes`
  already checked.
- **The new commands** are reached through the gateway only; no MCP tool uses them yet.
  `ExecuteCommands` and `ModifyCurtainWallClasses` are writes and need `confirm=true`.
  `ExecuteCommands` runs only the element, layer, property and classification commands its
  schema lists, so the gateway's schema check refuses, say, `QuitArchicad` inside a batch.

Live check, 07.12.2026: the branch's code on MCP-Test (Archicad 29 build 5101, stock Tapir
2.2.0, loaded after Archicad was restarted), on elements made for the check and deleted after it.
The model held a wall and a window of its own before and after, and was not saved.

- **Commands:** all 842 stock commands answer `IsAddOnCommandAvailable`; only the local fork's
  `GetStairBoundaries` does not, as expected.
- **Column end cuts:** a column created with Custom cuts of 0.5 and -0.3 rad read both back;
  `modify_elements` changed them to Horizontal and Custom 0.785398, read back.
- **A cut Archicad turns around:** a Vertical cut on an upright column became Horizontal, and a
  Horizontal cut on a level beam became Vertical, as on 2.1.0. Tapir reports the item as failed
  ("Archicad did not keep the given end cut"), but the element changed all the same: the Custom
  cut it had was lost. `modify_elements` now refuses such a cut unless the element is slanted or
  the change sets `isSlanted` true. A create with such a cut fails cleanly: Tapir creates
  nothing.
- **Polygonal walls:** one created from a four-point outline read back as Polygonal, with the
  closing point repeated and `begThickness` and `endThickness` 0. `modify_elements` replaced the
  outline with five points and an arc, read back. `polygonArcs` without `polygonOutline` is
  refused by Tapir ("its indices refer to the outline's points") and now beforehand by
  `modify_elements`. `thickness` on a polygonal wall is refused by Tapir ("does not apply to a
  Polygonal wall"); nothing changed and the commit reported it under `failed`.
- **No conversion:** Archicad 29 did not turn an existing straight or trapezoid wall polygonal:
  `geometryType` Polygonal with an outline failed three ways ("Failed to change the outline of
  the polygonal wall"), and a polygonal wall did not turn Straight ("Failed to modify wall").
  Nothing changed. Tapir refuses Polygonal without an outline and an outline without Polygonal.
  Not guarded: the dry run plans the change and the commit reports it failed. A polygonal wall is
  made new with `create_elements`. Straight to Trapezoid worked.
- **`drawIndex` at create:** 3 on a line and 5 on a wall read back; a line sent without one got
  9. A `drawIndex` of 15 was refused by the dry run.
- **New reads** through `execute_read_api_command`: `GetModelSummary` counted the 8 elements
  `GetAllElements` lists (sub-elements such as `BeamSegment` and `ColumnSegment` included) by
  type, story, layer and renovation status; `GetElementTable` gave one row per element;
  `GetPropertyValueSummary` on the Element ID gave 8 distinct values with counts and samples;
  `GetAddOnStartupStatistics` gave 842 commands and 276 ms to initialise.
- **`ExecuteCommands`** through `execute_write_api_command`: refused without `confirm`; a dry run
  of two `CreateLineElements` answered both and `rolledBack`, leaving nothing; a real run created
  both; a batch whose second command failed (deleting a missing element) rolled the first back,
  leaving nothing.
- **`delete_elements`:** a wall with two doors still lists both under `also_deleted`.
- **Live suite:** 16 passed, 4 skipped (no slab, no label or polyline, not Teamwork, no linked
  GDL workspace).

Not run: a column or wall into another database, `coordinate3D` witness points,
`ModifyCurtainWallClasses`, the other commands that now report an error where Archicad ignores a
change, Archicad 30.

## Tapir 2.2.0 in the tools: the live check of 07.12.2026

Five tools use Tapir 2.2.0's new commands where the command is registered, and keep their
old path where it is not: `get_model_summary` (`GetModelSummary`), the `unique-value` and
`value-pattern` rules (`GetPropertyValueSummary`), `find_elements` on the Element ID and
layer (`GetElementTable`), `modify_elements` on a curtain wall's classes
(`ModifyCurtainWallClasses`) and `modify_elements(one_undo_step=true)` (`ExecuteCommands`).

Live check, 07.12.2026: the branch's code on MCP-Test (Archicad 29 build 5101, stock Tapir
2.2.0). While it ran, the model also held three hotlinks with about 78,000 texts, hatches,
polylines and arcs on SI Site Context layers beside its own wall and window, placed and
later removed by other work; the check did not touch them. Everything made for the check
was deleted (after the main steps all 78,579 elements present at the start were there),
and the model was not saved.

- **`get_model_summary`:** 78,583 elements on both paths. Tapir answered in 0.76 s, the
  element-by-element count took 8.03 s, and with `include_layer_story` the old path is
  refused at the property read ceiling where Tapir gives layers, stories and renovation
  status. A beam's `BeamSegment` came under `parts`, a zone's stamp under `owned_parts`.
- **Curtain wall classes:** on a new curtain wall (frame classes 4 Mullion Frame and 5
  Transom Frame, panel classes 1 Main Panel and 2 Distinct Panel) the dry run showed the
  current and new values per class, and the commit changed frame class 4's `a1` and `a2`
  from 0.04 to 0.045 and panel class 1's thickness from 0.02 to 0.03, read back. A
  `height`, and panel class 99, were refused with the classes the wall has. A panel class
  surface (`outerSurfaceId` "Glass - Clear Fast", given by name) was accepted by Archicad
  and not applied, with `usePanelTypesAttributes` on; Tapir answered failure and the tool
  listed it under `failed`. Archicad's own Transom Frame reads `b1` -0.01, which the schema
  (minimum 0) would refuse if sent back.
- **`unique-value` and `value-pattern`:** on four walls with the IDs `DUP-1`, `DUP-1`,
  `dup-1` and `bad id`, the summary and the element-by-element read failed the same
  elements (the two `DUP-1`; `SPTEST`, `dup-1`, `bad id` against `[A-Z]+-\d+`), in 2.1 s
  against 8.5 s. The summary keeps `DUP-1` and `dup-1` apart. A rule over the whole model
  (78,692 elements then) is refused at the ceiling, as before. Archicad keeps spaces in
  an Element ID, and the summary neither trims them nor merges `T-1 ` with `T-1`: on
  `T-1 `, `T-1` and ` T-2` both paths failed the same two against `\S(.*\S)?`. Neither
  rule is among the bundled defaults: where the summary cannot answer, they read the
  property across every element of their type, which the default audit never did.
- **`find_elements`:** `GetElementTable`'s Element ID and layer strings equal the
  official read on all 8 elements compared, and three queries (Element ID equal, layer
  starts with, Element ID has no value) found the same elements with and without the
  table, with `table_reads` instead of `property_reads`. What the table leaves of two
  property reads stays two reads, so a query the ceiling allowed before is not refused
  now. The repo's two live tests for it
  skip on this model: its most numerous type (32,702 polylines) is past their canary limit.
- **One undo step:** an Element ID change and a height change went as one `ExecuteCommands`
  (`SetDetailsOfElements`, `ModifyWalls`) and both landed. A call whose second wall was
  refused (`polygonOutline` on a straight wall) rolled back the first wall's Element ID
  and height too; the read-back showed nothing changed and the result said so
  (`rolled_back`, `failed`, `not_changed`). A call with a beam was refused with nothing
  sent.

Not run: the undo step's name in Archicad's Edit menu, a summary or table over more than
the ceiling, a curtain wall class change with pending panel changes in one call, Archicad 30.

## Tapir 3.0.0: the sync and the new uses, 14 and 15.12.2026

The definitions synced from the 3.0.0 tag (released 14.12.2026, a major release by
Tapir's label, not by a removal). 846 stock Tapir commands, four of them new
(`GetAppCommands`, `ExecuteAppCommand`, `ShowScriptProgress`, `TestProgressRing`), none
removed; no input or output field removed; 50 commands take new inputs. The gateway reaches
920 (401 reads, 519 writes). The four are labelled 3.0.0 and absent from 2.2.0, so no label
needs correcting. `install_tapir` pins 3.0.0 (the AC29 and AC30 Mac sizes and sha256 equal
GitHub's digests). What matters here:

- **A read the person stops:** Tapir 3.0.0 keeps the palette's progress turning during long
  reads and writes, and Esc or its Stop button stops them (`CommandCancel.hpp`). A stopped read
  answers what it had read with `cancelled: true`, its lists shorter than the input; a stopped
  change is rolled back and answers an error ("The command was stopped with ..."). Many tools
  pair answers with their input by position, so a short list would have been taken for a whole
  one: a stopped `GetElementsByType` could even count a layer empty before a delete. The
  connection now raises `CommandStopped` for the eleven reads whose answer's top level has
  `cancelled` as `#/CancelledFlag`, also through a shared definition: `FilterElements`,
  `GetDetailsOfElements`, the 2D and 3D bounding boxes, `GetGDLParametersOfElements`,
  `GetPropertyValuesOfElements`, `GetClassificationsOfElements`, `GetAllElements`,
  `GetElementsByType`, `GetElementsInCreationOrder` and `GetElementsInDrawOrder`. It is not an
  API error, so no except clause that skips a check swallows it; a tool answers an error
  naming the stop. The commits of `modify_elements`, `set_element_data` and `apply_favorites`
  catch it like an API error, and `delete_elements` around its read after the delete, so a
  readback stopped after the writes still reports what landed, as unconfirmed. A stopped
  change stays the API error Tapir answers, which every commit already records under
  `stopped`. The pickers' own `cancelled` (Escape instead of a click) stays an answer. Not
  tried live: a read long enough to stop on MCP-Test.
- **Gated on the installed Tapir:** `modify_elements` refuses before 3.0.0 the new fields
  (`FIELD_SINCE`: a beam's `holeDefaults`, a column's `zoneRel`, a hatch's area text and contour
  weight, a polyline's `lineCategory`, a railing's `defaultNode` and `defaultSegment`, a curtain
  wall's frames, borders and `zoneRel`) and, new, the keys added inside older fields
  (`SUBFIELD_SINCE`: a dimension's `textBox.useLeaderLine` and `layerId`, 24 keys of a label's
  `symbolStyle`, a mesh's `floorFill.use3DHatching`, a railing's node and segment models, a
  stair part's `libraryPartGuid`). A test checks every gated path against the definitions.
- **Picked up from the schemas, no code:** `create_elements` takes the new fields of 50
  commands (line categories, a column's zone relation, a shell's junction order, stair part
  library parts, Symbol label styles and more).

Live, 15.12.2026: the branch's code on MCP-Test (Archicad 29 build 5101, stock Tapir 3.0.0),
on elements made for the check and deleted after it. The model held its wall and window before
and after, and was not saved. Scripts and answers are in the vault's
`payload/tapir-300-live/`.

- All 846 stock commands are registered; only the fork's `GetStairBoundaries` is not.
- A polyline's `lineCategory`, a column's `zoneRel` and a hatch's `areaTextPen` landed at
  create and through `modify_elements`, and read back.
- **`undo_last_change`:** Edit > Undo is command 769 and Redo 770 (developer and product 0);
  1025 and 1026 are the text editor's. A column was undone and redone. The menu text names the
  step ("Undo Create Column / Ground Floor", "Undo ModifyHatches / Ground Floor"). A polyline
  drawn between the dry run and the confirm made the confirm refuse. **Trap:** two columns made
  one after the other were both "Undo Create Column / Ground Floor", so Tapir's text guard let
  the second one be undone; the tool's description says so.
- **A wall with openings:** a wall with a door and a window came in as one step ("Undo
  create_elements / Ground Floor"); the door's owner was the new wall; one Undo took all three
  back. **Trap:** a door at `centerOffset` 40 on a 4 m wall was created without an error, so
  nothing rolled back; `create_elements` now holds back a straight wall whose opening's centre
  lies off it.
- **Curtain wall settings:** `zoneRel`, `distanceInside`, a partial `boundaryFrame` (angle and
  one contour value; the rest kept) and `frameCutLineTypeId` by name landed and read back. A
  call with class lists and other settings together is refused with the reason.
- **`run_script` and the palette:** with the palette closed `ShowScriptProgress` answered
  `shown: false` and the script ran on. With it open, Stop pressed after 36 s ended the script
  at its next call (round 71) with `ScriptStopped`, no changeset, and the palette put back.
  That run asked before each call; a review then found in Tapir's source that a Stop no ask
  answers within a second is forgotten for a script Tapir did not start (`StopGrace`,
  `ForceScriptStop`), so the asks now come from a thread every 0.3 s. Checked live again with a
  script that waits 2.5 s between calls: Stop pressed during a wait was caught by the thread,
  the script ended at its next call (12.8 s, round 5), no changeset.
- **Live suite:** 17 passed, 4 skipped.

A review of the branch found four more things, fixed before commit: the element listings were
missing from the stoppable reads (see above); a stopped readback lost a commit's report; the
script Stop could be forgotten (see above); a killed script left the palette showing it, now
put back by the server. It also found that `ModifyCurtainWalls` took its display fields only
from Tapir 2.0.1; they are gated.

Not run: a stop of a long read, Archicad 30, an older Tapir against the new gates.

## Tapir 3.1.0: the sync, 23 and 24.12.2026

The definitions synced from the 3.1.0 tag (released 21.12.2026). 848 stock Tapir commands, two
of them new (`GetRenovationStatusOfElements`, `SetRenovationStatusOfElements`), none removed; no
input field removed; 32 commands take new inputs. The gateway reaches 922 (402 reads, 520
writes). Both new commands are labelled 3.1.0 and absent from 3.0.0, so no label needs
correcting. `install_tapir` pins 3.1.0. What matters here:

- **MEP elements have a type:** `GetDetailsOfElements` typed a native MEP element `Unknown`;
  from 3.1.0 (Archicad 28 and later) it gives the MEP type (`RoutingElement`, `RigidSegment`,
  `Terminal`, ...). `find_elements` with `Unknown`, and rules scoped to it, would have found
  none without a word. `Unknown` now also means the MEP types, and `find_elements` takes the
  MEP types by name; on an older Tapir it answers such a name with a note to ask for `Unknown`.
  `GetElementsByType` and the value summary know none of them, so both are left out for them.
- **A location Archicad cannot read is an error:** `GetGeoLocation` answered zeros before,
  which `get_project_info` counted as present. It now answers `geolocation_present: null` with
  `geolocation_error`, and the rest of the project info stays.
- **What Tapir says of one field:** the definitions put it beside a `$ref` (2039 places), and
  the registry kept only the shared type's text. 3.1.0 puts its warnings there ("Archicad does
  not keep it", "Written in a change of their own"), so `describe_api_command` now shows them.
- **`modify_elements`:** the new fields are gated on 3.1.0 (`FIELD_SINCE`, `SUBFIELD_SINCE_3_1`).
  Refused with the reason: `linkToSettings` (its `homeStoryDifference` counts from the
  story shown at the moment; `story` says it exactly) on every type, also on walls, slabs,
  morphs, objects and lamps, which took it before; eight fields whose definitions say
  Archicad keeps no value (one of them fails the element's whole change); and fields Tapir
  writes in a change of their own when others stand beside them (a panel's `isHidden` with
  `classIndex`, a curtain wall's `segmentDefaults` with `height`). `isHidden: true` warns that
  it deletes the panel.
- **Objects and lamps from a model view:** sent from a section, an elevation or a 3D document,
  3.1.0 creates them on the floor plan; before, they could land on another story with a
  success. `create_elements` no longer asks to switch windows there on 3.1.0.
- **Still `Unknown` in the model summary:** `GetModelSummary` does not use the MEP names, so
  `get_model_summary` counts MEP elements as `Unknown` where `find_elements` names them.
- **Picked up from the schemas, no code:** `create_elements` takes an angle dimension's text,
  custom text per witness point of a dimension, and a stair's home story link.
- **Checked in Tapir's source, no change needed:** `RunParameterScriptOfElements` now fails an
  element without a library part, and `set_element_data` runs it only on placed parts. The
  eleven reads a person can stop are the same ones. On macOS, Esc or a click in another
  application no longer stops a command.

Live, 24.12.2026: the branch's code on MCP-Test (Archicad 29 build 5101, stock Tapir 3.1.0), on
elements made for the check and deleted after it; the project was not saved.

- **MEP:** a duct route came as five parts: a `RoutingElement`, a `RigidSegment` and three that
  stay `Unknown` (its routing segment and two nodes, for which Tapir has no MEP type).
  `find_elements` found all five as `Unknown` and each type by its name.
- **Landed and read back:** door and window insets and `wallCutUsing`, a roof's `edgeTrim`, an
  angle dimension's `customText` and `textContent`, a curtain wall's `cutFillPen` and
  `segmentDefaults`, a railing segment's `slantAngle`, a panel hidden and brought back. A detail
  marker's `markerReference` lands too, and reads as `linkData`.
- **A roof's `junctionOrder` takes only some values:** 4200, 4300 and 5200 were kept, 700 and 4100
  were not; Tapir fails the change and names the value that stayed.
- **The refusals hold:** sent straight to Tapir, a wall's `connectionPriority` and a beam's
  `junctionSequence` failed as "not kept", and the wall's `height` sent beside it was put back.
- **An object from a section** with z 3.5 came on the story above, at 3.5.
- **`SetRenovationStatusOfElements`** set a wall. It answered an error for a railing and a duct
  segment, which stayed `Existing`; its message speaks of doors and windows in both cases.
- **Found and fixed, older than 3.1.0:** `modify_elements` reported every change of a beam's or a
  column's `segments` and of a railing's `segments` or `nodes` under `not_applied` although it had
  landed: it compared the items sent, which pick a part by index, with the whole list. It now
  compares part by part, and counts as unverified a part the read does not show whole.
- **Live suite:** 17 passed, 4 skipped, from the floor plan. The attribute canary left its layer
  behind when the 3D window was active, since a layer is deleted only from the floor plan; it now
  skips there.

Not run: Archicad 30, an older Tapir against the new gates, a project whose location Archicad
cannot read.

## Tapir 3.2.0: the sync, 29.12.2026

The definitions synced from the 3.2.0 tag (released 28.12.2026). 855 stock Tapir commands, seven
of them new (`CreateWallEnds`, `Get3DModelBodiesOfElements`, `SetProfileValuesOfElements`,
`GetStairSymbolParametersOfDefaults`, `SetStairSymbolParametersOfDefaults`,
`MoveClassificationItems`, `ShowQuickPick`), none removed; no input field removed; 27 commands
with changed inputs. The gateway reaches 929 (404 reads, 525 writes). The new commands are
labelled 3.2.0 and absent from 3.1.0, so no label needs correcting. `install_tapir` pins 3.2.0,
and its description now takes the number from the pin (it had said 2.0.0 since that release).
What matters here:

- **Curtain wall panel classes work:** `ModifyCurtainWallPanels` wrote the class through the
  curtain wall's memo, which Archicad ignored; 3.2.0 changes the panel itself. Classes also take a
  library part, and new ones can be added. `modify_elements` takes `libraryPartName`,
  `libraryPartIndex` and `panelType` in `panelClasses`, and `addPanelClasses`, all gated on 3.2.0,
  and returns the numbers of the new classes under `added_panel_classes`. A library part reads
  back by its document name whichever name was sent, so its name is looked up in the loaded
  library first, as Tapir looks it up; a name that is not loaded is refused in the dry run. Tapir
  fails a curtain wall's whole class change over one bad item, so what it would refuse (a Generic
  class with a library part, a name with an index) is refused there too.
- **Morphs turn the right way:** up to 3.1.0 `xAxis`, `yAxis` and `zAxis` were taken, and read
  back, as the rows of the rotation, which turned the morph the opposite way. A script that sent
  the inverse rotation to make up for it must now send the real one. `create_elements` and
  `modify_elements` warn on an older Tapir. `create_swept_beam`, `create_road_marking` and
  `create_road_arrow` read a turned guide morph mirrored up to v1.8.0; they now read it right on
  every Tapir.
- **`offset` and `useFixedAngle` of objects and lamps stay refused in `modify_elements`:** 3.2.0's
  definitions of `ModifyObjects` and `ModifyLamps` no longer say that Archicad discards them, but
  it does (live, below), and Tapir now fails the item after its
  other fields landed.
- **Wall ends:** a new `create_elements` type. Archicad keeps a wall end as a Window element, so
  searches, rules and counts of windows include wall ends, drawn by hand or not. Only
  `GetDetailsOfElements` tells them apart, by `variation` `WAEN`.
- **`SetDetailsOfElements` answers in the order of the input:** before, doors, windows and
  skylights came first. `modify_elements` sends each batch in that order already, so results match
  on either.
- **Listings leave out owned objects by Archicad's own filter:** `GetAllElements` and
  `GetElementsByType` used a slower check of their own before, which Tapir's source says gives the
  same list. Other sub-elements (curtain wall panels, treads, a `BeamSegment`) are still listed.
- **Changed elements light up for four seconds** while the Tapir palette shows the activity. Tapir
  puts the lights out before it saves a picture, exports or publishes, and leaves a highlight set
  with `HighlightElements` alone, so `capture_window` and `highlight_failures` are not affected.
- **Picked up from the schemas, no code:** a curtain wall's `arcs` and `angle` 0, a spline's
  `bezierHandles`, a skylight's `markerLibraryPartName`. 2D elements on a locked or missing
  `layerIndex` are now refused by Tapir, item by item.
- **A railing's story change moved it twice as far** up to 3.1.0. `modify_elements` warns there,
  and on every Tapir now compares the height a railing got with its story and lists a wrong one
  under `not_applied` as `elevation`.
- **A stair a favourite moved to another story** (Archicad 30) comes back as a failure from 3.2.0,
  after the settings went on and before Tapir wrote back the kept fields. `apply_favorites` now
  reads failed elements too, writes back what `keep` names, and lists a changed story.
- **Older than 3.2.0, found by the review:** from Tapir 2.0.2 the sentence for a GDL value Archicad
  did not keep reads "the given value of", so `set_element_data` no longer knew it and listed the
  element's other values as failed although they were written.
- **`MoveClassificationItems`** moves a classification item under another one, which
  `edit_classifications` does not do; its description names the command.
- **`ShowQuickPick` waits for the person** and answers only when they choose or cancel, so a call
  through the gateway hangs until then. Read from its definition, not tried.

Live, 29.12.2026: the branch's code on MCP-Test (Archicad 29 build 5101, stock Tapir 3.2.0), on
elements made for the check and deleted after it; the project was not saved.

- **Panels:** on a new curtain wall a panel went from class 2 to 1 and back, both read back. A new
  class with the library part "GS Curtain Wall Door Panel" came as number 3 and a plain copy as 4; a
  panel took class 3 and reads that part. The same part given to class 2 by its file name landed.
- **What Archicad does not keep on a class:** `panelType` Generic and a panel surface
  (`outerSurfaceId`); each came back under `failed` and the curtain wall was put back.
- **Morph:** a 4 x 1 x 1 m box with axes for +30 degrees lies where +30 degrees puts it (bounding
  box x 69.50 to 73.46, y 60 to 62.87), and at +90 degrees after `modify_elements`.
- **`offset` and `useFixedAngle`:** kept on none of six objects of different library parts, nor on a
  lamp ("Ceiling Lamp").
- **Wall end:** placed at the end of a wall, as high as the wall, `variation` `WAEN`; a second one
  there was refused. `find_elements` counts it among the windows. An ordinary window made by
  `CreateWindows` reads `CRWD` and a door `DOOR`, so no other `variation` says what the element is.
- **Railing:** moved from story 0 to 1 it kept its 0.2 m above the story, and back with
  `keep_elevation` it stayed at 3.2 m. The same holds in one undo step.
- **Listing:** of 882 elements `GetAllElements` left out 454, all of them owned objects, the number
  `get_model_summary` gives under `owned_parts`.
- **Listing in an opened section:** the wall and the two beds the section cuts are listed; the
  objects left out are its six story markers. Layouts and master layouts list the same either way.
- **A GDL value the part changed:** a bed's `B` sent as 0.5 came back 1.2 and is under
  `not_applied`; its `A`, sent in the same call, counts as applied.
- **A stair given a favourite** on Archicad 29 stayed on its story and kept its Element ID.
- **A surface's texture flag** was switched off and on again; the rest of the texture stayed.
- **Also as designed:** spline handles, a curved and a horizontal curtain wall, undo by menu text,
  selection, showing in plan and in 3D, and a capture with the same colours with the lights on and out.
- **Live suite:** 17 passed, 4 skipped, one of the 17 from the floor plan.

Not run: Archicad 26 to 28 and 30, an older Tapir against the new gates and warnings.

## Teamwork reservation: what Tapir reports and what is derived

Tapir 1.5.9's `ReserveElements` (present since 1.1.4, wrapping
`ACAPI_Teamwork_ReserveElements` with dialogs off) answers with an
`executionResult` and a `conflicts` list: the elements it could not reserve,
each with the holding user's id and name. Nothing else. `ReleaseElements`
answers with an `executionResult` only. So of the four outcomes
`reserve_elements` reports, one comes from Archicad and three are derived:

| Outcome | Source |
|---|---|
| `reserved_by_others` | Tapir `conflicts` |
| `not_found` | GUIDs the official `GetTypesOfElements` does not know |
| `already_mine` | Tapir `FilterElements` with `InMyWorkspace`, before the attempt |
| `indirectly_reserved` | `InMyWorkspace` over the whole plan before and after the attempt, minus what was asked for |

Up to Tapir 1.8.0 there is **no read that says who holds an element** without
trying to reserve it. `ACAPI_Teamwork_GetLockableStatus` covers lockable object
sets (attributes), not elements. `GetReservationStatusOfElements` (1.7.3) looks
like one, but it takes its answer from `elemHead.lockId`, the Edit > Locking
state, so an element a teammate has reserved answers `Free`. That is why the dry
run there stops at not-found and already-mine, and why the tool is confirm-gated
instead of dry-run-by-default in the usual sense.

Tapir's `main`, after 1.8.0, reads `elemHead.userId`, so `reserve_elements` trusts
the status only on a Tapir newer than 1.8.0 and there lists the holders under
`held_by_others`. That Tapir's `ReserveElements` also fails its `executionResult`
over a GUID that is no element (a navigator item, a layout), and lists it under
`notElements`, even when it reserved the elements beside it. A real refusal of
the whole attempt can arrive with the same list, so the tool reads the reservation
back as usual, reports the GUIDs as `not_elements` and passes the message on as
`note`. Both are read from Tapir's source and not yet tried on a Teamwork project.

**Verified live (03.09.2026, AC 29/5101, Tapir 1.5.9)** on a BIMcloud Teamwork
project with 62,997 elements, with the owner's go-ahead, on one selected door:

| Step | Result |
|---|---|
| dry run | the door listed under `would_attempt`, nothing sent to Archicad |
| `reserve_elements(confirm=true)` | the door reserved; `indirectly_reserved` held its **wall and the wall's other door**, neither asked for. 8.6 s, most of it the two whole-plan `InMyWorkspace` sweeps |
| `release_elements(confirm=true)` on all three | all three released, `still_mine` empty. 1.7 s |

So Archicad does reserve linked elements on the side, in both directions
(door to wall, wall to its other door), and the before-and-after sweep is what
catches it. Tapir reports none of that; the DevKit documentation is silent on
it. Not seen live yet: a `reserved_by_others` conflict, because no teammate
held the door at the time. Its shape is the one in Tapir's source.

### Non-element object sets (Tapir 1.7.1)

`reserve_elements` and `release_elements` take `object_sets`, which go through
Tapir 1.7.1's `ReserveLockableObjectSet`, `ReleaseLockableObjectSet` and
`GetLockableObjectSetStatus` (`ACAPI_Teamwork_ReserveLockable`,
`ReleaseLockable`, `GetLockableStatus`, dialogs off). Unlike elements, a set's
holder can be read without attempting the reservation, so the dry run is
complete. A commit reads the status back rather than trusting the answer.

- **Solo projects answer an error for every name.** Live on MCP-Test
  (19.10.2026): "No lockable object set named 'LayerSettingsDialog' was
  found", for documented names too. `FindLockableObjectSet` finds nothing
  outside Teamwork, so the tools ask only when `isTeamwork` is true, and the
  names cannot be checked in a solo project.
- **Layers and layer combinations are one set**, `LayerSettingsDialog`. The
  DevKit says a member of a compound set must not be reserved alone, so
  `Layers` and `LayerCombinations` both map to it.
- **Releasing sends.** The DevKit: the set's modifications are sent to the
  server right before it is unlocked.
- **Properties and classifications: an undocumented set.** No documented set
  covers them. Archicad 29's and 30's `APICore` have
  `ClassificationsAndProperties` in the same string table as the documented
  names, so `Properties` and `Classifications` map to it. On CVP (Teamwork,
  19.10.2026, status reads only) it answered `Free` like every documented name,
  while an unknown name errored. The definition tools and `edit_attributes`
  skip an edit whose set is free or held by someone else, with the reason and
  the reserve call; a status that cannot be read (server offline, an old
  Tapir) only warns.
- **Not tried on a Teamwork project yet:** reserving, releasing, the
  `Editable` and `Locked` answers, and Archicad's refusal of an edit without
  the reservation. Unit-tested against the shapes in Tapir's source.

## Creating elements: what Tapir's schemas leave out

Found drawing a whole basement into a test project on 23.10.2026 (Archicad 29
build 5101, Tapir 1.7.2). `create_elements` now replies these as `notes` with
the item schema (`items=[]`) and warns where it can check them.

- **Heights.** A column's `coordinates.z`, a slab's `level`, and a beam's and a
  stair's `zCoordinate` are absolute elevations even when `floorIndex` is given;
  a wall's `zCoordinate` is the offset above that story. A column sent with z 0
  on a story at -2.80 stood from 0.00 to 2.60. The dry run warns when such a
  height lies off the story it names.
- **Sides.** With `referenceLineLocation` Outside a wall's body lies to the left
  of begin to end, so an outer outline drawn clockwise ends up outside the
  building. A door with `oSide` false swings to the right of its wall's
  direction; flipping `oSide` also moves the hinge to the other jamb, and
  `reflected` moves it back. A window with `oSide` false has its outside on the
  right.
- **Stairs.** `baseLinePoints` is the stair's left edge and the flight lies
  `flightWidth` to its right. A U given as its centre line overlaps itself and
  Archicad answers only "Failed to create new Stair"; the dry run now warns.
  Up to Tapir 1.8.0, CreateStairs has no turn or winder setting, so a tight U (16
  risers in 2.2 x 2.0 m) ran its top flight 1.65 m past the baseline and through
  the slab above, and the create reports such a stair. A Tapir newer than 1.8.0
  takes `baselinePosition`, `baselineOffset`, `baseLineEdges` and
  `baseLineVertices`, and pins `treadDepth` as the going; none of it tried live yet.
  The overlap check follows `baselinePosition` and stands down when an item gives
  its own edges or turns. It also stands down on a non-zero `baselineOffset`,
  because neither Tapir's schema nor the DevKit says which way a positive offset
  runs. A stair that leaves its position to a favourite or the Stair tool is still
  checked as if the baseline were its left edge.
- **Element IDs.** Doors and windows placed from a favourite took the
  favourite's ID, and zones the tool's: 14 doors were all `DOO - 004`. The
  create warns and points to `set_element_data` (`General_ElementID`).
- **Zone stamps.** Zones from CreateZones showed no stamp, in the app or a
  saved picture, even after UpdateZones. Not a fault: the template's Model View
  Options hid zone stamps (that office labels zones with the Label tool), and
  switched on, every stamp was there.
- **Counts.** Tapir's GetAllElements lists a stair's own GDL parts (its grid,
  break marks, ...), which the official API types Object; `get_model_summary`
  counts them apart as `owned_parts`. From Tapir 1.7.3 `GetAllElements` leaves such
  parts out (#1471), so the element-by-element count no longer sees them; on Tapir 2.2.0
  `owned_parts` comes from `GetModelSummary` with `IncludeSubElemObjects` (live
  07.12.2026: a zone's stamp).

## `publish` is unvalidated

The test model had no publisher sets, so `publish` has never run end to end.
Everything else in the tool list has, as listed below.

## Connection

The server scans ports **19723-19743** and picks the instance with a project
open. Behaviour worth knowing:

| Situation | What happens |
|---|---|
| Nothing on any port | `No running Archicad found. Start Archicad 29 and open a project.` |
| Archicad running, no project open | Reported by `list_instances` with `project_open: false` and version/build `0`. Archicad refuses even `API.GetProductInfo` (error `4001`) until a project is open, and tools then fail with a message naming the two possible causes below. |
| Archicad running, project open, but a modal dialog open (e.g. Object Settings) | The dialog blocks the whole API with the same error `4001` as a missing project, so this looks identical to the row above and the two cannot be told apart. Tools fail with a message naming both causes; close the dialog and retry. |
| Archicad running, project open, but busy (saving, opening, a long command) | If it answers `API.GetProductInfo` but not the Tapir probe within 3 s, `list_instances` still reports it, with `project_open: true` and a `status_error` naming the timeout, and lists the other instances as usual. Tools on that port fail with that message until it is free. Without `port` it still counts, so discovery asks which instance instead of picking another. If it does not answer even `API.GetProductInfo` in time, it is left out. |
| Several instances, projects open | Discovery refuses to guess. Pass `port` to the tool; `list_instances` shows the options. |
| Archicad quits or crashes mid-session | Tools report that Archicad is not responding on that port and may have been closed or crashed. |

Tapir absence is concluded **only** from a command-level failure, never from a
transport failure. Otherwise a crashed Archicad would report as "Tapir not
installed" and send you off reinstalling a perfectly good add-on.

## Built-in property names (verified)

Confirmed against a live Archicad 29.0 model on 2026-07-16:

- The layer name is **`ModelView_LayerName`**. There is no `General_LayerName`.
- Zone number and name are **`Zone_ZoneNumber`** and **`Zone_ZoneName`**.
- An element's **story is not a property**. It comes from Tapir
  `GetDetailsOfElements.floorIndex`, the **story index** (ground floor 0,
  basements negative), which is why the
  `story` address in `find_elements` and the `get_model_summary` breakdowns key
  on floorIndex.

## Validated end to end

Live-run against Archicad 29.0/4006:

- Instance discovery, `get_model_summary`, `query_elements` (type + story filters;
  replaced by `find_elements` in 0.4.0, whose live canary is in `tests/test_live.py`)
- `get_element_data`, `set_element_data` (dry-run, commit, read-back)
- `get_selection`, `set_selection` (replaces rather than appends), `clear_selection`
- `create_elements`, then `move_elements`, then `delete_elements`, including
  their dry-run and `confirm=true` guards
- `audit_delivery_readiness`, `run_rule`, `highlight_failures`,
  `create_issues_from_failures`, `verify_ifc_export_readiness`, `list_issues`,
  `create_issue`
- The tier-3 gateway (309 commands, writes included)

The 0.2.0 `win32` bundle, cross-built on macOS, was installed on Windows and
runs: the extension starts, the tools appear, and it reaches Archicad. That is
the check the build machine cannot perform for itself.

The live runs above predate the 0.2.0 tool split, which renamed these tools
without changing what they send to Archicad: `manage_selection` became
`get_selection` / `set_selection` / `clear_selection`, `manage_issues` became
`list_issues` and five single-purpose write tools, and `execute_api_command`
became `execute_read_api_command` and `execute_write_api_command`. The offline
suite covers the new surface; the live re-run is still owed.

Live-run against Archicad 29.0/5101 with Tapir 1.5.9 on 03.09.2026, on a
four-element test model carrying a classification system and a
classification-scoped custom property:

- `search_definitions`: every property address it returned resolved through
  `GetPropertyIds`; attribute search covered all ten working types.
- `find_elements`: a layer comparison agreed with a direct property read; `and`
  of a value with its own negation was empty and the `or` was everything;
  story and classification comparisons made zero property reads; the
  availability pre-check answered the two uncovered elements without a read,
  and the covered ones split cleanly into one `equal`, one `is_user_undefined`,
  with `has_no_value` counting all three non-values. Branch tests ran against
  the live tree.

Not validated: `publish`.

The Tapir-backed enumeration was re-verified live on AC 29/5101 with Tapir
1.5.10 (28.09.2026): Tapir `GetAllElements` listed 63127 elements against 16469
from the official command, and the whole plan was typed through the path above.
Not yet re-verified live: the `projectLocation` scrub. It is covered by unit
tests against recorded API shapes, not by a live run.

## Running the live canary

Read-only checks against a running instance. Use a **small, non-sensitive**
model, never a client or teamwork project, and re-read the crash warning above:

```bash
ARCHICAD_MCP_LIVE_PORT=<port> uv run pytest -m live -v
```

Pinning the port is deliberate: it stops the suite finding and touching whatever
model happens to be open.

The definition-editing canaries write (and restore) definitions, so they also
check the project name and skip unless it is `MCP-Test`: a blank project from the
default template with an "MCP Test" classification system (Building > Wall, Slab,
Object; Site) and an "MCP Test/Fire Rating" property available for Wall and
Object. Ports are handed out per launch, so a port alone does not identify a
test model.

## Schedules

Schedules have no programmatic interface. No command in the official JSON API
or Tapir reads or writes a schedule, and Graphisoft's developer forum states
the C++ API does not reach them either. The only supported route is the Scheme
Settings Import and Export XML, which is what the `*_schedule_scheme` tools
operate on. This means every schedule edit needs two manual clicks in Archicad,
before and after.

Whether re-importing an edited scheme updates it in place or creates a numbered
duplicate is **not yet confirmed**. Graphisoft's documentation says duplicate
names are auto-numbered, but exported schemes carry stable IDs that suggest an
in-place match may be possible. Test on a scratch project before relying on
either behaviour.

## Scripts keep the property-read ceiling

`ac.props` and `ac.details` in `run_script` refuse to read across more than
`ARCHICAD_MCP_MAX_PROPERTY_ELEMENTS` elements (default 5000) in one call, like
every other property read. Read in scoped chunks.

`ac.set_props` hits the same ceiling: planning reads each element's current
value, so one call that changes more than 5000 elements is refused. Split the
changes into several `set_props` calls; they still end up in one changeset.
