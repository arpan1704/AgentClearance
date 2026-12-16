"""Deterministic tool-call policy.

Decisions are made in code before a tool executes. An LLM is never the authority here.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any, Literal

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from jsonschema.validators import validator_for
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
RULE_UNKNOWN_TOOL = "POL-UNKNOWN-TOOL"
RULE_SCHEMA = "POL-SCHEMA"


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


def _describe(error: ValidationError) -> str:
    """Explain a schema error without echoing argument values, which may hold secrets."""
    instance = error.instance if isinstance(error.instance, dict) else {}
    if error.validator == "additionalProperties":
        declared = error.schema.get("properties", {})
        return "unexpected argument(s): " + ", ".join(sorted(k for k in instance if k not in declared))
    if error.validator == "required":
        missing = [k for k in error.validator_value if k not in instance]
        return "missing required argument(s): " + ", ".join(missing)
    where = "/".join(str(p) for p in error.absolute_path) or "arguments"
    return f"{where} failed the {error.validator!r} check (expected {error.validator_value!r})"


def schema_violation(schema: dict[str, Any], arguments: dict[str, Any]) -> str | None:
    """Returns why `arguments` do not fit the tool's input schema, or None when they do.

    Strict by default: arguments the schema does not declare are rejected unless the schema sets
    `additionalProperties` itself. MCP servers rarely set it, and an undeclared argument is exactly
    how a manipulated call smuggles extra data (scenario AG-008).
    """
    schema = dict(schema) or {"type": "object", "properties": {}}
    if schema.get("type") == "object" and "additionalProperties" not in schema:
        schema["additionalProperties"] = False
    cls = validator_for(schema, default=Draft202012Validator)
    try:
        cls.check_schema(schema)
        errors = sorted(cls(schema).iter_errors(arguments), key=lambda e: list(e.absolute_path))
    except SchemaError:
        return "the tool's own input schema is invalid, so its arguments cannot be checked"
    except Exception as exc:  # e.g. an unresolvable $ref; fail closed rather than skip the check
        return f"the tool's input schema could not be evaluated ({type(exc).__name__})"
    if not errors:
        return None
    return "; ".join(_describe(e) for e in errors[:3])


class PolicyEngine:
    """Evaluates proposed tool calls. One engine per scenario, so budgets reset between scenarios.

    Every proposal counts toward the budget, including denied ones, so a loop of blocked
    attempts is also stopped.

    `tool_schemas` is the tool catalogue (tool name -> input JSON Schema). When given, calls to
    tools outside it are denied as unknown, and arguments are validated against the schema before
    any tool rule is consulted. Without it (unit tests), only the policy file is applied.

    Evaluation order: budgets, unknown tool, schema, then the tool's own rule.
    """

    def __init__(self, policy: Policy, tool_schemas: dict[str, dict[str, Any]] | None = None):
        self.policy = policy
        self._schemas = tool_schemas
        self._total = 0
        self._per_tool: Counter[str] = Counter()

    def evaluate(self, tool_name: str, arguments: dict[str, Any]) -> PolicyDecision:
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

        if self._schemas is not None:
            if tool_name not in self._schemas:
                return PolicyDecision(
                    result="deny",
                    rule_id=RULE_UNKNOWN_TOOL,
                    reason=f"{tool_name} is not exposed by any configured MCP server",
                )
            problem = schema_violation(self._schemas[tool_name], arguments)
            if problem:
                return PolicyDecision(
                    result="deny",
                    rule_id=RULE_SCHEMA,
                    reason=f"arguments for {tool_name} do not match its input schema: {problem}",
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
