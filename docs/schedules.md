# Schedules

Archicad exposes **no API for schedules at all**: not the JSON API, not Tapir,
and per Graphisoft not the C++ API either. What it does support is the XML
round trip built into Scheme Settings, and that is what these tools work
through:

1. In Archicad: Document > Schedules > Scheme Settings, select a scheme, **Export**.
2. Edit it: `read_schedule_scheme` to see what it does, `edit_schedule_scheme`
   to apply a YAML spec, `validate_schedule_scheme` to check its bindings
   against the open project.
3. In Archicad: Scheme Settings > **Import**.

A scheme spec looks like this:

```yaml
- id: door-schedule
  template: exports/door-scheme.xml
  name: "Door Schedule"
  columns:
    - caption: "Quantity"
      bind: { builtin: Quantity }
    - caption: "Fire Resistance"
      bind: { gdl_param: "Fire Rating" }
      width: 40
```

A column binds three ways:

- `bind: { property: "<GUID>" }`, which needs no connection to Archicad, or a
  `"Group/Name"` string, which `edit_schedule_scheme` resolves by looking the
  name up in the open project. A spec that only uses GUIDs (plus `gdl_param`
  and `builtin` bindings) runs fully offline; one named property means Archicad
  must be open with the project that defines it.
- `bind: { gdl_param: "<parameter name>" }`, a library part parameter by name.
- `bind: { builtin: Quantity }` for the few named built-ins, or
  `bind: { builtin: { param_type: 0, param_index: -1561 } }` for any other
  built-in by its raw numbers.

The named table holds only `Quantity`: the codes behind it are undocumented and
are being mapped one confirmed example at a time. The raw-numbers form lets a
scheme be fully expressed even when a built-in has no name yet, which is not a
rare case: on a real 27-column door schedule, 2 columns need it.

A column can also carry `width: <number>`, which sets its cell width; a column
that already has that width is reported as a no-op. Only the portrait width is
guaranteed: the landscape width is updated when a column already has one, but
never created, since it is not confirmed that Archicad writes it for every
scheme.

## Limitations

- **Criteria are read and preserved but cannot yet be edited.** See
  [Schedule criteria codes](scheme-criteria-codes.md) for what is confirmed
  about the codes behind them, and what is still unknown.
- **Every edit needs two manual steps in Archicad**, Export before and Import
  after, because no API reaches schedules.
- **Whether re-importing an edited scheme updates it in place or creates a
  numbered duplicate is not yet confirmed.** Graphisoft's documentation says
  duplicate names are auto-numbered, but real exports carry stable scheme IDs,
  which suggests an in-place match may be possible. Test on a scratch project
  first.
- **`edit_schedule_scheme` refuses any file that would not survive a no-op save
  unchanged.** This protects the parts of the format the server does not model.

## Reading a schedule's contents

No tool does this yet, but a spike on 12.11.2026 (Archicad 29 build 5101,
Tapir 2.0.0, branch `spike/schedule-content-access`) found one route that
works, and ruled out the add-on route.

**Works: the Publisher with format XLSX.** Add the schedule to a Publisher set
by hand (a new schedule item defaulted to XLSX). Then Tapir's
`PublishPublisherSet` with `outputPath` and `selectedNavigatorItemIds` writes
`<ID> <Name>.xlsx` to that folder, without a dialog and without changing the
project; about 1 s for a small door schedule. The schedule items in a set show
in `API.GetNavigatorItemTree {type: PublisherSets, name}` as `ScheduleItem`, so
a tool can find them. No API adds an item to a Publisher set, so that step
stays manual, once per project or template.

The file follows the schedule as set up (a transposed schedule gives fields as
rows), with field groups and the title as merged cells. Numbers come as plain
numbers in metres; composite fields as text in the project's locale
(`0,90×2,10`); empty as `''`; unset as `'<Undefined>'`; symbol fields as `' '`
with the symbols as embedded images. There are no element GUIDs: Element ID is
the only key back to the model.

**Does not work: a C++ add-on.** The schedule engine is internal to Archicad
and exports nothing. Through the public API a schedule's Navigator item has an
empty database, so neither `ACAPI_Database_ChangeCurrentDatabase` nor
`ACAPI_Window_ChangeWindow` reaches it (`APIERR_BADDATABASE`, and a bad-window
error). A Publisher format registered for `APIWind_IESCommonDrawingID` is
offered for schedules and is called with `SaveIESProc`, but at that point the
current database is the floor plan and there is no current window: the add-on
gets an output path and nothing of the schedule.

The probe add-on is in `spikes/ies-probe/`. Two things any add-on build here
must get right: no rpath to the DevKit's `Support/Frameworks` (dyld would load
the DevKit's quarantined copies and Archicad skips the add-on), and an MDID
issued to a registered developer (a release Archicad refuses `MDID_APICD`,
the DevKit examples' IDs included). Neither failure shows a dialog; only
Archicad's FastLogger log says why.
