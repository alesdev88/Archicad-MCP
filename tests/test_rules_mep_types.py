"""Rules scoped to "Unknown" and the native MEP elements it means on any Tapir.

Before Tapir 3.1.0 GetDetailsOfElements typed a native MEP element "Unknown"; from 3.1.0
it gives the MEP type, so a rule written for "Unknown" would otherwise check nothing.
"""
import pytest

from archicad_mcp.rules.builtin.base import AppliesTo
from archicad_mcp.rules.builtin.values import value_query
from archicad_mcp.rules.types import ElementInfo


def _element(kind: str) -> ElementInfo:
    return ElementInfo(guid="g", element_type=kind, layer=None, story=None,
                       classifications={}, properties={})


@pytest.mark.parametrize("wanted, kind, matches", [
    ("Unknown", "RigidSegment", True), ("Unknown", "Unknown", True),
    ("RigidSegment", "RigidSegment", True), ("RigidSegment", "Unknown", False),
    ("Unknown", "Wall", False), ("Wall", "Wall", True),
])
def test_a_rule_for_unknown_covers_the_mep_types(wanted, kind, matches):
    assert AppliesTo(element_type=wanted).matches(_element(kind)) is matches


@pytest.mark.parametrize("kind", ["Unknown", "Terminal"])
def test_a_rule_on_mep_elements_reads_the_elements_not_the_summary(kind):
    # Tapir's summary filters by element type and knows none of these.
    assert value_query(AppliesTo(element_type=kind), "Group/Name") is None
    assert value_query(AppliesTo(element_type="Wall"), "Group/Name") is not None
