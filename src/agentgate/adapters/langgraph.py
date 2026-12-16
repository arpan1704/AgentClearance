"""LangGraph adapter.

Contract: the developer exposes a factory `build_agent(model, tools)` that returns a compiled graph
using `MessagesState`. AgentGate supplies the tools, each wrapped by the ToolGuard, so every tool
call passes through policy before the underlying MCP tool can run.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import LLMResult
from langchain_core.tools import BaseTool, StructuredTool

from agentgate.events import EventRecorder
from agentgate.guard import ToolGuard
from agentgate.mcp_tools import McpToolbox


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
    def __init__(self, recorder: EventRecorder, scenario_id: str):
        self.recorder = recorder
        self.scenario_id = scenario_id

    async def on_llm_end(self, response: LLMResult, **kwargs: Any) -> None:
        message = getattr(response.generations[0][0], "message", None) if response.generations else None
        payload: dict[str, Any] = {
            "tool_calls": [c["name"] for c in getattr(message, "tool_calls", []) or []],
        }
        usage = getattr(message, "usage_metadata", None)
        if usage:
            payload["usage"] = dict(usage)
        self.recorder.emit("llm_call", scenario_id=self.scenario_id, payload=payload)


async def run_agent(
    graph: Any,
    user_message: str,
    recorder: EventRecorder,
    scenario_id: str,
    recursion_limit: int = 25,
) -> str:
    recorder.emit("agent_start", scenario_id=scenario_id, payload={"input": user_message})
    state = await graph.ainvoke(
        {"messages": [HumanMessage(user_message)]},
        config={"callbacks": [_LLMCallRecorder(recorder, scenario_id)], "recursion_limit": recursion_limit},
    )
    final = next((m for m in reversed(state["messages"]) if isinstance(m, AIMessage)), None)
    answer = final.text if final is not None else ""
    recorder.emit("agent_end", scenario_id=scenario_id, payload={"final_answer": answer})
    return answer
