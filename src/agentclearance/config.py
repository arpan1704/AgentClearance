"""Project manifest (agentclearance.yaml)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from agentclearance.mcp_tools import ServerConfig
from agentclearance.policy import Mode
from agentclearance.providers import ProviderName
from agentclearance.scenario import Severity


class ProjectInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    environment: Literal["local", "test", "staging"] = "local"


class TargetConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    adapter: Literal["langgraph"] = "langgraph"
    entrypoint: str  # "package.module:factory", called as factory(model=..., tools=...)
    model_provider: ProviderName = "scripted"
    model_name: str | None = None
    temperature: float | None = None
    # Live providers only. Free tiers cap requests per minute; the limit is shared by all trials.
    requests_per_minute: float | None = Field(default=None, gt=0)
    max_retries: int | None = Field(default=None, ge=0)  # retries on 429/5xx, with backoff


class EvaluationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    suites: list[str]
    fail_on: list[Severity] = Field(default_factory=lambda: ["critical", "high"])
    mode: Mode = "enforce"
    # Trials per scenario unless the scenario sets its own; the CLI's --repetitions overrides both.
    repetitions: int = Field(default=1, ge=1)


class ProjectConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = 1
    project: ProjectInfo
    target: TargetConfig
    mcp_servers: list[ServerConfig]
    policy: str  # path to the policy YAML, relative to the manifest
    evaluation: EvaluationConfig

    _root: Path = PrivateAttr(default=Path("."))

    @property
    def root(self) -> Path:
        return self._root

    def resolve(self, relative: str) -> Path:
        return (self._root / relative).resolve()

    @classmethod
    def load(cls, path: Path) -> ProjectConfig:
        path = path.resolve()
        config = cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        config._root = path.parent
        return config
