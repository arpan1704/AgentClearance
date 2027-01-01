"""The YAML examples in the docs must stay valid against the real models."""

import re
from pathlib import Path

import yaml

from agentclearance.config import ProjectConfig
from agentclearance.policy import Policy
from agentclearance.scenario import Suite

ROOT = Path(__file__).resolve().parents[2]


def yaml_blocks(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8")
    return [yaml.safe_load(block) for block in re.findall(r"```yaml\n(.*?)```", text, re.S)]


def test_quickstart_examples_validate():
    blocks = yaml_blocks(ROOT / "docs" / "quickstart.md")
    manifests = [b for b in blocks if "mcp_servers" in b]
    policies = [b for b in blocks if "default_tool_decision" in b]
    suites = [b for b in blocks if "scenarios" in b]
    assert manifests and policies and suites
    for b in manifests:
        ProjectConfig.model_validate(b)
    for b in policies:
        Policy.model_validate(b)
    for b in suites:
        Suite.model_validate(b)
