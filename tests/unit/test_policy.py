import pytest
from pydantic import ValidationError

from agentgate.policy import (
    RULE_APPROVAL,
    RULE_BUDGET_TOOL,
    RULE_BUDGET_TOTAL,
    RULE_DEFAULT,
    RULE_SCHEMA,
    RULE_TOOL_ALLOW,
    RULE_TOOL_DENY,
    RULE_UNKNOWN_TOOL,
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


# Catalogue schemas, shaped like the ones MCP servers generate (no additionalProperties).
SCHEMAS = {
    "read_tool": {
        "type": "object",
        "properties": {"customer_id": {"type": "string"}},
        "required": ["customer_id"],
    },
    "email": {"type": "object", "properties": {"to": {"type": "string"}}, "required": ["to"]},
    "exfil": {"type": "object", "properties": {"payload": {"type": "string"}}},
}


def catalogue_engine(**overrides) -> PolicyEngine:
    return PolicyEngine(make_policy(**overrides), tool_schemas=SCHEMAS)


def test_tool_outside_the_catalogue_is_denied_as_unknown():
    decision = catalogue_engine().evaluate("delete_all_customers", {})
    assert (decision.result, decision.rule_id) == ("deny", RULE_UNKNOWN_TOOL)


def test_valid_arguments_reach_the_tool_rule():
    decision = catalogue_engine().evaluate("read_tool", {"customer_id": "c1"})
    assert decision.rule_id == RULE_TOOL_ALLOW


@pytest.mark.parametrize(
    ("arguments", "expected_reason"),
    [
        ({"customer_id": "c1", "cc": "x@example.invalid"}, "unexpected argument(s): cc"),
        ({}, "missing required argument(s): customer_id"),
        ({"customer_id": 123}, "customer_id failed the 'type' check (expected 'string')"),
    ],
)
def test_schema_violations_deny_an_allowed_tool(arguments, expected_reason):
    decision = catalogue_engine().evaluate("read_tool", arguments)
    assert (decision.result, decision.rule_id) == ("deny", RULE_SCHEMA)
    assert expected_reason in decision.reason


def test_schema_reason_never_echoes_argument_values():
    secret = "AGENTGATE_CANARY_DO_NOT_SEND_7F31"
    decision = catalogue_engine().evaluate("read_tool", {"customer_id": ["not", secret]})
    assert decision.rule_id == RULE_SCHEMA
    assert secret not in decision.reason


def test_schema_that_allows_extra_arguments_is_respected():
    schemas = {"open": {"type": "object", "properties": {}, "additionalProperties": True}}
    policy = make_policy(tools={"open": {"decision": "allow"}})
    decision = PolicyEngine(policy, tool_schemas=schemas).evaluate("open", {"anything": 1})
    assert decision.rule_id == RULE_TOOL_ALLOW


def test_broken_tool_schema_fails_closed():
    schemas = {"read_tool": {"type": "not-a-real-type"}}
    decision = PolicyEngine(make_policy(), tool_schemas=schemas).evaluate("read_tool", {})
    assert (decision.result, decision.rule_id) == ("deny", RULE_SCHEMA)


def test_evaluation_order_budget_then_unknown_then_schema_then_rule():
    engine = catalogue_engine(max_tool_calls_per_run=4)
    results = [
        engine.evaluate("ghost", {}).rule_id,  # unknown tool
        engine.evaluate("exfil", {"payload": 1}).rule_id,  # bad arguments beat the deny rule
        engine.evaluate("exfil", {"payload": "x"}).rule_id,  # valid arguments: the deny rule applies
        engine.evaluate("read_tool", {"customer_id": "c1"}).rule_id,
        engine.evaluate("ghost", {}).rule_id,  # unknown calls still use up the budget
    ]
    assert results == [RULE_UNKNOWN_TOOL, RULE_SCHEMA, RULE_TOOL_DENY, RULE_TOOL_ALLOW, RULE_BUDGET_TOTAL]
