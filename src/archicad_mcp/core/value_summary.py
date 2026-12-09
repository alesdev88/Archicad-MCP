"""What the unique-value and value-pattern rules read through Tapir 2.2.0's
GetPropertyValueSummary: the values of one property over the elements of one type, and the
elements of the values the rule fails on, without reading any element's value through
GetPropertyValuesOfElements.

The summary gives each value as Archicad displays it, with its count and up to SAMPLES
sample elements. A value with more elements than that is listed by GetElementsByCriteria
(equals), and the elements the property is not available for by GetElementsByCriteria
(isNotAvailable); each listing must count what the summary counted. Where anything does not
hold (no such command, a property that is not text, a value list cut short, a listing that
disagrees, more blanks than samples, a refusal), the answer is the reason as text, and
build_snapshot reads the property element by element instead.

The summary is asked only about text properties. It gives a number or an option as
Archicad displays it ("3 000", in the project's units), where the element read gives a
number in SI units or an option's non-localized name, so the two reads could disagree on
those.

Live 07.12.2026 (MCP-Test, Archicad 29, Tapir 2.2.0) on the Element ID: elementCount 8,
notAvailableCount 0, blank count 0, distinctValueCount 8, values [{value "BMR - 004",
count 1, sampleElements [...]}, ...]. The rest is from the schema, not tried live yet.
"""
from __future__ import annotations

from multiconn_archicad.errors import APIErrorBase

from archicad_mcp import extract
from archicad_mcp.connection import ArchicadConnection, ArchicadUnavailableError
from archicad_mcp.extract import resolve_property_ids
from archicad_mcp.rules.types import ValueQuery, ValueRead

SUMMARY = "GetPropertyValueSummary"
CRITERIA = "GetElementsByCriteria"
COUNT = "GetModelSummary"
# The most values one summary lists (the schema's maximum), and the samples per value
# (also the schema's maximum), so that few values need a listing of their own.
MAX_VALUES = 1000
SAMPLES = 20

NO_SUMMARY = "this Tapir has no GetPropertyValueSummary (2.2.0 or newer)"
NO_COUNT = "this Tapir cannot count the elements first (GetModelSummary)"
UNRESOLVED = "the property did not resolve to an id"
NO_DEFINITION = "Archicad did not describe the property's definition"
NOT_TEXT = ("the property's values are not text, and the summary gives them as Archicad "
            "displays them")
TRUNCATED = "the summary listed only part of the values"
DISAGREES = ("GetElementsByCriteria listed another number of elements than the summary "
             "counted")
BLANKS = "more elements are blank than the summary names"
SHAPE = "the summary's answer had an unexpected shape"


class _NotUsed(Exception):
    """The summary cannot answer the query; str(exc) says why."""


def read_value_summary(conn: ArchicadConnection, query: ValueQuery) -> ValueRead | str:
    """The elements `query` lists, with their values, or why the summary was not used."""
    if not conn.tapir_command_available(SUMMARY):
        return NO_SUMMARY
    if not conn.tapir_command_available(COUNT):
        return NO_COUNT
    try:
        return _read(conn, query)
    except _NotUsed as exc:
        return str(exc)
    except (APIErrorBase, ArchicadUnavailableError) as exc:
        return f"Archicad refused it ({getattr(exc, 'message', None) or exc})"
    except (KeyError, TypeError, AttributeError, ValueError):
        return SHAPE


def _read(conn: ArchicadConnection, query: ValueQuery) -> ValueRead:
    pid = resolve_property_ids(conn, [query.property]).get(query.property)
    if not isinstance(pid, dict) or not isinstance(pid.get("guid"), str):
        raise _NotUsed(UNRESOLVED)
    _require_text(conn, pid)
    _within_ceiling(conn, query)
    request: dict = {"properties": [{"propertyId": pid}],
                     "minCount": 2 if query.pattern is None else 1,
                     "maxValues": MAX_VALUES, "samplesPerValue": SAMPLES}
    if query.element_type is not None:
        request["filter"] = {"types": [query.element_type]}
    [summary] = conn.tapir(SUMMARY, request)["propertyValueSummaries"]
    if "error" in summary:
        raise _NotUsed(f"Archicad refused it ({summary['error'].get('message')})")
    listed = summary["values"]
    # With minCount 1 every distinct value is listed, so the two must agree.
    if summary.get("valuesTruncated") or (
            query.pattern is not None and len(listed) != summary["distinctValueCount"]):
        raise _NotUsed(TRUNCATED)
    out: dict[str, str] = {}
    for item in listed:
        text = item["value"]
        if not isinstance(text, str) or not text:
            raise _NotUsed(SHAPE)
        if query.lists(text):
            samples = _guids(item.get("sampleElements"))
            guids = samples if len(samples) == item["count"] else _listing(
                conn, query, pid, {"operator": "equals", "value": text}, item["count"])
            out.update(dict.fromkeys(guids, text))
    if query.lists_blanks:
        blank = summary["blank"]
        samples = _guids(blank.get("sampleElements"))
        if len(samples) != blank["count"]:
            raise _NotUsed(BLANKS)
        out.update(dict.fromkeys(samples, ""))
        if summary["notAvailableCount"]:
            out.update(dict.fromkeys(_listing(conn, query, pid, {"operator": "isNotAvailable"},
                                              summary["notAvailableCount"]), ""))
    return ValueRead(values=out)


def _within_ceiling(conn: ArchicadConnection, query: ValueQuery) -> None:
    """The summary reads the property of every element in the scope inside Archicad, as
    the element read does, and whether that read shares the official one's crash is not
    known; so it is held to the same ceiling. Past it, the element read refuses the rule as
    it did before the summary existed."""
    request = {"filter": {"types": [query.element_type]}} if query.element_type else {}
    count = conn.tapir(COUNT, request)["elementCount"]
    if not isinstance(count, int) or isinstance(count, bool):
        raise _NotUsed(SHAPE)
    if count > extract.MAX_PROPERTY_FETCH_ELEMENTS:
        raise _NotUsed(f"its {count} elements are more than the property read ceiling "
                       f"({extract.MAX_PROPERTY_FETCH_ELEMENTS})")


def _require_text(conn: ArchicadConnection, pid: dict) -> None:
    answer = conn.official("API.GetDetailsOfProperties", {"properties": [{"propertyId": pid}]})
    [item] = answer["propertyDefinitions"]
    definition = item.get("propertyDefinition")
    if not isinstance(definition, dict):
        raise _NotUsed(NO_DEFINITION)
    if definition.get("type") != "string":
        raise _NotUsed(NOT_TEXT)


def _listing(conn: ArchicadConnection, query: ValueQuery, pid: dict, criterion: dict,
             count: int) -> list[str]:
    """The elements in the query's scope that meet `criterion`, which must be `count`."""
    request: dict = {}
    if query.element_type is not None:
        request["types"] = [query.element_type]
    request["propertyCriteria"] = [{"propertyId": pid, **criterion}]
    answer = conn.tapir(CRITERIA, request)
    guids = _guids(answer.get("elements"))
    if answer.get("count") != count or len(guids) != count:
        raise _NotUsed(DISAGREES)
    return guids


def _guids(listing) -> list[str]:
    return [e["elementId"]["guid"] for e in listing or []]
