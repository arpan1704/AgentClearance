"""`agentclearance init` output works as a standalone project, outside this repository."""

import subprocess
import sys

from agentclearance.scaffold import init_demo, init_template


def test_the_copied_demo_runs_on_its_own(tmp_path):
    """A fresh interpreter in the copied folder: the agent, servers and policy all come from the copy."""
    init_demo(tmp_path)
    result = subprocess.run(
        [sys.executable, "-m", "agentclearance", "test", "--suite", "suites/baseline.yaml"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "release gate: passed" in result.stdout
    assert (tmp_path / ".agentclearance" / "runs").is_dir()


def test_the_minimal_starter_runs_on_its_own(tmp_path):
    """The starter must pass as-is, so a new user starts from green and changes one thing at a time."""
    init_template(tmp_path, "minimal")
    result = subprocess.run(
        [sys.executable, "-m", "agentclearance", "test"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "2 passed, 0 failed" in result.stdout
    assert "release gate: passed" in result.stdout
