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


def test_live_gemini_manifest_matches_the_demo_apart_from_the_model():
    demo = ProjectConfig.load(ROOT / "agentclearance.yaml")
    live = ProjectConfig.load(ROOT / "agentclearance.gemini.yaml")
    assert live.target.model_provider == "gemini"
    assert live.target.model_name and live.target.requests_per_minute
    # Same agent, servers, policy and suites: a live run must test the same thing as the demo.
    assert live.mcp_servers == demo.mcp_servers
    assert (live.policy, live.evaluation) == (demo.policy, demo.evaluation)
    assert live.target.entrypoint == demo.target.entrypoint


def test_readme_links_are_absolute_so_they_work_on_pypi():
    # PyPI renders the README as the project page, where relative links lead nowhere.
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    relative = [t for t in re.findall(r"\]\(([^)\s]+)\)", text) if not t.startswith(("https://", "#"))]
    assert not relative, relative
