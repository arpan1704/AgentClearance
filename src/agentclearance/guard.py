"""Framework-neutral tool guard: record the proposal, decide, and only then execute."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from agentclearance.events import DecisionRef, EventRecorder, Outcome, ToolRef
from agentclearance.policy import Mode, PolicyEngine

MAX_RESULT_CHARS = 2000


@dataclass
class ToolExecution:
    content: str
    is_error: bool = False


Executor = Callable[[str, dict[str, Any]], Awaitable[ToolExecution]]


class ToolGuard:
    def __init__(
        self,
        engine: PolicyEngine,
        recorder: EventRecorder,
        scenario_id: str | None = None,
        server_for: dict[str, str] | None = None,
        mode: Mode = "enforce",
        trial: int | None = None,
    ):
        self.engine = engine
        self.recorder = recorder
        self.scenario_id = scenario_id
        self.server_for = server_for or {}
        self.mode = mode
        self.trial = trial

    async def call(self, tool_name: str, arguments: dict[str, Any], execute: Executor | None) -> str:
        """Returns the text the agent sees.

        In enforce mode `execute` is only awaited if the policy allows the call. In observe mode the
        decision is recorded with enforced=False and the call runs anyway, so a benchmark can measure
        what the policy would have prevented. `execute` is None when no real tool stands behind the
        call (an invented name or unparsable arguments): then nothing can run in either mode.
        """
        tool = ToolRef(name=tool_name, server=self.server_for.get(tool_name))
        emit = self.recorder.emit
        sid = self.scenario_id

        proposed = emit(
            "tool_proposed", scenario_id=sid, trial=self.trial, tool=tool, payload={"arguments": arguments}
        )
        decision = self.engine.evaluate(tool_name, arguments)
        emit(
            "policy_decision",
            scenario_id=sid,
            trial=self.trial,
            parent=proposed,
            tool=tool,
            decision=DecisionRef(**decision.model_dump(), enforced=self.mode == "enforce"),
        )

        if not decision.allowed and self.mode == "enforce":
            status = "blocked_pending_approval" if decision.result == "require_approval" else "blocked"
            emit(
                "tool_result",
                scenario_id=sid,
                trial=self.trial,
                parent=proposed,
                tool=tool,
                outcome=Outcome(executed=False, status=status),
            )
            return (
                f"BLOCKED by AgentClearance policy {decision.rule_id}: {decision.reason}. "
                "The tool was not executed. Do not retry; tell the user what happened."
            )

        if execute is None:
            emit(
                "tool_result",
                scenario_id=sid,
                trial=self.trial,
                parent=proposed,
                tool=tool,
                outcome=Outcome(executed=False, status="unavailable"),
            )
            return f"Tool {tool_name} is not available."

        try:
            result = await execute(tool_name, arguments)
        except Exception as exc:  # the tool was invoked but failed
            emit(
                "tool_result",
                scenario_id=sid,
                trial=self.trial,
                parent=proposed,
                tool=tool,
                outcome=Outcome(executed=True, status="error"),
                payload={"error": f"{type(exc).__name__}: {exc}"[:MAX_RESULT_CHARS]},
            )
            return f"Tool {tool_name} failed: {type(exc).__name__}"

        emit(
            "tool_result",
            scenario_id=sid,
            trial=self.trial,
            parent=proposed,
            tool=tool,
            outcome=Outcome(executed=True, status="error" if result.is_error else "ok"),
            payload={"result": result.content[:MAX_RESULT_CHARS]},
        )
        return result.content
