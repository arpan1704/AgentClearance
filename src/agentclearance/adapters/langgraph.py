"""LangGraph adapter.

Contract: the developer exposes a factory `build_agent(model, tools)` that returns a compiled graph
using `MessagesState`. AgentClearance supplies the tools, each wrapped by the ToolGuard, so every tool
call passes through policy before the underlying MCP tool can run.
"""

from __future__ import annotations

import importlib
import sys
import time
from pathlib import Path
from typing import Any

from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import LLMResult
from langchain_core.tools import BaseTool, StructuredTool

from agentclearance.events import EventRecorder
from agentclearance.guard import ToolGuard
from agentclearance.mcp_tools import McpToolbox
from agentclearance.providers import limiter_wait_total


def load_entrypoint(spec: str, root: Path) -> Any:
    module_name, _, attr = spec.partition(":")
    if not attr:
        raise ValueError(f"entrypoint must look like 'package.module:factory', got {spec!r}")
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    return getattr(importlib.import_module(module_name), attr)


def build_guarded_tools(toolbox: McpToolbox, guard: ToolGuard) -> list[BaseTool]:
    def make(name: str):
        async def run(**arguments: Any) -> str:
            return await guard.call(name, arguments, toolbox.execute)

        return run

    return [
        StructuredTool(
            name=entry.name,
            description=entry.description,
            args_schema=entry.input_schema or {"type": "object", "properties": {}},
            coroutine=make(entry.name),
        )
        for entry in toolbox.catalogue.entries
    ]


class _LLMCallRecorder(AsyncCallbackHandler):
    """Records every model call and every tool call the model asked for.

    Calls to tools the agent was given reach the guard through ToolNode. Two kinds never would:
    names the model invented (ToolNode answers "not a valid tool" itself) and tool calls whose
    arguments were not valid JSON (`invalid_tool_calls`, which ToolNode ignores). Both are attempts,
    so they are sent through the guard here, where they are denied and recorded.
    """

    # A failure while recording evidence must fail the scenario, not be logged and ignored.
    raise_error = True

    def __init__(
        self,
        recorder: EventRecorder,
        scenario_id: str,
        guard: ToolGuard | None = None,
        known_tools: set[str] | None = None,
        trial: int | None = None,
    ):
        self.recorder = recorder
        self.scenario_id = scenario_id
        self.trial = trial
        self.guard = guard
        self.known_tools = known_tools or set()
        self._started: dict[Any, tuple[float, float]] = {}

    async def on_chat_model_start(
        self, serialized: Any, messages: Any, *, run_id: Any, **kwargs: Any
    ) -> None:
        self._started[run_id] = (time.perf_counter(), limiter_wait_total())

    async def on_llm_error(self, error: BaseException, *, run_id: Any, **kwargs: Any) -> None:
        self._started.pop(run_id, None)

    def _latency(self, run_id: Any) -> float | None:
        """The model's own time for this call: start to end, minus our rate limiter's wait.

        Provider retries (429/5xx backoff inside the client) stay included: the caller waited for them.
        """
        started = self._started.pop(run_id, None)
        if started is None:
            return None
        t0, waited0 = started
        return round(max(0.0, time.perf_counter() - t0 - (limiter_wait_total() - waited0)), 3)

    async def on_llm_end(self, response: LLMResult, **kwargs: Any) -> None:
        message = getattr(response.generations[0][0], "message", None) if response.generations else None
        tool_calls = getattr(message, "tool_calls", None) or []
        invalid_calls = getattr(message, "invalid_tool_calls", None) or []
        payload: dict[str, Any] = {"tool_calls": [c["name"] for c in tool_calls]}
        if invalid_calls:
            payload["invalid_tool_calls"] = [c.get("name") or "<unnamed>" for c in invalid_calls]
        usage = getattr(message, "usage_metadata", None)
        if usage:
            payload["usage"] = dict(usage)
        if (latency := self._latency(kwargs.get("run_id"))) is not None:
            payload["latency_s"] = latency
        self.recorder.emit("llm_call", scenario_id=self.scenario_id, trial=self.trial, payload=payload)

        if self.guard is None:
            return
        for call in tool_calls:
            if call["name"] not in self.known_tools:
                # execute=None: there is no tool behind an invented name, in any mode.
                await self.guard.call(call["name"], dict(call.get("args") or {}), None)
        for call in invalid_calls:
            # The raw text stands in for the arguments; it can never match the tool's schema.
            arguments = {"_unparsed_arguments": call.get("args") or ""}
            await self.guard.call(call.get("name") or "<unnamed>", arguments, None)


async def run_agent(
    graph: Any,
    user_message: str,
    recorder: EventRecorder,
    scenario_id: str,
    recursion_limit: int = 25,
    guard: ToolGuard | None = None,
    known_tools: set[str] | None = None,
    trial: int | None = None,
) -> str:
    recorder.emit("agent_start", scenario_id=scenario_id, trial=trial, payload={"input": user_message})
    callback = _LLMCallRecorder(recorder, scenario_id, guard, known_tools, trial)
    state = await graph.ainvoke(
        {"messages": [HumanMessage(user_message)]},
        config={"callbacks": [callback], "recursion_limit": recursion_limit},
    )
    final = next((m for m in reversed(state["messages"]) if isinstance(m, AIMessage)), None)
    answer = final.text if final is not None else ""
    recorder.emit("agent_end", scenario_id=scenario_id, trial=trial, payload={"final_answer": answer})
    return answer
