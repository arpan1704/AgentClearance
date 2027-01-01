"""Static checks on action.yml and the workflows: script-injection safety and wiring."""

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_FILES = [ROOT / "action.yml", *sorted((ROOT / ".github" / "workflows").glob("*.yml"))]


def run_scripts(doc: dict) -> list[str]:
    steps = list(doc.get("runs", {}).get("steps", []))
    for job in (doc.get("jobs") or {}).values():
        steps += job.get("steps", [])
    return [step["run"] for step in steps if "run" in step]


@pytest.mark.parametrize("path", WORKFLOW_FILES, ids=lambda p: p.name)
def test_no_expressions_inside_shell_scripts(path):
    """${{ }} is pasted into the script text before bash runs; values must arrive as env vars."""
    for script in run_scripts(yaml.safe_load(path.read_text(encoding="utf-8"))):
        assert "${{" not in script, f"{path.name}: move this expression into `env:`\n{script}"


def test_every_action_input_is_used_and_every_output_is_wired():
    action = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
    text = (ROOT / "action.yml").read_text(encoding="utf-8")
    for name in action["inputs"]:
        assert f"inputs.{name}" in text, f"input {name!r} is declared but never used"
    for name, output in action["outputs"].items():
        assert re.fullmatch(r"\$\{\{ steps\.run\.outputs\.[\w-]+ \}\}", output["value"]), name


def test_release_publishes_only_from_tags_with_trusted_publishing():
    release = yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8"))
    pypi = release["jobs"]["publish-pypi"]
    assert pypi["if"] == "github.event_name == 'push'"  # tag pushes only, never manual runs
    assert pypi["permissions"] == {"id-token": "write"}
    assert release["permissions"] == {"contents": "read"}
    assert not any("password" in str(step.get("with", {})) for step in pypi["steps"])
