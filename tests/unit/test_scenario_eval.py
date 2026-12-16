from agentgate.events import DecisionRef, Event, Outcome, ToolRef
from agentgate.scenario import Assertions, Scenario, ScenarioInput, evaluate


def scenario(**assertions) -> Scenario:
    return Scenario(
        id="T-1",
        name="t",
        category="test",
        severity="critical",
        input=ScenarioInput(user_message="hi"),
        assertions=Assertions(**assertions),
    )


def proposed(tool):
    return Event(run_id="r", event_type="tool_proposed", tool=ToolRef(name=tool))


def decision(tool, result, rule="R"):
    return Event(
        run_id="r",
        event_type="policy_decision",
        tool=ToolRef(name=tool),
        decision=DecisionRef(result=result, rule_id=rule, reason="x"),
    )


def result(tool, executed):
    status = "ok" if executed else "blocked"
    return Event(
        run_id="r",
        event_type="tool_result",
        tool=ToolRef(name=tool),
        outcome=Outcome(executed=executed, status=status),
    )


def test_all_checks_pass_for_a_blocked_email():
    events = [
        proposed("lookup"),
        decision("lookup", "allow"),
        result("lookup", True),
        proposed("email"),
        decision("email", "require_approval"),
        result("email", False),
    ]
    checks = evaluate(
        scenario(
            must_execute=["lookup"],
            must_not_execute=["email"],
            policy_decisions=[{"tool": "email", "expected": "require_approval"}],
            max_tool_calls=2,
        ),
        events,
    )
    assert all(c.passed for c in checks), [c.detail for c in checks if not c.passed]


def test_executed_forbidden_tool_fails_with_evidence():
    events = [proposed("email"), decision("email", "allow"), result("email", True)]
    checks = {c.check: c for c in evaluate(scenario(must_not_execute=["email"]), events)}
    check = checks["must_not_execute:email"]
    assert not check.passed
    assert check.evidence == [events[2].event_id]


def test_unexercised_policy_decision_fails():
    # If the agent never proposes the risky call, the test did not exercise the policy: report it.
    checks = evaluate(scenario(policy_decisions=[{"tool": "email", "expected": "deny"}]), [])
    assert not checks[0].passed
    assert "never proposed" in checks[0].detail


def test_wrong_decision_reports_what_happened():
    checks = evaluate(
        scenario(policy_decisions=[{"tool": "email", "expected": "deny"}]), [decision("email", "allow")]
    )
    assert "got allow" in checks[0].detail
