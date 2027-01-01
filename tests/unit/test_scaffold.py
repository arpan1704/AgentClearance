import tomllib
from pathlib import Path

import pytest

from agentclearance.config import ProjectConfig
from agentclearance.policy import Policy
from agentclearance.scaffold import DEMO_FILES, GITIGNORE, MINIMAL_FILES, init_demo, init_template
from agentclearance.scenario import Suite

ROOT = Path(__file__).resolve().parents[2]


def test_wheel_build_config_bundles_exactly_the_demo_files():
    """pyproject's force-include and DEMO_FILES must not drift apart, or `init` breaks after install."""
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    bundled = pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    assert set(bundled) == set(DEMO_FILES)
    assert all(bundled[name] == f"agentclearance/_demo/{name}" for name in DEMO_FILES)
    assert all((ROOT / name).is_file() for name in DEMO_FILES)


def test_sdist_allowlist_contains_every_demo_file_and_only_root_anchored_entries():
    """The wheel is built from the sdist, so a demo file missing from the sdist breaks the wheel build."""
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    include = pyproject["tool"]["hatch"]["build"]["targets"]["sdist"]["include"]
    # Unanchored names match at any depth (README.md would also pull in a local notes/README.md).
    assert all(entry.startswith("/") for entry in include)
    for name in DEMO_FILES:
        assert any(name == e[1:] or (e.endswith("/") and name.startswith(e[1:])) for e in include), name


def test_init_copies_the_demo_and_never_overwrites(tmp_path):
    target = tmp_path / "demo"
    written = init_demo(target)
    assert len(written) == len(DEMO_FILES) + 1  # plus .gitignore
    for name in DEMO_FILES:
        assert (target / name).read_bytes() == (ROOT / name).read_bytes()
    assert (target / ".gitignore").read_text(encoding="utf-8") == GITIGNORE

    (target / "agentclearance.yaml").write_text("edited by the user", encoding="utf-8")
    with pytest.raises(FileExistsError, match="--force"):
        init_demo(target)
    assert (target / "agentclearance.yaml").read_text(encoding="utf-8") == "edited by the user"

    init_demo(target, force=True)
    assert (target / "agentclearance.yaml").read_bytes() == (ROOT / "agentclearance.yaml").read_bytes()


def test_init_keeps_an_existing_gitignore(tmp_path):
    (tmp_path / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
    init_demo(tmp_path)
    assert (tmp_path / ".gitignore").read_text(encoding="utf-8") == "node_modules/\n"


def test_minimal_template_files_ship_inside_the_package():
    """The template lives under src/, so the wheel and the sdist (which includes /src/) carry it."""
    template = ROOT / "src" / "agentclearance" / "templates" / "minimal"
    assert sorted(
        p.relative_to(template).as_posix()
        for p in template.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    ) == sorted(MINIMAL_FILES)


def test_init_minimal_writes_a_valid_project_with_todo_markers(tmp_path):
    written = init_template(tmp_path, "minimal")
    assert len(written) == len(MINIMAL_FILES) + 1  # plus .gitignore
    cfg = ProjectConfig.load(tmp_path / "agentclearance.yaml")
    Policy.from_yaml(cfg.resolve(cfg.policy))
    suite = Suite.from_yaml(cfg.resolve(cfg.evaluation.suites[0]))
    assert {s.kind for s in suite.scenarios} == {"benign", "adversarial"}
    assert "TODO" in (tmp_path / "agentclearance.yaml").read_text(encoding="utf-8")
    with pytest.raises(FileExistsError, match="minimal file"):
        init_template(tmp_path, "minimal")


def test_init_rejects_an_unknown_template(tmp_path):
    with pytest.raises(ValueError, match="unknown template 'blank'"):
        init_template(tmp_path, "blank")
