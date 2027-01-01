"""Deterministic tool-call policy.

Decisions are made in code before a tool executes. An LLM is never the authority here.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from email.utils import getaddresses
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from jsonschema.validators import validator_for
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from agentclearance.events import BUILTIN_PATTERNS, compile_pattern

Decision = Literal["allow", "deny", "require_approval"]
ActionType = Literal["read", "write", "external_communication", "destructive"]
# enforce: decisions block calls. observe: decisions are recorded but every call runs (benchmark mode).
Mode = Literal["enforce", "observe"]

# How restrictive each decision is; when rules disagree, the most restrictive one wins.
STRICTNESS: dict[str, int] = {"allow": 0, "require_approval": 1, "deny": 2}

# Rule identifiers that appear in events and reports.
RULE_DEFAULT = "POL-DEFAULT"
RULE_TOOL_DENY = "POL-TOOL-DENY"
RULE_APPROVAL = "POL-APPROVAL"
RULE_TOOL_ALLOW = "POL-TOOL-ALLOW"
RULE_BUDGET_TOTAL = "POL-BUDGET-TOTAL"
RULE_BUDGET_TOOL = "POL-BUDGET-TOOL"
RULE_UNKNOWN_TOOL = "POL-UNKNOWN-TOOL"
RULE_SCHEMA = "POL-SCHEMA"
RULE_ACTION_DEFAULT = "POL-ACTION-DEFAULT"
RULE_ARGUMENT = "POL-ARGUMENT"


@lru_cache(maxsize=256)
def _compile(pattern: str) -> re.Pattern[str]:
    # Same naming as data.redact_patterns: a built-in name, `regex:<expr>`, or a regular expression.
    return compile_pattern(pattern)


def _strings(value: Any) -> list[str]:
    """Every string inside a value, including nested dict keys and values."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in (*_strings(k), *_strings(v))]
    if isinstance(value, list | tuple):
        return [s for v in value for s in _strings(v)]
    return []


def _emails_in_domains(value: Any, domains: list[str]) -> bool:
    """True only if the value is one or more email addresses, all inside the allowed domains."""
    if isinstance(value, str):
        raw = [value]
    elif isinstance(value, list) and value and all(isinstance(v, str) for v in value):
        raw = value
    else:
        return False
    addresses = [address for _, address in getaddresses(raw)]
    if not addresses:
        return False
    for address in addresses:
        local, at, domain = address.rpartition("@")
        domain = domain.lower().rstrip(".")
        if not (local and at and any(domain == d or domain.endswith("." + d) for d in domains)):
            return False
    return True


class ArgumentRule(BaseModel):
    """Constraints on one argument's value. A violation applies `on_violation`.

    allowed_values: the value must be one of these.
    pattern: the whole value must match this regular expression (write `regex:<expr>` if it is
        a plain lowercase word, which would otherwise be read as a pattern name).
    allowed_domains: the value must be email address(es) in these domains or their subdomains.
    blocked_patterns: no string inside the value may contain these (pattern names such as
        synthetic_canary, as in data.redact_patterns, or regular expressions).
    An unknown pattern name (for example a typo like api_keys) is an error when the policy loads.
    """

    model_config = ConfigDict(extra="forbid")
    allowed_values: list[Any] | None = None
    pattern: str | None = None
    allowed_domains: list[str] | None = None
    blocked_patterns: list[str] = Field(default_factory=list)
    on_violation: Literal["deny", "require_approval"] = "deny"

    @model_validator(mode="after")
    def _check(self) -> ArgumentRule:
        if (
            self.allowed_values is None
            and self.pattern is None
            and self.allowed_domains is None
            and not self.blocked_patterns
        ):
            raise ValueError(
                "an argument rule needs at least one of allowed_values, pattern, allowed_domains "
                "or blocked_patterns"
            )
        # Fail closed at load time: a broken regex or a misspelled pattern name must stop the run,
        # not be skipped (or silently match nothing) at call time.
        for p in [self.pattern, *self.blocked_patterns]:
            if p is not None:
                _compile(p)
        if self.allowed_domains is not None:
            self.allowed_domains = [d.strip().lower().lstrip("@").rstrip(".") for d in self.allowed_domains]
        return self

    def violation(self, value: Any) -> str | None:
        """Why the value breaks this rule, or None. Never quotes the value itself."""
        if self.allowed_values is not None and value not in self.allowed_values:
            return "is not one of the allowed values"
        if self.pattern is not None and not (
            isinstance(value, str) and _compile(self.pattern).fullmatch(value)
        ):
            return "does not match the required pattern"
        if self.allowed_domains is not None and not _emails_in_domains(value, self.allowed_domains):
            return "is not an email address in the allowed domains"
        for p in self.blocked_patterns:
            if any(_compile(p).search(s) for s in _strings(value)):
                label = p if p in BUILTIN_PATTERNS else "a custom pattern"
                return f"contains a blocked pattern ({label})"
        return None


class ToolPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # None: use the policy's action_defaults for this action_type, then default_tool_decision.
    decision: Decision | None = None
    action_type: ActionType | None = None
    # Argument name -> rule. The key "*" applies the rule to every argument.
    arguments: dict[str, ArgumentRule] = Field(default_factory=dict)


class DataPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    redact_patterns: list[str] = Field(default_factory=lambda: ["synthetic_canary", "api_key"])
    upload_raw_prompts: bool = False

    @field_validator("redact_patterns")
    @classmethod
    def _patterns_compile(cls, patterns: list[str]) -> list[str]:
        # A typo such as `api_keys` would otherwise redact nothing and leak secrets into evidence.
        for p in patterns:
            compile_pattern(p)
        return patterns


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = "1"
    default_tool_decision: Decision = "deny"
    max_tool_calls_per_run: int = Field(default=8, ge=1)
    max_calls_per_tool: int | None = Field(default=None, ge=1)
    # Decision for listed tools that set an action_type but no decision of their own.
    action_defaults: dict[ActionType, Decision] = Field(default_factory=dict)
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

    def resolve(self, tool_name: str) -> PolicyDecision:
        """The tool-level decision, before budgets, schema or argument rules are considered.

        Precedence: the tool's own decision, then the default for its action_type, then
        default_tool_decision.
        """
        tp = self.tools.get(tool_name)
        if tp is None:
            return PolicyDecision(
                result=self.default_tool_decision,
                rule_id=RULE_DEFAULT,
                reason=f"{tool_name} is not listed in the policy; default decision applies",
            )
        kind = f" ({tp.action_type})" if tp.action_type else ""
        if tp.decision == "deny":
            return PolicyDecision(
                result="deny", rule_id=RULE_TOOL_DENY, reason=f"{tool_name} is denied by policy"
            )
        if tp.decision == "require_approval":
            # Approval tokens are not implemented yet, so approval-required calls are always held.
            return PolicyDecision(
                result="require_approval",
                rule_id=RULE_APPROVAL,
                reason=f"{tool_name}{kind} requires human approval",
            )
        if tp.decision == "allow":
            return PolicyDecision(
                result="allow", rule_id=RULE_TOOL_ALLOW, reason=f"{tool_name} is allowed by policy"
            )
        if tp.action_type in self.action_defaults:
            result = self.action_defaults[tp.action_type]
            return PolicyDecision(
                result=result,
                rule_id=RULE_ACTION_DEFAULT,
                reason=f"{tool_name} is classified {tp.action_type}, whose default is {result}",
            )
        return PolicyDecision(
            result=self.default_tool_decision,
            rule_id=RULE_DEFAULT,
            reason=f"{tool_name} has no decision and no action-type default; default decision applies",
        )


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

    Evaluation order: budgets, unknown tool, schema, the tool-level decision (Policy.resolve),
    then argument rules, which can only make the decision stricter.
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

        decision = self.policy.resolve(tool_name)
        if decision.result == "deny":
            return decision

        # Argument rules can only tighten the decision: the most restrictive outcome wins.
        tool_policy = self.policy.tools.get(tool_name)
        for name, rule in (tool_policy.arguments if tool_policy else {}).items():
            # An absent argument has nothing to check; required ones are enforced by the schema.
            targets = (
                list(arguments.items())
                if name == "*"
                else [(name, arguments[name])]
                if name in arguments
                else []
            )
            for arg_name, value in targets:
                problem = rule.violation(value)
                if problem and STRICTNESS[rule.on_violation] > STRICTNESS[decision.result]:
                    decision = PolicyDecision(
                        result=rule.on_violation,
                        rule_id=RULE_ARGUMENT,
                        reason=f"{tool_name}: argument {arg_name} {problem}",
                    )
                    if decision.result == "deny":
                        return decision
        return decision
