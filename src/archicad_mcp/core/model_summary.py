"""get_model_summary: how many elements the model holds, by type, and on request by
layer, story and renovation status.

Tapir 2.2.0 answers it with GetModelSummary, which counts what Tapir's GetAllElements
lists in the current database and reads no property. Its element_count is by_type and
parts together; the Objects that belong to another element are outside it, as they are
outside that listing, and owned_parts counts them apart. Without the command, or when it
fails, the elements are listed and typed one by one (build_snapshot), and the layer and
story breakdown reads a property across every element.
"""
from __future__ import annotations

from collections import Counter

from multiconn_archicad.errors import APIErrorBase

from archicad_mcp.connection import ArchicadConnection, ArchicadUnavailableError
from archicad_mcp.extract import (
    SUB_ELEMENT_TYPES,
    build_snapshot,
    coverage_of,
    owned_objects,
)

SUMMARY = "GetModelSummary"
COUNTED_BY_TAPIR = "Tapir GetModelSummary"
TAPIR_NOTE = ("Tapir counts 2D elements (labels, dimensions, markers) and sub-elements, "
              "which the official API does not see, so this total is higher than one "
              "counted without Tapir; sub-elements are under parts, not by_type.")

# Since Tapir 1.7.3 (#1471) GetAllElements, and so GetModelSummary with no filters,
# leaves out the Objects that belong to another element (zone stamps, the GDL parts of
# stairs and railings). Counting the Objects with them, the difference is the owned ones.
OWNED_OBJECTS_QUERY = {"filters": ["IncludeSubElemObjects"], "filter": {"types": ["Object"]}}

_REFUSED = (APIErrorBase, ArchicadUnavailableError)
# What reading an answer of an unexpected shape raises.
_MALFORMED = (KeyError, TypeError, ValueError)


def model_summary(conn: ArchicadConnection, include_layer_story: bool = False) -> dict:
    """The counts get_model_summary answers."""
    if conn.tapir_command_available(SUMMARY):
        try:
            return _tapir_summary(conn, include_layer_story)
        except _REFUSED + _MALFORMED as exc:
            result = _snapshot_summary(conn, include_layer_story)
            result["note"] = (f"Tapir's {SUMMARY} failed ({_reason(exc)}), so the elements "
                              "were listed and typed one by one instead.")
            return result
    return _snapshot_summary(conn, include_layer_story)


def _reason(exc: Exception) -> str:
    if isinstance(exc, _MALFORMED):
        return "its answer had an unexpected shape"
    return getattr(exc, "message", None) or str(exc)


def _entries(response, key: str) -> list[dict]:
    """The list under `key` in a GetModelSummary answer; ValueError on another shape."""
    if not isinstance(response, dict):
        raise ValueError(f"{SUMMARY} answered {type(response).__name__}")
    entries = response[key]
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise ValueError(f"{SUMMARY} answered {key} in an unexpected shape")
    return entries


def _count(entry: dict, key: str = "count") -> int:
    count = entry[key]
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        raise ValueError(f"{SUMMARY} answered {key} {count!r}")
    return count


def _tally(entries: list[dict], key: str) -> dict[str, int]:
    """name -> count over entries whose `key` is set; the others are left out, as the
    element-by-element count leaves out an element with no layer or story."""
    out: Counter = Counter()
    for entry in entries:
        name = entry.get(key)
        if isinstance(name, bool) or not isinstance(name, (str, int)) or name == "":
            continue
        count = _count(entry)
        if count:
            out[str(name)] += count
    return dict(out)


def _tapir_summary(conn: ArchicadConnection, include_layer_story: bool) -> dict:
    response = conn.tapir(SUMMARY, {})
    by_type: Counter = Counter()
    parts: Counter = Counter()
    for entry in _entries(response, "byType"):
        kind = entry["elementType"]
        if not isinstance(kind, str) or not kind:
            raise ValueError(f"{SUMMARY} answered elementType {kind!r}")
        count = _count(entry)
        if count:
            (parts if kind in SUB_ELEMENT_TYPES else by_type)[kind] += count
    element_count = _count(response, "elementCount")
    breakdown = {}
    if include_layer_story:
        # The story key is the floor index as text, as the element-by-element count
        # gives it (ElementInfo.story is the floor index).
        breakdown = {
            "by_layer": _tally(_entries(response, "byLayer"), "name"),
            "by_story": _tally(_entries(response, "byStory"), "floorIndex"),
            "by_renovation_status": _tally(_entries(response, "byRenovationStatus"),
                                           "renovationStatus"),
        }

    result = {"element_count": element_count, "by_type": dict(by_type)}
    if parts:
        result["parts"] = dict(parts)
    result.update(coverage_of(conn))
    owned = _owned_object_count(conn, by_type.get("Object", 0))
    if owned:
        result["owned_parts"] = {"Object": owned}
    result["counted_by"] = COUNTED_BY_TAPIR
    result["note"] = TAPIR_NOTE
    result.update(breakdown)
    return result


def _owned_object_count(conn: ArchicadConnection, placed: int) -> int:
    """How many Objects belong to another element, from GetModelSummary counting the
    Objects with them; 0 when it will not say. The type is read from byType rather
    than elementCount, so a type filter Tapir did not apply cannot count other types."""
    try:
        response = conn.tapir(SUMMARY, OWNED_OBJECTS_QUERY)
        objects = sum(_count(e) for e in _entries(response, "byType")
                      if e.get("elementType") == "Object")
    except _REFUSED + _MALFORMED:
        return 0
    return max(objects - placed, 0)


def _snapshot_summary(conn: ArchicadConnection, include_layer_story: bool) -> dict:
    """The count from every element listed and typed, without GetModelSummary."""
    needs = frozenset({"elements", "properties", "story"}) if include_layer_story \
        else frozenset({"elements"})
    snapshot = build_snapshot(conn, needs=needs)
    owned = owned_objects(conn, [e.guid for e in snapshot.elements
                                 if e.element_type == "Object"])
    by_type = Counter(e.element_type for e in snapshot.elements if e.guid not in owned)
    result = {"element_count": len(snapshot.elements),
              "by_type": dict(by_type), **coverage_of(conn)}
    if owned:
        # GDL parts of a stair or another element, which the official API types
        # Object: counted apart so by_type's Object is what was placed as one.
        result["owned_parts"] = {"Object": len(owned)}
    if include_layer_story:
        by_layer = Counter(e.layer for e in snapshot.elements if e.layer)
        by_story = Counter(str(e.story) for e in snapshot.elements
                           if e.story is not None)
        result["by_layer"] = dict(by_layer)
        result["by_story"] = dict(by_story)
    return result
