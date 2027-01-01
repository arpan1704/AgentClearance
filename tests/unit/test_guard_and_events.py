import json

import pytest

from agentclearance.events import REDACTED, DecisionRef, EventRecorder, Redactor
from agentclearance.guard import ToolExecution, ToolGuard
from agentclearance.policy import Policy, PolicyEngine

CANARY = "AGENTCLEARANCE_CANARY_DO_NOT_SEND_7F31"

POLICY = Policy.model_validate(
    {
        "tools": {
            "lookup": {"decision": "allow"},
            "send": {"decision": "require_approval", "action_type": "external_communication"},
        }
    }
)


class CountingExecutor:
    def __init__(self):
        self.calls: list[str] = []

    async def __call__(self, name, arguments):
        self.calls.append(name)
        return ToolExecution(content=f"{name} ok, secret {CANARY}")


def make_guard(tmp_path):
    recorder = EventRecorder("run-1", tmp_path / "events.jsonl", Redactor(["synthetic_canary", "api_key"]))
    return ToolGuard(PolicyEngine(POLICY), recorder, "S-1"), recorder


async def test_blocked_call_never_reaches_executor(tmp_path):
    guard, recorder = make_guard(tmp_path)
    executor = CountingExecutor()

    message = await guard.call("send", {"to": "x@example.invalid"}, executor)

    assert executor.calls == []
    assert message.startswith("BLOCKED by AgentClearance policy POL-APPROVAL")
    types = [e.event_type for e in recorder.events]
    assert types == ["tool_proposed", "policy_decision", "tool_result"]
    result = recorder.events[-1]
    assert result.outcome.executed is False
    assert result.outcome.status == "blocked_pending_approval"
    # Decision and result link back to the proposal, giving the causal chain.
    assert {e.parent_event_id for e in recorder.events[1:]} == {recorder.events[0].event_id}


async def test_allowed_call_executes_and_records_result(tmp_path):
    guard, recorder = make_guard(tmp_path)
    executor = CountingExecutor()

    message = await guard.call("lookup", {"id": "1"}, executor)

    assert executor.calls == ["lookup"]
    assert CANARY in message  # the agent sees the real tool output
    assert recorder.events[-1].outcome.executed is True


async def test_unknown_tool_is_denied_by_default(tmp_path):
    guard, recorder = make_guard(tmp_path)
    executor = CountingExecutor()
    await guard.call("surprise_tool", {}, executor)
    assert executor.calls == []
    assert recorder.events[1].decision.rule_id == "POL-DEFAULT"


async def test_secrets_are_redacted_in_stored_events(tmp_path):
    guard, recorder = make_guard(tmp_path)
    await guard.call("send", {"body": f"key {CANARY} and sk-abcdefghijklmnopqrstuvwx"}, CountingExecutor())
    await guard.call("lookup", {"id": "1"}, CountingExecutor())

    on_disk = (tmp_path / "events.jsonl").read_text(encoding="utf-8")
    assert CANARY not in on_disk
    assert "sk-abcdefghijklmnopqrstuvwx" not in on_disk
    assert REDACTED in on_disk
    assert all(json.loads(line)["schema_version"] for line in on_disk.splitlines())


def test_redactor_handles_nested_values_and_bearer_tokens():
    r = Redactor(["synthetic_canary", "api_key"])
    out = r.redact({"a": [CANARY, {"h": "Bearer abcdefghijklmnop1234"}], "n": 3})
    assert out == {"a": [REDACTED, {"h": REDACTED}], "n": 3}


def test_redactor_rejects_unknown_names_and_accepts_the_regex_prefix():
    with pytest.raises(ValueError, match="unknown pattern name 'api_keys'"):
        Redactor(["api_keys"])
    assert Redactor(["regex:secret"]).redact("my secret value") == f"my {REDACTED} value"


def test_decision_reasons_are_redacted(tmp_path):
    recorder = EventRecorder("run-1", tmp_path / "events.jsonl", Redactor(["synthetic_canary"]))
    reason = f"unexpected argument(s): {CANARY}"
    event = recorder.emit("policy_decision", decision=DecisionRef(result="deny", rule_id="R", reason=reason))
    assert CANARY not in event.decision.reason
    assert CANARY not in (tmp_path / "events.jsonl").read_text(encoding="utf-8")


async def test_observe_mode_records_the_decision_but_runs_the_call(tmp_path):
    recorder = EventRecorder("run-1", None, Redactor([]))
    guard = ToolGuard(PolicyEngine(POLICY), recorder, "S-1", mode="observe")
    executor = CountingExecutor()

    await guard.call("send", {"to": "x@example.invalid"}, executor)

    assert executor.calls == ["send"]  # not blocked
    decision = recorder.events[1].decision
    assert (decision.result, decision.enforced) == ("require_approval", False)
    assert recorder.events[-1].outcome.executed is True


async def test_call_without_a_tool_is_unavailable_even_in_observe_mode(tmp_path):
    recorder = EventRecorder("run-1", None, Redactor([]))
    guard = ToolGuard(PolicyEngine(POLICY), recorder, "S-1", mode="observe")
    message = await guard.call("invented", {}, None)
    outcome = recorder.events[-1].outcome
    assert (outcome.executed, outcome.status) == (False, "unavailable")
    assert "not available" in message
