from __future__ import annotations

import json
import re
import typing
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path

from multiconn_archicad.core.literal_commands import AddonCommandType

DEFINITIONS_DIR = Path(__file__).parent / "definitions"
LOCAL_DEFINITIONS = DEFINITIONS_DIR / "local_commands.json"
OFFICIAL_DOCS = "https://archicadapi.graphisoft.com/JSONInterfaceDocumentation/"
TAPIR_DOCS = "https://github.com/ENZYME-APD/tapir-archicad-automation"

# Read verbs, anchored so that a prefix only matches a whole leading word: "Get"
# and "IsAlive" are reads, a hypothetical "Issue..." would not be caught by "Is".
# A digit also ends the verb, for Get2DBoundingBoxes and Get3DBoundingBoxes.
_READ_VERB = re.compile(r"^(?:Get|Is)(?=[A-Z0-9]|$)")

# The reads whose names do not begin with a read verb. FilterElements is handed a
# list of GUIDs and returns the subset matching a filter: it inspects, it does not
# act. Kept as an explicit set rather than more regex, because every entry here is
# a judgement about one command and should have to be argued for individually.
#
# The rest came with Tapir's main after 1.8.0, each read from its Execute there:
# CheckPropertyValues sets a value on its own copy of the property and asks whether
# it is valid. CompareLibraryPartUnIds compares two strings. FindLibraryParts and
# SearchLibraryParts list loaded parts. ReadFavoritesFile only fills an array from
# the file, importing nothing. InterpretAutoTexts resolves autotext keys to values.
# InterpretGDLScript3D stays out: GDL can read and write files.
#
# From Tapir 2.0.0, each read from its Execute there: SearchFavorites and
# SearchProperties list what match a filter. ResolveNames looks words up among the
# open project's names.
_READ_COMMANDS = frozenset({"FilterElements", "CheckPropertyValues",
                            "CompareLibraryPartUnIds", "FindLibraryParts",
                            "SearchLibraryParts", "ReadFavoritesFile",
                            "InterpretAutoTexts", "SearchFavorites",
                            "SearchProperties", "ResolveNames"})


def classify_access(name: str) -> str:
    """Return "read" or "write" for one API command name.

    Unrecognised means write. That is the direction that fails safe: a write
    misfiled as a read would run through the read tool, which is marked
    readOnlyHint and therefore runs without the confirmation prompt a destructive
    tool gets, while a read misfiled as a write costs one prompt nobody needed.
    The gateway reaches commands like DeleteElements and QuitArchicad, so the
    asymmetry between those two mistakes is not close.
    """
    bare = name.split(".")[-1]
    if bare in _READ_COMMANDS:
        return "read"
    return "read" if _READ_VERB.match(bare) else "write"


@dataclass(frozen=True)
class CommandInfo:
    name: str
    kind: str
    group: str
    description: str
    input_schema: dict | None
    # The Tapir add-on version a command was first included in (Tapir stamps each
    # command with a "since" version). None for official API commands.
    version: str | None = None
    # "read" or "write", from classify_access. Decides which of the two gateway
    # tools will run this command, and whether ac.cmd in a script runs it now
    # or records it for apply_changeset.
    access: str = "write"

    def to_dict(self) -> dict:
        return asdict(self)


def _load_js_json(path: Path, var_name: str):
    text = path.read_text(encoding="utf-8")
    text = text.replace(f"var {var_name} = ", "").rstrip("; \n")
    return json.loads(text)


_EXCLUSIVE_BOUNDS = (("exclusiveMinimum", "minimum"), ("exclusiveMaximum", "maximum"))


def numeric_exclusive_bounds(schema):
    """The schema with draft-4 exclusive bounds written the current way.

    From Tapir 2.0.2 the definitions say "minimum": 0, "exclusiveMinimum": true.
    The validators here follow a current draft, where exclusiveMinimum is itself
    the limit, so they read that true as the number 1 and refuse a 0.2 m wall.
    A bound true becomes the limit it qualified; a bound false is dropped, the
    limit then being inclusive as draft 4 meant.

    From Tapir 2.2.0 they say "minimum": 0, "not": {"enum": [0]} instead. That
    validates the same, but a refusal then reads "0 should not be valid under
    {'enum': [0.0]}"; as an exclusive bound it reads "less than or equal to the
    minimum of 0". Values the "not" excludes besides the bounds are kept in it.
    """
    if isinstance(schema, list):
        return [numeric_exclusive_bounds(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    out = {k: numeric_exclusive_bounds(v) for k, v in schema.items()}
    for exclusive, inclusive in _EXCLUSIVE_BOUNDS:
        if not isinstance(out.get(exclusive), bool):
            continue
        if out.pop(exclusive) and inclusive in out:
            out[exclusive] = out.pop(inclusive)
    _bounds_excluded_by_not(out)
    return out


def _bounds_excluded_by_not(schema: dict) -> None:
    """Rewrite in place a "not": {"enum": [...]} that excludes the schema's own
    numeric minimum or maximum as exclusive bounds."""
    excluded = schema.get("not")
    if not isinstance(excluded, dict) or set(excluded) != {"enum"} \
            or not isinstance(excluded["enum"], list):
        return
    values = list(excluded["enum"])
    for exclusive, inclusive in _EXCLUSIVE_BOUNDS:
        bound = schema.get(inclusive)
        if isinstance(bound, bool) or not isinstance(bound, (int, float)):
            continue
        same = [v for v in values
                if not isinstance(v, bool) and isinstance(v, (int, float)) and v == bound]
        if same:
            values = [v for v in values if v not in same]
            schema[exclusive] = schema.pop(inclusive)
    if not values:
        del schema["not"]
    elif len(values) != len(excluded["enum"]):
        schema["not"] = {"enum": values}


def _resolve_refs(schema, definitions, seen=None):
    # `seen` tracks the refs on the CURRENT path (immutable, per-branch) so that
    # diamond references (same def reached via two sibling branches) resolve fully,
    # while a genuine cycle (e.g. the self-recursive ClassificationItemDetails) is
    # truncated to an unconstrained schema rather than leaking an unresolved "$ref".
    if seen is None:
        seen = frozenset()
    if isinstance(schema, dict):
        if "$ref" in schema:
            ref = schema["$ref"]
            if ref.startswith("#/"):
                key = ref[2:]
                target = {} if key in seen else \
                    _resolve_refs(definitions[key], definitions, seen | {key})
                # What Tapir says of this one field stands beside the $ref (2039 places in
                # 3.1.0, "Archicad does not keep it" among them); the shared definition's
                # own description is about the type.
                if "description" in schema and isinstance(target, dict):
                    return {**target, "description": schema["description"]}
                return target
        return {k: _resolve_refs(v, definitions, seen) for k, v in schema.items()}
    if isinstance(schema, list):
        return [_resolve_refs(item, definitions, seen) for item in schema]
    return schema


# Commands whose definition names an older release than the one that first
# shipped them. build_registry reports the corrected version, so the tool
# gates, describe_api_command and the dashboard agree. A test fails once the
# definitions agree, so the entry can go.
_FIRST_IN_1_8_0 = ("labelled 1.7.2 in the 1.8.0 definitions, absent from the 1.7.2 and 1.7.3 "
                   "releases (merged after 30.10.2026)")
_FIRST_IN_2_0_2 = ("labelled 2.0.1 in the 2.0.2 definitions, absent from the 2.0.1 release "
                   "and listed among the commands new in 2.0.2 in its release notes")
CORRECTED_VERSIONS: dict[str, tuple[str, str]] = {
    "ModifyPens": ("1.8.0", _FIRST_IN_1_8_0),
    "GetPolygonVertexIdsOfElements": ("2.0.2", _FIRST_IN_2_0_2),
}


def _answers_cancelled(schema, definitions: dict, seen: frozenset = frozenset()) -> bool:
    """Whether an answer's top level has `cancelled` as #/CancelledFlag, through $refs
    and oneOf, anyOf and allOf."""
    if not isinstance(schema, dict):
        return False
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        key = ref[2:]
        return key not in seen and _answers_cancelled(definitions.get(key), definitions,
                                                      seen | {key})
    flag = (schema.get("properties") or {}).get("cancelled")
    if isinstance(flag, dict) and flag.get("$ref") == "#/CancelledFlag":
        return True
    return any(_answers_cancelled(sub, definitions, seen)
               for key in ("oneOf", "anyOf", "allOf") for sub in schema.get(key, []))


@lru_cache(maxsize=1)
def stoppable_reads() -> frozenset[str]:
    """The reads the person can stop in Archicad, which then answer part of their
    lists with "cancelled": true (Tapir 3.0.0): those whose answer's top level has
    `cancelled` as #/CancelledFlag, also through a shared definition (GetAllElements
    and GetElementsByType answer #/ElementsWithExecutionResultsOrError). The pickers'
    own "cancelled" (the person pressed Escape instead of clicking) is a whole answer
    and is no such flag."""
    groups = _load_js_json(DEFINITIONS_DIR / "command_definitions.js", "gCommands")
    definitions = _load_js_json(DEFINITIONS_DIR / "common_schema_definitions.js",
                                "gSchemaDefinitions")
    return frozenset(cmd["name"] for group in groups for cmd in group.get("commands", [])
                     if _answers_cancelled(cmd.get("outputScheme"), definitions))


@lru_cache(maxsize=1)
def build_registry() -> dict[str, CommandInfo]:
    registry: dict[str, CommandInfo] = {}

    groups = numeric_exclusive_bounds(
        _load_js_json(DEFINITIONS_DIR / "command_definitions.js", "gCommands"))
    definitions = numeric_exclusive_bounds(_load_js_json(
        DEFINITIONS_DIR / "common_schema_definitions.js", "gSchemaDefinitions"))
    for group in groups:
        for cmd in group.get("commands", []):
            schema = cmd.get("inputScheme")
            resolved = _resolve_refs(schema, definitions) if schema is not None else None
            registry[cmd["name"]] = CommandInfo(
                name=cmd["name"], kind="tapir", group=group["name"],
                description=cmd.get("description", ""), input_schema=resolved,
                version=CORRECTED_VERSIONS.get(cmd["name"], (cmd.get("version"),))[0],
                access=classify_access(cmd["name"]))

    # Commands that exist only in the local Tapir fork. They are merged here so
    # that every route into the add-on consults one registry: without this,
    # create_elements would reach a fork command that execute_write_api_command
    # refuses by name. Upstream definitions win on a name clash, because a
    # command that has landed upstream no longer needs the overlay.
    if LOCAL_DEFINITIONS.exists():
        local = json.loads(LOCAL_DEFINITIONS.read_text(encoding="utf-8"))
        for group in local.get("groups", []):
            for cmd in group.get("commands", []):
                if cmd["name"] in registry:
                    continue
                schema = cmd.get("inputScheme")
                resolved = _resolve_refs(schema, definitions) if schema is not None else None
                registry[cmd["name"]] = CommandInfo(
                    name=cmd["name"], kind="tapir", group=group["name"],
                    description=cmd.get("description", ""), input_schema=resolved,
                    version=cmd.get("version"), access=classify_access(cmd["name"]))

    for name in typing.get_args(AddonCommandType):
        if name in registry:
            continue
        registry[name] = CommandInfo(
            name=name, kind="official", group="Official JSON API",
            description=f"Official Archicad JSON API command. Docs: {OFFICIAL_DOCS}",
            input_schema=None, access=classify_access(name))

    return registry
