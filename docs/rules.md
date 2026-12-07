# Writing rules

A rule is a check that runs against the open model and returns a verdict. Rules
live in a directory of YAML files that you point the server at:

```bash
archicad-mcp --rules-dir /path/to/office-rules
# or
export ARCHICAD_MCP_RULES_DIR=/path/to/office-rules
```

Without a rules directory the [bundled examples](../src/archicad_mcp/rules/examples/example-rules.yaml)
load, so `audit_delivery_readiness` has something to run. They are deliberately
generic.

> **Keep real office standards outside this repo.** Your rules encode how your
> office works. Put them in their own directory, ideally their own private repo,
> and point `ARCHICAD_MCP_RULES_DIR` at it.

Each `.yaml` file holds a **list** of rules. `list_rules` reports what loaded and
any file that failed to parse; a bad rule is reported as an error rather than
taking the server down.

## Fields every rule has

| Field | Required | Default | Notes |
|---|---|---|---|
| `id` | yes | n/a | String, unique. This is what `run_rule` and `highlight_failures` take. |
| `type` | yes | n/a | One of the ten below. |
| `severity` | no | `error` | `error` or `warning`. Only `error` rules can fail the audit. |
| `tags` | no | `[]` | Free-form. `audit_delivery_readiness(ruleset="…")` filters on these. |
| `applies_to` | no | all elements | `{ element_type: Wall, where: [...] }`. Omit it, or use `*`, to match everything. |

Scoping `applies_to` is worth doing: an audit only fetches properties for the
element types its rules target, and a rule that targets everything can push the
audit over the element ceiling and get refused. See
[Known issues](known-issues.md#the-element-ceiling-is-blast-radius-control-not-a-fix).

A value counts as **missing** when it is `null`, an empty string or an empty
list. That is the `has_no_value` sense of the [criteria language](query.md).

A rule that reads a property or the layer does not count a value it could not read
as missing. The official API cannot read 2D elements, sub-elements or some property
definitions; Tapir 2.0.0 or newer reads what it cannot. An element of a type the rule
applies to on which such a value could not be read is not checked. The rule checks
the other elements as usual. If one of them fails, the rule fails, and its message
ends with how many elements could not be read and were not checked. If none fails,
the rule reports `skipped`, with the name and the reason. A skipped rule does not
count in the score.

On a Tapir older than 2.0.0, a rule without `applies_to.element_type` cannot pass
while the plan holds 2D elements: it fails if a readable element fails and is
skipped otherwise. Scope it with `applies_to.element_type`, or update Tapir.

### `applies_to.where`

`where` narrows the scope further with a list of criteria, all of which must
hold. They take exactly the shape `find_elements` takes, so a scope worked out
interactively pastes straight into a rule:

```yaml
- id: external-walls-fire-rating
  type: property-required
  property: "OFFICE/Fire Rating"
  applies_to:
    element_type: Wall
    where:
      - { property: "OFFICE/Wall Type", operator: equal, value: External }
      - { property: story, operator: greater_or_equal, value: 0 }
      - { property: "classification:Archicad Classification", operator: has_value }
  severity: error
```

`property` addresses a property (`Group/Name`, a built-in API name, or a
property GUID), the home story as `story` (Archicad's story index: ground floor 0,
basements negative), or the element's
item in a classification system as `classification:<System name>`. Every
operator from `find_elements` works except the four branch operators
(`is_in_branch_of` and friends): a rule snapshot carries item GUIDs and not the
tree, so those are refused at load time. Compare a classification with `equal`
against an item GUID, or test `has_value` / `has_no_value`.

Properties named in `where` are fetched with the rule's own, and `story` or
`classification:` criteria add the story or classification read. The
element-type scope still decides how many elements are read, so keep
`element_type` set.

## Rule types

### `property-required`

Fails elements where an Archicad property is missing.

```yaml
- id: walls-fire-rating
  type: property-required
  property: "OFFICE/Fire Rating"   # user properties are "Group/Name"
  applies_to: { element_type: Wall }
  severity: error
  tags: [ifc-delivery]
```

`property` (string, required). Built-in properties use their API name, e.g.
`ModelView_LayerName`. The
[verified names](known-issues.md#built-in-property-names-verified) are worth a
look; several obvious guesses do not exist.

### `classification-required`

Fails elements with no classification in a given system.

```yaml
- id: walls-classified
  type: classification-required
  system: "ARCHICAD Classification"
  applies_to: { element_type: Wall }
  severity: warning
```

`system` (string, required): the classification system's name.

### `layer-compliance`

Fails elements sitting on a layer that is not on the allowed list and does not
match the pattern.

```yaml
- id: walls-on-office-layers
  type: layer-compliance
  applies_to: { element_type: Wall }
  allowed: ["OFFICE-WALL-EXT", "OFFICE-WALL-INT"]
  pattern: "^OFFICE-WALL-"
  severity: error
```

`allowed` (list) and/or `pattern` (regex), **at least one is required**. A layer
passes if it is in `allowed` *or* matches `pattern`. An element with no layer
always fails.

The regex is applied with `re.match`, so it anchors at the **start** of the layer
name and is not required to match the whole thing. Anchor the end with `$` if you
mean an exact match.

### `zone-number-required`

Fails zones with no room number.

```yaml
- id: zones-have-numbers
  type: zone-number-required
  severity: error
  tags: [delivery]
```

No extra fields. This one checks **all zones**: `applies_to` is accepted but
ignored, since the rule only ever looks at zones.

### `ifc-property-required`

Fails elements missing an IFC property, using the `Pset.Name` form.

```yaml
- id: walls-fire-rating-ifc
  type: ifc-property-required
  property: "Pset_WallCommon.FireRating"
  applies_to: { element_type: Wall }
  severity: warning
  tags: [ifc-delivery]
```

`property` (string, required).

Needs the Tapir add-on with `GetIFCPropertiesOfElements`; **1.4.0 does not have
it**. When IFC data is unavailable the rule reports `skipped` with a reason
instead of a false failure, and skipped rules do not count toward the score.

### `no-collisions`

Fails when elements of some types clash with elements of other types, or with
each other. The same check `find_collisions` makes, as a rule.

```yaml
- id: beams-vs-objects
  type: no-collisions
  element_types: [Beam, Column]
  against_types: [Object]        # optional; omit it to check the first group against itself
  volume_tolerance: 0.001        # optional, m3, the default
  surface_tolerance: 0.01        # optional, m2; also reports touching faces over this area
  severity: error
  tags: [coordination]
```

`element_types` (list, required) and `against_types` (list) take Archicad's
element type names; a misspelt one is a load error. `applies_to` is not used:
the groups are the types, over the whole plan. A failure counts the colliding
pairs, and the failing GUIDs are every element in a pair, so
`highlight_failures` shows both sides.

Archicad leaves out what its own junctions clean up (crossing walls). The volume
check sees only closed bodies, so an open surface (a Morph surface, say) clashes
only when `surface_tolerance` is set, and building materials set not to take part
in collision detection are left out. A pass is not proof that nothing overlaps. Needs the Tapir add-on with
`GetCollisions` (1.2.2); without it the rule reports `skipped`.

### `library-parts-loaded`

Fails on objects, lamps, windows and doors whose library part is not loaded, the ones
Archicad draws as dots.

```yaml
- id: library-parts-loaded
  type: library-parts-loaded
  severity: error
  tags: [delivery]
```

`applies_to` is not used. It reads no properties, so it is safe where a property read
can crash Archicad 29. The failing GUIDs go to `highlight_failures` as usual. Like every
verdict it names no model data, so to learn which parts they are, send those GUIDs to
`GetMissingLibPartNames` through `execute_read_api_command`. An element whose part name
cannot be read is counted in the message and does not fail the rule. If some library
entries could not be read, a part not in the listing may still be loaded, so the rule
reports `skipped` rather than fail on it. Needs a Tapir newer than 1.8.0; without it the
rule reports `skipped`. Not tried live yet.

### `ifc-spatial-structure`

Fails when Archicad reports no IfcProject, IfcSite or IfcBuilding. With `element_types`,
it also fails on an element whose story in the IFC model is not its home story.
`verify_ifc_export_readiness` runs it too.

```yaml
- id: ifc-structure
  type: ifc-spatial-structure
  element_types: [Wall, Slab]    # optional; a misspelt one is a load error
  severity: warning
  tags: [ifc-delivery]
```

`applies_to` is not used, and it reads no properties. How often the two stories differ in
a real project is not known yet, so the comparison runs only when `element_types` asks
for it. Needs a Tapir newer than 1.8.0 and Archicad 28; otherwise the rule reports
`skipped`. Not tried live yet.

### `unique-value`

Fails every element whose value of a property another element in scope shares: duplicate
Element IDs, door numbers, zone numbers.

```yaml
- id: door-ids-unique
  type: unique-value
  property: General_ElementID    # the Element ID
  applies_to: { element_type: Door }
  severity: error
  tags: [delivery]
```

`property` (string, required), addressed as for `property-required`. Every element that
shares a value fails, not only the second one, so `highlight_failures` shows all of them.
Values compare exactly, as text: `D01` and `d01` differ, and so do `D01` and `D01 ` with a
trailing space. A blank value, or an element the property is not available for, is no
duplicate; `property-required` is the check for those. The message counts the elements
and the repeated values, and names up to five of the values, the most frequent first.

### `value-pattern`

Fails every element whose value of a property does not match a regular expression: a
naming or numbering scheme.

```yaml
- id: door-ids-follow-scheme
  type: value-pattern
  property: General_ElementID
  pattern: 'D-\d{3}'             # the whole value: D-001, not XD-001 or D-0012
  allow_blank: false             # optional, the default
  applies_to: { element_type: Door }
  severity: warning
```

`pattern` (regex, required) is applied with `re.fullmatch`, so it must match the **whole**
value and needs no `^` or `$`. That is unlike `layer-compliance`, whose `re.match` anchors
at the start only. An invalid regex is a load error. Write it in single quotes: in a
double-quoted YAML string a backslash starts an escape, and `"\d"` does not parse.
`allow_blank` (optional, default `false`): a blank value, or an element the property is not
available for, fails unless it is `true`. The message counts the failing elements, says
how many of them are blank, and names up to five of the values that do not match.

### How `unique-value` and `value-pattern` read

With Tapir 2.2.0 or newer, a rule whose `applies_to` names an element type and no `where`
(or no scope at all) asks Tapir's `GetPropertyValueSummary` for the property's distinct
values, how many elements have each, and up to 20 of those elements. No element's value
then goes through `GetPropertyValuesOfElements`, the read that can crash Archicad 29, and
the answer stays small on a large model. A failing value with more than 20 elements is
listed with `GetElementsByCriteria`, as are the elements the property is not available
for when blanks fail; each listing must find as many elements as the summary counted.

Everywhere else the rule reads the property element by element, as `property-required`
does, under the same element ceiling:

- on a Tapir older than 2.2.0, or with a `where` clause, which the summary cannot filter by
- for a property whose values are not text: the summary gives a number or an option as
  Archicad displays it ("3 000"), where the element read gives a number in SI units, so the
  two could disagree on those
- when the summary lists only part of the values: more than 1000 repeated values for
  `unique-value`, more than 1000 distinct values for `value-pattern`
- when a listing finds another number of elements than the summary counted, or more
  elements are blank than the summary names
- when Archicad refuses the summary

The verdict is the same either way. Each result says which read answered in `via`:
`GetPropertyValueSummary`, or `GetPropertyValuesOfElements` followed by the reason the
summary was not used. The summary reads every element of the type inside Tapir, without
the element ceiling; whether that read shares the fault of the official one is not known.

The values a message names are model data. In `verdicts` mode the message leaves them out
and keeps the counts. An issue `create_issues_from_failures` files keeps them in its name,
in the project.

## Custom rules

For anything the ten types cannot express, drop a `custom_rules.py` into the
same directory and expose a module-level `RULES` list:

```python
# custom_rules.py
from dataclasses import dataclass

from archicad_mcp.rules.types import ModelSnapshot, RuleResult


@dataclass(frozen=True)
class NoWallsOnStoryZero:
    rule_id: str = "no-walls-on-story-zero"
    severity: str = "warning"
    tags: frozenset = frozenset({"delivery"})

    @property
    def needs(self) -> frozenset:
        return frozenset({"elements", "story"})

    @property
    def needed_properties(self) -> frozenset:
        return frozenset()

    def check(self, snapshot: ModelSnapshot) -> RuleResult:
        failing = tuple(e.guid for e in snapshot.elements
                        if e.element_type == "Wall" and e.story == 0)
        return RuleResult(
            rule_id=self.rule_id,
            passed=not failing,
            severity=self.severity,
            message=f"{len(failing)} wall(s) on story 0",
            failure_count=len(failing),
            failing_guids=failing,
        )


RULES = [NoWallsOnStoryZero()]
```

A rule object needs `rule_id`, `severity`, `tags`, `check(snapshot)`, and two
properties that tell the engine what to fetch:

- **`needs`**: any of `elements`, `properties`, `classifications`, `layers`,
  `zones`, `story`, `ifc`. Ask only for what you use. Each one costs an API call,
  and `properties` is the one that can crash Archicad.
- **`needed_properties`**: the exact property names to fetch, so the engine can
  request them in one batch.

`archicad_mcp.criteria` is importable without a connection. A custom rule can
evaluate a `find_elements`-style comparison over an `ElementInfo` with
`Cell.from_value` and `comparison_matches`, which is what `applies_to.where`
does, so a plugin rule and a YAML rule agree on what "empty" or "equal" means.

`ElementInfo.not_read` names, per element, the properties (and `layer` for the
layer) that could not be read, with the reason. A plugin rule that reads
`e.properties` or `e.layer` should use the shared helper of the built-in rules,
`split_unread` and `checked_result` in `archicad_mcp.rules.builtin.base`, so an
unread value is not checked as missing and the rule fails or skips as the
built-in rules do.

Plugin import failures are caught and reported through `list_rules`; user code
never takes the server down.

## Scoring

`audit_delivery_readiness` and `run_rule` return a
[verdict](../src/archicad_mcp/rules/types.py):

```json
{
  "score": 67,
  "pass": false,
  "results": [
    {"rule": "walls-fire-rating", "pass": false, "severity": "error",
     "message": "12 element(s) missing required property 'OFFICE/Fire Rating'",
     "failures": 12, "guids": ["..."]}
  ]
}
```

- **`score`**: percentage of non-skipped rules that passed, rounded. All rules
  count equally regardless of severity. No rules to score means `100`.
- **`pass`**: true when every non-skipped **`error`** rule passed. Warnings drag
  the score down but never fail the audit.
- **`guids`**: feed these to `highlight_failures` to see them in the Archicad
  window, or `create_issues_from_failures` to file them as issues. Both need Tapir.
- **`via`**: on `unique-value` and `value-pattern` only, which read answered (see
  [above](#how-unique-value-and-value-pattern-read)).

Skipped rules (an IFC rule with no Tapir, say) are excluded from the score rather
than counted as failures.
