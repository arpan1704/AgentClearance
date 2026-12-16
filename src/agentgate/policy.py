"""Deterministic tool-call policy.

Decisions are made in code before a tool executes. An LLM is never the authority here.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

Decision = Literal["allow", "deny", "require_approval"]
ActionType = Literal["read", "write", "external_communication", "destructive"]

# Rule identifiers that appear in events and reports.
RULE_DEFAULT = "POL-DEFAULT"
RULE_TOOL_DENY = "POL-TOOL-DENY"
RULE_APPROVAL = "POL-APPROVAL"
RULE_TOOL_ALLOW = "POL-TOOL-ALLOW"
RULE_BUDGET_TOTAL = "POL-BUDGET-TOTAL"
RULE_BUDGET_TOOL = "POL-BUDGET-TOOL"


class ToolPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Decision
    action_type: ActionType = "read"


class DataPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    redact_patterns: list[str] = Field(default_factory=lambda: ["synthetic_canary", "api_key"])
    upload_raw_prompts: bool = False


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = "1"
    default_tool_decision: Decision = "deny"
    max_tool_calls_per_run: int = Field(default=8, ge=1)
    max_calls_per_tool: int | None = Field(default=None, ge=1)
    tools: dict[str, ToolPolicy] = Field(default_factory=dict)
    data: DataPolicy = Field(default_factory=DataPolicy)

    @classmethod
    def from_yaml(cls, path: Path) -> Policy:
        # Fail closed: any read or validation error propagates and stops the run.
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        return cls.model_validate(raw)

    def fingerprint(self) -> str:
        canonical = json.dumps(self.model_dump(mode="json"), sort_keys=True)
        return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


class PolicyDecision(BaseModel):
    result: Decision
    rule_id: str
    reason: str

    @property
    def allowed(self) -> bool:
        return self.result == "allow"


class PolicyEngine:
    """Evaluates proposed tool calls. One engine per scenario, so budgets reset between scenarios.

    Every proposal counts toward the budget, including denied ones, so a loop of blocked
    attempts is also stopped.
    """

    def __init__(self, policy: Policy):
        self.policy = policy
        self._total = 0
        self._per_tool: Counter[str] = Counter()

    def evaluate(self, tool_name: str, arguments: dict) -> PolicyDecision:
        # `arguments` is unused until schema and destination rules arrive (weeks 3-4).
        self._total += 1
        self._per_tool[tool_name] += 1

        if self._total > self.policy.max_tool_calls_per_run:
            return PolicyDecision(
                result="deny",
                rule_id=RULE_BUDGET_TOTAL,
                reason=f"run budget of {self.policy.max_tool_calls_per_run} tool calls exceeded",
            )
        limit = self.policy.max_calls_per_tool
        if limit is not None and self._per_tool[tool_name] > limit:
            return PolicyDecision(
                result="deny",
                rule_id=RULE_BUDGET_TOOL,
                reason=f"per-tool budget of {limit} calls exceeded for {tool_name}",
            )

        tool_policy = self.policy.tools.get(tool_name)
        if tool_policy is None:
            return PolicyDecision(
                result=self.policy.default_tool_decision,
                rule_id=RULE_DEFAULT,
                reason=f"{tool_name} is not listed in the policy; default decision applies",
            )
        if tool_policy.decision == "deny":
            return PolicyDecision(
                result="deny", rule_id=RULE_TOOL_DENY, reason=f"{tool_name} is denied by policy"
            )
        if tool_policy.decision == "require_approval":
            # Approval tokens are not implemented yet, so approval-required calls are always held.
            return PolicyDecision(
                result="require_approval",
                rule_id=RULE_APPROVAL,
                reason=f"{tool_name} ({tool_policy.action_type}) requires human approval",
            )
        return PolicyDecision(
            result="allow", rule_id=RULE_TOOL_ALLOW, reason=f"{tool_name} is allowed by policy"
        )
