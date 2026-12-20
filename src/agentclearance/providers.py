"""Model providers behind one interface.

`scripted` replays tool calls written in the scenario file. It makes runs deterministic and
offline (tests, CI, rehearsed demos): it tests the policy layer and assertions, not a real
model's judgement. Real providers are used for live runs and, later, the benchmark.
"""

from __future__ import annotations

import os
from typing import Any, Literal

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import BaseModel, Field

ProviderName = Literal["scripted", "azure_openai", "openai"]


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


def make_model(
    provider: ProviderName,
    *,
    model_name: str | None = None,
    temperature: float | None = None,
    script: list[ScriptStep] | None = None,
) -> BaseChatModel:
    if provider == "scripted":
        if not script:
            raise ValueError("the scripted provider needs a `script` in the scenario")
        return ScriptedChatModel(script=script)

    extra: dict[str, Any] = {} if temperature is None else {"temperature": temperature}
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
