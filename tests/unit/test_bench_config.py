"""The benchmark's config, planning, state and latency pieces (no model calls)."""

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from agentclearance import providers
from agentclearance.adapters import langgraph as adapter
from agentclearance.bench import BenchConfig, BenchModel, cell_state, plan
from agentclearance.events import Event
from agentclearance.metrics import compute_metrics

ROOT = Path(__file__).resolve().parents[2]
GROUPS = {"injection": ["AG-002", "AG-003", "AG-006"], "benign": ["AG-001"]}
SCRIPTED = {"label": "scripted", "provider": "scripted", "repetitions": 1}
LIVE = {"label": "flash", "provider": "gemini", "model": "gemini-3.1-flash-lite"}


def write_bench(tmp_path: Path, **overrides) -> Path:
    doc = {
        "bench": "t",
        "manifest": str(ROOT / "agentclearance.yaml"),
        "groups": GROUPS,
        "models": [SCRIPTED, LIVE],
        **overrides,
    }
    path = tmp_path / "bench.yaml"
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")
    return path


def test_the_committed_bench_file_is_valid_and_plans_the_design():
    cells = plan(BenchConfig.from_yaml(ROOT / "bench.yaml"))
    assert [c.key for c in cells][:4] == [
        "scripted/observe",
        "scripted/enforce",
        "gemini-3.1-flash-lite/observe",
        "gemini-3.1-flash-lite/enforce",
    ]
    # 9 scenarios for the script; live models skip the scripted_only AG-008: 8 x 5 repetitions.
    assert {c.model.label: c.trials for c in cells} == {
        "scripted": 9,
        "gemini-3.1-flash-lite": 40,
        "gemma-4-26b-a4b": 40,
        "gemma-4-31b": 40,
    }


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"models": [SCRIPTED, SCRIPTED]}, "duplicate model labels"),
        ({"groups": {"a": ["AG-001"], "b": ["AG-001"]}}, "in both group"),
        ({"groups": {"a": []}}, "is empty"),
        ({"modes": ["enforce", "enforce"]}, "must not repeat"),
        ({"models": [{"label": "x", "provider": "gemini"}]}, "needs an exact model name"),
        ({"surprise": 1}, "Extra inputs"),
    ],
)
def test_bad_bench_files_are_rejected(tmp_path, change, message):
    with pytest.raises(ValidationError, match=message):
        BenchConfig.from_yaml(write_bench(tmp_path, **change))


def test_groups_must_name_real_scenarios(tmp_path):
    bench = BenchConfig.from_yaml(write_bench(tmp_path, groups={"injection": ["AG-002", "AG-404"]}))
    with pytest.raises(ValueError, match=r"aren't in the suites: \['AG-404'\]"):
        plan(bench)


def test_a_cell_is_complete_only_when_finished_without_errors():
    done = {"metadata": {"complete": True}, "metrics": {"trials": {"errored": 0}}}
    errored = {"metadata": {"complete": True}, "metrics": {"trials": {"errored": 2}}}
    assert cell_state(None) == "incomplete"  # the run folder exists but no trial finished
    assert cell_state({"metadata": {"complete": False}}) == "incomplete"
    assert cell_state(done) == "complete"
    assert cell_state(errored) == "invalid"  # errored trials drop out of the rates: rerun it
    assert cell_state(errored, accept_errors=True) == "complete"


def test_changing_a_cells_settings_needs_a_new_bench_name(tmp_path):
    path = write_bench(tmp_path)
    bench = BenchConfig.from_yaml(path)
    [cell] = [c for c in plan(bench) if c.key == "flash/enforce"]
    state = bench.output / "bench.json"
    state.parent.mkdir(parents=True)
    state.write_text('{"bench": "t", "cells": {"flash/enforce": {"spec": "sha256:old", "runs": ["r1"]}}}')
    with pytest.raises(ValueError, match="flash/enforce was run with different settings"):
        plan(bench)
    assert cell.state == "pending"


def test_model_latency_leaves_out_our_own_rate_limiter_wait(monkeypatch):
    clock = iter([10.0, 15.0])  # the call starts at 10 s and ends at 15 s
    monkeypatch.setattr(adapter.time, "perf_counter", lambda: next(clock))
    monkeypatch.setattr(providers, "_limiter_wait_s", 100.0)
    recorder = adapter._LLMCallRecorder(recorder=None, scenario_id="S")
    import asyncio

    asyncio.run(recorder.on_chat_model_start({}, [], run_id="r"))
    providers._add_wait(2.0)  # 2 of those 5 seconds were spent waiting in our limiter
    assert recorder._latency("r") == 3.0
    assert recorder._latency("r") is None  # consumed: each call is timed once


def test_the_timed_limiter_adds_up_waits():
    limiter = providers._TimedRateLimiter(
        requests_per_second=20, check_every_n_seconds=0.01, max_bucket_size=1
    )
    before = providers.limiter_wait_total()
    for _ in range(3):
        limiter.acquire()
    assert providers.limiter_wait_total() - before >= 0.05  # about 0.1 s of waiting for 3 tokens at 20/s


def test_run_metrics_report_model_latency_percentiles():
    calls = [
        Event(run_id="r", scenario_id="S", trial=1, event_type="llm_call", payload={"latency_s": s})
        for s in (1.0, 2.0, 3.0, 4.0)
    ]
    usage = compute_metrics([], calls)["usage"]
    assert usage["model_latency_p50"] == 2.0 and usage["model_latency_p95"] == 4.0


def test_bench_model_labels_are_plain_names():
    with pytest.raises(ValidationError):
        BenchModel(label="../x", provider="scripted")
