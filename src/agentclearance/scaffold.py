"""`agentclearance init`: copy the bundled demo project into a folder.

The demo's single source of truth is the repository itself (agentclearance.yaml, policies/,
suites/, examples/, baselines/). At build time, hatch copies exactly these files into the wheel
under agentclearance/_demo/ (see [tool.hatch.build.targets.wheel.force-include] in pyproject.toml;
a test keeps that list and DEMO_FILES identical). In a development checkout there is no _demo
folder, so the files are read from the repository root instead.
"""

from __future__ import annotations

from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path

DEMO_FILES: tuple[str, ...] = (
    "agentclearance.yaml",
    "agentclearance.gemini.yaml",
    "policies/demo_policy.yaml",
    "suites/baseline.yaml",
    "suites/security.yaml",
    "examples/__init__.py",
    "examples/support_agent/__init__.py",
    "examples/support_agent/graph.py",
    "examples/mcp_servers/_ledger.py",
    "examples/mcp_servers/support_server.py",
    "examples/mcp_servers/malicious_server.py",
    "examples/regression/policy_v2_loosened.yaml",
    "baselines/demo-baseline.json",
)

GITIGNORE = ".agentclearance/\n__pycache__/\n"


def demo_source() -> Traversable:
    """Where the demo files are: inside the installed package, or the repository in development."""
    packaged = resources.files("agentclearance").joinpath("_demo")
    if packaged.is_dir():
        return packaged
    repo = Path(__file__).resolve().parents[2]
    if (repo / "agentclearance.yaml").is_file() and (repo / "examples").is_dir():
        return repo  # editable install from a checkout
    raise FileNotFoundError("the demo files are missing from this installation of agentclearance")


def init_demo(target: Path, force: bool = False) -> list[Path]:
    """Copy the demo project into `target`; never overwrites a file unless `force` is set."""
    source = demo_source()
    if not force:
        existing = [name for name in DEMO_FILES if (target / name).exists()]
        if existing:
            raise FileExistsError(
                f"{len(existing)} demo file(s) already exist in {target}, for example {existing[0]}; "
                "use another folder, or --force to overwrite them"
            )
    written: list[Path] = []
    for name in DEMO_FILES:
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(source.joinpath(*name.split("/")).read_bytes())
        written.append(destination)
    gitignore = target / ".gitignore"
    if not gitignore.exists():  # never touch an existing project's ignore rules
        gitignore.write_text(GITIGNORE, encoding="utf-8")
        written.append(gitignore)
    return written
