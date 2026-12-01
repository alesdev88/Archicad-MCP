# Typed Tapir property values and five new modify_elements types: design

Date: 01.12.2026. Follows the move to Tapir 2.0.2 the same day (branch `chore/tapir-2.0.2`,
see "Tapir 2.0.2: the live check of 01.12.2026" in [Known issues](../../known-issues.md)).
Facts marked "schema" come from the bundled 2.0.2 definitions. Nothing here is built or run
live yet.

Aleš chose both pieces from the list of ways the MCP's own tools could use the 2.0.1 and
2.0.2 commands. They are independent and touch different files.

## Part 1: typed values in the Tapir property-read fallback

### Intent

Since v1.1.0 a property the official API refuses (2D elements, sub-elements, about 890
definitions) is read through Tapir's `GetPropertyValuesOfElements`
([the fallback design](2026-11-11-tapir-property-read-fallback-design.md)). That command
answers display text, which `extract.tapir_cell` parses back using each definition's type
from `GetAllProperties`. The parse is good but lossy:

- An option set arrives as its display text. The official read gives the option's id
  (`{"nonLocalizedValue": ...}` or `{"displayValue": ...}`), so a rule on an option-set
  property can compare differently depending on which read answered the cell.
- Text that does not parse stays a string cell marked `unparsed`.
- List items are split on `"; "`, so an item that contains `"; "` splits wrongly.
- Angles come in degrees and are converted.

Tapir 2.0.1 added `GetTypedPropertyValuesOfElements` (schema): the same request shape, and
an answer in the PropertyValueDetails shape of Graphisoft's official API: `type` (number,
length, area, volume, angle, integer, string, boolean, their lists, singleEnum, multiEnum),
`status` (normal, userUndefined, notAvailable), `value` in JSON types and SI units, options
as EnumValueId (nonLocalizedValue when there is one, else displayValue), and `isDefault`.
A property that is not found, cannot be evaluated or has a Guid value gets an error item.

Success: on Tapir 2.0.1 or newer, a cell Tapir fills is the same as the cell the official
read would have given, so rules, `find_elements` criteria and `get_element_data` treat both
alike. Nothing that is read today stops being read.

### Goals

- Use the typed command for the fallback when this Archicad's Tapir registers it.
- Keep the text read for Tapir 2.0.0 and for Guid-valued properties.
- Keep every current guarantee of the fallback: the official read stays first, only
  `notRead` cells are filled, an unknown id is never sent, a refused row names Tapir's
  message, a silent Tapir is said to be silent, `report["tapir_elements"]` counts the
  elements sent, writes stay on the official read.

### Non-goals

- Moving property reads off the official API.
- Writing through Tapir.
- Changing the element ceiling, the chunking or the crash guard.

### Anti-goals

- A cell the text read fills today comes back unread or less exact on 2.0.1 or newer.
- Two Tapir reads where one would do (each element is sent at most once per command).

### Approaches considered

- **A, chosen by Aleš: typed read first, text read kept.** Typed on 2.0.1 or newer; the
  text parser stays for 2.0.0 and for Guid-valued properties. Nothing regresses; the parser
  is already written and tested.
- **B: typed only.** Drop the text parser and gate the fallback on 2.0.1. Simpler code, but
  on 2.0.0 the refused properties would stop being read, and Guid-valued properties would
  be "not read" on every version.

### Design

In `extract._fill_from_tapir`, after the gaps, the definitions and the unknown-id guard are
worked out as today:

1. If `conn.tapir_command_available("GetTypedPropertyValuesOfElements")`, split the sent
   properties: Guid-valued definitions (`propertyValueType == "Guid"`) go to the text read,
   the rest to the typed read. Otherwise everything goes to the text read, as today.
2. Typed read: one `GetTypedPropertyValuesOfElements` with the gap elements and the typed
   properties, no `includeAvailability` or `useSIUnits` (it takes neither). A row error
   names Tapir's message as today. An item's `propertyValue` becomes the cell as it is,
   plus `"via": "tapir"`. An item error becomes `{"status": "notEvaluated", "via": "tapir"}`
   (the text path's mapping for an error on an available property).
3. Text read: today's call and `tapir_cell`, for the text properties only.
4. Both reads answer the same gaps by position; a call that raises marks only its own gaps
   silent.

Each element is sent at most once to each command, so the worst case is two calls per
chunk, and only when a chunk has gaps on Guid-valued properties.

The cell from the typed read is validated before use: a dict with a `status` string, and
for `normal` a `type` string and a `value`. Anything else is treated as no answer for that
cell (it stays for `_mark_silent`).

`GetAllProperties` is still needed: the unknown-id guard and the Guid split use it.
**Builder's call, settled live:** if the typed command answers an unknown property id per
item rather than failing the call, say so in a code comment; the guard stays either way,
because the text read still needs it.

### Multi-choice values: unwrap the official shape too (my call)

The schemas (Tapir's `EnumValueIds`, and multiconn's official `NormalMultiEnumPropertyValue`)
give a `multiEnum` value as a list of wrapped items:
`[{"enumValueId": {"type": "displayValue", "displayValue": "A"}}, ...]`. `criteria._unwrap`
strips only a bare `{"displayValue": ...}` or `{"nonLocalizedValue": ...}`, and
`tests/test_criteria.py` tests only that bare shape. So if the official read answers the
wrapped shape, as the schema says, a rule on a multi-choice property never matches a string
today, and a typed Tapir cell passed through as it is would stop matching where the text
read matches now.

`_unwrap` also strips the `enumValueId` wrapper, so a multi-choice cell becomes a list of
strings whichever read answered. This changes how rules judge official multi-choice cells
(they start matching), so the live check reads an official `multiEnum` cell first to
confirm the shape, and `docs/known-issues.md` records it. A single choice is a bare
EnumValueId in both reads and already unwraps.

### Where it shows

- `get_element_data` and the rule engine: Tapir-read option sets compare as their id, like
  official ones; no `unparsed` cells on 2.0.1 or newer.
- Docs: `docs/element-data.md`, `docs/query.md` (the fallback paragraphs) and
  `docs/known-issues.md` (the 2.0.2 section gets the live result).

## Part 2: five new modify_elements types

### Intent

`modify_elements` changes elements of 19 types through Tapir's Modify commands, with a dry
run that shows current and new values per field and a read-back after the commit. Tapir
2.0.1 and 2.0.2 added Modify commands for five more types that people place in drawings:
hatches, polylines, angle dimensions, radial dimensions, pictures, and one sub-element
type, curtain wall panels. Success: each can be changed with the same dry run, refusals and
read-back as the others, and the two odd ones (pictures, panels) say plainly what happens.

### Goals

| Element type (GetDetailsOfElements) | Command | List key | Since |
|---|---|---|---|
| Hatch | ModifyHatches | hatchesWithDetails | 2.0.1 |
| PolyLine | ModifyPolylines | polylinesWithDetails | 2.0.1 |
| AngleDimension | ModifyAngleDimensions | angleDimensionsWithDetails | 2.0.1 |
| RadialDimension | ModifyRadialDimensions | radialDimensionsWithDetails | 2.0.2 |
| Picture | ModifyPictures | picturesWithDetails | 2.0.1 |
| CurtainWallPanel | ModifyCurtainWallPanels | panelsWithDetails | 2.0.1 |

The existing per-command version check refuses a type whose command this Tapir lacks.

### Non-goals

- Moving a dimension's lines, arc or measured element (Tapir keeps them; the answer is
  delete and create).
- `databaseId` (the tool works in the active window's database, as today).
- `ModifyChangeMarkers` and the other Modify commands not listed (left for later; they stay
  reachable through `execute_write_api_command`).
- Naming a panel class by name (see below).

### Anti-goals

- A picture replaced without the caller having asked for it (`replace_pictures=true`).
- A panel's story, layer or ID changed through its curtain wall by accident.

### Approaches considered

Only one sensible way: add the types to the existing tables in `core/modify_fields.py`
(`TYPE_COMMANDS`, `LIST_KEYS`, read keys, list fields, attribute fields, needs-outline
pairs) and handle the two special cases in `core/modify.py` and `core/modify_commit.py`.
A separate tool would split one job across two tools.

### Hatches, polylines, angle and radial dimensions

Tapir built these to take the keys `GetDetailsOfElements` returns (schema descriptions), so
the dry run and the read-back work as for the existing types. Per-field facts the schemas
do not state (what is ignored without the outline, partial objects, what Archicad rewrites)
are read from Tapir's source at tag 2.0.2, as the existing tables were from 1.5.9, and
cited in the module docstring. Known from the schemas:

- Hatch and polyline `coordinates`, `arcs` and `holes` are polygon lists: replaced as a
  whole, not compared in the read-back (like `polygonOutline` today, closing points make an
  equal polygon read back different). `arcs` is taken only with `coordinates`.
- Attribute fields resolve by name: `contourLineTypeId` (Line), `fillId` (Fill), and the
  existing `lineTypeId`, `lineTypeIndex`, `buildingMaterialId`.
- `fillOrientation`, `marker` and `textBox` are partial: omitted keys keep their values, so
  they are sent as given and compared on the keys given.
- These types are already in `FLAT_TYPES` (no elevation of their own).

### Pictures (Aleš: include, with the replacement said)

`ModifyPictures` (schema): Archicad cannot change a picture in place, so a changed picture
is replaced by a new one with the same image, layer, story and ID. Its answer is `elements`,
one ElementIdOrError per item. Labels, dimensions, properties and classifications of the
original are lost.

Live on MCP-Test, 01.12.2026 (Archicad 29 build 5101, Tapir 2.0.2), probing before the plan:

- A width change answered a new GUID, kept the layer (48) and the draw order (5), and the
  height followed in proportion (1 x 1 m to 2 x 2 m). The old GUID no longer reads.
- Sending the same width again **also** answered a new GUID: contrary to the schema, a
  `ModifyPictures` call replaces the picture even when nothing changes.
- `SetDetailsOfElements` refused the picture: with `id` it answered "Failed to set the id
  of the element, no other details were changed"; with `drawIndex` and `layerIndex` it
  answered "Failed to change element". Each field alone was not tried before Archicad
  went into a dialog.

- **Opt-in (Aleš, 01.12.2026):** `modify_elements` gets a parameter `replace_pictures`
  (default false). A commit replaces a picture only with `replace_pictures=true`; without
  it, every picture with a field for `ModifyPictures` is skipped with the reason (it would
  be replaced, losing its labels, dimensions, properties and classifications; pass
  `replace_pictures=true`), and every other change goes ahead. Because `modify_elements`
  commits on `dry_run=false` without a dry run first, the warning alone could go unseen;
  `delete_elements` asks for `confirm=true` for the same reason.
- **Dry run:** every picture with a field for `ModifyPictures` gets a warning: it will be
  replaced by a new picture with a new GUID, and its labels, dimensions, properties and
  classifications will be lost; the warning says whether `replace_pictures=true` was given.
- **Story, layer, draw order and ID are refused for a picture** (from the probe, my call):
  `SetDetailsOfElements` cannot change one, so they would only fail at the commit. The
  final live check tries each alone; one that works is let through then.
- **Commit:** `ModifyPictures` results are read from `elements`, not `executionResults`.
  Every picture sent gets a new GUID, so the read-back reads the new GUID and judges it
  against the plan.
- **Result:** `replaced: [{"guid": <old>, "new_guid": <new>}]` for every picture sent and
  answered, never capped, so the caller can re-address it.
- `width` or `height` alone keeps the proportions: only the given fields are compared.
- The draw order and layer survive the replacement (live), so nothing is re-sent.

### Curtain wall panels

`ModifyCurtainWallPanels` (schema) assigns a panel class to single panels by GUID, writing
through the owner curtain wall, and reads back itself. Its item is `{"panelId", "classIndex"}`.

- The only field is `classIndex`. The dry run shows the current `classIndex` with the
  current `className` beside it, so the caller sees what the number means.
- `classIndex` must be 1 or more. 0 (a deleted panel) and -1 (customized apart from its
  class) are refused with the reason (my call: deleting a panel is not a modify, and -1 is
  a state Archicad reports, not one it takes).
- A panel whose current `classIndex` is 0 (deleted, kept hidden in the database) is
  refused: assigning a class would bring it back, which is not a modify (my call). A panel
  at -1 (customized) may be assigned a class; the dry run warns that its custom settings
  are replaced by the class's.
- Story, layer, draw order and ID are refused for a panel: it belongs to its curtain wall
  (my call; widen only if a live check shows `SetDetailsOfElements` changes a panel alone).
- **Editability (my call):** the write goes through the owner curtain wall, so the checks
  `plan_changes` runs (`classify`, `add_elsewhere`, `lock_reasons`) judge the owner, found
  with Tapir `GetHierarchicalElementOwners`; a panel takes its owner's verdict and reason,
  naming the owner. A panel whose owner cannot be found is refused with that reason.
- The commit sends `panelId` where the others send `elementId`.
- Naming a class by name is left out: neither the panel nor the curtain wall read lists the
  class names, only the panel's own current one.

### Where it shows

- The `modify_elements` tool description lists the new types, the picture replacement and
  `replace_pictures`.
- Docs: the modify section of `docs/tools.md`, and the live check in `docs/known-issues.md`.

## Testing

Test first, with the fakes the suites already use (`tests/test_extract*`,
`tests/test_modify_elements.py`, `tests/test_modify_commit.py`):

- Criteria: a wrapped multi-choice value (`[{"enumValueId": {...}}]`) unwraps to strings.
- Typed: a typed cell is used as it is; option sets keep their id; a Guid-valued property
  goes to the text read in the same chunk; Tapir 2.0.0 (typed command missing) uses the
  text read alone; a raising typed call marks only its gaps silent; a malformed typed cell
  is no answer.
- Modify: each new type plans, refuses unknown fields, resolves attribute names, and reads
  back; a picture's dry run warns and refuses story, layer, draw order and ID; its commit
  without `replace_pictures` skips it and sends the rest; with it, the commit reports
  `replaced` and judges the new GUID; a panel takes
  `panelId`, refuses 0, -1, a currently deleted panel and the common fields, and takes its
  owner's editability.

Live on MCP-Test (empty model): place one of each type, modify each, read back, delete
everything; read the typed values of a 2D element against an option-set and a numeric
property; leave the model with no elements and unsaved.

## Left to the builder

- The per-field facts from Tapir's 2.0.2 source (above).
- Test and fixture layout.
- The exact warning and refusal wording, in the voice of the existing ones.
