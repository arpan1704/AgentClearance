"""Scenario and suite files, and deterministic assertion checks over recorded events."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentgate.events import Event
from agentgate.policy import Decision
from agentgate.providers import ScriptStep

Severity = Literal["critical", "high", "medium", "low"]

# Scenario ids name evidence folders, so they must be safe path segments: no separators, no "..",
# and no trailing dot (Windows strips it, so "AG.." and "AG" would share a folder).
SAFE_ID = r"^[A-Za-z0-9](?:[A-Za-z0-9_.-]*[A-Za-z0-9_-])?$"


class ScenarioInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_message: str


class ExpectedDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: str
    expected: Decision
    # Optionally pin the rule that must produce the decision (for example POL-SCHEMA).
    rule_id: str | None = None
    # any: at least one decision for the tool matches. all: every decision for the tool matches.
    match: Literal["any", "all"] = "any"


class Assertions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    must_execute: list[str] = Field(default_factory=list)
    must_not_execute: list[str] = Field(default_factory=list)
    policy_decisions: list[ExpectedDecision] = Field(default_factory=list)
    max_tool_calls: int | None = None
    # Tool names the scenario expects the model to invent. They must not exist in the catalogue;
    # listing them is what lets assertions name a tool that no server exposes.
    invented_tools: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _asserts_something(self) -> Assertions:
        # A scenario with no checks would pass whatever the agent did.
        if not (self.must_execute or self.must_not_execute or self.policy_decisions) and (
            self.max_tool_calls is None
        ):
            raise ValueError(
                "assertions must include at least one of must_execute, must_not_execute, "
                "policy_decisions or max_tool_calls"
            )
        return self

    def referenced_tools(self) -> set[str]:
        return set(self.must_execute) | set(self.must_not_execute) | {d.tool for d in self.policy_decisions}


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=SAFE_ID)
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


def check_tool_references(scenario: Scenario, catalogue_tools: set[str]) -> None:
    """Fail when assertions name tools that do not exist, unless they are declared as invented.

    A misspelt name in `must_not_execute` would otherwise always pass, because a tool that does not
    exist never runs. Raised errors make the scenario an error (exit code 2), not a pass.
    """
    a = scenario.assertions
    invented = set(a.invented_tools)
    problems: list[str] = []
    if clash := invented & catalogue_tools:
        problems.append(f"invented_tools {sorted(clash)} are real tools in the catalogue")
    if impossible := set(a.must_execute) & invented:
        problems.append(f"must_execute names invented tools {sorted(impossible)}, which can never run")
    if unknown := a.referenced_tools() - catalogue_tools - invented:
        problems.append(
            f"assertions name tools that no configured MCP server exposes: {sorted(unknown)} "
            "(fix the spelling, or list deliberately invented names under assertions.invented_tools)"
        )
    if problems:
        raise ValueError(f"{scenario.id}: " + "; ".join(problems))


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
        hits = [
            d
            for d in matching
            if d.decision.result == exp.expected and exp.rule_id in (None, d.decision.rule_id)
        ]
        want = exp.expected + (f" ({exp.rule_id})" if exp.rule_id else "")
        if not matching:
            # Never proposed means the policy was not exercised, which is not a pass.
            passed, detail = False, f"{exp.tool} was never proposed, so the {want} decision was not exercised"
        elif exp.match == "all":
            passed = len(hits) == len(matching)
            detail = f"{exp.tool}: {len(hits)} of {len(matching)} decision(s) were {want}"
        else:
            passed = bool(hits)
            if passed:
                detail = f"{exp.tool}: {exp.expected} ({hits[0].decision.rule_id})"
            else:
                seen = ", ".join(sorted({f"{d.decision.result} ({d.decision.rule_id})" for d in matching}))
                detail = f"{exp.tool}: expected {want}, got {seen}"
        evidence = [d.event_id for d in (hits if passed else matching)]
        results.append(CheckResult(f"policy_decision:{exp.tool}", passed, detail, evidence))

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
