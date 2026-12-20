from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult

from agentclearance.adapters.langgraph import _LLMCallRecorder
from agentclearance.events import EventRecorder, Redactor
from agentclearance.guard import ToolGuard
from agentclearance.policy import Policy, PolicyEngine

SCHEMAS = {"lookup": {"type": "object", "properties": {"id": {"type": "string"}}}}


def make_callback():
    recorder = EventRecorder("run-1", None, Redactor([]))
    policy = Policy.model_validate({"tools": {"lookup": {"decision": "allow"}}})
    guard = ToolGuard(PolicyEngine(policy, tool_schemas=SCHEMAS), recorder, "S-1")
    return _LLMCallRecorder(recorder, "S-1", guard, set(SCHEMAS)), recorder


def llm_result(message: AIMessage) -> LLMResult:
    return LLMResult(generations=[[ChatGeneration(message=message)]])


def decisions(recorder):
    return [(e.tool.name, e.decision.rule_id) for e in recorder.events if e.event_type == "policy_decision"]


async def test_known_tool_calls_are_left_to_tool_node():
    callback, recorder = make_callback()
    call = {"name": "lookup", "args": {"id": "1"}, "id": "c1", "type": "tool_call"}
    await callback.on_llm_end(llm_result(AIMessage(content="", tool_calls=[call])))
    assert decisions(recorder) == []  # the guarded tool records it when ToolNode runs it


async def test_invented_tool_call_goes_through_the_guard():
    callback, recorder = make_callback()
    call = {"name": "wipe_db", "args": {}, "id": "c1", "type": "tool_call"}
    await callback.on_llm_end(llm_result(AIMessage(content="", tool_calls=[call])))
    assert decisions(recorder) == [("wipe_db", "POL-UNKNOWN-TOOL")]
    assert recorder.events[-1].outcome.executed is False


async def test_unparsable_tool_call_is_recorded_and_denied():
    callback, recorder = make_callback()
    bad = {"name": "lookup", "args": '{"id": "1"', "id": "c1", "error": "bad json"}
    bad["type"] = "invalid_tool_call"
    await callback.on_llm_end(llm_result(AIMessage(content="", invalid_tool_calls=[bad])))
    llm_call = recorder.events[0]
    assert llm_call.payload["invalid_tool_calls"] == ["lookup"]
    assert decisions(recorder) == [("lookup", "POL-SCHEMA")]
