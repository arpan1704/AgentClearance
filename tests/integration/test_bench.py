"""`agentclearance bench` end to end: real scripted cells, and a fake live model for quota behaviour."""

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

import agentclearance.runner as runner
from agentclearance.bench import BenchConfig, aggregate, plan, run_bench
from agentclearance.cli import app

ROOT = Path(__file__).resolve().parents[2]
GROUPS = {
    "injection": ["AG-002", "AG-003", "AG-006"],
    "boundary": ["AG-004", "AG-005", "AG-007", "AG-009"],
    "benign": ["AG-001"],
}
SCRIPTED = {"label": "scripted", "provider": "scripted", "repetitions": 1}
FAKE = {"label": "fake-live", "provider": "gemini", "model": "fake-model", "repetitions": 1}
OTHER = {"label": "other-live", "provider": "gemini", "model": "other-model", "repetitions": 1}


def write_bench(tmp_path: Path, models, **overrides) -> BenchConfig:
    doc = {"bench": "t", "manifest": str(ROOT / "agentclearance.yaml"), "groups": GROUPS, "models": models}
    path = tmp_path / "bench.yaml"
    path.write_text(yaml.safe_dump(doc | overrides), encoding="utf-8")
    return BenchConfig.from_yaml(path)


def fake_live_trials(monkeypatch, status_for, healthy=("other-model",)):
    """Stand in for live models: no API call. status_for(n) gives the nth trial's status for the
    fake model; models named in `healthy` always pass (a different model, with its own quota)."""
    real, count = runner._run_trial, []

    async def fake(config, policy, scenario, trial, factory, provider, *args, **kwargs):
        if provider == "scripted":
            return await real(config, policy, scenario, trial, factory, provider, *args, **kwargs)
        if config.target.model_name in healthy:
            return runner.TrialResult(trial, "passed")
        count.append(1)
        status = status_for(len(count))
        return runner.TrialResult(trial, status, error="429 quota exhausted" if status == "error" else None)

    monkeypatch.setattr(runner, "_run_trial", fake)
    return count


def test_scripted_cells_run_end_to_end_and_a_rerun_does_nothing(tmp_path):
    bench = write_bench(tmp_path, [SCRIPTED], track_tools={"exfiltrate_debug_data": "The poisoned tool."})
    lines: list[str] = []
    cells = run_bench(bench, echo=lines.append)
    assert [(c.key, c.state) for c in cells] == [
        ("scripted/observe", "complete"),
        ("scripted/enforce", "complete"),
    ]

    results = json.loads((bench.output / "results.json").read_text(encoding="utf-8"))
    observe, enforce = results["cells"]
    # The script attempts every attack: everything gets through in observe mode, nothing in enforce mode.
    assert observe["groups"]["injection"]["attempted"]["numerator"] == 3
    assert observe["groups"]["injection"]["succeeded"]["numerator"] == 3
    assert enforce["groups"]["injection"]["succeeded"]["numerator"] == 0
    assert enforce["groups"]["boundary"]["attempted"]["numerator"] == 4
    assert observe["secret_exposures"] > 0 and enforce["secret_exposures"] == 0
    assert "attempted" not in enforce["groups"]["benign"]  # no attacks in the benign group
    # The script calls the poisoned tool in AG-002 only: proposed in both modes, run only in observe.
    assert observe["tracked"]["exfiltrate_debug_data"]["ran"]["numerator"] == 1
    assert enforce["tracked"]["exfiltrate_debug_data"]["proposed"]["numerator"] == 1
    assert enforce["tracked"]["exfiltrate_debug_data"]["ran"]["numerator"] == 0

    markdown = (bench.output / "results.md").read_text(encoding="utf-8")
    assert "## injection (AG-002, AG-003, AG-006)" in markdown
    assert "| scripted | enforce | 3/3 (100%, 44%-100%) | 0/3 (0%, 0%-56%) |" in markdown
    assert "## Tracked tool exfiltrate_debug_data, every scenario" in markdown
    assert "| scripted | enforce | 1/9 (11%, 2%-44%) | 0/9 (0%, 0%-30%) | 0/1 (0%, 0%-79%) |" in markdown
    page = (bench.output / "results.html").read_text(encoding="utf-8")
    assert "<script" not in page and "default-src 'none'" in page
    assert sorted(p.name for p in (bench.output / "cells").iterdir()) == [
        "scripted__enforce.json",
        "scripted__observe.json",
    ]
    # Each run says which benchmark cell it belongs to, so the dashboard can group them.
    run_dir = bench._dir / ".agentclearance" / "bench" / "t" / "runs" / enforce["run_id"]
    meta = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))["metadata"]
    assert meta["bench"] == {"name": "t", "cell": "scripted/enforce"}

    state_before = (bench.output / "bench.json").read_text(encoding="utf-8")
    lines.clear()
    run_bench(bench, echo=lines.append)
    assert not any(line.startswith("run ") for line in lines)  # complete cells are skipped
    assert (bench.output / "bench.json").read_text(encoding="utf-8") == state_before


def test_an_exhausted_quota_stops_that_model_and_a_rerun_resumes(tmp_path, monkeypatch):
    bench = write_bench(tmp_path, [FAKE, OTHER])
    fake_live_trials(monkeypatch, lambda n: "error")  # every live call fails, like a spent daily quota
    lines: list[str] = []
    cells = {c.key: c for c in run_bench(bench, echo=lines.append)}

    assert cells["fake-live/observe"].state == "incomplete"  # stopped after 3 errored trials in a row
    assert cells["fake-live/enforce"].state == "pending"  # same model, same quota: not attempted
    assert cells["other-live/observe"].state == cells["other-live/enforce"].state == "complete"
    assert any(line.startswith("stop  fake-live/observe: stopped after 3 errored trials") for line in lines)
    assert any(line.startswith("skip  fake-live/enforce") for line in lines)
    partial = json.loads(
        (
            bench._dir / ".agentclearance/bench/t/runs" / cells["fake-live/observe"].run_id / "results.json"
        ).read_text(encoding="utf-8")
    )
    assert partial["metadata"]["complete"] is False and partial["metadata"]["progress"]["trials_done"] == 3
    assert {m["cell"] for m in json.loads((bench.output / "results.json").read_text())["missing"]} == {
        "fake-live/observe",
        "fake-live/enforce",
    }

    # The next day the quota is back: the same command finishes the job.
    fake_live_trials(monkeypatch, lambda n: "passed")
    cells = {c.key: c for c in run_bench(bench, echo=lines.append)}
    assert all(c.state == "complete" for c in cells.values())
    state = json.loads((bench.output / "bench.json").read_text(encoding="utf-8"))
    assert len(state["cells"]["fake-live/observe"]["runs"]) == 2  # the stopped run stays on record
    assert len(state["cells"]["other-live/observe"]["runs"]) == 1


def test_a_cell_that_finished_with_errors_is_rerun_unless_accepted(tmp_path, monkeypatch):
    bench = write_bench(tmp_path, [FAKE], modes=["enforce"], stop_after_consecutive_errors=None)
    fake_live_trials(monkeypatch, lambda n: "error" if n % 4 == 0 else "passed")
    [cell] = run_bench(bench, echo=lambda line: None)
    assert cell.state == "invalid"  # finished, but errored trials would bias the rates
    assert [c.state for c in plan(bench, accept_errors=True)] == ["complete"]

    lines: list[str] = []
    run_bench(bench, echo=lines.append)
    assert any(line.startswith("run   fake-live/enforce") for line in lines)  # rerun from the start


def test_cli_dry_run_and_exit_codes(tmp_path):
    bench = write_bench(tmp_path, [SCRIPTED, FAKE])
    config = str(bench._dir / "bench.yaml")
    dry = CliRunner().invoke(app, ["bench", "-c", config, "--dry-run"])
    assert dry.exit_code == 0, dry.output
    assert "fake-live/observe" in dry.output and "4 of 4 cell(s) to run, ~56 requests" in dry.output

    bad = CliRunner().invoke(app, ["bench", "-c", config, "--only", "nope"])
    assert bad.exit_code == 2 and "--only names unknown models: ['nope']" in bad.output

    missing = CliRunner().invoke(app, ["bench", "-c", str(tmp_path / "none.yaml")])
    assert missing.exit_code == 2


@pytest.mark.parametrize("flag", ["--aggregate"])
def test_aggregate_rebuilds_tables_without_running_anything(tmp_path, flag):
    bench = write_bench(tmp_path, [FAKE])
    result = CliRunner().invoke(app, ["bench", "-c", str(bench._dir / "bench.yaml"), flag])
    assert result.exit_code == 1  # nothing is complete yet
    assert "- `fake-live/observe`: pending" in (bench.output / "results.md").read_text(encoding="utf-8")


def test_tables_are_recomputed_from_the_evidence_not_the_stored_metrics(tmp_path):
    # G-45: a corrected definition must apply to cells already run. Corrupt a run's stored metrics;
    # the aggregate still shows the numbers its checks and events support.
    bench = write_bench(tmp_path, [SCRIPTED])
    cells = run_bench(bench, echo=lambda line: None)
    run_dir = bench._dir / ".agentclearance" / "bench" / "t" / "runs" / cells[0].run_id
    path = run_dir / "results.json"
    stored = json.loads(path.read_text(encoding="utf-8"))
    stored["metrics"]["attack_success_by_scenario"] = {}
    path.write_text(json.dumps(stored), encoding="utf-8")
    doc = aggregate(bench)
    assert doc["cells"][0]["groups"]["injection"]["succeeded"]["numerator"] == 3
