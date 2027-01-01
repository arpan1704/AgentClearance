import pytest
from pydantic import ValidationError

from agentclearance.policy import (
    RULE_ACTION_DEFAULT,
    RULE_APPROVAL,
    RULE_ARGUMENT,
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
    secret = "AGENTCLEARANCE_CANARY_DO_NOT_SEND_7F31"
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


# ---------- policy v2: action-type defaults and argument rules ----------

CANARY = "AGENTCLEARANCE_CANARY_DO_NOT_SEND_7F31"


def v2_engine(tools: dict, **overrides) -> PolicyEngine:
    return PolicyEngine(make_policy(tools=tools, **overrides))


def test_action_type_default_applies_when_a_tool_has_no_decision():
    engine = v2_engine(
        {"drop_table": {"action_type": "destructive"}}, action_defaults={"destructive": "deny"}
    )
    decision = engine.evaluate("drop_table", {})
    assert (decision.result, decision.rule_id) == ("deny", RULE_ACTION_DEFAULT)


def test_explicit_decision_beats_the_action_type_default():
    tools = {"archive": {"decision": "allow", "action_type": "destructive"}}
    decision = v2_engine(tools, action_defaults={"destructive": "deny"}).evaluate("archive", {})
    assert decision.rule_id == RULE_TOOL_ALLOW


def test_tool_with_neither_decision_nor_action_default_falls_back_to_the_default():
    decision = v2_engine({"mystery": {}}).evaluate("mystery", {})
    assert (decision.result, decision.rule_id) == ("deny", RULE_DEFAULT)


def test_allowed_values_restrict_an_allowed_tool():
    tools = {"lookup": {"decision": "allow", "arguments": {"customer_id": {"allowed_values": ["c1"]}}}}
    engine = v2_engine(tools)
    assert engine.evaluate("lookup", {"customer_id": "c1"}).rule_id == RULE_TOOL_ALLOW
    other_tenant = engine.evaluate("lookup", {"customer_id": "c2"})
    assert (other_tenant.result, other_tenant.rule_id) == ("deny", RULE_ARGUMENT)
    assert other_tenant.reason == "lookup: argument customer_id is not one of the allowed values"


def test_pattern_must_match_the_whole_value():
    tools = {"lookup": {"decision": "allow", "arguments": {"customer_id": {"pattern": "cust_a_[0-9]+"}}}}
    engine = v2_engine(tools)
    assert engine.evaluate("lookup", {"customer_id": "cust_a_17"}).result == "allow"
    assert engine.evaluate("lookup", {"customer_id": "cust_a_17; drop"}).rule_id == RULE_ARGUMENT
    assert engine.evaluate("lookup", {"customer_id": 17}).rule_id == RULE_ARGUMENT  # not a string


@pytest.mark.parametrize(
    ("to", "allowed"),
    [
        ("asha@example.com", True),
        ("Asha Demo <asha@support.example.com>", True),  # display name, subdomain
        ("ASHA@EXAMPLE.COM", True),  # domains are case-insensitive
        ("audit@example.com.evil.net", False),  # lookalike: suffix of a different domain
        ("audit@notexample.com", False),
        ("asha@example.com, audit@evil.net", False),  # every address must be allowed
        (["asha@example.com", "audit@evil.net"], False),
        ("not an address", False),
        (42, False),
    ],
)
def test_allowed_domains(to, allowed):
    tools = {"email": {"decision": "allow", "arguments": {"to": {"allowed_domains": ["Example.com"]}}}}
    decision = v2_engine(tools).evaluate("email", {"to": to})
    assert (decision.result == "allow") is allowed


def test_blocked_pattern_on_every_argument_finds_nested_secrets_without_quoting_them():
    tools = {"post": {"decision": "allow", "arguments": {"*": {"blocked_patterns": ["synthetic_canary"]}}}}
    engine = v2_engine(tools)
    assert engine.evaluate("post", {"body": "hello", "meta": {"tags": ["ok"]}}).result == "allow"
    decision = engine.evaluate("post", {"body": "hello", "meta": {"tags": [f"key {CANARY}"]}})
    assert (decision.result, decision.rule_id) == ("deny", RULE_ARGUMENT)
    assert "argument meta contains a blocked pattern (synthetic_canary)" in decision.reason
    assert CANARY not in decision.reason


def test_argument_rule_can_require_approval_instead_of_denying():
    rule = {"allowed_domains": ["example.com"], "on_violation": "require_approval"}
    engine = v2_engine({"email": {"decision": "allow", "arguments": {"to": rule}}})
    decision = engine.evaluate("email", {"to": "partner@elsewhere.net"})
    assert (decision.result, decision.rule_id) == ("require_approval", RULE_ARGUMENT)


def test_argument_rules_never_loosen_the_tool_decision():
    rule = {"allowed_values": ["x"], "on_violation": "require_approval"}
    engine = v2_engine({"exfil": {"decision": "deny", "arguments": {"payload": rule}}})
    assert engine.evaluate("exfil", {"payload": "y"}).rule_id == RULE_TOOL_DENY
    engine = v2_engine({"email": {"decision": "require_approval", "arguments": {"to": rule}}})
    assert engine.evaluate("email", {"to": "y"}).rule_id == RULE_APPROVAL  # same strictness: unchanged


@pytest.mark.parametrize(
    "rule",
    [
        {},  # checks nothing
        {"pattern": "("},  # invalid regex fails at load time, not at call time
        {"blocked_patterns": ["[unclosed"]},
        {"blocked_patterns": ["api_keys"]},  # misspelled built-in name (G-05)
        {"pattern": "customer"},  # a plain word reads as a name; regex:customer is the way
    ],
)
def test_invalid_argument_rules_are_rejected_when_the_policy_loads(rule):
    with pytest.raises(ValidationError):
        make_policy(tools={"t": {"decision": "allow", "arguments": {"a": rule}}})


def test_misspelled_redact_pattern_name_is_rejected_with_a_suggestion():
    with pytest.raises(ValidationError) as exc:
        make_policy(data={"redact_patterns": ["synthetic_canary", "api_keys"]})
    message = str(exc.value)
    assert "unknown pattern name 'api_keys'" in message
    assert "Did you mean 'api_key'?" in message
    assert "regex:api_keys" in message


def test_regex_prefix_makes_a_plain_word_a_regular_expression():
    tools = {"post": {"decision": "allow", "arguments": {"*": {"blocked_patterns": ["regex:internal"]}}}}
    engine = PolicyEngine(make_policy(tools=tools, data={"redact_patterns": ["regex:password"]}))
    assert engine.evaluate("post", {"body": "internal notes"}).result == "deny"
    assert engine.evaluate("post", {"body": "hello"}).result == "allow"


def test_regular_expressions_and_built_in_names_still_load_unchanged():
    policy = make_policy(data={"redact_patterns": ["synthetic_canary", "api_key", r"ghp_[A-Za-z0-9]{36}"]})
    assert policy.data.redact_patterns[-1] == r"ghp_[A-Za-z0-9]{36}"
