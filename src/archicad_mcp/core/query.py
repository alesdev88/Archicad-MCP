"""find_elements: criteria over the open model, evaluated in the server.

Property criteria are evaluated here, after reading the values. Live-probed on
AC 29 / Tapir 1.5.9 (2026-09-03), no official or Tapir command filtered
elements by property value server-side: Tapir's FilterElements knew only
visibility and editability flags, and the official GetElementsByClassification
matches one exact item. Tapir 2.0.0 added GetElementsByCriteria, which is not
used here: its property criteria lack starts_with, ends_with, does_not_contain
and the classification tests, compare an option by its displayed text, and
still read the values they compare inside Archicad. Property values come from
the crash-prone GetPropertyValuesOfElements, and this module exists to make
that read as small as it can be:

1. Element types narrow server-side (Tapir GetElementsByType, one call per type).
2. Story and classification comparisons are cheap reads that never touch the
   property command, and in an `and` group they narrow the set before any
   property is read.
3. User-defined properties are pre-checked for availability
   (GetPropertyDefinitionAvailability x the element's classification), and an
   (element, property) pair the definition does not cover is answered as
   notAvailable without asking Archicad for it. Verified live: the prediction
   agreed with GetAllPropertyIdsOfElements on 228 of 228 custom definitions.
   The recorded crashes were user-defined property reads, so this is aimed at
   the hypothesised trigger, but it is bounding, not proof of safety.
4. The property fetch ceiling (ARCHICAD_MCP_MAX_PROPERTY_ELEMENTS) still refuses
   an oversized read outright.
5. Values the official API refuses (2D elements, sub-elements, unsupported
   definitions) are read through Tapir 2.0.0 or newer; what nothing could read
   is reported in `not_read` and matches no operator.
6. With Tapir's GetElementTable (2.2.0), comparisons on the Element ID and the
   layer name are answered from its ElementID and Layer field columns instead
   of the property read, under the same ceiling, unless an operator that tests
   statuses needs them (see _STATUS_OPERATORS). An element the table does not
   answer, and every element when the call fails, is read as a property.
"""
from __future__ import annotations

from collections import Counter, defaultdict

from archicad_mcp.connection import ArchicadConnection
from archicad_mcp.criteria import (
    MEP_TYPES,
    Cell,
    ClassificationTree,
    Comparison,
    CriteriaError,
    CriteriaGroup,
    group_matches,
    needs_story,
    only_read_back,
    parse_groups,
    properties_referenced,
    systems_referenced,
    type_in,
)
from archicad_mcp.extract import (
    ELEMENT_TABLE,
    TABLE_FIELDS,
    _fetch_classifications,
    _fetch_floor_indices,
    _fetch_types,
    check_property_ceiling,
    coverage_of,
    fetch_property_cells,
    fetch_table_fields,
    get_all_element_ids,
    get_element_ids_of_type,
    get_selected_element_ids,
    resolve_property_ids,
    selection_coverage_of,
)
from archicad_mcp.tapir_requirements import _key, installed_version

# The operators that tell a cell's statuses apart. GetElementTable answers an
# empty string both for an element with no value and for one the property is
# not available for, so a property one of these tests keeps the property read.
_STATUS_OPERATORS = frozenset({"is_user_undefined", "is_not_user_undefined",
                               "available", "not_available"})


# The first Tapir whose GetDetailsOfElements names native MEP elements by their MEP type, and
# the first Archicad it does so on.
MEP_TYPES_TAPIR = (3, 1, 0)
MEP_TYPES_ARCHICAD = 28


def _mep_names_note(conn: ArchicadConnection, asked: list[str]) -> str | None:
    """Why asking for MEP elements by type finds none here, or None when it can."""
    names = ", ".join(asked)
    if not conn.tapir_available():
        return (f"{names}: only Tapir lists and names MEP elements, and this Archicad has "
                "none loaded (install_tapir installs it)")
    version = installed_version(conn)
    if version is None or _key(version) < MEP_TYPES_TAPIR:
        return (f"{names}: Tapir names MEP elements by type from 3.1.0, and this "
                "Archicad has an older one, which types them all 'Unknown'; ask for "
                "'Unknown' instead, or update with install_tapir")
    archicad = conn.archicad_version()
    if archicad is not None and archicad < MEP_TYPES_ARCHICAD:
        return (f"{names}: Tapir names MEP elements by type from Archicad "
                f"{MEP_TYPES_ARCHICAD}, and this is {archicad}; ask for 'Unknown' instead")
    return None


def _starting_sets(conn: ArchicadConnection, groups: list[CriteriaGroup],
                   selection_only: bool) -> tuple[list[list[str]], dict[str, str]]:
    """Per-group candidate GUIDs, plus the known type of every candidate."""
    if selection_only:
        guids = get_selected_element_ids(conn)
        types = _fetch_types(conn, guids) if guids else {}
        return [[g for g in guids if grp.type_matches(types.get(g, ""))] for grp in groups], types

    all_guids: list[str] | None = None
    all_types: dict[str, str] = {}
    types: dict[str, str] = {}
    sets: list[list[str]] = []

    def read_whole_plan() -> list[str]:
        nonlocal all_guids, all_types
        if all_guids is None:
            all_guids = get_all_element_ids(conn)
            all_types = _fetch_types(conn, all_guids) if all_guids else {}
            types.update(all_types)
        return all_guids

    for grp in groups:
        if grp.element_types and grp.element_types_operator == "is":
            guids: list[str] = []
            for t in grp.element_types:
                if only_read_back(t):
                    # Keep the type read: "Unknown" and a MEP type name the same element, so
                    # the name asked for in one group would hide it from another.
                    guids.extend(g for g in read_whole_plan()
                                 if type_in(all_types.get(g), (t,)))
                    continue
                found = get_element_ids_of_type(conn, t)
                guids.extend(found)
                types.update({g: t for g in found})
            sets.append(list(dict.fromkeys(guids)))
            continue
        sets.append([g for g in read_whole_plan() if grp.type_matches(all_types.get(g, ""))])
    return sets, types


def _split_cheap(group: CriteriaGroup) -> tuple[tuple[Comparison, ...], tuple[Comparison, ...]]:
    cheap = tuple(c for c in group.comparisons if c.kind != "property")
    costly = tuple(c for c in group.comparisons if c.kind == "property")
    return cheap, costly


def find_elements(conn: ArchicadConnection, groups: list[dict],
                  selection_only: bool = False) -> dict:
    try:
        parsed = parse_groups(groups)
    except CriteriaError as exc:
        return {"error": str(exc)}

    sets, types = _starting_sets(conn, parsed, selection_only)
    candidates = list(dict.fromkeys(g for s in sets for g in s))
    notes: list[str] = []
    mep = sorted({t for grp in parsed for t in grp.element_types} & MEP_TYPES)
    if mep and (note := _mep_names_note(conn, mep)):
        notes.append(note)

    # ---- cheap data: story and classifications ----
    floors: dict[str, int | None] = {}
    if needs_story(parsed) and candidates:
        floors = _fetch_floor_indices(conn, candidates)
        if not floors:
            notes.append("story comparisons need the Tapir add-on (floorIndex); "
                         "without it no element matches a story comparison")

    systems = systems_referenced(parsed)
    prop_names = properties_referenced(parsed)
    ids = resolve_property_ids(conn, prop_names) if prop_names else {}
    for name in prop_names:
        if name not in ids:
            notes.append(f"property '{name}' did not resolve; its comparisons "
                         "treat every element as notAvailable "
                         "(search_definitions finds the exact address)")

    availability = _custom_availability(conn, ids) if ids else {}
    classif: dict[str, dict[str, str | None]] = {}
    trees: dict[str, ClassificationTree | None] = {}
    if candidates and (systems or availability):
        classif = _fetch_classifications(conn, candidates)
    if systems:
        trees = _load_trees(conn, systems)
        for name in systems:
            if trees.get(name) is None:
                notes.append(f"classification system '{name}' not found in the "
                             "project; its comparisons match nothing")

    def cheap_cell(guid: str, cmp: Comparison) -> Cell:
        if cmp.kind == "story":
            if guid in floors and floors[guid] is not None:
                return Cell("normal", floors[guid])
            return Cell("notAvailable")
        item = classif.get(guid, {}).get(cmp.system)
        if cmp.system not in trees or trees[cmp.system] is None:
            return Cell("notAvailable")
        return Cell("normal", item) if item else Cell("userUndefined")

    # ---- decide which elements need which property reads ----
    # For an `and` group, elements failing a cheap comparison are dropped before
    # the property read; for an `or` group every candidate must be read.
    need_read: dict[str, set[str]] = defaultdict(set)  # guid -> property names
    survivors: list[list[str]] = []
    for grp, guids in zip(parsed, sets):
        cheap, costly = _split_cheap(grp)
        keep = []
        for g in guids:
            if grp.logical_operator == "and" and cheap:
                if not all(_matches(c, cheap_cell(g, c), trees) for c in cheap):
                    continue
            keep.append(g)
            for c in costly:
                need_read[g].add(c.property)
        survivors.append(keep)

    # ---- availability pre-check, then the property reads ----
    cells: dict[str, dict[str, Cell]] = defaultdict(dict)
    skipped = 0
    by_request: dict[frozenset[str], list[str]] = defaultdict(list)
    for guid, names in need_read.items():
        readable = set()
        for name in names:
            if name not in ids:
                cells[guid][name] = Cell("notAvailable")
                continue
            allowed = availability.get(name)
            if allowed is not None:
                items = {v for v in classif.get(guid, {}).values() if v}
                if not (items & allowed):
                    cells[guid][name] = Cell("notAvailable")
                    skipped += 1
                    continue
            readable.add(name)
        if readable:
            by_request[frozenset(readable)].append(guid)

    table_count = 0
    requests = list(by_request.items())
    fields = _table_fields(conn, parsed, ids) if by_request else {}
    if fields:
        # The table answers what these property reads would have asked, so it
        # is held to the same ceiling, request by request, before any read.
        for guids in by_request.values():
            check_property_ceiling(len(guids))
        requests, table_count = _read_table(conn, by_request, fields, cells)

    read_count = 0
    for names, guids in requests:
        report: dict = {}
        raw = fetch_property_cells(conn, guids, sorted(names),
                                   tapir_fallback=True, report=report)
        read_count += len(guids) + report.get("tapir_elements", 0)
        for g in guids:
            for name in names:
                cells[g][name] = Cell.from_api(raw.get(g, {}).get(name))

    # ---- evaluate ----
    matched: dict[str, None] = {}
    for grp, guids in zip(parsed, survivors):
        for g in guids:
            def provider(c: Comparison, g=g) -> Cell:
                if c.kind == "property":
                    return cells.get(g, {}).get(c.property, Cell("notAvailable"))
                return cheap_cell(g, c)
            if group_matches(grp, types.get(g, ""), provider, lambda s: trees.get(s)):
                matched.setdefault(g)

    # ---- what nothing could read: the cells that were evaluated ----
    unread: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for grp, guids in zip(parsed, survivors):
        names = {c.property for c in grp.comparisons if c.kind == "property"}
        for g in guids:
            for name in names:
                cell = cells.get(g, {}).get(name)
                if cell is not None and cell.status == "notRead":
                    unread[cell.reason][name].add(g)
    not_read = [{"reason": reason,
                 "properties": sorted(by_name),
                 "cells": sum(len(gs) for gs in by_name.values())}
                for reason, by_name in sorted(unread.items())]

    guids_out = list(matched)
    result = {"count": len(guids_out), "guids": guids_out,
              "by_type": dict(Counter(types.get(g, "") for g in guids_out)),
              "candidates": len(candidates),
              "property_reads": read_count,
              **(selection_coverage_of(conn) if selection_only else coverage_of(conn))}
    if table_count:
        result["table_reads"] = table_count
    if skipped:
        result["skipped_not_available"] = skipped
    if not_read:
        result["not_read"] = not_read
    if notes:
        result["notes"] = notes
    return result


def _table_fields(conn: ArchicadConnection, groups: list[CriteriaGroup],
                  ids: dict[str, dict]) -> dict[str, str]:
    """Property name -> GetElementTable field, for the referenced properties
    the table answers: the Element ID and the layer name by their API names,
    when they resolved and no status operator tests them. {} without the
    command, which is only asked about when such a property is referenced."""
    comparisons = [c for g in groups for c in g.comparisons if c.kind == "property"]
    status_tested = {c.property for c in comparisons if c.operator in _STATUS_OPERATORS}
    referenced = {c.property for c in comparisons}
    fields = {name: field for name, field in TABLE_FIELDS.items()
              if name in referenced and name in ids and name not in status_tested}
    if not fields or not conn.tapir_command_available(ELEMENT_TABLE):
        return {}
    return fields


def _read_table(conn: ArchicadConnection, by_request: dict[frozenset[str], list[str]],
                fields: dict[str, str], cells: dict[str, dict[str, Cell]],
                ) -> tuple[list[tuple[frozenset[str], list[str]]], int]:
    """Answer the `fields` properties from GetElementTable into `cells`.

    Returns the property reads still needed, each original request regrouped by
    what its elements still lack, and how many elements were sent to the table.
    An element the table did not answer keeps its whole request. What is left of
    two requests is never merged into one read, which could pass the ceiling
    where neither did. A value is a string, as the
    official read gives these two, and an empty one is a normal cell with no
    usable value, as the official read gives an empty Element ID.
    """
    wanted = {g: names & fields.keys() for names, guids in by_request.items() for g in guids}
    wanted = {g: names for g, names in wanted.items() if names}
    if not wanted:
        return list(by_request.items()), 0
    columns = [field for name, field in fields.items()
               if any(name in names for names in wanted.values())]
    answered = fetch_table_fields(conn, list(wanted), columns)
    rest: list[tuple[frozenset[str], list[str]]] = []
    for names, guids in by_request.items():
        left_of_request: dict[frozenset[str], list[str]] = defaultdict(list)
        for g in guids:
            left = names
            row = answered.get(g)
            if row is not None:
                for name in wanted.get(g, ()):
                    cells[g][name] = Cell("normal", row[fields[name]])
                left = names - wanted.get(g, frozenset())
            if left:
                left_of_request[frozenset(left)].append(g)
        rest.extend(left_of_request.items())
    return rest, len(wanted)


def _matches(cmp: Comparison, cell: Cell, trees: dict) -> bool:
    from archicad_mcp.criteria import comparison_matches
    tree = trees.get(cmp.system) if cmp.kind == "classification" else None
    return comparison_matches(cmp, cell, tree)


def _custom_availability(conn: ArchicadConnection,
                         ids: dict[str, dict]) -> dict[str, frozenset[str]]:
    """name -> classification item GUIDs the definition is available for.

    Only definitions with a non-empty list are returned: built-ins report an
    empty list (their availability is by element type, not classification),
    and for those no cheap pre-check exists.
    """
    names = list(ids)
    response = conn.official("API.GetPropertyDefinitionAvailability",
                             {"propertyIds": [{"propertyId": ids[n]} for n in names]})
    out: dict[str, frozenset[str]] = {}
    for name, item in zip(names, response.get("propertyDefinitionAvailabilityList", [])):
        inner = item.get("propertyDefinitionAvailability", {})
        items = frozenset(x.get("classificationItemId", {}).get("guid", "")
                          for x in inner.get("availableClassifications", []))
        items -= {""}
        if items:
            out[name] = items
    return out


def _load_trees(conn: ArchicadConnection, systems: list[str]) -> dict[str, ClassificationTree | None]:
    known = conn.official("API.GetAllClassificationSystems").get("classificationSystems", [])
    by_name = {s.get("name"): s for s in known}
    out: dict[str, ClassificationTree | None] = {}
    for name in systems:
        system = by_name.get(name)
        if system is None:
            out[name] = None
            continue
        tree = conn.official("API.GetAllClassificationsInSystem",
                             {"classificationSystemId": system["classificationSystemId"]})
        out[name] = ClassificationTree(tree.get("classificationItems", []))
    return out
