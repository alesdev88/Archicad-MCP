from __future__ import annotations

import math
import os
import re
from typing import Iterable

from multiconn_archicad.errors import APIErrorBase, TapirCommandError

from archicad_mcp.connection import ArchicadConnection, ArchicadUnavailableError
from archicad_mcp.rules.types import LAYER_KEY, ElementInfo, ModelSnapshot, ValueRead, ZoneInfo
from archicad_mcp.tapir_requirements import _key, installed_version

# Verified against a live Archicad 29.0 model (2026-07-16):
#   layer name  -> ModelView_LayerName  (NOT General_LayerName, which does not exist)
#   zone number -> Zone_ZoneNumber, zone name -> Zone_ZoneName  (confirmed)
# There is no built-in "home story number" property; an element's story comes
# from Tapir GetDetailsOfElements.floorIndex instead (see _fetch_floor_indices).
BUILTIN_LAYER = "ModelView_LayerName"
BUILTIN_ZONE_NUMBER = "Zone_ZoneNumber"
BUILTIN_ZONE_NAME = "Zone_ZoneName"
# The Element ID, as create_elements and apply_favorites read and write it.
BUILTIN_ELEMENT_ID = "General_ElementID"

# Max element GUIDs per GetPropertyValuesOfElements request. Wide property
# queries against large models have crashed Archicad's API bridge inside
# GetPropertyValuesOfElementsCommand::ComposeResult (observed AC 29.0 build
# 4006); chunking caps the per-request response size to reduce that risk.
PROPERTY_FETCH_CHUNK = 500

# Hard ceiling on how many elements a single property fetch may span. The
# ComposeResult crash above is server-side and unrecoverable mid-session:
# chunking alone did NOT prevent it on a 16k-element model, because a single
# un-composable property on any element in any chunk still aborts Archicad.
# So we refuse, with an actionable error, rather than risk crashing the
# user's Archicad. Scope the query first (find_elements / rule applies_to),
# or raise the ceiling deliberately via ARCHICAD_MCP_MAX_PROPERTY_ELEMENTS.
def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    try:
        return int(raw) if raw not in (None, "") else default
    except ValueError:
        return default


MAX_PROPERTY_FETCH_ELEMENTS = _int_env("ARCHICAD_MCP_MAX_PROPERTY_ELEMENTS", 5000)

# Max element GUIDs per GetTypesOfElements request. Enumeration now spans the
# whole plan (63122 elements on a live project, vs the 16221 the official
# GetAllElements reported), and a single request that wide is the same shape of
# call that has crashed the API bridge on property reads.
TYPE_FETCH_CHUNK = 2000

# The type of an element that exists but that neither the official API nor
# Tapir can name. Tapir's own word for it: GetDetailsOfElements types a native
# MEP route "Unknown".
UNTYPED = "Unknown"

# The types, in Tapir's element type enum, of the parts that make up another
# element: a beam's or column's segments, a curtain wall's segments, frames,
# panels, junctions and accessories, a stair's treads, risers and structure, and
# a railing's rails, posts, balusters, panels, segments, nodes, ends and
# connections. Tapir's GetAllElements lists them beside the element they belong
# to; the official API answers 7203 for each.
SUB_ELEMENT_TYPES = frozenset({
    "BeamSegment", "ColumnSegment",
    "CurtainWallSegment", "CurtainWallFrame", "CurtainWallPanel", "CurtainWallJunction",
    "CurtainWallAccessory",
    "Riser", "Tread", "StairStructure",
    "RailingToprail", "RailingHandrail", "RailingRail", "RailingPost", "RailingInnerPost",
    "RailingBaluster", "RailingPanel", "RailingSegment", "RailingNode", "RailingBalusterSet",
    "RailingPattern", "RailingToprailEnd", "RailingHandrailEnd", "RailingRailEnd",
    "RailingToprailConnection", "RailingHandrailConnection", "RailingRailConnection",
    "RailingEndFinish",
})

# Per-element error codes of the official API.GetTypesOfElements (live, AC
# 29/5101, 2026-09-28). 7203 "Element not supported" means the element exists
# and the official API has no type for it; 7204 "Element not found" means it
# does not exist. Live, 7203 answered for 35902 of 63127 plan elements: every
# label, line, polyline, dimension and marker, curtain wall, stair and railing
# parts, beam and column segments, and native MEP elements.
ELEMENT_NOT_SUPPORTED = 7203

# The two refusals of API.GetPropertyValuesOfElements (live, AC 29): 7203 on a
# whole row means the element is outside the official property read, 6702 on a
# cell means the property definition is. Both are kept as notRead cells, with
# the reason, so a Tapir read can fill exactly those cells.
OFFICIAL_UNSUPPORTED_DEFINITION = 6702
OFFICIAL_UNSUPPORTED_ELEMENT = ELEMENT_NOT_SUPPORTED
# A notRead cell carries its cause beside the reason, because the remedy is true
# only where the cell is read: a write cannot take it (NOT_READ_WRITE), and a
# Tapir that was asked and did not answer cannot be the remedy (NOT_READ_TAPIR_SILENT).
NOT_READ_DEFINITION_CAUSE = "the official API does not support this property definition"
NOT_READ_ELEMENT_CAUSE = (
    "the official API reads no property of this element (2D and annotation "
    "elements, and sub-elements such as stair treads and curtain wall panels, "
    "are outside it)")
NOT_READ_DEFINITION = NOT_READ_DEFINITION_CAUSE + "; Tapir 2.0.0 or newer reads it"
NOT_READ_ELEMENT = NOT_READ_ELEMENT_CAUSE + "; Tapir 2.0.0 or newer reads them"
NOT_READ_TAPIR_SILENT = "; Tapir did not answer it either"
NOT_READ_WRITE = "; property writes go through the official API, so it cannot be written"

# The Tapir read that fills those notRead cells (see _fill_from_tapir). The
# gate is on useSIUnits, which Tapir's GetPropertyValuesOfElements takes since
# 2.0.0; includeAvailability is older.
TAPIR_VALUE_FALLBACK_SINCE = (2, 0, 0)
# Tapir 2.0.1 answers the official PropertyValueDetails shape directly.
TYPED_VALUES = "GetTypedPropertyValuesOfElements"
NOT_READ_UNKNOWN_ID = "the property id is not among the project's definitions"
NOT_READ_TAPIR_ELEMENT = "Tapir could not read this element either: "

# What an enumeration actually covered. Only Tapir sees the whole plan; the
# official API.GetAllElements returns model elements only, so every 2D /
# annotation / viewpoint type is missing from it. Measured live on AC 29.0/4006:
# official 16221 elements vs Tapir 63122 (26%). Tools say which one they got,
# because a bare count that silently omits three quarters of the project reads
# as a verified total.
COVERAGE_FULL = "whole-plan"
COVERAGE_PARTIAL = "model-elements-only"
COVERAGE_PARTIAL_NOTE = (
    "Without the Tapir add-on only model elements are visible: markers, labels, "
    "dimensions, section lines and other 2D elements are NOT counted. Install "
    "Tapir for whole-plan coverage.")


def coverage_of(conn: ArchicadConnection) -> dict:
    """The coverage marker to merge into any whole-model result."""
    if conn.tapir_available():
        return {"coverage": COVERAGE_FULL}
    return {"coverage": COVERAGE_PARTIAL, "coverage_note": COVERAGE_PARTIAL_NOTE}


# The official API.GetSelectedElements drops every selected element whose type
# the official JSON API does not support. Live on AC 29/5101 (2026-09-28): a
# selected native MEP duct route read back as [] while Tapir returned it, and
# API.GetTypesOfElements answered 7203 "Element not supported" for its GUID.
SELECTION_PARTIAL_NOTE = (
    "Read through the official API, which leaves out selected elements of types "
    "it does not support: markers, labels, dimensions and other 2D elements, and "
    "native MEP routes, segments and nodes. An empty list is not proof that "
    "nothing is selected. Install or update the Tapir add-on to see every "
    "selected element.")


def _tapir_reads_selection(conn: ArchicadConnection) -> bool:
    return conn.tapir_command_available("GetSelectedElements")


def selection_coverage_of(conn: ArchicadConnection) -> dict:
    """The coverage marker for a result built on get_selected_element_ids()."""
    if _tapir_reads_selection(conn):
        return {"coverage": COVERAGE_FULL}
    from archicad_mcp.tapir_install.hint import install_hint
    note = SELECTION_PARTIAL_NOTE
    if not conn.tapir_available():
        note += " " + install_hint(conn.archicad_version())
    return {"coverage": COVERAGE_PARTIAL, "coverage_note": note}


class PropertyFetchTooWideError(ArchicadUnavailableError):
    """Raised before a property fetch that could crash Archicad's API bridge."""


_PROPERTY_GUID = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _property_name_payload(name: str) -> dict:
    """User-defined properties are addressed 'Group/Name'; everything else BuiltIn."""
    if "/" in name:
        group, prop = name.split("/", 1)
        return {"type": "UserDefined", "localizedName": [group, prop]}
    return {"type": "BuiltIn", "nonLocalizedName": name}


def resolve_property_ids(conn: ArchicadConnection, names: Iterable[str]) -> dict[str, dict]:
    """name -> propertyId. A name may also be a property GUID, which needs no
    lookup: Tapir lists ~1000 built-in definitions (live count on AC 29) that
    have no official non-localized name, and the GUID is the only address
    search_definitions can hand out for those."""
    names = list(names)
    if not names:
        return {}
    out: dict[str, dict] = {}
    to_resolve = []
    for n in names:
        if _PROPERTY_GUID.match(n):
            out[n] = {"guid": n}
        else:
            to_resolve.append(n)
    if to_resolve:
        payload = [_property_name_payload(n) for n in to_resolve]
        response = conn.official("API.GetPropertyIds", {"properties": payload})
        for name, item in zip(to_resolve, response.get("properties", [])):
            if "propertyId" in item:
                out[name] = item["propertyId"]
    return out


def _guids_of(response: dict) -> list[str]:
    return [e["elementId"]["guid"] for e in response.get("elements", [])]


def get_all_element_ids(conn: ArchicadConnection) -> list[str]:
    """Every element on the plan, 2D and annotation included.

    Tapir's GetAllElements returns the whole plan; the official
    API.GetAllElements returns model elements only (see COVERAGE_PARTIAL_NOTE).
    Falls back to the official command when Tapir is absent -- callers pair the
    result with coverage_of() so a partial enumeration is never reported as a
    project total.
    """
    if conn.tapir_available():
        return _guids_of(conn.tapir("GetAllElements"))
    return _guids_of(conn.official("API.GetAllElements"))


def get_element_ids_of_type(conn: ArchicadConnection, element_type: str) -> list[str]:
    """GUIDs of one element type, without a types sweep over the whole plan.

    Tapir filters server-side, so this costs one request instead of enumerating
    every element and reading its type back (16k+ reads to answer "how many
    walls"). Without Tapir there is no such command, so the client-side filter
    remains -- over model elements only. Tapir also refuses to filter by
    UNTYPED (live: "Invalid elementType 'Unknown'"), so that one is matched
    against the types read back, over the whole plan.
    """
    if conn.tapir_available() and element_type != UNTYPED:
        return _guids_of(conn.tapir("GetElementsByType", {"elementType": element_type}))
    guids = get_all_element_ids(conn)
    types = _fetch_types(conn, guids) if guids else {}
    return [g for g in guids if types.get(g) == element_type]


def owned_objects(conn: ArchicadConnection, object_guids: list[str]) -> set[str]:
    """Those of `object_guids` (typed Object) that are parts of another element.

    Live 23.10.2026 (AC 29, Tapir 1.7.2, Test.pln): Tapir's GetAllElements listed 70
    GDL parts owned by one stair (its grid, break marks, ...); the official API typed
    them Object, and GetElementsByType Object left every one of them out. So an
    Object the type listing leaves out is a part. None without Tapir, which is the
    only source of such parts, or when the listing fails.
    """
    if not object_guids or not conn.tapir_available():
        return set()
    try:
        placed = {g.upper() for g in get_element_ids_of_type(conn, "Object")}
    except APIErrorBase:
        return set()
    return {g for g in object_guids if g.upper() not in placed}


def get_selected_element_ids(conn: ArchicadConnection) -> list[str]:
    """The current selection. Official GetSelectedElements returns [] for a
    selected marker (a CutPlane, say) or a native MEP route; Tapir's returns
    both. Callers pair the result with selection_coverage_of()."""
    if _tapir_reads_selection(conn):
        return _guids_of(conn.tapir("GetSelectedElements"))
    return _guids_of(conn.official("API.GetSelectedElements"))


def element_payload(guids: list[str]) -> list[dict]:
    return [{"elementId": {"guid": g}} for g in guids]


def _fetch_types(conn, guids: list[str]) -> dict[str, str]:
    """guid -> element type for every GUID that exists; a missing GUID is left out.

    The official read answers one item per requested element, in request order:
    {"typeOfElement": {...}} or {"error": {"code", "message"}}. It names model
    elements only (see ELEMENT_NOT_SUPPORTED); the rest exist and are typed by
    Tapir instead. Asking Tapir only for those costs 3.2 s on a 63k-element
    plan, against 8.3 s for typing the whole plan through Tapir. Chunked: see
    TYPE_FETCH_CHUNK.
    """
    out: dict[str, str] = {}
    unsupported: list[str] = []
    for start in range(0, len(guids), TYPE_FETCH_CHUNK):
        chunk = guids[start:start + TYPE_FETCH_CHUNK]
        response = conn.official("API.GetTypesOfElements",
                                 {"elements": element_payload(chunk)})
        for guid, item in zip(chunk, response.get("typesOfElements", [])):
            if "typeOfElement" in item:
                out[guid] = item["typeOfElement"].get("elementType") or UNTYPED
            elif item.get("error", {}).get("code") == ELEMENT_NOT_SUPPORTED:
                unsupported.append(guid)
    out.update(_fetch_tapir_types(conn, unsupported))
    return out


def _fetch_tapir_types(conn, guids: list[str]) -> dict[str, str]:
    """Tapir's type for elements the official API cannot type, UNTYPED where
    Tapir has none (a native MEP element, or no usable Tapir)."""
    out = {g: UNTYPED for g in guids}
    if not guids or not conn.tapir_command_available("GetDetailsOfElements"):
        return out
    for start in range(0, len(guids), TYPE_FETCH_CHUNK):
        chunk = guids[start:start + TYPE_FETCH_CHUNK]
        try:
            # `fields` (Tapir 1.5.7+) skips everything but the type; without it
            # every element's 2D drawing is regenerated. If a Tapir older than
            # that refuses the call, the elements keep UNTYPED.
            response = conn.tapir("GetDetailsOfElements",
                                  {"elements": element_payload(chunk), "fields": ["type"]})
        except TapirCommandError:
            continue
        for guid, item in zip(chunk, response.get("detailsOfElements", [])):
            if isinstance(item, dict) and item.get("type"):
                out[guid] = item["type"]
    return out


# Tapir's GetPropertyValuesOfElements answers every value as text.
TAPIR_UNDEFINED_TEXT = "<Undefined>"
TAPIR_LIST_SEPARATOR = "; "

_TAPIR_REAL = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_TAPIR_INTEGER = re.compile(r"[+-]?\d+")
_TAPIR_MEASURE_TYPES = {"Length": "length", "Area": "area", "Volume": "volume", "Angle": "angle"}


def _tapir_item(text: str, value_type: str, measure: str):
    """One item of Tapir's text as (parsed, value); parsed is False when it does not parse."""
    if value_type == "Real":
        if not _TAPIR_REAL.fullmatch(text):
            return False, None
        number = float(text)
        if not math.isfinite(number):
            return False, None
        return True, math.radians(number) if measure == "Angle" else number
    if value_type == "Integer":
        if not _TAPIR_INTEGER.fullmatch(text):
            return False, None
        return True, int(text)
    if value_type == "Boolean":
        if text in ("True", "False"):
            return True, text == "True"
        return False, None
    return True, text


def tapir_cell(raw: dict, definition: dict) -> dict:
    """Turn one item of Tapir's propertyValues into a typed cell. It never raises
    on the text. It assumes `raw`, and `raw["propertyValue"]` where present, are
    dicts; its one caller, _fill_from_tapir, guards both."""
    if "error" in raw or "propertyValue" not in raw:
        status = "notEvaluated" if raw.get("isAvailable", False) else "notAvailable"
        return {"status": status, "via": "tapir"}
    text = raw["propertyValue"].get("value")
    if not isinstance(text, str):
        return {"status": "notAvailable", "via": "tapir"}
    if text == TAPIR_UNDEFINED_TEXT:
        return {"status": "userUndefined", "via": "tapir"}

    value_type = definition.get("propertyValueType")
    collection = definition.get("propertyCollectionType")
    measure = definition.get("propertyMeasureType")
    if value_type not in ("Real", "Integer", "Boolean", "String", "Guid"):
        value_type = "String"
    is_list = collection in ("List", "MultipleChoiceEnumeration")

    if value_type == "Real":
        base = _TAPIR_MEASURE_TYPES.get(measure, "number")
    else:
        base = {"Integer": "integer", "Boolean": "boolean"}.get(value_type, "string")

    texts = ([] if text == "" else text.split(TAPIR_LIST_SEPARATOR)) if is_list else [text]
    values = []
    for item in texts:
        parsed, value = _tapir_item(item, value_type, measure)
        if not parsed:
            return {"status": "normal", "type": "string", "value": text,
                    "unparsed": True, "via": "tapir"}
        values.append(value)
    if not is_list:
        return {"status": "normal", "type": base, "value": values[0], "via": "tapir"}
    cell_type = "multiEnum" if collection == "MultipleChoiceEnumeration" else base + "List"
    return {"status": "normal", "type": cell_type, "value": values, "via": "tapir"}


def _typed_cell(raw: object) -> dict | None:
    """The cell for one item of Tapir's typed answer, or None when it is not
    usable (the gap is then left for _mark_silent)."""
    if not isinstance(raw, dict):
        return None
    if "error" in raw:
        return {"status": "notEvaluated", "via": "tapir"}
    detail = raw.get("propertyValue")
    if not isinstance(detail, dict) or not isinstance(detail.get("status"), str):
        return None
    if detail["status"] == "normal" and not (
            isinstance(detail.get("type"), str) and "value" in detail):
        return None
    return {**detail, "via": "tapir"}


def _error_code(item: dict) -> int | None:
    return (item.get("error") or {}).get("code")


def _not_read(reason: str, cause: str | None = None) -> dict:
    cell = {"status": "notRead", "reason": reason}
    if cause is not None:
        cell["cause"] = cause
    return cell


def _is_not_read(cell: dict) -> bool:
    return cell.get("status") == "notRead"


# What _tapir_definitions answers when it has no definitions to give.
_GATE_CLOSED = "gate closed"
_DEFINITIONS_UNREAD = "definitions unread"


def _tapir_definitions(conn) -> dict[str, dict] | str:
    """Lower-cased property GUID -> Tapir's definition. _GATE_CLOSED when the
    fallback may not run (no Tapir, one older than TAPIR_VALUE_FALLBACK_SINCE);
    _DEFINITIONS_UNREAD when GetAllProperties fails or lists none."""
    if not conn.tapir_available():
        return _GATE_CLOSED
    if _key(installed_version(conn) or "") < TAPIR_VALUE_FALLBACK_SINCE:
        return _GATE_CLOSED
    try:
        response = conn.tapir("GetAllProperties")
    except APIErrorBase:
        return _DEFINITIONS_UNREAD
    out: dict[str, dict] = {}
    for definition in response.get("properties") or []:
        if not isinstance(definition, dict):
            continue
        guid = (definition.get("propertyId") or {}).get("guid")
        if isinstance(guid, str):
            out[guid.lower()] = definition
    return out or _DEFINITIONS_UNREAD


def _mark_silent(out: dict[str, dict[str, dict]], gaps: dict[str, list[str]]) -> None:
    """Tapir was asked and gave no value: an official refusal still unread now
    says so, rather than offer Tapir 2.0.0 as the remedy."""
    for guid, gap in gaps.items():
        for name in gap:
            cell = out[guid][name]
            if _is_not_read(cell) and "cause" in cell:
                out[guid][name] = _not_read(cell["cause"] + NOT_READ_TAPIR_SILENT, cell["cause"])


def _fill_from_tapir(conn, chunk: list[str], out: dict[str, dict[str, dict]],
                     names: list[str], ids: dict[str, dict],
                     definitions: dict[str, dict] | str | None,
                     report: dict | None) -> dict[str, dict] | str | None:
    """Fill this chunk's notRead cells from Tapir.

    With Tapir 2.0.1's GetTypedPropertyValuesOfElements, every property that is
    not Guid-valued is read typed (the official shape, taken as it comes); the
    rest, and all of them without that command, go through one text
    GetPropertyValuesOfElements parsed by tapir_cell. Each call sends only the
    elements with a gap on one of its properties, and only those properties.

    `definitions` is None until a chunk first has a gap; then the gate and
    GetAllProperties are asked once, and the result (see _tapir_definitions)
    is returned for the following chunks. A gap whose id is not among the
    definitions is marked NOT_READ_UNKNOWN_ID and never sent, because one
    unknown id fails every element of a Tapir call (the typed command too:
    live 01.12.2026, Tapir 2.0.2, it answered the element's row with an
    error, not one error item). Only elements with a gap
    on a sendable property, and only properties with such a gap, are sent
    (see above).
    A cell the official read answered is never replaced. With the gate
    closed a gap keeps its reason. With it open, a gap Tapir gave no value
    for (the definitions or the value call failed, or the answer was short
    or malformed) says Tapir did not answer it either; a row Tapir refused
    names Tapir's message.
    """
    gaps = {guid: [n for n in names if _is_not_read(out[guid].get(n, {}))]
            for guid in chunk if guid in out}
    gaps = {guid: gap for guid, gap in gaps.items() if gap}
    if not gaps:
        return definitions
    if definitions is None:
        definitions = _tapir_definitions(conn)
    if definitions == _GATE_CLOSED:
        return definitions
    if definitions == _DEFINITIONS_UNREAD:
        _mark_silent(out, gaps)
        return definitions

    def definition_of(name: str) -> dict | None:
        guid = ids[name].get("guid")
        return definitions.get(guid.lower()) if isinstance(guid, str) else None

    for guid, gap in gaps.items():
        for name in gap:
            if definition_of(name) is None:
                out[guid][name] = _not_read(NOT_READ_UNKNOWN_ID)
    gaps = {guid: [n for n in gap if definition_of(n) is not None] for guid, gap in gaps.items()}
    gaps = {guid: gap for guid, gap in gaps.items() if gap}
    if not gaps:
        return definitions
    typed_ok = conn.tapir_command_available(TYPED_VALUES)
    typed_names, text_names = [], []
    for name in names:
        if not any(name in gap for gap in gaps.values()):
            continue
        is_guid = definition_of(name).get("propertyValueType") == "Guid"
        (text_names if is_guid or not typed_ok else typed_names).append(name)

    def elements_with_gap(call_names: list[str]) -> list[str]:
        return [g for g, gap in gaps.items() if any(n in gap for n in call_names)]

    def read(command: str, call_names: list[str], extra: dict, cell_of) -> None:
        """One Tapir call for `call_names`; fills those names' gaps."""
        if not call_names:
            return
        elements = elements_with_gap(call_names)
        try:
            response = conn.tapir(command, {
                "elements": element_payload(elements),
                "properties": [{"propertyId": ids[n]} for n in call_names],
                **extra,
            })
        except APIErrorBase:
            return
        rows = response.get("propertyValuesForElements")
        for guid, row in zip(elements, rows if isinstance(rows, list) else []):
            if not isinstance(row, dict):
                continue
            cells = out[guid]
            error = row.get("error")
            if isinstance(error, dict):
                reason = NOT_READ_TAPIR_ELEMENT + str(error.get("message") or "")
                for name in call_names:
                    if name in gaps[guid]:
                        cells[name] = _not_read(reason)
                continue
            items = row.get("propertyValues")
            for name, item in zip(call_names, items if isinstance(items, list) else []):
                if name not in gaps[guid] or not isinstance(item, dict):
                    continue
                cell = cell_of(name, item)
                if cell is not None:
                    cells[name] = cell

    def text_cell(name: str, item: dict) -> dict | None:
        if "error" not in item and not isinstance(item.get("propertyValue", {}), dict):
            return None
        return tapir_cell(item, definition_of(name))

    if report is not None:
        report["tapir_elements"] += len(set(elements_with_gap(typed_names))
                                        | set(elements_with_gap(text_names)))
    # The typed call takes no includeAvailability or useSIUnits: it answers
    # values in SI units, with options as EnumValueId.
    read(TYPED_VALUES, typed_names, {}, lambda name, item: _typed_cell(item))
    read("GetPropertyValuesOfElements", text_names,
         {"includeAvailability": True, "useSIUnits": True}, text_cell)
    _mark_silent(out, gaps)
    return definitions


def check_property_ceiling(count: int) -> None:
    """Refuse a property read across more than MAX_PROPERTY_FETCH_ELEMENTS elements."""
    if count > MAX_PROPERTY_FETCH_ELEMENTS:
        raise PropertyFetchTooWideError(
            f"Refusing to read properties across {count} elements "
            f"(limit {MAX_PROPERTY_FETCH_ELEMENTS}). Wide property queries have "
            "crashed Archicad's API on large models. Scope the query first "
            "(find_elements by element type, story or classification, or a rule's "
            "applies_to), or "
            "raise ARCHICAD_MCP_MAX_PROPERTY_ELEMENTS if you accept the risk.")


def fetch_property_cells(conn, guids: list[str], names: list[str], *,
                         tapir_fallback: bool = False,
                         report: dict | None = None) -> dict[str, dict[str, dict]]:
    """guid -> {property name -> the raw propertyValue dict (or {})}.

    A cell the official read refused (an unsupported element or definition) is
    {"status": "notRead", "reason": ..., "cause": ...}: the cause alone, and the
    reason, which adds what is true where it is read. Any other failure stays {}.

    With `tapir_fallback`, and a Tapir of TAPIR_VALUE_FALLBACK_SINCE or newer,
    the notRead cells of each chunk are filled from Tapir (see
    _fill_from_tapir); those cells carry "via": "tapir". When `report` is
    given, report["tapir_elements"] counts the elements sent to Tapir.

    The raw cell carries `type` ("string", "singleEnum", …) and `status`
    ("normal", "userUndefined", …) alongside `value`. Writers need the type,
    because API.SetPropertyValuesOfElements requires a fully-typed value.

    Requests are chunked into PROPERTY_FETCH_CHUNK-sized element batches to cap
    the per-request response size (a wide query on a large model can crash the
    Archicad API bridge); the per-chunk results are merged. If the element set
    exceeds MAX_PROPERTY_FETCH_ELEMENTS this refuses rather than risk a crash.
    """
    if report is not None:
        report["tapir_elements"] = 0
    if not guids or not names:
        return {g: {} for g in guids}
    check_property_ceiling(len(guids))
    ids = resolve_property_ids(conn, names)
    resolved = [n for n in names if n in ids]
    property_payload = [{"propertyId": ids[n]} for n in resolved]
    out: dict[str, dict[str, object]] = {}
    definitions: dict[str, dict] | str | None = None
    for start in range(0, len(guids), PROPERTY_FETCH_CHUNK):
        chunk = guids[start:start + PROPERTY_FETCH_CHUNK]
        response = conn.official("API.GetPropertyValuesOfElements", {
            "elements": element_payload(chunk),
            "properties": property_payload,
        })
        rows = response.get("propertyValuesForElements", [])
        for guid, row in zip(chunk, rows):
            cells: dict[str, dict] = {}
            if _error_code(row) == OFFICIAL_UNSUPPORTED_ELEMENT:
                for name in resolved:
                    cells[name] = _not_read(NOT_READ_ELEMENT, NOT_READ_ELEMENT_CAUSE)
            for name, cell in zip(resolved, row.get("propertyValues", [])):
                if _error_code(cell) == OFFICIAL_UNSUPPORTED_DEFINITION:
                    cells[name] = _not_read(NOT_READ_DEFINITION, NOT_READ_DEFINITION_CAUSE)
                else:
                    cells[name] = cell.get("propertyValue") or {}
            for name in names:
                cells.setdefault(name, {})
            out[guid] = cells
        if tapir_fallback:
            definitions = _fill_from_tapir(conn, chunk, out, resolved, ids, definitions, report)
    return out


def fetch_property_values(conn, guids: list[str], names: list[str], *,
                          tapir_fallback: bool = False) -> dict[str, dict[str, object]]:
    """guid -> {property name -> value or None}. Thin view over the raw cells."""
    cells = fetch_property_cells(conn, guids, names, tapir_fallback=tapir_fallback)
    return {guid: {name: cell.get("value") for name, cell in per_name.items()}
            for guid, per_name in cells.items()}


# Tapir 2.2.0's GetElementTable answers chosen columns of the given elements as
# one row of strings per element (its GUID first), a page at a time: `limit`
# rows (at most 5000) from `offset`, with nextOffset only when more follow. Its
# field columns ElementID and Layer stand for these two built-in properties; a
# value is empty when the element has none or the property is not available
# for it. Its propertyId columns are property reads and are not used here.
ELEMENT_TABLE = "GetElementTable"
TABLE_FIELDS = {BUILTIN_ELEMENT_ID: "ElementID", BUILTIN_LAYER: "Layer"}


def fetch_table_fields(conn, guids: list[str], fields: list[str]) -> dict[str, dict[str, str]]:
    """guid -> {field -> its string}, from GetElementTable, for the elements it
    answered. The caller checks conn.tapir_command_available(ELEMENT_TABLE).

    One call per PROPERTY_FETCH_CHUNK elements, paged with offset and
    nextOffset. Rows are matched by GUID without case (Tapir answers them upper
    case). A refused call, an answer whose header is not the one asked for, and
    a row that is short or holds a non-string leave their elements out of the
    result, for the caller to read some other way.
    """
    out: dict[str, dict[str, str]] = {}
    columns = [{"field": f} for f in fields]
    header = ["guid", *fields]
    for start in range(0, len(guids), PROPERTY_FETCH_CHUNK):
        chunk = guids[start:start + PROPERTY_FETCH_CHUNK]
        spelled = {g.upper(): g for g in chunk}
        offset = 0
        while True:
            try:
                response = conn.tapir(ELEMENT_TABLE, {
                    "columns": columns, "elements": element_payload(chunk),
                    "offset": offset, "limit": len(chunk)})
            except APIErrorBase:
                break
            if not isinstance(response, dict) or response.get("columns", header) != header:
                break
            rows = response.get("rows")
            if not isinstance(rows, list):
                break
            for row in rows:
                if not (isinstance(row, list) and len(row) == len(header)
                        and all(isinstance(v, str) for v in row)):
                    continue
                guid = spelled.get(row[0].upper())
                if guid is not None:
                    out[guid] = dict(zip(fields, row[1:]))
            # Given elements, the table has at most one row per element, so a
            # nextOffset at or past the chunk's end, or not past this page's
            # offset, cannot lead to more rows.
            following = response.get("nextOffset")
            if (not isinstance(following, int) or isinstance(following, bool)
                    or following <= offset or following >= len(chunk)):
                break
            offset = following
    return out


def _fetch_classifications(conn, guids: list[str]) -> dict[str, dict[str, str | None]]:
    systems = conn.official("API.GetAllClassificationSystems").get("classificationSystems", [])
    system_names = {s["classificationSystemId"]["guid"]: s["name"] for s in systems}
    system_payload = [{"classificationSystemId": {"guid": g}} for g in system_names]
    out: dict[str, dict[str, str | None]] = {}
    for start in range(0, len(guids), PROPERTY_FETCH_CHUNK):
        chunk = guids[start:start + PROPERTY_FETCH_CHUNK]
        response = conn.official("API.GetClassificationsOfElements", {
            "elements": element_payload(chunk),
            "classificationSystemIds": system_payload,
        })
        for guid, row in zip(chunk, response.get("elementClassifications", [])):
            per_system: dict[str, str | None] = {}
            for item in row.get("classificationIds", []):
                cid = item.get("classificationId", {})
                system_guid = cid.get("classificationSystemId", {}).get("guid")
                name = system_names.get(system_guid, system_guid or "?")
                # Live shape (AC 29, 2026-09-03): the item sits under
                # "classificationItemId" and is absent when the element is
                # unclassified in that system. The key used to be read as
                # "classificationId", which never exists here, so every element
                # looked unclassified.
                inner = cid.get("classificationItemId")
                per_system[name] = inner.get("guid") if inner else None
            out[guid] = per_system
    return out


def _fetch_layer_names(conn) -> tuple[str, ...]:
    ids = conn.official("API.GetAttributesByType", {"attributeType": "Layer"})
    attribute_ids = ids.get("attributeIds", [])
    if not attribute_ids:
        return ()
    response = conn.official("API.GetLayerAttributes", {"attributeIds": attribute_ids})
    return tuple(a["layerAttribute"]["name"] for a in response.get("attributes", []))


def parse_ifc_response(chunk: list[str], response: dict) -> dict[str, dict[str, str] | str]:
    """guid -> {"Pset.Name": text}, or the error message for an error entry.

    Tapir answers elementIFCProperties[i].ifcProperties, one entry per
    requested element in request order (1.5.1 to 1.7.1 source; live on
    MCP-Test 19.10.2026). This used to read elements[i].properties, which
    Tapir never answers, so every element read as having no IFC properties
    and every ifc-property-required rule failed every element. Matched by
    position: Tapir answers GUIDs uppercase.
    """
    out: dict[str, dict[str, str] | str] = {}
    for guid, item in zip(chunk, response.get("elementIFCProperties", [])):
        if not isinstance(item, dict) or "error" in item:
            error = item.get("error", {}) if isinstance(item, dict) else {}
            out[guid] = error.get("message") or "Archicad did not read it"
            continue
        out[guid] = {f"{p.get('propertySetName')}.{p.get('name')}": p.get("value")
                     for p in item.get("ifcProperties", [])}
    return out


def _fetch_ifc(conn, guids: list[str]) -> dict[str, dict[str, object]] | None:
    # Tapir may be installed but predate the IFC commands (1.4.0 has no
    # GetIFCPropertiesOfElements), so ask before calling and let IFC rules skip
    # instead of erroring the whole snapshot with a 4010.
    if not conn.tapir_command_available("GetIFCPropertiesOfElements"):
        return None
    out: dict[str, dict[str, object]] = {}
    for start in range(0, len(guids), PROPERTY_FETCH_CHUNK):
        chunk = guids[start:start + PROPERTY_FETCH_CHUNK]
        try:
            response = conn.tapir("GetIFCPropertiesOfElements",
                                  {"elements": element_payload(chunk)})
        except (ArchicadUnavailableError, APIErrorBase):
            return None
        for guid, props in parse_ifc_response(chunk, response).items():
            out[guid] = props if isinstance(props, dict) else {}
    return out


# Tapir #917: FilterElements keeps the elements of the given stories (floorIndices).
FLOOR_FILTER_TAPIR = (1, 7, 3)
FLOOR_FILTER_CHUNK = 2000


def _floor_indices_by_filter(conn, guids: list[str]) -> dict[str, int | None] | None:
    """guid -> home-story index from one FilterElements per story and chunk, which
    reads no details; None when this Tapir cannot (before 1.7.3) or the read fails."""
    version = installed_version(conn)
    if version is None or _key(version) < FLOOR_FILTER_TAPIR:
        return None
    out: dict[str, int | None] = dict.fromkeys(guids)
    spelled = {g.upper(): g for g in guids}
    try:
        stories = [int(s["index"]) for s in conn.tapir("GetStories").get("stories", [])]
        for index in stories:
            for start in range(0, len(guids), FLOOR_FILTER_CHUNK):
                chunk = guids[start:start + FLOOR_FILTER_CHUNK]
                response = conn.tapir("FilterElements", {"elements": element_payload(chunk),
                                                         "floorIndices": [index]})
                for e in response.get("elements", []):
                    guid = spelled.get(e["elementId"]["guid"].upper())
                    if guid is not None:
                        out[guid] = index
    except (APIErrorBase, ArchicadUnavailableError, KeyError, TypeError, ValueError):
        return None
    return out


def _fetch_floor_indices(conn, guids: list[str]) -> dict[str, int | None]:
    """guid -> home-story (floor) index, via Tapir GetDetailsOfElements.

    Archicad exposes no built-in story-number property; floorIndex on the
    element detail is the reliable source. From Tapir 1.7.3 FilterElements by
    story gives it without a details read, so without the read ceiling.
    Returns {} if Tapir is unavailable.
    """
    if not guids or not conn.tapir_available():
        return {}
    by_filter = _floor_indices_by_filter(conn, guids)
    if by_filter is not None:
        return by_filter
    if len(guids) > MAX_PROPERTY_FETCH_ELEMENTS:
        raise PropertyFetchTooWideError(
            f"Refusing to read element details across {len(guids)} elements "
            f"(limit {MAX_PROPERTY_FETCH_ELEMENTS}). Scope the query first, or "
            "raise ARCHICAD_MCP_MAX_PROPERTY_ELEMENTS if you accept the risk.")
    out: dict[str, int | None] = {}
    for start in range(0, len(guids), PROPERTY_FETCH_CHUNK):
        chunk = guids[start:start + PROPERTY_FETCH_CHUNK]
        try:
            response = conn.tapir("GetDetailsOfElements", {"elements": element_payload(chunk)})
        except ArchicadUnavailableError:
            return {}
        for guid, item in zip(chunk, response.get("detailsOfElements", [])):
            out[guid] = item.get("floorIndex") if isinstance(item, dict) else None
    return out


def _with_element_read(needs: frozenset[str], property_names: frozenset[str],
                       element_types: frozenset[str] | None, queries: list):
    """needs, property_names and element_types widened to read the property of each
    ValueQuery in `queries` element by element, over the query's element type (every
    type for None) on top of what the other rules read."""
    types = {q.element_type for q in queries}
    if None in types:
        scope = None
    elif "elements" not in needs:
        # No other rule reads elements, so element_types narrows nothing yet.
        scope = frozenset(types)
    else:
        scope = None if element_types is None else element_types | types
    return (needs | {"elements", "properties"},
            property_names | {q.property for q in queries}, scope)


def build_snapshot(conn: ArchicadConnection, needs: frozenset[str],
                   property_names: frozenset[str] = frozenset(),
                   element_types: frozenset[str] | None = None,
                   collision_queries: frozenset = frozenset(),
                   ifc_story_types: frozenset[str] = frozenset(),
                   value_queries: frozenset = frozenset()) -> ModelSnapshot:
    """Build a ModelSnapshot fetching only what `needs` demands.

    When `element_types` is given, the per-element data (types, properties,
    classifications, story, ifc) is fetched only for elements of those types.
    The extractor still lists all element ids and their types once (cheap), then
    narrows before the expensive/crash-prone property sweep. `None` means no
    narrowing (fetch every element). Zones and the layer name list are
    independent of this filter. `collision_queries` (core.collisions
    CollisionQuery) are answered when `needs` has "collisions", once each.
    `ifc_story_types` are the types whose IFC story "ifc_structure" reads.
    `value_queries` (rules.types ValueQuery) are answered first, when `needs` has
    "value_summary", by GetPropertyValueSummary; a query it cannot answer adds its
    property and element type to the element read, for its rule to judge.
    """
    value_reads = None
    if "value_summary" in needs:
        # Imported here: core.value_summary imports this module.
        from archicad_mcp.core.value_summary import read_value_summary
        value_reads = {q: read_value_summary(conn, q) for q in sorted(value_queries, key=repr)}
        unanswered = [q for q, read in value_reads.items() if not isinstance(read, ValueRead)]
        if unanswered:
            needs, property_names, element_types = _with_element_read(
                needs, frozenset(property_names), element_types, unanswered)

    elements: tuple[ElementInfo, ...] = ()
    layers: tuple[str, ...] = ()
    zones: tuple[ZoneInfo, ...] = ()
    ifc: dict[str, dict[str, object]] | None = None

    want_elements = bool(needs & {"elements", "properties", "classifications", "ifc", "zones"})
    all_guids = get_all_element_ids(conn) if want_elements else []
    types = _fetch_types(conn, all_guids) if all_guids else {}

    if element_types is None:
        guids = all_guids
    else:
        guids = [g for g in all_guids if types.get(g) in element_types]

    if "elements" in needs and guids:
        prop_names = set(property_names)
        if needs & {"properties", "layers"}:
            prop_names |= {BUILTIN_LAYER}
        cells = (fetch_property_cells(conn, guids, sorted(prop_names), tapir_fallback=True)
                 if "properties" in needs or "layers" in needs else {g: {} for g in guids})
        values = {g: {name: cell.get("value") for name, cell in per_name.items()}
                  for g, per_name in cells.items()}
        unread = {g: {(LAYER_KEY if name == BUILTIN_LAYER else name): cell.get("reason")
                      for name, cell in per_name.items() if cell.get("status") == "notRead"}
                  for g, per_name in cells.items()}
        classif = (_fetch_classifications(conn, guids)
                   if "classifications" in needs else {g: {} for g in guids})
        floors = _fetch_floor_indices(conn, guids) if "story" in needs else {}
        elements = tuple(
            ElementInfo(
                guid=g,
                element_type=types.get(g, ""),
                layer=values.get(g, {}).get(BUILTIN_LAYER),
                story=floors.get(g),
                classifications=classif.get(g, {}),
                properties={k: v for k, v in values.get(g, {}).items()
                            if k != BUILTIN_LAYER},
                not_read=unread.get(g, {}),
            )
            for g in guids
        )

    if "layers" in needs:
        layers = _fetch_layer_names(conn)

    if "zones" in needs:
        # Zones are found across ALL elements, independent of element_types
        # (which scopes the element-property sweep, not zone discovery).
        zone_guids = [g for g in all_guids if types.get(g) == "Zone"]
        zone_values = fetch_property_values(
            conn, zone_guids, [BUILTIN_ZONE_NUMBER, BUILTIN_ZONE_NAME])
        zones = tuple(
            ZoneInfo(guid=g,
                     number=zone_values.get(g, {}).get(BUILTIN_ZONE_NUMBER),
                     name=zone_values.get(g, {}).get(BUILTIN_ZONE_NAME))
            for g in zone_guids
        )

    if "ifc" in needs:
        ifc = _fetch_ifc(conn, guids)

    collisions = None
    if "collisions" in needs and collision_queries \
            and conn.tapir_command_available("GetCollisions"):
        # Imported here: core.collisions imports this module.
        from archicad_mcp.core.collisions import answer
        collisions = {}
        for query in collision_queries:
            try:
                collisions[query] = tuple(answer(conn, query))
            except (APIErrorBase, ArchicadUnavailableError) as exc:
                # One refused query skips its rule, not the whole audit.
                message = getattr(exc, "message", None) or str(exc)
                collisions[query] = f"Archicad refused the check ({message})"

    missing_parts = ifc_structure = None
    if needs & {"library_parts", "ifc_structure"}:
        # Imported here: core.qa_reads imports this module.
        from archicad_mcp.core.qa_reads import read_ifc_structure, read_missing_parts
        if "library_parts" in needs:
            missing_parts = read_missing_parts(conn)
        if "ifc_structure" in needs:
            ifc_structure = read_ifc_structure(conn, ifc_story_types)

    return ModelSnapshot(elements=elements, layers=layers, zones=zones, ifc_properties=ifc,
                         collisions=collisions, missing_parts=missing_parts,
                         ifc_structure=ifc_structure, value_reads=value_reads)
