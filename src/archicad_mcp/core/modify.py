"""Change existing elements: Tapir SetDetailsOfElements (story, layer, draw
order) and the Modify commands (core.modify_fields.LIST_KEYS), dry run by default.

The raw commands hide traps a caller cannot see from their schemas (read in
the Tapir source, 1.5.9 to 1.7.1; core.modify_fields has the tables): absolute
z writes that move an element to another story, partial objects that zero
their missing fields, a morph rotation about the wrong axis. Planning reads
every element first, so the dry run shows current -> new in the frame the
write uses, and names each element Archicad would refuse and why before
anything is sent. The design is docs/superpowers/specs/2026-10-19-modify-elements-design.md.

A change may give `placement` for a placed learned part instead of the Tapir fields
it works out (core.modify_placement); planning turns it into those fields first.

A curtain wall takes its frameClasses and panelClasses (ModifyCurtainWallClasses): each
item picks one of the classes the curtain wall's read lists and goes out by its
classIndex, and the dry run shows the given fields per class.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache

import jsonschema
from jsonschema.exceptions import best_match

from archicad_mcp.connection import ArchicadConnection
from archicad_mcp.core import modify_fields as mf
from archicad_mcp.core.attributes import layer_table, tapir_attributes
from archicad_mcp.core.editability import (
    LOCKED,
    NOT_FOUND,
    add_elsewhere,
    classify,
    hierarchical_owners,
    lock_reasons,
    reason_text,
)
from archicad_mcp.core.element_data import cap_list
from archicad_mcp.core.element_kinds import tapir_version as _version
from archicad_mcp.core.modify_placement import resolve_placements
from archicad_mcp.core.mutate import _group
from archicad_mcp.core.part_records import PartRecords
from archicad_mcp.extract import PROPERTY_FETCH_CHUNK, element_payload
from archicad_mcp.gateway.registry import build_registry

RELEASES = "https://github.com/ENZYME-APD/tapir-archicad-automation/releases"
DETAIL_FIELDS = ["type", "id", "floorIndex", "layerIndex", "drawIndex", "details",
                 "hotlinkId"]


@dataclass
class Planned:
    guid: str
    type: str
    id: str | None
    entry: dict
    story: int | None = None
    layer: int | None = None
    draw_order: int | None = None
    element_id: str | None = None  # a new Element ID
    keep_elevation: bool = False
    command: str | None = None
    item: dict = field(default_factory=dict)
    display: dict[str, dict] = field(default_factory=dict)
    expected: dict[str, object] = field(default_factory=dict)
    level_shift: float = 0.0
    part: str | None = None        # the learned part a placement was worked out from
    leaves: dict | None = None     # its leaf state {"state", "parameters"}, set after the commit
    opening: dict = field(default_factory=dict)    # a door's hinge and swing, in words


@dataclass
class Plan:
    requested: int
    planned: list[Planned] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)
    warnings: dict[str, list[str]] = field(default_factory=dict)
    window: str | None = None
    stories: list[dict] = field(default_factory=list)
    suspend_groups: bool | None = None
    groups: dict[str, str] = field(default_factory=dict)
    tapir: tuple[int, int, int] = (0, 0, 0)


class _Skip(Exception):
    """One element's change cannot be sent; the message is the reason."""


def _merge_changes(changes) -> tuple[dict[str, dict], dict[str, str]] | str:
    """(GUID -> its fields, GUID -> conflict), or the error for a malformed call.

    GUIDs are uppercased: Tapir answers them uppercase, and every lookup by
    GUID after the first read would miss a lowercase one.
    """
    if not isinstance(changes, list):
        return "changes must be a list of {guid, ...fields} objects"
    merged: dict[str, dict] = {}
    conflicts: dict[str, str] = {}
    for number, change in enumerate(changes, 1):
        guid = change.get("guid") if isinstance(change, dict) else None
        if not isinstance(guid, str) or not guid.strip():
            return f"change {number} has no guid"
        guid = guid.strip().upper()
        target = merged.setdefault(guid, {})
        for key, value in change.items():
            if key == "guid":
                continue
            if key in target and target[key] != value:
                conflicts[guid] = f"'{key}' is given two different values"
            target[key] = value
    return merged, conflicts


def _version_text(version: tuple[int, int, int]) -> str:
    return ".".join(str(n) for n in version)


def _read_details(conn: ArchicadConnection, guids: list[str]) -> dict[str, dict]:
    """GUID -> GetDetailsOfElements item, for the elements the read finds."""
    found: dict[str, dict] = {}
    for start in range(0, len(guids), PROPERTY_FETCH_CHUNK):
        chunk = guids[start:start + PROPERTY_FETCH_CHUNK]
        items = conn.tapir("GetDetailsOfElements", {
            "elements": element_payload(chunk), "fields": DETAIL_FIELDS,
        }).get("detailsOfElements", [])
        for guid, item in zip(chunk, items):
            if isinstance(item, dict) and "error" not in item:
                found[guid] = item
    return found


def _match_name(name: str, items: list[dict], what: str) -> dict:
    """The one item called `name`: exact first, then trimmed and caseless."""
    exact = [i for i in items if i["name"] == name]
    if len(exact) == 1:
        return exact[0]
    wanted = name.strip().casefold()
    loose = [i for i in items if i["name"].strip().casefold() == wanted] if wanted else []
    if len(loose) == 1:
        return loose[0]
    if len(exact) + len(loose) > 1:
        raise _Skip(f"more than one {what} is named '{name}'")
    raise _Skip(f"no {what} named '{name}'")


class _Context:
    """What planning reads once per call: stories, layers, attributes by type."""

    def __init__(self, conn: ArchicadConnection, stories: list[dict],
                 layers: dict[int, dict], tapir: tuple[int, int, int]):
        self.conn = conn
        self.stories = stories
        self.levels = {s["index"]: float(s["level"]) for s in stories}
        self.layers = layers
        self.tapir = tapir
        self._attributes: dict[str, list[dict]] = {}
        self._library = None

    def library_part(self, name: str) -> tuple[str, str]:
        """(the name to send for a library part, the document name it reads back under).

        Found as Tapir finds it (FindLibPartIndexByFileOrDocumentName): the first loaded
        part whose file or document name is `name`, with or without .gsm; another case is
        sent as the document name. A library that cannot be listed, or not all of it, leaves
        a name it does not show for Tapir to judge."""
        # create imports favorites, which imports this module.
        from archicad_mcp.core.create import LoadedParts, closest_names
        if self._library is None:
            self._library = LoadedParts(self.conn)
        parts = sorted(self._library.parts(), key=lambda e: e.get("index") or 0)
        wanted = {name, name if name.lower().endswith(".gsm") else f"{name}.gsm"}
        for part in parts:
            if wanted & {part.get("fileName"), part.get("documentName")}:
                return name, str(part.get("documentName"))
        spelt = self._library.spellings().get(name.strip().casefold())
        if spelt is not None:
            return spelt, spelt
        if self._library.answer() is None or not self._library.complete():
            return name, name.removesuffix(".gsm")
        names = sorted({str(part.get("documentName")) for part in parts})
        raise _Skip(f"no loaded library part named '{name}'{closest_names(name, names)}")

    def attributes(self, attribute_type: str) -> list[dict]:
        if attribute_type not in self._attributes:
            self._attributes[attribute_type] = tapir_attributes(self.conn, attribute_type)
        return self._attributes[attribute_type]

    def attribute_name(self, attribute_type: str, *, guid: str | None = None,
                       index: int | None = None):
        for a in self.attributes(attribute_type):
            if (guid is not None and a["guid"].upper() == guid.upper()) or \
                    (index is not None and a["index"] == index):
                return a["name"]
        return guid if guid is not None else index

    def story(self, value) -> int:
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            raise _Skip("story takes a story index or a story name")
        if isinstance(value, int):
            if value not in self.levels:
                indexes = sorted(self.levels)
                raise _Skip(f"no story {value}; the stories run from {indexes[0]} "
                            f"to {indexes[-1]}" if indexes else f"no story {value}")
            return value
        named = [{"name": s.get("name") or "", "index": s["index"]} for s in self.stories
                 if s.get("name")]
        return _match_name(value, named, "story")["index"]

    def layer(self, name) -> int:
        if not isinstance(name, str):
            raise _Skip("layer takes a layer name")
        items = [{"name": v["name"], "index": k} for k, v in self.layers.items()]
        return _match_name(name, items, "layer")["index"]


@lru_cache(maxsize=None)
def _validator(command: str):
    schema = mf.item_schema(command)
    return jsonschema.validators.validator_for(schema)(schema)


def _schema_refusal(command: str, item: dict) -> str | None:
    """Why the command's item schema refuses `item`, or None."""
    error = best_match(_validator(command).iter_errors(item))
    if error is None:
        return None
    path = ".".join(str(part) for part in error.absolute_path)
    return (f"{command} refuses '{path}': {error.message}" if path
            else f"{command} refuses these fields: {error.message}")


def _resolve(field_name: str, value, ctx: _Context):
    """(the value to send, the value to show) for attribute fields given by name."""
    if field_name in mf.ATTRIBUTE_FIELDS and isinstance(value, str):
        kind = mf.ATTRIBUTE_FIELDS[field_name]
        return {"guid": _match_name(value, ctx.attributes(kind), kind)["guid"]}, value
    if field_name in mf.INDEX_ATTRIBUTE_FIELDS and isinstance(value, str):
        kind = mf.INDEX_ATTRIBUTE_FIELDS[field_name]
        return _match_name(value, ctx.attributes(kind), kind)["index"], value
    if field_name in mf.SURFACE_OVERRIDES:
        if isinstance(value, str):
            guid = _match_name(value, ctx.attributes("Surface"), "Surface")["guid"]
            return {"overridden": True, "attributeId": {"guid": guid}}, value
        if isinstance(value, dict) and "attributeId" in value and "overridden" not in value:
            return {"overridden": True, **value}, value
    if field_name in mf.PEN_OVERRIDES and isinstance(value, dict) \
            and "penIndex" in value and "overridden" not in value:
        return {"overridden": True, **value}, value
    return value, value


def _shown_current(field_name: str, value, ctx: _Context):
    """A current value as the caller would name it: attributes by name."""
    if field_name in mf.ATTRIBUTE_FIELDS and isinstance(value, dict) and "guid" in value:
        return ctx.attribute_name(mf.ATTRIBUTE_FIELDS[field_name], guid=value["guid"])
    if field_name in mf.INDEX_ATTRIBUTE_FIELDS and isinstance(value, int):
        return ctx.attribute_name(mf.INDEX_ATTRIBUTE_FIELDS[field_name], index=value)
    if field_name in mf.SURFACE_OVERRIDES and isinstance(value, dict):
        attribute = value.get("attributeId") or {}
        if not value.get("overridden"):
            return "not overridden"
        return ctx.attribute_name("Surface", guid=attribute.get("guid", ""))
    return mf.summarize(value)


def _project(full, given):
    """`full` cut down to the keys `given` names, at every level."""
    if isinstance(full, dict) and isinstance(given, dict):
        return {k: _project(full.get(k), v) for k, v in given.items()}
    return full


def _shown_pair(current, new, given) -> tuple:
    """Current and new for a report. A large object (a fill, a text style)
    shows only the keys the caller gave, so the change stays visible; a small
    one (coordinates) shows whole, completed."""
    if isinstance(given, dict) and (len(json.dumps(current, default=str)) > 200
                                    or len(json.dumps(new, default=str)) > 200):
        return _project(current, given), _project(new, given)
    return current, new


def _plan_common(p: Planned, fields: dict, ctx: _Context) -> None:
    entry = p.entry
    if p.type in mf.NO_COMMON_FIELDS and {"story", "layer", "draw_order", "id"} & set(fields):
        raise _Skip(mf.NO_COMMON_FIELDS[p.type])
    if "story" in fields:
        if p.type in mf.HOSTED_TYPES:
            raise _Skip(f"a {p.type} lives in its host's story; change the host's "
                        "story instead")
        p.story = ctx.story(fields["story"])
        current = entry.get("floorIndex")
        p.level_shift = ctx.levels.get(p.story, 0.0) - ctx.levels.get(current, 0.0)
        p.display["story"] = {"current": current, "new": p.story}
        p.expected["story"] = p.story
    if "keep_elevation" in fields:
        keep = fields["keep_elevation"]
        if not isinstance(keep, bool):
            raise _Skip("keep_elevation takes true or false")
        if keep and "story" not in fields:
            raise _Skip("keep_elevation goes with a story change; give 'story' too")
        if keep and p.type in mf.FLAT_TYPES:
            raise _Skip(f"keep_elevation: a {p.type} has no elevation")
        p.keep_elevation = keep
    if "layer" in fields:
        p.layer = ctx.layer(fields["layer"])
        current = entry.get("layerIndex")
        p.display["layer"] = {"current": ctx.layers.get(current, {}).get("name", current),
                              "new": ctx.layers[p.layer]["name"]}
        p.expected["layer"] = p.layer
    if "draw_order" in fields:
        order = fields["draw_order"]
        if isinstance(order, bool) or not isinstance(order, int) or not 0 <= order <= 14:
            raise _Skip("draw_order takes an integer 0 to 14 (0 = the type's default)")
        p.draw_order = order
        p.display["draw_order"] = {"current": entry.get("drawIndex"), "new": order}
        if order:
            p.expected["draw_order"] = order
    if "id" in fields:
        if not isinstance(fields["id"], str):
            raise _Skip("id takes the Element ID as text")
        if ctx.tapir < mf.ELEMENT_ID_TAPIR:
            raise _Skip(f"the installed Tapir ({_version_text(ctx.tapir)}) cannot write the "
                        "Element ID; Tapir 1.7.3 can. Set it with set_element_data "
                        "(General_ElementID)")
        p.element_id = fields["id"]
        p.display["id"] = {"current": entry.get("id") or "", "new": p.element_id}
        p.expected["id"] = p.element_id


def _pick_class(name: str, item: dict, classes: list[dict]) -> dict:
    """The class of the curtain wall a class item picks by classIndex, className or both;
    a name matches as layer names do (exact first, then trimmed and caseless)."""
    word = mf.CLASS_LISTS.get(name, "panel")
    index_field = "copyOfClassIndex" if name == mf.ADDED_CLASSES else "classIndex"
    listing = ", ".join(mf.class_label(c) for c in classes)
    has = (f"its {word} classes are {listing}" if classes
           else f"it has no {'custom ' if word == 'frame' else ''}{word} classes")
    by_index = by_name = None
    if "classIndex" in item:
        by_index = next((c for c in classes if c.get("classIndex") == item["classIndex"]), None)
        if by_index is None:
            raise _Skip(f"{name}: this curtain wall has no {word} class {item['classIndex']}; "
                        f"{has}")
    if "className" in item:
        named = [{"name": c.get("className") or "", "index": c.get("classIndex")}
                 for c in classes]
        try:
            index = _match_name(item["className"], named, f"{word} class")["index"]
        except _Skip as skip:
            raise _Skip(f"{name}: {skip}; {has}") from None
        by_name = next(c for c in classes if c.get("classIndex") == index)
    if by_index is None and by_name is None:
        raise _Skip(f"{name}: each item picks its {word} class by classIndex or className")
    if by_index is not None and by_name is not None and by_index is not by_name:
        raise _Skip(f"{name}: {index_field} {item['classIndex']} is "
                    f"'{by_index.get('className')}', not '{item['className']}'")
    return by_index or by_name


def _shown_class_field(key: str, value, given, ctx: _Context):
    """A class field as the dry run shows it: a surface by name, an object by the keys
    the caller gave."""
    if key in mf.ATTRIBUTE_FIELDS:
        return "not overridden" if value is None else _shown_current(key, value, ctx)
    return _project(value, given)


def _class_values(name: str, item: dict, ctx: _Context) -> tuple[dict, dict]:
    """(the fields a class item sets, what they read back as): the same but for a library
    part, which reads back under its document name."""
    refused = mf.class_refusal(item)
    if refused is not None:
        raise _Skip(f"{name}: {refused}")
    fields = mf.class_fields(name)
    given = {k: v for k, v in item.items() if k in fields}
    expected = dict(given)
    if "libraryPartName" in given:
        try:
            given["libraryPartName"], expected["libraryPartName"] = ctx.library_part(
                given["libraryPartName"])
        except _Skip as skip:
            raise _Skip(f"{name}: {skip}") from None
    return given, expected


def _plan_classes(p: Planned, name: str, value, ctx: _Context) -> None:
    """A curtain wall's frameClasses or panelClasses: each item picks one of its classes
    and goes out by its classIndex with the fields it gives, surfaces given by name
    resolved. The dry run and the read compare per class ("4 (Mullion 60)")."""
    command, word = mf.CURTAIN_WALL_CLASSES, mf.CLASS_LISTS[name]
    fields = mf.class_fields(name)
    if isinstance(value, list):
        value = [{k: _resolve(k, v, ctx)[0] if k in fields else v for k, v in item.items()}
                 if isinstance(item, dict) else item for item in value]
    refused = _schema_refusal(command, {name: value})
    if refused is not None:
        raise _Skip(refused)
    if not value:
        raise _Skip(f"{name} lists no class to change")
    classes = (p.entry.get("details") or {}).get(name)
    if not isinstance(classes, list):
        raise _Skip(f"{name}: GetDetailsOfElements does not list this curtain wall's {word} "
                    "classes (Archicad could not return them), so none can be picked")
    sent, current, new, expected = [], {}, {}, {}
    for item in value:
        picked = _pick_class(name, item, classes)
        label = mf.class_label(picked)
        given, reads = _class_values(name, item, ctx)
        if label in expected:
            raise _Skip(f"{name}: {word} class {label} is given twice")
        if not given:
            raise _Skip(f"{name}: {word} class {label} is given without a field to change")
        sent.append({"classIndex": picked["classIndex"], **given})
        expected[label] = reads
        read = mf.class_read(picked)
        current[label] = {k: _shown_class_field(k, read.get(k), v, ctx)
                          for k, v in given.items()}
        new[label] = {k: _shown_class_field(k, v, v, ctx) for k, v in given.items()}
    p.item[name] = sent
    p.display[name] = {"current": current, "new": new}
    p.expected[name] = expected


def _plan_added_classes(p: Planned, value, ctx: _Context) -> None:
    """A curtain wall's addPanelClasses (Tapir 3.2.0): each a copy of one of its panel
    classes, the first unless copyOfClassIndex or copyOfClassName picks another, under a name
    of its own. Archicad numbers them after the existing ones, in the order given."""
    name = mf.ADDED_CLASSES
    fields = mf.class_fields(name)
    if isinstance(value, list):
        value = [{k: _resolve(k, v, ctx)[0] if k in fields else v for k, v in item.items()}
                 if isinstance(item, dict) else item for item in value]
    refused = _schema_refusal(mf.CURTAIN_WALL_CLASSES, {name: value})
    if refused is not None:
        raise _Skip(refused)
    if not value:
        raise _Skip(f"{name} lists no class to add")
    classes = (p.entry.get("details") or {}).get("panelClasses")
    if not isinstance(classes, list):
        raise _Skip(f"{name}: GetDetailsOfElements does not list this curtain wall's panel "
                    "classes (Archicad could not return them), so none can be copied")
    if not classes:
        raise _Skip(f"{name}: this curtain wall has no panel class to copy")
    taken = {c.get("className") for c in classes}
    sent, new, expected = [], {}, {}
    for item in value:
        called = item["newClassName"]
        if called in taken:
            raise _Skip(f"{name}: this curtain wall already has a panel class named '{called}'")
        if called in expected:
            raise _Skip(f"{name}: the panel class '{called}' is given twice")
        pick = {key: item[given] for key, given in (("classIndex", "copyOfClassIndex"),
                                                    ("className", "copyOfClassName"))
                if given in item}
        source = _pick_class(name, pick, classes) if pick else classes[0]
        given, expected[called] = _class_values(name, item, ctx)
        sent.append({"newClassName": called, "copyOfClassIndex": source["classIndex"], **given})
        label = f"{len(classes) + len(sent)} ({called}), a copy of {mf.class_label(source)}"
        new[label] = {k: _shown_class_field(k, v, v, ctx) for k, v in given.items()}
    p.item[name] = sent
    p.display[name] = {"current": None, "new": new}
    p.expected[name] = expected


PICTURE_UNCHANGED = ("nothing to change: every field already has this value, and "
                     "ModifyPictures would replace the picture anyway")


def _plan_typed(p: Planned, fields: dict, typed: dict, ctx: _Context) -> None:
    command = mf.command_for(p.type, typed)
    if command is None:
        raise _Skip(f"a {p.type} takes only story, layer, draw_order and id here; no "
                    "Modify command covers its other fields")
    allowed = mf.allowed_fields(command)
    for name, value in typed.items():
        reason = mf.refusal(command, name, fields, p.entry, ctx.tapir)
        if reason is not None:
            raise _Skip(f"{name}: {reason}")
        if name not in allowed:
            raise _Skip(f"{command} has no field '{name}'; it takes: "
                        f"{', '.join(sorted(allowed))}")
        if name == mf.ADDED_CLASSES:
            _plan_added_classes(p, value, ctx)
            continue
        if command == mf.CURTAIN_WALL_CLASSES:
            _plan_classes(p, name, value, ctx)
            continue
        sent, shown = _resolve(name, value, ctx)
        sent = mf.complete(command, name, sent, p.entry)
        p.item[name] = sent
        current = mf.current_value(command, name, p.entry)
        # An attribute shows by the name it was given; anything else shows as
        # sent, completed, so it compares with the current value.
        new = shown if isinstance(shown, str) and shown is value else sent
        parts = mf.picked_parts(command, name, sent)
        if parts is None:
            current, new = _shown_pair(current, new, value)
        else:
            current, new = _project(current or {}, parts), parts
        current = mf.labelled(command, name, current, p.entry)
        p.display[name] = {"current": _shown_current(name, current, ctx),
                           "new": mf.summarize(new)}
        if mf.compared(command, name, sent, p.entry):
            p.expected[name] = mf.expected_read(command, name, sent, p.entry)
    refused = _schema_refusal(command, p.item)
    if refused is not None:
        raise _Skip(refused)
    if not ctx.conn.tapir_command_available(command):
        since = build_registry()[command].version
        raise _Skip(f"the installed Tapir ({_version_text(ctx.tapir)}) has no {command}; "
                    f"it arrived in Tapir {since}; install_tapir updates it")
    # ModifyPictures replaces the picture even when nothing changes, so a change the
    # read-back would find landed already is not sent.
    if command in mf.ELEMENT_ANSWERS and set(p.item) <= set(p.expected) and all(
            mf.values_match(expected, mf.current_value(command, name, p.entry))
            for name, expected in p.expected.items()):
        raise _Skip(PICTURE_UNCHANGED)
    p.command = command


def _plan_element(guid: str, entry: dict, fields: dict, ctx: _Context) -> Planned:
    p = Planned(guid=guid, type=entry.get("type", ""), id=entry.get("id") or None,
                entry=entry)
    typed = {k: v for k, v in fields.items() if k not in mf.COMMON_FIELDS}
    _plan_common(p, fields, ctx)
    if typed:
        _plan_typed(p, fields, typed, ctx)
    return p


def _element_warnings(p: Planned, typed: dict, ctx: _Context) -> list[str]:
    out = []
    if p.story is not None and p.level_shift:
        if p.keep_elevation:
            out.append("stays at the same height; its offset from the story changes "
                       f"by {-p.level_shift:+.2f} m")
        else:
            out.append("keeps its height above the story, so it moves by "
                       f"{p.level_shift:+.2f} m")
        if p.type == "Railing" and ctx.tapir < mf.RAILING_STORY_FIXED_IN:
            out.append("Tapir before 3.2.0 moves a railing twice as far as its story: the "
                       "commit reports the height it got; set bottomOffset in a second call, "
                       "or update Tapir with install_tapir first")
    if p.command is not None:
        z_field = mf.ABSOLUTE_Z_FIELDS.get(p.command)
        z = mf.absolute_z(p.command, z_field, p.item.get(z_field)) if z_field else None
        if z is not None:
            old, new = p.entry.get("floorIndex"), mf.home_story(z, ctx.stories)
            if new != old:
                out.append(f"moves from story {old} to story {new}: Tapir takes the "
                           "story from the absolute z")
        out.extend(mf.side_effects(p.command, typed, p.entry, ctx.tapir))
    if p.draw_order is not None and p.type in mf.OPENING_TYPES:
        out.append("draw_order on a door or window goes through its wall: 0 resets the "
                   "wall and every opening in it, a level above 7 lifts every opening "
                   "in that wall, and 1 to 6 are unreachable")
    return out


def _groups(conn: ArchicadConnection, guids: list[str]) -> dict[str, str]:
    if not guids or not conn.tapir_command_available("GetGroupsOfElements"):
        return {}
    out: dict[str, str] = {}
    for start in range(0, len(guids), PROPERTY_FETCH_CHUNK):
        chunk = guids[start:start + PROPERTY_FETCH_CHUNK]
        items = conn.tapir("GetGroupsOfElements",
                           {"elements": element_payload(chunk)}).get("groupGuids", [])
        for guid, item in zip(chunk, items):
            group = (item or {}).get("groupId", {}).get("guid") if isinstance(item, dict) else None
            if group:
                out[guid] = group
    return out


NO_OWNER = "the curtain wall this panel belongs to could not be found"


def _judged(conn: ArchicadConnection, guids: list[str],
            entries: dict[str, dict]) -> tuple[dict[str, str], dict[str, dict]]:
    """(GUID -> the GUID whose editability decides it, the details of every such GUID).

    ModifyCurtainWallPanels writes a panel through its curtain wall, so a panel is judged
    by its curtain wall, read here when the call did not name it; a panel whose curtain
    wall cannot be found is left out. Every other element is judged by itself.
    """
    panels = {g for g in guids if (entries.get(g) or {}).get("type") == "CurtainWallPanel"}
    owners = hierarchical_owners(conn, [g for g in guids if g in panels])
    judged = {g: owners.get(g, g) for g in guids if g not in panels or g in owners}
    unread = [o for o in dict.fromkeys(owners.values()) if o not in entries]
    return judged, {**entries, **(_read_details(conn, unread) if unread else {})}


def _refused(guid: str, kinds: dict[str, str], known: dict[str, dict],
             locks: dict[str, str], window: str | None) -> str | None:
    """Why Archicad would refuse to change `guid`, or None."""
    kind = kinds.get(guid)
    if guid not in known or kind == NOT_FOUND:
        return reason_text(NOT_FOUND, window)
    if kind not in (None, LOCKED):
        return reason_text(kind, window)
    if guid in locks:
        return locks[guid]
    if kind == LOCKED:
        return reason_text(LOCKED, window)
    return None


PICTURES = "ModifyPictures"


def _picture_warning(replace_pictures: bool) -> str:
    if replace_pictures:
        return mf.PICTURE_REPLACED + "; replace_pictures=true is given, so the commit replaces it"
    return mf.PICTURE_REPLACED + "; without replace_pictures=true the commit skips it"


def plan_changes(conn: ArchicadConnection, changes,
                 records: PartRecords | None = None,
                 replace_pictures: bool = False) -> Plan | dict:
    """Read, resolve and check every change; nothing is written.

    Returns a Plan, or {"error"} for a malformed call, a missing or old Tapir, or a
    placement that cannot be worked out. `records` is the learned-parts store a
    placement reads (None: the default one). `replace_pictures` only words the
    warning a picture gets; the plan keeps the picture either way.
    """
    merged = _merge_changes(changes)
    if isinstance(merged, str):
        return {"error": merged}
    by_guid, conflicts = merged
    guids = list(by_guid)
    plan = Plan(requested=len(guids))
    if not guids:
        return plan
    tapir = _version(conn)
    if tapir is None:
        return {"error": "modify_elements needs the Tapir add-on (1.5.9 or newer), which "
                         f"this Archicad does not answer for. Releases: {RELEASES}"}
    if tapir < mf.MIN_TAPIR:
        return {"error": "modify_elements needs Tapir 1.5.9 or newer; this Archicad has "
                         f"{_version_text(tapir)}. Releases: {RELEASES}"}
    plan.tapir = tapir
    entries = _read_details(conn, guids)
    placed = {}
    if any("placement" in change for change in changes):
        resolved = resolve_placements(conn, changes, by_guid, entries, records)
        if isinstance(resolved, str):
            return {"error": resolved}
        changes, placed = resolved
        by_guid, conflicts = _merge_changes(changes)
    judged, known = _judged(conn, guids, entries)
    targets = list(dict.fromkeys(judged.values()))
    kinds, window = classify(conn, targets)
    # From the floor plan the details read finds other views' elements too.
    window = add_elsewhere(conn, [t for t in targets if t in known and t not in kinds],
                           kinds, window)
    plan.window = window
    plan.stories = conn.tapir("GetStories").get("stories", [])
    ctx = _Context(conn, plan.stories, layer_table(conn), tapir)
    lockable = {t: known[t] for t in targets
                if t in known and kinds.get(t) in (None, LOCKED)}
    locks = lock_reasons(conn, lockable, ctx.layers) if lockable else {}

    typed_fields: dict[str, dict] = {}
    for guid in guids:
        fields = by_guid[guid]
        target = judged.get(guid)
        refused = None if target is None else _refused(target, kinds, known, locks, window)
        if target is None:
            plan.skipped[guid] = NO_OWNER
        elif refused is not None:
            plan.skipped[guid] = (refused if target == guid
                                  else f"its curtain wall {target}: {refused}")
        elif guid in conflicts:
            plan.skipped[guid] = conflicts[guid]
        elif not set(fields) - {"keep_elevation"}:
            plan.skipped[guid] = "nothing to change: give a field besides guid"
        else:
            try:
                planned = _plan_element(guid, entries[guid], fields, ctx)
            except _Skip as skip:
                plan.skipped[guid] = str(skip)
                continue
            if guid in placed:
                planned.part, planned.leaves = placed[guid].part, placed[guid].leaves
                planned.opening = placed[guid].opening
            plan.planned.append(planned)
            typed_fields[guid] = {k: v for k, v in fields.items()
                                  if k not in mf.COMMON_FIELDS}

    for p in plan.planned:
        warnings = _element_warnings(p, typed_fields[p.guid], ctx)
        if p.command == PICTURES:
            warnings.insert(0, _picture_warning(replace_pictures))
        if p.guid in placed:
            warnings += placed[p.guid].warnings
        if warnings:
            plan.warnings[p.guid] = warnings
    plan.groups = _groups(conn, [p.guid for p in plan.planned])
    if plan.groups:
        plan.suspend_groups = bool(conn.tapir("GetSuspendGroupsMode").get("suspendGroups"))
        state = "on" if plan.suspend_groups else "off"
        for guid in plan.groups:
            plan.warnings.setdefault(guid, []).append(
                f"is in a group (Suspend Groups is {state}); only this element is sent, "
                "its group mates are not part of the request")
    return plan


def _grouped_warnings(warnings: dict[str, list[str]]) -> list[dict]:
    by_text: dict[str, list[str]] = {}
    for guid, texts in warnings.items():
        for text in texts:
            by_text.setdefault(text, []).append(guid)
    out = []
    for text, guids in sorted(by_text.items(), key=lambda item: -len(item[1])):
        shown, rest = cap_list(guids)
        group = {"warning": text, "count": len(guids), "guids": shown}
        if rest:
            group["not_shown"] = rest
        out.append(group)
    return out


def _view(p: Planned) -> dict:
    view = {"guid": p.guid, "type": p.type}
    if p.id:
        view["id"] = p.id
    view["changes"] = p.display
    if p.part is not None:
        view["placement"] = {"part": p.part, **p.opening}
        if p.leaves is not None:
            view["placement"]["leaves"] = p.leaves
    return view


def report_dry_run(plan: Plan) -> dict:
    out: dict = {"dry_run": True, "requested": plan.requested,
                 "planned_count": len(plan.planned)}
    shown, rest = cap_list(plan.planned)
    if shown:
        out["planned"] = [_view(p) for p in shown]
    if rest:
        out["not_shown"] = rest
    if plan.skipped:
        out["skipped"] = _group(plan.skipped)
    if plan.warnings:
        out["warnings"] = _grouped_warnings(plan.warnings)
    if plan.window is not None:
        out["active_window"] = plan.window
    return out


PICTURE_NOT_SENT = ("not sent: it " + mf.PICTURE_REPLACED
                    + ". Pass replace_pictures=true to replace it")


def _hold_pictures(plan: Plan) -> None:
    """Skip every picture ModifyPictures would replace, for a commit the caller did not
    allow to replace pictures. The skip reason says what the warning said, so the
    picture's warnings go, and so does its group entry (it is no longer sent)."""
    held = [p for p in plan.planned if p.command == PICTURES]
    for p in held:
        plan.skipped[p.guid] = PICTURE_NOT_SENT
        plan.warnings.pop(p.guid, None)
        plan.groups.pop(p.guid, None)
    plan.planned = [p for p in plan.planned if p.command != PICTURES]


UNDO_STEP_REFUSED = ("nothing was sent: one_undo_step is set, and this call cannot go as "
                     "one undo step (one_undo_step says why)")


def modify_elements(conn: ArchicadConnection, changes, dry_run: bool = True,
                    records: PartRecords | None = None,
                    replace_pictures: bool = False, one_undo_step: bool = False) -> dict:
    """Plan the changes, then report the dry run or commit. A commit replaces a picture
    (ModifyPictures gives it a new GUID) only with `replace_pictures`; without it every
    picture is skipped and the rest is sent.

    With `one_undo_step` the commit goes as one ExecuteCommands call, which Archicad rolls
    back whole when a command in it fails. A plan that needs what that call cannot carry
    is refused before anything is sent, and the dry run says whether the call can go so.
    """
    plan = plan_changes(conn, changes, records, replace_pictures)
    if isinstance(plan, dict):
        return plan
    from archicad_mcp.core.modify_commit import commit, undo_step_check  # imports this module
    if dry_run:
        out = report_dry_run(plan)
        if one_undo_step:
            # A picture is sent only with replace_pictures; without it the commit skips it.
            sent = [p for p in plan.planned if replace_pictures or p.command != PICTURES]
            out["one_undo_step"] = undo_step_check(conn, plan, sent)
        return out
    if not replace_pictures:
        _hold_pictures(plan)
    if one_undo_step:
        check = undo_step_check(conn, plan, plan.planned)
        if not check["possible"]:
            return {"dry_run": False, "requested": plan.requested, "modified": 0,
                    "error": UNDO_STEP_REFUSED, "one_undo_step": check}
    return commit(conn, plan, one_undo_step=one_undo_step)
