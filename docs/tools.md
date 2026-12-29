# Tools

What each tool does, what it checks before it writes, and what it needs. The
[README](../README.md#what-you-can-ask) has the one-table overview.

Every tool that changes elements, their data, attributes or definitions is a dry
run by default and shows current and new values; pass `dry_run=false` to commit.
Delete, move, Teamwork reservations and the gateway's writes need `confirm=true`
instead. A few tools act at once: the view and selection tools, the issue and
BCF tools, `publish`, `learn_library_part` (it places samples and deletes them
in the same call), `record_library_part` (it writes only the server's own
learned-parts file) and `run_script` (it plans its writes; `apply_changeset`
sends them). A tool that needs a newer Tapir than the one installed refuses
before sending anything and names both versions.

## Forms

When the client declares forms (MCP elicitation) and **Confirm changes in forms**
is on (`--confirm-forms`, `ARCHICAD_MCP_CONFIRM_FORMS=true`; off by default), nine
tools show a confirmation form after `confirm=true`: `delete_elements`, `move_elements`, `save_project`,
`reserve_elements`, `release_elements`, `install_tapir`, `update_extension`,
`execute_write_api_command` and `apply_changeset` (when scripts are on). The form
says what will happen: counts, the elements skipped and why, the project. Accept
commits and the result carries `"confirmed_in_form": true`. Decline, cancel or a
form that fails commits nothing and returns `{"declined": true, "note": ...}`; the
note asks the model not to repeat the call unless you ask for it (a failed form's
note suggests turning off **Confirm changes in forms** or `--no-forms` instead). A
dry run gets no form. A client that does not declare forms, **Confirm changes in
forms** off (the default), or **Ask in forms** off (`--no-forms`,
`ARCHICAD_MCP_FORMS=false`), commits on `confirm=true` as before. **Confirm
changes in forms** does nothing while **Ask in forms** is off. The server logs one line per session saying
what the client declared and both settings. Two more forms are not tied to `confirm`
and need only **Ask in forms**: the project
picker (under QA below) and, on Archicad 29, the offer to save before an element
property read ([Known issues](known-issues.md#reading-property-values-can-crash-archicad)).

Reads and writes are separate tools, and every tool declares whether it is
read-only or destructive, so a client can run reads without asking and prompt
for writes. The gateway splits the command catalog the same way, by command
name, with anything unrecognised treated as a write.

## QA

`list_instances`, `get_model_summary`, `list_rules`, `run_rule`,
`audit_delivery_readiness`, `verify_ifc_export_readiness`, `highlight_failures`,
`create_issues_from_failures`, `save_project`. These are the tools of `verdicts`
mode too.

`save_project` is File > Save behind `confirm=true`, for the moment before a
property read that could crash Archicad. A refused save is explained: a project
made in an older Archicad needs File > Save As once, as does one never saved, and
the tool does no Save As itself. Its form shows the project. `file_updated` says whether the file on disk
changed. On a Teamwork project it saves your local copy and sends nothing.

**Project picker.** With several Archicad projects open and no `port` (and no
`--port`), a form asks which project. The choice holds for the session while the
same project answers on that port; a different project on that port, or the
project closing, asks again, and a call never moves to another project you did
not pick, even when only one is left. An explicit `port` always wins.
`list_instances` marks the remembered one with `"picked": true` (full mode) while
that project still answers on its port. Declining returns an error saying no
project was chosen. Without forms, or when the form fails, the error is "Multiple
Archicad instances running", as before; a form that fails after the picked
project stopped answering returns an error asking for `port`.

`get_model_summary` counts the elements by type, and with `include_layer_story` by
layer, story and renovation status. On Tapir 2.2.0 it asks Tapir's `GetModelSummary`:
one call and no property read, with sub-elements (a beam's segments, a curtain wall's
frames and panels, stair and railing parts) under `parts` and the GDL objects that belong
to another element (zone stamps, stair parts) under `owned_parts`. Live on a model of
78,583 elements it gave the same total as the element-by-element count in 0.8 s instead
of 8 s, and the layer and story breakdown that the old path refuses at the property read
ceiling.

`highlight_failures` zooms to the failures as well as highlighting them; a rule
with no failures removes the highlight. Rules are described in
[Writing rules](rules.md).

## Finding and reading

`find_elements` is a criteria query in the shape of Archicad's Find & Select:
groups of comparisons, AND or OR within a group, OR between groups, an
element-type filter per group, 22 operators including string matching,
classification branch tests and the four senses of "empty". Story comparisons
need no element read on Tapir 1.7.3, so they have no element ceiling there.
On Tapir 2.2.0, comparisons on the Element ID and the layer name are answered from
Tapir's `GetElementTable` without a property read (`table_reads` in the result).
`search_definitions` is the step before it: a fuzzy, accent-insensitive search
over property and attribute definitions that returns the exact address the
other tools accept and whether the value can be written. Both are documented in
[Finding elements](query.md).

`get_element_data` reads properties, classifications (`classification:<System>`),
GDL parameters (`gdl:<name>`), door and window marker parameters
(`marker:<name>`) and local IFC properties (`ifc:<Pset>.<Name>`), in one call.
See [Reading and writing element data](element-data.md).

`find_collisions` is a clash check between two groups of elements, or within one.
It returns the colliding pairs with both elements' type and ID, counts by type
pair, and every element involved, ready for `show_elements`. A volume tolerance
ignores small overlaps; a surface tolerance also reports touching faces.
Archicad leaves out what its own junctions clean up, such as crossing walls, so
an empty answer is not proof that nothing overlaps. Clashes can also be a QA
rule, `no-collisions`. Needs Tapir 1.5.7.

`get_project_info` and `list_attributes` read the project's stories, location,
info fields and attributes.

## Changing

`set_element_data` writes the same addresses `get_element_data` reads, mixed in
one call. A commit sends classifications first and reads everything back, so a
GDL value a Parameter Script replaced shows up under `not_applied`. Lengths are
in metres and angles in radians throughout; the tool converts for Tapir before
1.7.3, which took GDL angles in degrees. On Tapir 1.7.3,
`run_parameter_script=true` runs the Parameter Script of the elements written,
so parameters that depend on them update. IFC writes work only in Archicad 27
and older, where Tapir supports them.

`modify_elements` changes elements that already exist: story, layer, draw order
and (Tapir 1.7.3) Element ID for any element, and for walls, beams, slabs,
columns, doors, windows, morphs, multi-plane roofs, meshes, objects, lamps,
texts and labels the fields of Tapir's own Modify command (height, thickness,
sill height, sizes, attributes by name). A story change moves the element with
the story, as Archicad does; `keep_elevation` keeps it in place. Elements
Archicad would refuse (another view's, a hidden or locked layer, a hotlinked
module, locked, not reserved) are named and skipped, never unlocked. A commit
reads the elements back, so a field Archicad answered success for but did not
change shows up under `not_applied`. Needs Tapir 1.5.9.

On a Tapir newer than 1.8.0 it also changes stairs and railings, and the name and
reference ID of sections, elevations and detail and worksheet markers, and a
marker's clip polygon. `id` stays the Element ID everywhere, so the reference ID in
the marker is `reference_id`. Archicad solves a stair again after a change and may
adjust the step values, which show up under `not_applied`. On Tapir 2.0.1 or newer it
also changes hatches, polylines, angle dimensions, pictures and curtain wall
panels, and on 2.0.2 radial dimensions. On 2.2.0 columns take their end cuts
(`begCut`, `endCut`) and a polygonal wall a new outline (`polygonOutline`,
`polygonArcs`). A Vertical cut on an upright column, or a Horizontal one on a level
beam, is refused unless the element is slanted: Archicad would make it the other
plane and lose the cut it had. Archicad 29 does not turn an existing wall polygonal
or back, so such a change comes back under `failed`; a polygonal wall is made new
with `create_elements`. A dimension changes its settings only,
never its measured lines or arc. A curtain wall panel takes `classIndex`,
the panel class (1 or more; the dry run shows the current `className` beside it),
or, from Tapir 3.1.0 and in a call without `classIndex`, `isHidden` (true deletes the
panel, false brings it back), `className`, `centroid` and `isDefaultSubElement`. It is judged by its curtain wall's editability. A class
change lands from Tapir 3.2.0; an older one answers that Archicad accepted the change
but did not apply it, and the commit lists the panel under `failed`. Panels and pictures take no
story, layer, draw order or `id`. Archicad cannot change a picture in place: it
replaces it with a new one with a new GUID, and the labels, dimensions,
properties and classifications of the old one are lost. A commit therefore
replaces a picture the call changes only with `replace_pictures=true`; without
it the picture is skipped with the reason and the other changes go ahead. A call
that would change nothing on a picture (every field given already has that
value) is skipped either way, since Archicad would replace the picture all the
same. The dry run warns about each picture, and `replaced` in the result lists
`guid` and `new_guid` of every picture replaced. MEP elements stay in the
gateway (`ModifyMEPElements`).

On Tapir 3.1.0 windows and doors also take the insets of their opening
(`jambDepthLeft`, `jambDepthRight`, `jambDepthHead`, `jambDepthSill`) and `wallCutUsing`,
roofs `junctionOrder` (Archicad keeps only some values) and `edgeTrim`, angle dimensions `textContent` and `customText`,
detail and worksheet markers `markerReference`, and a railing's segments their slant and
skew angles and the top rail's `symbolId`. Some fields that Tapir's schema lists are
refused with the reason: `linkToSettings` on every type (give `story`), and those
Archicad never keeps, which would fail the element's whole change (a beam's
`junctionSequence`, a wall's `connectionPriority`, a hatch's `areaTextContent`, `areaTextLayerId` and
`areaTextLeaderPoints`, a curtain wall's `boundaryFramePosition`, `junctionPlacement`
and `accessoryType`). So are an object's or a lamp's `offset` and `useFixedAngle`:
Archicad keeps the library part's own values.

A morph's `xAxis`, `yAxis` and `zAxis` are the directions of its own axes in the project
from Tapir 3.2.0. An older Tapir turns the morph the opposite way from the axes given,
and `modify_elements` and `create_elements` warn about it.

On Tapir 2.2.0 a curtain wall takes `frameClasses` and `panelClasses`: its custom frame
classes (4 and up) and its panel classes (1 and up), each picked by `classIndex` or
`className`, with only the given fields changed (a frame contour's `a1`, `a2`, `b1`,
`b2`; a panel's `thickness` and surfaces, by name or GUID). Every frame or panel of the
class in that curtain wall takes the change. A curtain wall's other settings go through
`ModifyCurtainWalls`, in a call that names no class list (one command per element): its
height, bottom `zCoordinate` (absolute, it picks the story), side, offset, nominal width,
patterns, pens and line types (by name), and from Tapir 3.0.0 its `boundaryFrame` and
`cornerFrame`, `zoneRel`, `distanceInside` and `distanceOutside`, from 3.1.0 its
`cutFillPen` and `cutFillBackgroundPen`. `segmentDefaults`, `cornerFrameClass`,
`boundaryFrameClass` and `junctionType` (3.1.0) go in a call without its other settings,
and `segment`, one placed segment, in a call of its own. Its `coordinates` and
`cells` are not read back. Live on Archicad 29, frame contours
and panel thickness landed and read back; a panel class surface did not: Archicad
accepted it and applied nothing, and the commit lists it under `failed`.

From Tapir 3.2.0 a panel class also takes a library part, so a curtain wall can get door
panels without a favourite: `libraryPartName` (or `libraryPartIndex`) in `panelClasses`
changes a class, and `addPanelClasses` adds one, a copy of the first panel class or of
the one `copyOfClassIndex` or `copyOfClassName` names, under its `newClassName`. The dry
run shows the number the new class will get, the commit returns it under
`added_panel_classes`, and a second call gives it to single panels as their
`classIndex`. Archicad 29 keeps no `panelType` Generic on a class.

`one_undo_step=true` (Tapir 2.2.0) sends the whole commit as one `ExecuteCommands`: one
Undo in Archicad takes it all back, and it is all or nothing. When one change fails,
Archicad rolls back everything, `modified` is 0, `rolled_back` is true, `failed` names
what failed and `not_changed` the rest. A call that needs a command `ExecuteCommands`
does not run (beams, columns, doors, windows, stairs, railings, markers, labels,
dimensions, curtain walls and their panels, pictures), the door and window leaf write,
or Suspend Groups switched for a move is refused before anything is sent, and the dry
run says whether the call can go as one step. Without it a commit stays best effort,
one undo step per command (Tapir adds one of its own when it puts a railing right after a
story change).

`apply_favorites` makes elements match an office favourite: "make these 40 doors
Internal Door". Without a favourite it lists the ones that fit. The dry run
warns what a favourite takes over besides materials and pens, because Tapir's
"never geometry" is not what Archicad does: live, a wall took the favourite's
height, top link, reference line and layer, and doors and windows its library
part, size and sill. Each element keeps its own Element ID by default (`keep`),
since a favourite's ID is a template value; `keep` also takes the layer. On
Tapir 1.7.3 Tapir keeps them itself, `keep` also takes `width`, `height`,
`sillHeight`, `referenceLineLocation`, `topOffset` and `relativeTopStory` (keep
the last three together), and the dry run names the favourite's library part,
marker and folder. On a Tapir newer than 1.8.0 and Archicad 29 it also names the
favourite's layer and Element ID, and warns only about elements that would change.
On Tapir 1.8.0 a door or window keeps its own library part,
Element ID and layer: live, it took only the favourite's size and the parameters
both parts have, so changing the part takes `ChangeLibraryPartOfElements`
through `execute_write_api_command`. A commit reports every field that changed,
per element. `to_defaults=true` sets a tool's defaults instead. Needs Tapir 1.5.7.

`move_elements` and `delete_elements` need `confirm=true`, and with forms on
show what will move or go, the skipped elements and the vector first (only with
**Confirm changes in forms** on). Archicad changes only
elements in the active window's database and answers success for the rest, so
both leave out the elements it would refuse and say why; delete reads back
afterwards what actually went. From Tapir 2.1.0 delete also lists under
`also_deleted` what Archicad deleted with them because it belongs to one: a wall's
or slab's doors, windows and openings, a roof's skylights, the railings on a
deleted edge.

`edit_attributes` creates, changes and deletes attributes (layers, layer
combinations, lines, fills, zone categories, pen tables, profiles, building
materials, composites, surfaces) and sets their property values. Tapir's
attribute commands create or overwrite, and an overwrite quietly drops what it
is not sent, so a `create` never replaces an existing attribute, a `modify` keeps
every field it does not change, and values Tapir would silently replace with a
default are refused. A layer is deleted only when no element is on it. Attribute
writes cannot be undone in Archicad. Needs Tapir 1.5.4.

On a Tapir newer than 1.8.0 and Archicad 27, `{"replace": "Fill", "attribute": ...,
"with": ...}` deletes a fill, line, surface or building material and rewrites
everything that used it to another one of the same type, like Delete and Replace in
the Attribute Manager. One call changes the whole project, in one undo step per type,
so read the dry run: it lists the elements, tool defaults, favourites, other attributes
and override rules that use it. Elements on hidden or locked layers change too, as
Tapir shows and unlocks those layers and puts them back. Hotlinked elements cannot be
changed, indices typed into GDL scripts are not found, and if an element cannot be
changed the attribute stays and the change reports under `failed`.

`edit_property_definitions`, `edit_classifications` and `import_definitions` edit
property definitions and classification systems in place, instead of the XML
round trip through Property Manager or Classification Manager. A property can be
renamed, moved, given a new default or expressions, made available for a
classification branch, and have its enum options renamed, removed, added or
reordered. Everything keeps its GUID, so values on elements survive, except
where you remove an enum option (those show `<Undefined>`) or availability.
Needs Tapir 1.6.0.

## Creating

`create_elements` places any of the 55 element types Tapir can create: walls,
beams, columns, slabs, roofs, shells, morphs, meshes, stairs, railings (also along
a 3D polyline), zones, curtain walls, grid elements, objects, lamps, doors and
windows in walls, skylights in roofs and shells, openings (also from the Opening
tool's settings, Archicad 29), analytical loads, supports and links (Archicad 26),
wall ends (Tapir 3.2.0), MEP routes, elements, flexible segments and take-offs (Archicad 28), electrical
panels, devices and circuits (Archicad 30), sections, elevations (Tapir 2.0), interior elevations, detail
and worksheet markers, hotlink instances, 2D lines to texts and labels, keynote
labels, dimensions, angle and radial dimensions, pictures, change markers (Tapir 2.0.1)
and drawings on a layout. Shells, skylights, polyline railings,
flexible segments, take-offs and the two markers need a Tapir newer than 1.8.0. Items use Tapir's own
fields; `items=[]` returns a type's schema with notes on what it leaves out. The
dry run validates every item, checks that a named favourite or library part
exists (with the closest names when it does not), and checks hosts for
existence, type and editability, so an item that would fail is skipped with its
reason. It warns about an object without `dimensions` (it would take the tool's
current size), about `offset` and `useFixedAngle` (Archicad discards them), and
about a door or window without `sillHeight`. On Tapir 1.7.3 most types also take
the Element ID as `id`. Model elements are placed from the floor plan or the 3D
window (from Tapir 3.1.0 an object or lamp sent from a section, an elevation or a 3D
document lands on the floor plan); 2D elements go into the active drawing window, or, on a Tapir newer than
1.8.0, into the database given as `database` (a `{"guid": ...}`, for lines, arcs,
circles, polylines, splines, hatches, hotspots, texts and labels, and from Tapir
2.1.0 level dimensions, into a floor plan, worksheet or detail). With `database`,
a label's parent is not checked, because that check knows only the active window's
elements. From Tapir 2.2.0 items take `drawIndex`, the Display Order level (1 to 14),
columns take their end cuts, and walls a polygonal outline (`geometryType`
Polygonal with `polygonOutline` and `polygonArcs`). From Tapir 3.2.0 a curtain wall takes
curved segments (`arcs`) and `angle` 0 (horizontal), a spline its own `bezierHandles`,
and a skylight its marker (`markerLibraryPartName`).

From Tapir 3.0.0 a wall item may carry `openings`: door and window items as
`create_elements` takes them for those types, each with `kind` `door` or `window`
and without `ownerWallId`. The walls and their openings go as one `ExecuteCommands`
call, one undo step: `CreateWalls`, then `CreateDoors` and `CreateWindows`, each
opening's wall taken from the first answer (`resultOf`). It is all or nothing: if
any of them fails, Archicad keeps none, and `failed` names the wall item and the
opening. An opening that cannot be sent (its schema, an unknown favourite or library
part, or a centre off its straight wall, which Archicad would place all the same)
holds back its wall and the wall's other openings. Openings take no `placement`
(its leaves are a write of their own), need the floor plan as the current window,
and do not go into another database. The reply adds `openings` (item index,
opening, kind, wall GUID, GUID) and `one_undo_step`.

`create_swept_beam`, `create_road_marking` and `create_road_arrow` place GDL objects
of this project along a path or an existing element: a beam swept along a 3D path
([Swept Beam](swept-beam.md)), road markings draped over slabs and meshes
([Road marking](road-marking.md)), and road arrows at stations along a lane
([Road arrow](road-arrow.md)).

`learn_library_part`, `record_library_part` and `list_library_part_records`
teach the server a library part once, so a sketch can become a placement.
Archicad's API does not say where a part's insertion point sits on its
footprint, which end of a bed is its head, or what `reflected` and `oSide` do to
a door's hinge and swing. `learn_library_part` places a few samples just past
the model's right edge, measures their footprints, returns one floor plan image
of them and deletes them again. The agent looks at the image and records what it
shows with `record_library_part`. Then `create_elements` and `modify_elements`
take `placement` instead of coordinates, angle, `reflected` and sizes: an
object's footprint centre, size and head direction, or a door's or window's two
points and which leaves open. The records are one JSON file on this machine,
shared by every project. Learning needs Tapir 1.7.2. On Tapir 1.8.0 and older a door
or window learned leaves the Door or Window tool holding the part, with parameters
that cannot be read. On a newer Tapir, learning samples an object or lamp at the part's
own size and 1.5 times it, and the record keeps that own size: `create_elements` then
takes an object's `placement` without `size`, and fills a door's or window's width and
height when the item leaves them out. `modify_elements` still needs `size`, since an
element already placed has one. The part's own values are as stored in it, so one that
clamps its size may draw otherwise; the existing warning catches that.

`preview_library_parts` draws the 2D symbols of up to 8 parts in one image with nothing
placed, so an agent can compare candidates before learning one. It gives each part's default
size and extent as JSON. It shows the default parameters, and only lines, arcs and polygons,
so it does not replace the look after placing. Needs a Tapir newer than 1.8.0.

The tool descriptions carry the rules for reading a sketch, so the agent follows
them without being told: learn a part before placing it; choose the part from
what the sketch draws (the lines dividing a window give its sashes, the arcs
which one opens); treat width as a check and ask when count and width disagree;
the head of a part is the end against the wall; and after placing, look with
`capture_window` and correct before reporting done.

## Looking

`show_elements` is how an agent points at something. It finds the view that
holds the elements (the floor plan with their story, or a section, elevation,
detail, worksheet or layout), opens it, selects, highlights and zooms. Archicad
answers success for selections and zooms it did not make, so the selection is
read back and the story or window checked after the switch. `guids=[]` removes
the highlight and the selection. Needs Tapir 1.3.1; the story switch needs 1.7.0.
On a Tapir newer than 1.8.0, `in_3d=true` opens the 3D window on just the floor
plan's elements among them, as Show Selection in 3D does, and reports the rest where
they are. They always become the selection, 2D elements show nothing there, and
`guids=[]` shows everything.

`capture_window` is how an agent looks: it saves what the current window shows
(floor plan, section, 3D, layout) as a PNG and returns it as an image, so a
placement can be checked by eye. Call `show_elements` first to bring the
elements into view. Needs Tapir 1.7.2.

`get_selection`, `set_selection` and `clear_selection` read and set the
selection.

`undo_last_change` takes back the last step, as Edit > Undo, or with `redo=true`
redoes it (Tapir 3.0.0's `GetAppCommands` and `ExecuteAppCommand`). Without
`confirm` it returns `menu_text`, the menu item as Archicad shows it now, which names
the step ("Undo create_elements / Ground Floor"). Called with `confirm=true` and that
`menu_text`, it runs the item only while the menu still says it, so a step of another
name made in between is not taken back; two steps of the same name (two columns
created one after the other) cannot be told apart. One step per call; the reply gives
`undo_now` and `redo_now`, the steps Undo and Redo would take next. The menu items are
found by their command ids, so it works in any Archicad language.

## Issues, output and Teamwork

`list_issues`, `create_issue`, `add_issue_comment`, `attach_elements_to_issue`,
`export_issues_bcf` and `import_issues_bcf` work with Archicad's Issue Manager
and BCF files.

`export_ifc` saves the project as `.ifc` or `.ifczip` with a translator chosen by
name and one of Archicad's five element scopes. It never replaces an existing
file without `overwrite=true`, checks the file is there afterwards, and never
opens or merges IFC. Needs Tapir 1.6.0. `publish` runs a Publisher set; on a Tapir
newer than 1.8.0 an unknown name is refused with the project's sets.

`reserve_elements` and `release_elements` are confirm-gated, with a form showing
the project and the element counts (only with **Confirm changes in forms** on). A dry run reports
unknown GUIDs, elements already in your workspace and, on a Tapir newer than
1.8.0, who holds the rest; on older Tapir that is only learned by attempting. A
reservation reports what was reserved, what others hold (with their names), any
GUIDs that are not elements, and what Archicad pulled in on the side: reserving
one door also reserved its wall and the wall's other door. Both also take
`object_sets`: an attribute type, `Properties`,
`Classifications` or any Archicad set name (`Favorites`, `ProjectInfo`, ...),
for which the dry run always says who holds them. In a Teamwork project the
definition tools and `edit_attributes` refuse an edit whose set is not reserved
and name the call to reserve it. Needs Tapir 1.7.1 for the sets.

## Schedules

`read_schedule_scheme`, `edit_schedule_scheme` and `validate_schedule_scheme`
work through Scheme Settings' XML export and import, because Archicad has no
schedule API at all. See [Schedules](schedules.md).

## Library parts from meshes

`list_gdl_sources`, `inspect_gdl_source`, `build_gdl_object` and
`deploy_gdl_object` turn mesh models (OBJ, 3DS) into placeable library parts
with finish variants, without the GDL editor. Deploying places the object,
renders it and returns the image, because Archicad silently drops defective 3D
bodies that every offline validator passes. On a Tapir newer than 1.8.0 it also
says whether the part's script ran and what it made. Needs the GDL workspace folder
set and added to Archicad's Library Manager once, which `link_workspace=true` can do
there. `replace_embedded=true` replaces a part already in the embedded library. See
[GDL pipeline](gdl-pipeline.md).

## Gateway and scripting

`list_api_commands`, `describe_api_command`, `execute_read_api_command` and
`execute_write_api_command` reach the whole official and Tapir command surface:
929 commands with the Tapir 3.2.0 definitions (73 official, 856 Tapir), 404
reads and 525 writes. The write half needs `confirm=true`, because it can reach
`DeleteElements` and `QuitArchicad`; its form shows the command and its
parameters (only with **Confirm changes in forms** on). The
[API dashboard](https://alesdev88.github.io/Archicad-MCP/api-dashboard.html)
shows which commands have a tool of their own.

`install_tapir` is the tool form of `archicad-mcp install-tapir`
([Install](install.md#tapir)). Its form names the Tapir version and the Archicad
versions it will install into. It asks only with **Confirm changes in forms** on.

`update_extension` moves the Claude Desktop bundle to the newest release. A dry
run compares the versions; `confirm=true` downloads the bundle, checks its sha256
and opens Desktop's install dialog, on macOS in the Claude Desktop the extension
runs in ([Install](install.md#claude-desktop-extension)). Its form shows the
installed and the new extension version. It asks only with **Confirm changes in
forms** on.

`run_script` and `apply_changeset` are off by default. `run_script` runs a short
Python script next to Archicad and returns what it returns; its writes are
planned into a changeset, which `apply_changeset` writes after `confirm=true`
and, with **Confirm changes in forms** on, a form that summarises the changeset.
There is no sandbox. See [Scripting](scripting.md).
