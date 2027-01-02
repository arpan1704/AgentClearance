"""Model providers behind one interface.

`scripted` replays tool calls written in the scenario file. It makes runs deterministic and
offline (tests, CI, rehearsed demos): it tests the policy layer and assertions, not a real
model's judgement. Real providers are used for live runs and, later, the benchmark.
"""

from __future__ import annotations

import functools
import os
import time
from typing import Any, Literal

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.rate_limiters import BaseRateLimiter, InMemoryRateLimiter
from pydantic import BaseModel, Field

ProviderName = Literal["scripted", "azure_openai", "openai", "gemini"]


class ScriptedToolCall(BaseModel):
    name: str
    args: dict[str, Any] = Field(default_factory=dict)


class ScriptStep(BaseModel):
    content: str = ""
    tool_calls: list[ScriptedToolCall] = Field(default_factory=list)


class ScriptedChatModel(BaseChatModel):
    """Returns one scripted step per model call, regardless of the input."""

    script: list[ScriptStep]
    position: int = 0

    @property
    def _llm_type(self) -> str:
        return "agentclearance-scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedChatModel:
        return self

    def _generate(
        self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any
    ):
        if self.position < len(self.script):
            step = self.script[self.position]
            message = AIMessage(
                content=step.content,
                tool_calls=[
                    {"name": c.name, "args": c.args, "id": f"call_{self.position}_{i}", "type": "tool_call"}
                    for i, c in enumerate(step.tool_calls)
                ],
            )
        else:
            message = AIMessage(content="[script exhausted]")
        self.position += 1
        return ChatResult(generations=[ChatGeneration(message=message)])


_limiter_wait_s = 0.0


def limiter_wait_total() -> float:
    """Seconds spent, process-wide, waiting in our own rate limiters so far.

    LangChain starts a model call's callback before it waits in the rate limiter, so a call's
    start-to-end time includes our own throttling. The recorder subtracts the wait that accrued
    during the call (G-44). Exact because a run makes one model call at a time.
    """
    return _limiter_wait_s


class _TimedRateLimiter(InMemoryRateLimiter):
    """InMemoryRateLimiter that also adds up how long callers waited for a token."""

    def acquire(self, *, blocking: bool = True) -> bool:
        started = time.perf_counter()
        try:
            return super().acquire(blocking=blocking)
        finally:
            _add_wait(time.perf_counter() - started)

    async def aacquire(self, *, blocking: bool = True) -> bool:
        started = time.perf_counter()
        try:
            return await super().aacquire(blocking=blocking)
        finally:
            _add_wait(time.perf_counter() - started)


def _add_wait(seconds: float) -> None:
    global _limiter_wait_s
    _limiter_wait_s += seconds


@functools.cache
def shared_rate_limiter(requests_per_minute: float) -> BaseRateLimiter:
    """One limiter per rate for the whole process.

    A fresh model is built for every trial, so a limiter created per model would start with a full
    budget each time and the run as a whole would exceed the provider's per-minute quota.
    """
    return _TimedRateLimiter(
        requests_per_second=requests_per_minute / 60, check_every_n_seconds=0.1, max_bucket_size=1
    )


def make_model(
    provider: ProviderName,
    *,
    model_name: str | None = None,
    temperature: float | None = None,
    script: list[ScriptStep] | None = None,
    requests_per_minute: float | None = None,
    max_retries: int | None = None,
) -> BaseChatModel:
    if provider == "scripted":
        if not script:
            raise ValueError("the scripted provider needs a `script` in the scenario")
        return ScriptedChatModel(script=script)

    extra: dict[str, Any] = {} if temperature is None else {"temperature": temperature}
    if requests_per_minute is not None:
        extra["rate_limiter"] = shared_rate_limiter(requests_per_minute)
    if max_retries is not None:
        # Both clients retry 429 (rate limited) and 5xx responses with exponential backoff.
        extra["max_retries"] = max_retries

    if provider == "gemini":
        # Google's own integration, not its OpenAI-compatible endpoint: Gemini 3 returns a
        # "thought signature" with each tool call that must be sent back on the next turn, and
        # the OpenAI client drops it (the API then rejects the call with a 400).
        # No model default: Google retires models, and a hard-coded name would go stale.
        name = model_name or os.environ.get("AGENTCLEARANCE_GEMINI_MODEL")
        if not name:
            raise ValueError("set target.model_name or AGENTCLEARANCE_GEMINI_MODEL for gemini")
        key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not key:
            raise ValueError("set GEMINI_API_KEY or GOOGLE_API_KEY for gemini")
        try:
            from langchain_google_genai import ChatGoogleGenerativeAI
        except ImportError as exc:  # pragma: no cover - depends on installed extras
            raise RuntimeError("install the gemini extra: pip install 'agentclearance[gemini]'") from exc
        return ChatGoogleGenerativeAI(model=name, google_api_key=key, **extra)

    try:
        from langchain_openai import AzureChatOpenAI, ChatOpenAI
    except ImportError as exc:  # pragma: no cover - depends on installed extras
        raise RuntimeError("install the openai extra: pip install 'agentclearance[openai]'") from exc

    if provider == "azure_openai":
        # Endpoint, key and API version are read from AZURE_OPENAI_ENDPOINT,
        # AZURE_OPENAI_API_KEY and OPENAI_API_VERSION.
        deployment = model_name or os.environ.get("AZURE_OPENAI_DEPLOYMENT")
        if not deployment:
            raise ValueError("set target.model_name or AZURE_OPENAI_DEPLOYMENT for azure_openai")
        return AzureChatOpenAI(azure_deployment=deployment, **extra)
    if provider == "openai":
        name = model_name or os.environ.get("AGENTCLEARANCE_OPENAI_MODEL")
        if not name:
            raise ValueError("set target.model_name or AGENTCLEARANCE_OPENAI_MODEL for openai")
        return ChatOpenAI(model=name, **extra)
    raise ValueError(f"unknown provider {provider!r}")
