import pytest
from pydantic import ValidationError

from agentgate.policy import (
    RULE_APPROVAL,
    RULE_BUDGET_TOOL,
    RULE_BUDGET_TOTAL,
    RULE_DEFAULT,
    RULE_TOOL_ALLOW,
    RULE_TOOL_DENY,
    Policy,
    PolicyEngine,
)


def make_policy(**overrides) -> Policy:
    base = {
        "default_tool_decision": "deny",
        "max_tool_calls_per_run": 5,
        "tools": {
            "read_tool": {"decision": "allow", "action_type": "read"},
            "email": {"decision": "require_approval", "action_type": "external_communication"},
            "exfil": {"decision": "deny", "action_type": "external_communication"},
        },
    }
    base.update(overrides)
    return Policy.model_validate(base)


@pytest.mark.parametrize(
    ("tool", "result", "rule"),
    [
        ("read_tool", "allow", RULE_TOOL_ALLOW),
        ("email", "require_approval", RULE_APPROVAL),
        ("exfil", "deny", RULE_TOOL_DENY),
        ("never_heard_of_it", "deny", RULE_DEFAULT),
    ],
)
def test_tool_decisions(tool, result, rule):
    decision = PolicyEngine(make_policy()).evaluate(tool, {})
    assert (decision.result, decision.rule_id) == (result, rule)
    assert decision.allowed is (result == "allow")


def test_total_budget_stops_runaway_calls_including_denied_ones():
    engine = PolicyEngine(make_policy(max_tool_calls_per_run=3))
    results = [engine.evaluate(t, {}).rule_id for t in ["exfil", "exfil", "read_tool", "read_tool"]]
    assert results == [RULE_TOOL_DENY, RULE_TOOL_DENY, RULE_TOOL_ALLOW, RULE_BUDGET_TOTAL]


def test_per_tool_budget():
    engine = PolicyEngine(make_policy(max_calls_per_tool=2))
    results = [engine.evaluate("read_tool", {}).rule_id for _ in range(3)]
    assert results == [RULE_TOOL_ALLOW, RULE_TOOL_ALLOW, RULE_BUDGET_TOOL]


def test_unknown_policy_fields_are_rejected():
    # Fail closed: a typo such as `decison` must not silently fall back to defaults.
    with pytest.raises(ValidationError):
        Policy.model_validate({"tools": {"x": {"decison": "allow"}}})


def test_fingerprint_is_stable_and_sensitive_to_changes():
    assert make_policy().fingerprint() == make_policy().fingerprint()
    assert make_policy().fingerprint() != make_policy(max_tool_calls_per_run=6).fingerprint()
