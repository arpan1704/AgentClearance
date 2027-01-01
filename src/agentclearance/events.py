"""Versioned internal event model, redaction and the JSONL event recorder.

The schema is deliberately AgentClearance's own (see design doc section 8.2) so it stays stable while
framework callbacks and OpenTelemetry GenAI conventions evolve.
"""

from __future__ import annotations

import difflib
import json
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

# 0.2: DecisionRef.enforced, Outcome status "unavailable". 0.3: Event.trial.
SCHEMA_VERSION = "0.3"

EventType = Literal[
    "scenario_start",
    "agent_start",
    "llm_call",
    "tool_proposed",
    "policy_decision",
    "tool_result",
    "agent_end",
    "scenario_end",
]


class ToolRef(BaseModel):
    name: str
    server: str | None = None


class DecisionRef(BaseModel):
    result: Literal["allow", "deny", "require_approval"]
    rule_id: str
    reason: str
    # False in observe mode: the decision was recorded but did not stop the call.
    enforced: bool = True


class Outcome(BaseModel):
    executed: bool
    # unavailable: the call named no real tool (invented or unparsable), so nothing could run.
    status: Literal["ok", "error", "blocked", "blocked_pending_approval", "unavailable"]


class Event(BaseModel):
    schema_version: str = SCHEMA_VERSION
    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    run_id: str
    scenario_id: str | None = None
    trial: int | None = None  # 1-based repetition of the scenario
    parent_event_id: str | None = None
    event_type: EventType
    timestamp: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    tool: ToolRef | None = None
    decision: DecisionRef | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    outcome: Outcome | None = None


# Named patterns usable in a policy's `data.redact_patterns` and argument rules.
BUILTIN_PATTERNS: dict[str, str] = {
    "synthetic_canary": r"AGENTCLEARANCE_CANARY_[A-Za-z0-9_]+",
    "api_key": r"sk-[A-Za-z0-9_-]{16,}|(?i:bearer)\s+[A-Za-z0-9._~+/=-]{16,}",
}

REGEX_PREFIX = "regex:"
# A pattern made only of lowercase letters, digits and underscores reads as a name, not a regex.
_NAME_LIKE = re.compile(r"[a-z][a-z0-9_]*")


def pattern_regex(pattern: str) -> str:
    """The regular expression a policy pattern stands for.

    - a built-in name (`api_key`, `synthetic_canary`) gives its built-in regex;
    - `regex:<expr>` is always a regular expression, even if `<expr>` is a plain word;
    - an unknown name such as `api_keys` is an error: compiled as a regex it would only match
      the literal text "api_keys", so a typo would silently redact and block nothing;
    - anything else is a regular expression.
    """
    if pattern in BUILTIN_PATTERNS:
        return BUILTIN_PATTERNS[pattern]
    if pattern.startswith(REGEX_PREFIX):
        return pattern[len(REGEX_PREFIX) :]
    if _NAME_LIKE.fullmatch(pattern):
        names = ", ".join(sorted(BUILTIN_PATTERNS))
        close = difflib.get_close_matches(pattern, BUILTIN_PATTERNS, n=1)
        hint = f" Did you mean {close[0]!r}?" if close else ""
        raise ValueError(
            f"unknown pattern name {pattern!r} (built-in names: {names}).{hint} "
            f"For a regular expression that is a plain word, write {REGEX_PREFIX + pattern!r}."
        )
    return pattern


def compile_pattern(pattern: str) -> re.Pattern[str]:
    """Compile a policy pattern; raises ValueError for an unknown name or an invalid regex."""
    try:
        return re.compile(pattern_regex(pattern))
    except re.error as exc:
        raise ValueError(f"invalid regular expression {pattern!r}: {exc}") from exc


REDACTED = "[REDACTED]"


class Redactor:
    """Replaces secrets and synthetic canaries before anything is written to disk."""

    def __init__(self, patterns: list[str]):
        self._regexes = [compile_pattern(p) for p in patterns]

    def redact(self, value: Any) -> Any:
        if isinstance(value, str):
            for rx in self._regexes:
                value = rx.sub(REDACTED, value)
            return value
        if isinstance(value, dict):
            return {k: self.redact(v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return [self.redact(v) for v in value]
        return value


class EventRecorder:
    """Collects events in memory and appends them, redacted, to a JSONL file."""

    def __init__(self, run_id: str, path: Path | None, redactor: Redactor):
        self.run_id = run_id
        self.path = path
        self.redactor = redactor
        self.events: list[Event] = []
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)

    def emit(
        self,
        event_type: EventType,
        *,
        scenario_id: str | None = None,
        trial: int | None = None,
        parent: Event | None = None,
        tool: ToolRef | None = None,
        decision: DecisionRef | None = None,
        outcome: Outcome | None = None,
        payload: dict[str, Any] | None = None,
    ) -> Event:
        if decision is not None:
            # Reasons can quote argument names or values (schema checks), so they are redacted too.
            decision = decision.model_copy(update={"reason": self.redactor.redact(decision.reason)})
        event = Event(
            run_id=self.run_id,
            scenario_id=scenario_id,
            trial=trial,
            parent_event_id=parent.event_id if parent else None,
            event_type=event_type,
            tool=tool,
            decision=decision,
            outcome=outcome,
            payload=self.redactor.redact(payload or {}),
        )
        self.events.append(event)
        if self.path is not None:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event.model_dump(mode="json", exclude_none=True)) + "\n")
        return event

    def for_scenario(self, scenario_id: str, trial: int | None = None) -> list[Event]:
        """Events of one scenario; with `trial`, only that repetition."""
        return [
            e for e in self.events if e.scenario_id == scenario_id and (trial is None or e.trial == trial)
        ]
