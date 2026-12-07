import dataclasses

import pytest

from archicad_mcp.rules.types import ElementInfo, ModelSnapshot, RuleResult, Verdict


def test_rule_result_is_verdicts_only():
    """Privacy guard: RuleResult must not grow fields that can carry raw model data.
    `via` names the read; `redacted_message` is the message without the model values a
    unique-value or value-pattern message names, and is what verdicts mode shows."""
    allowed = {"rule_id", "passed", "severity", "message",
               "failure_count", "failing_guids", "skipped", "skip_reason",
               "via", "redacted_message"}
    actual = {f.name for f in dataclasses.fields(RuleResult)}
    assert actual == allowed


def test_verdicts_mode_shows_the_redacted_message():
    r = RuleResult(rule_id="ids", passed=False, severity="error",
                   message="2 element(s) share 1 repeated value(s) of 'ID': 'X' (2)",
                   failure_count=2, failing_guids=("g-1", "g-2"),
                   redacted_message="2 element(s) share 1 repeated value(s) of 'ID'")
    v = Verdict(score=0, passed=False, results=(r,))
    assert v.to_dict()["results"][0]["message"].endswith("'X' (2)")
    assert v.to_dict(model_data=False)["results"][0]["message"] == r.redacted_message
    assert "redacted_message" not in v.to_dict()["results"][0]


def test_verdict_to_dict_round_trips():
    r = RuleResult(rule_id="walls-fire-rating", passed=False, severity="error",
                   message="1 element missing 'Fire Rating'",
                   failure_count=1, failing_guids=("g-1",))
    v = Verdict(score=50, passed=False, results=(r,))
    d = v.to_dict()
    assert d["score"] == 50
    assert d["pass"] is False
    assert d["results"][0]["rule"] == "walls-fire-rating"
    assert d["results"][0]["guids"] == ["g-1"]


def test_snapshot_defaults_are_empty_and_frozen():
    snap = ModelSnapshot()
    assert snap.elements == () and snap.ifc_properties is None
    with pytest.raises(dataclasses.FrozenInstanceError):
        snap.elements = ()  # type: ignore[misc]


def test_element_info_defaults():
    e = ElementInfo(guid="g-1")
    assert e.layer is None and e.properties == {}
