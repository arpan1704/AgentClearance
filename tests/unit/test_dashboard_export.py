import json

import pytest
from typer.testing import CliRunner

from agentclearance.cli import app as cli_app
from agentclearance.dashboard.export import export_site
from agentclearance.dashboard.store import FileRunStore, RunNotFoundError

A, B, C = "20270101T100000Z-aaaaaa", "20270101T110000Z-bbbbbb", "20270101T120000Z-cccccc"


@pytest.fixture
def runs(tmp_path, make_run):
    runs = tmp_path / "runs"
    make_run(runs, A, "2027-01-01T10:00:00+00:00")
    make_run(runs, B, "2027-01-01T11:00:00+00:00")
    make_run(runs, C, "2027-01-01T12:00:00+00:00", events=False)  # no event log: no timelines
    return runs


@pytest.fixture
def ui(tmp_path):
    """A stand-in for the built web UI, so the tests don't depend on `npm run build`."""
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
    (static / "assets" / "app.js").write_text("", encoding="utf-8")
    return static


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_exports_the_ui_every_run_timeline_and_comparison(runs, ui, tmp_path):
    out = tmp_path / "site"
    store = FileRunStore(runs)
    summary = export_site(store, out, static_dir=ui, link="https://example.org", built_from="abc")
    api = out / "api" / "v1"

    assert (out / "index.html").is_file() and (out / "assets" / "app.js").is_file()
    assert (out / ".nojekyll").is_file()
    config = _read(out / "config.json")
    assert config["source"] == "static" and config["link"] == "https://example.org"
    assert config["built_from"] == "abc"

    assert [r["run_id"] for r in _read(api / "runs.json")["runs"]] == [C, B, A]  # newest first
    assert _read(api / "runs.json")["next_cursor"] is None
    # A and B have event logs: one timeline per trial in their report. C has none.
    trials = sum(len(s["trials"]) for s in _read(api / "runs" / f"{A}.json")["scenarios"])
    assert summary.timelines == 2 * trials
    assert (api / "runs" / A / "events" / "AG-002" / "1.json").is_file()
    assert not (api / "runs" / C).exists()
    assert _read(api / "runs" / f"{C}.json")["events_available"] is False
    # Every pair, older run as the baseline.
    names = sorted(p.name for p in (api / "compare").iterdir())
    assert names == sorted([f"{A}..{B}.json", f"{A}..{C}.json", f"{B}..{C}.json"])
    assert (summary.runs, summary.comparisons) == (3, 3)


def test_exported_files_are_exactly_what_the_api_answers(runs, ui, tmp_path):
    # The UI reads either one; a difference would be a bug only the public demo shows.
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from agentclearance.dashboard.api import create_app

    out = tmp_path / "site"
    store = FileRunStore(runs)
    export_site(store, out, static_dir=ui)
    client = TestClient(create_app(store, static_dir=None))
    api = out / "api" / "v1"

    assert _read(api / "runs.json") == client.get("/api/v1/runs", params={"limit": 200}).json()
    assert _read(api / "runs" / f"{A}.json") == client.get(f"/api/v1/runs/{A}").json()
    params = {"scenario": "AG-002", "trial": 1}
    expected = client.get(f"/api/v1/runs/{A}/events", params=params).json()
    assert _read(api / "runs" / A / "events" / "AG-002" / "1.json") == expected
    assert expected["events"], "the fixture's AG-002 trial has events"
    expected = client.get("/api/v1/compare", params={"base": A, "head": C}).json()
    assert _read(api / "compare" / f"{A}..{C}.json") == expected


def test_exports_only_the_runs_asked_for(runs, ui, tmp_path):
    out = tmp_path / "site"
    summary = export_site(FileRunStore(runs), out, [A, C, A], static_dir=ui)
    assert [r["run_id"] for r in _read(out / "api" / "v1" / "runs.json")["runs"]] == [C, A]
    assert (summary.runs, summary.comparisons) == (2, 1)
    assert not (out / "api" / "v1" / "runs" / f"{B}.json").exists()


def test_refuses_an_unknown_run(runs, ui, tmp_path):
    with pytest.raises(RunNotFoundError):
        export_site(FileRunStore(runs), tmp_path / "site", ["20990101T000000Z-zzzzzz"], static_dir=ui)
    with pytest.raises(RunNotFoundError):
        export_site(FileRunStore(runs), tmp_path / "site", ["../runs"], static_dir=ui)


def test_never_writes_into_a_folder_that_has_files(runs, ui, tmp_path):
    out = tmp_path / "site"
    out.mkdir()
    (out / "keep.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(FileExistsError):
        export_site(FileRunStore(runs), out, static_dir=ui)
    assert [p.name for p in out.iterdir()] == ["keep.txt"]


def test_needs_a_built_ui(runs, tmp_path):
    with pytest.raises(FileNotFoundError, match="npm run build"):
        export_site(FileRunStore(runs), tmp_path / "site", static_dir=tmp_path / "missing")


def test_needs_at_least_one_run(ui, tmp_path):
    with pytest.raises(ValueError, match="no runs to export"):
        export_site(FileRunStore(tmp_path / "empty"), tmp_path / "site", static_dir=ui)


def test_refuses_a_scenario_id_that_is_not_a_plain_name(tmp_path, ui, make_run):
    # results.json is just a file: a crafted scenario id must not become a path outside the site.
    def hostile(results):
        results["scenarios"][0]["scenario_id"] = "../../../escaped"

    runs = tmp_path / "runs"
    make_run(runs, A, "2027-01-01T10:00:00+00:00", edit=hostile)
    out = tmp_path / "site" / "inner"
    with pytest.raises(ValueError, match="plain name"):
        export_site(FileRunStore(runs), out, static_dir=ui)
    assert not (tmp_path / "escaped").exists() and not (tmp_path / "site" / "escaped").exists()
    assert not out.exists()  # checked before anything was written


def test_cli_export(runs, ui, tmp_path, monkeypatch):
    monkeypatch.setattr("agentclearance.dashboard.export.STATIC_DIR", ui)
    out = tmp_path / "site"
    args = ["dashboard", "--runs-dir", str(runs), "export", "--out", str(out), "--run", A, "--run", B]
    result = CliRunner().invoke(cli_app, [*args, "--link", "https://example.org"])
    assert result.exit_code == 0, result.output
    assert "exported 2 run(s)" in result.output and "1 comparison(s)" in result.output
    assert _read(out / "config.json")["link"] == "https://example.org"

    result = CliRunner().invoke(cli_app, args)  # the folder now has files
    assert result.exit_code != 0 and "not an empty folder" in result.output
