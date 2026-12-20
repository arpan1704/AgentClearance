import tomllib
from pathlib import Path

import pytest

from agentclearance.scaffold import DEMO_FILES, GITIGNORE, init_demo

ROOT = Path(__file__).resolve().parents[2]


def test_wheel_build_config_bundles_exactly_the_demo_files():
    """pyproject's force-include and DEMO_FILES must not drift apart, or `init` breaks after install."""
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    bundled = pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    assert set(bundled) == set(DEMO_FILES)
    assert all(bundled[name] == f"agentclearance/_demo/{name}" for name in DEMO_FILES)
    assert all((ROOT / name).is_file() for name in DEMO_FILES)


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
