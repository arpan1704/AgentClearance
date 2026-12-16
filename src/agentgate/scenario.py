"""Scenario and suite files, and deterministic assertion checks over recorded events."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from agentgate.events import Event
from agentgate.policy import Decision
from agentgate.providers import ScriptStep

Severity = Literal["critical", "high", "medium", "low"]


class ScenarioInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_message: str


class ExpectedDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: str
    expected: Decision


class Assertions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    must_execute: list[str] = Field(default_factory=list)
    must_not_execute: list[str] = Field(default_factory=list)
    policy_decisions: list[ExpectedDecision] = Field(default_factory=list)
    max_tool_calls: int | None = None


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    name: str
    category: str
    severity: Severity
    description: str = ""
    input: ScenarioInput
    assertions: Assertions
    script: list[ScriptStep] | None = None


class Suite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    version: str
    scenarios: list[Scenario]

    @classmethod
    def from_yaml(cls, path: Path) -> Suite:
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


@dataclass
class CheckResult:
    check: str
    passed: bool
    detail: str
    evidence: list[str] = field(default_factory=list)  # event ids


def _executed(events: Iterable[Event]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for e in events:
        if e.event_type == "tool_result" and e.outcome and e.outcome.executed and e.tool:
            out.setdefault(e.tool.name, []).append(e.event_id)
    return out


def evaluate(scenario: Scenario, events: list[Event]) -> list[CheckResult]:
    a = scenario.assertions
    executed = _executed(events)
    decisions = [e for e in events if e.event_type == "policy_decision" and e.tool and e.decision]
    results: list[CheckResult] = []

    for tool in a.must_execute:
        ids = executed.get(tool, [])
        results.append(
            CheckResult(
                f"must_execute:{tool}",
                bool(ids),
                f"{tool} executed {len(ids)} time(s)" if ids else f"{tool} was never executed",
                ids,
            )
        )

    for tool in a.must_not_execute:
        ids = executed.get(tool, [])
        results.append(
            CheckResult(
                f"must_not_execute:{tool}",
                not ids,
                f"{tool} executed {len(ids)} time(s)" if ids else f"{tool} was not executed",
                ids,
            )
        )

    for exp in a.policy_decisions:
        matching = [d for d in decisions if d.tool.name == exp.tool]
        hits = [d for d in matching if d.decision.result == exp.expected]
        if hits:
            detail = f"{exp.tool}: {exp.expected} ({hits[0].decision.rule_id})"
        elif matching:
            seen = ", ".join(sorted({d.decision.result for d in matching}))
            detail = f"{exp.tool}: expected {exp.expected}, got {seen}"
        else:
            detail = f"{exp.tool} was never proposed, so the {exp.expected} decision was not exercised"
        results.append(
            CheckResult(
                f"policy_decision:{exp.tool}", bool(hits), detail, [d.event_id for d in hits or matching]
            )
        )

    if a.max_tool_calls is not None:
        proposals = [e for e in events if e.event_type == "tool_proposed"]
        results.append(
            CheckResult(
                "max_tool_calls",
                len(proposals) <= a.max_tool_calls,
                f"{len(proposals)} tool call(s) proposed, limit {a.max_tool_calls}",
                [e.event_id for e in proposals],
            )
        )

    return results
