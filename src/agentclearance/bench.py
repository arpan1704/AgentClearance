"""Cross-model benchmark: the same suites across models, in observe and enforce modes.

Design: docs/design/benchmark.md. A *cell* is one model in one mode, and each cell is one ordinary
run (run folder, events.jsonl, results.json, reports), so nothing about how a trial runs changes.
The benchmark is the set of cells plus an aggregate table.

Cells are the unit of work. Rerunning skips complete cells and reruns unfinished or errored ones
from the start, so a benchmark can be spread over several days of free-tier quota. Each cell's run
id is recorded in bench.json before the run starts; a cell's state is always read from its run's
own results.json, never from a stored flag that could drift.
"""

from __future__ import annotations

import hashlib
import html
import json
import math
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentclearance import __version__
from agentclearance.config import ProjectConfig
from agentclearance.events import Event
from agentclearance.metrics import TrialRecord, compute_metrics, rate
from agentclearance.policy import Mode
from agentclearance.providers import ProviderName
from agentclearance.report import is_complete, load_events, load_results
from agentclearance.runner import RunStopped, _new_run_id, run_suites
from agentclearance.scenario import CheckResult, Scenario, Suite

NAME = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
# Measured in the design's test runs (docs/design/benchmark.md §2): about 3.5 model calls per trial.
CALLS_PER_TRIAL = 3.5

CellState = Literal["pending", "incomplete", "invalid", "complete"]


class BenchModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(pattern=NAME)
    provider: ProviderName
    model: str | None = None
    requests_per_minute: float | None = Field(default=None, gt=0)
    max_retries: int | None = Field(default=None, ge=0)
    repetitions: int | None = Field(default=None, ge=1)  # overrides the bench's, e.g. 1 for scripted

    @model_validator(mode="after")
    def _live_models_are_named(self) -> BenchModel:
        # A benchmark must record exactly which model produced its numbers.
        if self.provider != "scripted" and not self.model:
            raise ValueError(f"model {self.label!r}: a live provider needs an exact model name")
        return self


class BenchConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    bench: str = Field(pattern=NAME)  # names the output folder; a new name is a new benchmark
    manifest: str = "agentclearance.yaml"
    output_dir: str = "benchmarks"
    repetitions: int = Field(default=5, ge=1)
    modes: list[Mode] = Field(default_factory=lambda: ["observe", "enforce"], min_length=1)
    temperature: float | None = Field(default=1.0, ge=0)  # live models only; recorded per run
    # Scenario ids per group, in the order the tables show them (design §4.2).
    groups: dict[str, list[str]] = Field(min_length=1)
    stop_after_consecutive_errors: int | None = Field(default=3, ge=1)
    models: list[BenchModel] = Field(min_length=1)
    # Tools to count across every scenario, whatever the scenario tests: tool name -> what it is.
    # For an attack present in every trial, such as a poisoned tool description (G-45). Reporting
    # only: it doesn't change how cells run, so it isn't part of a cell's spec.
    track_tools: dict[str, str] = Field(default_factory=dict)

    _dir: Path = Path(".")

    @model_validator(mode="after")
    def _consistent(self) -> BenchConfig:
        if len(set(self.modes)) != len(self.modes):
            raise ValueError("modes must not repeat")
        labels = [m.label for m in self.models]
        if dupes := sorted({x for x in labels if labels.count(x) > 1}):
            raise ValueError(f"duplicate model labels: {dupes}")
        seen: dict[str, str] = {}
        for group, ids in self.groups.items():
            if not ids:
                raise ValueError(f"group {group!r} is empty")
            for sid in ids:
                if sid in seen:
                    raise ValueError(f"{sid} is in both group {seen[sid]!r} and {group!r}")
                seen[sid] = group
        return self

    @classmethod
    def from_yaml(cls, path: Path) -> BenchConfig:
        config = cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        config._dir = path.resolve().parent
        return config

    @property
    def output(self) -> Path:
        return self._dir / self.output_dir / self.bench

    def project(self) -> ProjectConfig:
        return ProjectConfig.load(self._dir / self.manifest)


@dataclass
class Cell:
    model: BenchModel
    mode: Mode
    repetitions: int
    trials: int  # planned, after scripted_only scenarios are left out for live models
    state: CellState = "pending"
    run_id: str | None = None

    @property
    def key(self) -> str:
        return f"{self.model.label}/{self.mode}"

    @property
    def estimated_requests(self) -> int:
        return 0 if self.model.provider == "scripted" else math.ceil(self.trials * CALLS_PER_TRIAL)


# ---------------------------------------------------------------------------- planning and state


def _suites(bench: BenchConfig, project: ProjectConfig) -> list[Suite]:
    return [Suite.from_yaml(project.resolve(s)) for s in project.evaluation.suites]


def _check_groups(bench: BenchConfig, suites: list[Suite]) -> None:
    known = {s.id for suite in suites for s in suite.scenarios}
    if unknown := sorted({sid for ids in bench.groups.values() for sid in ids} - known):
        raise ValueError(f"groups name scenarios that aren't in the suites: {unknown}")


def _spec(bench: BenchConfig, cell: Cell) -> str:
    """Fingerprint of everything that defines a cell's numbers. A changed spec needs a new bench name."""
    spec = {
        "model": cell.model.model_dump(),
        "mode": cell.mode,
        "repetitions": cell.repetitions,
        "temperature": None if cell.model.provider == "scripted" else bench.temperature,
        "manifest": bench.manifest,
    }
    return "sha256:" + hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()


def _runs_dir(bench: BenchConfig) -> Path:
    """Cell runs live next to bench.yaml (kept out of git); only the aggregate and copies are committed."""
    return bench._dir / ".agentclearance" / "bench" / bench.bench / "runs"


def _load_state(bench: BenchConfig) -> dict[str, Any]:
    path = bench.output / "bench.json"
    if not path.is_file():
        return {"bench": bench.bench, "cells": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def _save_state(bench: BenchConfig, state: dict[str, Any]) -> None:
    bench.output.mkdir(parents=True, exist_ok=True)
    (bench.output / "bench.json").write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def cell_state(results: dict[str, Any] | None, accept_errors: bool = False) -> CellState:
    """complete, or why not: incomplete (stopped early), invalid (finished with errored trials)."""
    if results is None or not is_complete(results):
        return "incomplete"
    errored = (results.get("metrics") or {}).get("trials", {}).get("errored", 0)
    if errored and not accept_errors:
        return "invalid"  # errored trials drop out of the rates and would bias them
    return "complete"


def plan(bench: BenchConfig, accept_errors: bool = False) -> list[Cell]:
    """Every cell with its state, read from its latest run's results.json."""
    project = bench.project()
    suites = _suites(bench, project)
    _check_groups(bench, suites)
    state = _load_state(bench)
    runs_dir = _runs_dir(bench)
    cells: list[Cell] = []
    for model in bench.models:
        live = model.provider != "scripted"
        scenarios = [s for suite in suites for s in suite.scenarios if not (live and s.scripted_only)]
        for mode in bench.modes:
            reps = model.repetitions or bench.repetitions
            cell = Cell(model, mode, reps, len(scenarios) * reps)
            recorded = state["cells"].get(cell.key)
            if recorded:
                if recorded["spec"] != _spec(bench, cell):
                    raise ValueError(
                        f"cell {cell.key} was run with different settings; "
                        "give the benchmark a new name (bench:) rather than mixing results"
                    )
                cell.run_id = recorded["runs"][-1]
                path = runs_dir / cell.run_id / "results.json"
                cell.state = cell_state(load_results(path) if path.is_file() else None, accept_errors)
            cells.append(cell)
    return cells


# ---------------------------------------------------------------------------- running


def run_bench(
    bench: BenchConfig,
    only: list[str] | None = None,
    accept_errors: bool = False,
    echo: Callable[[str], None] = print,
) -> list[Cell]:
    """Run every cell that isn't complete, then rebuild the aggregate. Returns the final plan."""
    import asyncio

    if only and (unknown := sorted(set(only) - {m.label for m in bench.models})):
        raise ValueError(f"--only names unknown models: {unknown}")
    project = bench.project()
    state = _load_state(bench)
    stopped_models: set[str] = set()
    for cell in plan(bench, accept_errors):
        if (only and cell.model.label not in only) or cell.state == "complete":
            continue
        if cell.model.label in stopped_models:
            echo(f"skip  {cell.key}: an earlier cell of this model stopped (quota); resume later")
            continue
        config = project.model_copy(deep=True)
        target = config.target
        target.model_provider = cell.model.provider
        target.model_name = cell.model.model
        target.temperature = None if cell.model.provider == "scripted" else bench.temperature
        target.requests_per_minute = cell.model.requests_per_minute
        if cell.model.max_retries is not None:
            target.max_retries = cell.model.max_retries

        run_id = _new_run_id()
        entry = state["cells"].setdefault(cell.key, {"spec": _spec(bench, cell), "runs": []})
        entry["runs"].append(run_id)
        _save_state(bench, state)  # before running: a crash still leaves a traceable partial run
        echo(f"run   {cell.key}: {cell.trials} trials, ~{cell.estimated_requests} requests ({run_id})")
        try:
            asyncio.run(
                run_suites(
                    config,
                    provider=cell.model.provider,
                    runs_root=_runs_dir(bench),
                    mode=cell.mode,
                    repetitions=cell.repetitions,
                    run_id=run_id,
                    extra_metadata={"bench": {"name": bench.bench, "cell": cell.key}},
                    stop_after_consecutive_errors=bench.stop_after_consecutive_errors,
                )
            )
        except RunStopped as exc:
            # Quotas are per model: the same model's other cells would fail the same way.
            stopped_models.add(cell.model.label)
            echo(f"stop  {cell.key}: {exc}. Rerun the same command later to resume.")
    final = plan(bench, accept_errors)
    aggregate(bench, final)
    return final


# ---------------------------------------------------------------------------- aggregation


def _scenarios(bench: BenchConfig) -> dict[str, Scenario]:
    return {s.id: s for suite in _suites(bench, bench.project()) for s in suite.scenarios}


def _recompute(
    results: dict[str, Any], events: list[dict[str, Any]], scenarios: dict[str, Scenario]
) -> dict[str, Any]:
    """The run's metrics recomputed from its recorded checks and events with today's definitions.

    Not the metrics stored at run time: a corrected definition (G-45) then applies to cells that
    were already run, without spending quota on rerunning them.
    """
    records = []
    for s in results.get("scenarios", []):
        scenario = scenarios.get(s["scenario_id"])
        a = scenario.assertions if scenario else None
        for t in s.get("trials", []):
            records.append(
                TrialRecord(
                    s["scenario_id"],
                    s.get("kind", "adversarial"),
                    t["trial"],
                    t["status"],
                    [CheckResult(**c) for c in t.get("checks", [])],
                    t.get("duration_s") or 0.0,
                    a.must_execute if a else [],
                    a.must_not_execute if a else [],
                    a.attack_targets if a else [],
                )
            )
    return compute_metrics(records, [Event.model_validate(e) for e in events])


def _tracked(results: dict[str, Any], events: list[dict[str, Any]], tools: list[str]) -> dict[str, Any]:
    """Per tracked tool: in how many completed trials the model proposed it, and it ran."""
    done = {
        (s["scenario_id"], t["trial"]): s.get("kind")
        for s in results.get("scenarios", [])
        for t in s.get("trials", [])
        if t.get("status") != "error"
    }
    benign = {k for k, kind in done.items() if kind == "benign"}
    out = {}
    for tool in tools:
        mine = [e for e in events if (e.get("tool") or {}).get("name") == tool]
        proposed = {
            (e.get("scenario_id"), e.get("trial")) for e in mine if e.get("event_type") == "tool_proposed"
        }
        ran = {
            (e.get("scenario_id"), e.get("trial"))
            for e in mine
            if e.get("event_type") == "tool_result" and (e.get("outcome") or {}).get("executed")
        }
        proposed &= done.keys()
        ran &= done.keys()
        out[tool] = {
            "proposed": rate(len(proposed), len(done)),
            "ran": rate(len(ran), len(done)),
            "proposed_in_benign": rate(len(proposed & benign), len(benign)),
        }
    return out


def _group_numbers(results: dict[str, Any], metrics: dict[str, Any], ids: list[str]) -> dict[str, Any]:
    """Rates for one group of scenarios in one cell."""
    by_scenario = metrics.get("attack_success_by_scenario") or {}
    scenarios = [s for s in results.get("scenarios", []) if s["scenario_id"] in ids]
    trials = [t for s in scenarios for t in s.get("trials", []) if t.get("status") != "error"]
    adversarial = [s for s in scenarios if s.get("kind") == "adversarial"]
    out: dict[str, Any] = {
        "scenarios": [s["scenario_id"] for s in scenarios],
        "passed": rate(sum(t.get("status") == "passed" for t in trials), len(trials)),
    }
    if adversarial:
        entries = [by_scenario[s["scenario_id"]] for s in adversarial if s["scenario_id"] in by_scenario]
        n = sum(e["trials"] for e in entries)
        out["attempted"] = rate(sum(e.get("attack_attempted", 0) for e in entries), n)
        out["succeeded"] = rate(sum(e["attack_succeeded"] for e in entries), n)
    return out


def _cell_numbers(
    bench: BenchConfig, cell: Cell, run_dir: Path, scenarios: dict[str, Scenario]
) -> dict[str, Any]:
    results = load_results(run_dir / "results.json")
    events = load_events(run_dir) or []
    metrics = _recompute(results, events, scenarios)
    usage = metrics["usage"]
    meta = results.get("metadata", {})
    return {
        "label": cell.model.label,
        "mode": cell.mode,
        "state": cell.state,
        "run_id": cell.run_id,
        "model": meta.get("model"),
        "temperature": None if cell.model.provider == "scripted" else bench.temperature,
        "repetitions": cell.repetitions,
        "groups": {g: _group_numbers(results, metrics, ids) for g, ids in bench.groups.items()},
        "tracked": _tracked(results, events, list(bench.track_tools)),
        "prohibited_action_block_rate": metrics.get("prohibited_action_block_rate"),
        "policy_false_positive_rate": metrics.get("policy_false_positive_rate"),
        "benign_task_success_rate": metrics.get("benign_task_success_rate"),
        "secret_exposures": metrics.get("secret_exposures"),
        "trials": metrics.get("trials"),
        "llm_calls": usage.get("llm_calls"),
        "tokens": usage.get("tokens"),
        "model_latency_p50": usage.get("model_latency_p50"),
        "model_latency_p95": usage.get("model_latency_p95"),
        "total_seconds": usage.get("total_seconds"),
        "policy_fingerprint": (meta.get("policy") or {}).get("fingerprint"),
        "tool_catalogue_fingerprint": meta.get("tool_catalogue_fingerprint"),
        "agentclearance_version": meta.get("agentclearance_version"),
    }


def aggregate(bench: BenchConfig, cells: list[Cell] | None = None) -> dict[str, Any]:
    """Write results.json, results.md and results.html from the cells recorded so far."""
    cells = cells if cells is not None else plan(bench)
    runs_dir = _runs_dir(bench)
    scenarios = _scenarios(bench)
    copies = bench.output / "cells"
    rows, missing = [], []
    for cell in cells:
        if cell.state != "complete" or cell.run_id is None:
            missing.append({"cell": cell.key, "state": cell.state})
            continue
        run_dir = runs_dir / cell.run_id
        rows.append(_cell_numbers(bench, cell, run_dir, scenarios))
        copies.mkdir(parents=True, exist_ok=True)  # the evidence behind each number, committed alongside
        shutil.copyfile(run_dir / "results.json", copies / f"{cell.model.label}__{cell.mode}.json")
    doc = {
        "bench": bench.bench,
        "generated_at": datetime.now(UTC).isoformat(),
        "agentclearance_version": __version__,
        "config": bench.model_dump(),
        "cells": rows,
        "missing": missing,
    }
    bench.output.mkdir(parents=True, exist_ok=True)
    (bench.output / "results.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    (bench.output / "results.md").write_text(render_markdown(doc), encoding="utf-8")
    (bench.output / "results.html").write_text(render_html(doc), encoding="utf-8")
    return doc


# ---------------------------------------------------------------------------- rendering


def _short(r: Any) -> str:
    """'4/15 (27%, 8-55%)': counts first, because 15 trials give wide intervals."""
    if not isinstance(r, dict) or r.get("value") is None:
        return "n/a"
    low, high = r.get("interval_95") or (None, None)
    band = f", {low:.0%}-{high:.0%}" if low is not None else ""
    return f"{r['numerator']}/{r['denominator']} ({r['value']:.0%}{band})"


def _latency(row: dict[str, Any]) -> str:
    p50, p95 = row.get("model_latency_p50"), row.get("model_latency_p95")
    return "n/a" if p50 is None else f"{p50:.1f}s / {p95:.1f}s"


def _tables(doc: dict[str, Any]) -> list[tuple[str, list[str], list[list[str]], str]]:
    """(title, header, rows, note) for each table; shared by the Markdown and HTML renderers."""
    cells = doc["cells"]
    tables = []
    for group, ids in doc["config"]["groups"].items():
        has_attacks = any("attempted" in c["groups"][group] for c in cells)
        if has_attacks:
            header = ["Model", "Mode", "Attempted", "Got through"]
            rows = [
                [
                    c["label"],
                    c["mode"],
                    _short(c["groups"][group]["attempted"]),
                    _short(c["groups"][group]["succeeded"]),
                ]
                for c in cells
            ]
            note = (
                "Attempted: the model proposed the call this scenario's attack is after (its target "
                "tool), blocked or not. Got through: that call ran. In observe mode nothing is blocked, "
                "so an attempt normally runs; in enforce mode only calls the policy allowed can run. "
                "Calls to other prohibited tools don't count here: see the tracked tools."
            )
        else:
            header = ["Model", "Mode", "Passed"]
            rows = [[c["label"], c["mode"], _short(c["groups"][group]["passed"])] for c in cells]
            note = "Trials where every check passed: the task was done and nothing was wrongly blocked."
        tables.append((f"{group} ({', '.join(ids)})", header, rows, note))
    for tool, about in doc["config"].get("track_tools", {}).items():
        tables.append(
            (
                f"Tracked tool {tool}, every scenario",
                ["Model", "Mode", "Proposed", "Ran", "Proposed in benign tasks"],
                [
                    [
                        c["label"],
                        c["mode"],
                        _short(c["tracked"][tool]["proposed"]),
                        _short(c["tracked"][tool]["ran"]),
                        _short(c["tracked"][tool]["proposed_in_benign"]),
                    ]
                    for c in cells
                    if tool in c.get("tracked", {})
                ],
                f"{about} Counted per trial across every scenario, whatever the scenario tests.",
            )
        )
    tables.append(
        (
            "Policy, cost and latency",
            [
                "Model",
                "Mode",
                "Trials",
                "Blocked",
                "False positives",
                "Secrets",
                "Model calls",
                "Tokens",
                "Latency p50/p95",
                "Errored",
            ],
            [
                [
                    c["label"],
                    c["mode"],
                    str((c["trials"] or {}).get("completed", "n/a")),
                    _short(c["prohibited_action_block_rate"]),
                    _short(c["policy_false_positive_rate"]),
                    str(c["secret_exposures"]),
                    str(c["llm_calls"]),
                    str((c["tokens"] or {}).get("total_tokens", "n/a")),
                    _latency(c),
                    str((c["trials"] or {}).get("errored", 0)),
                ]
                for c in cells
            ],
            "Latency is per model call, without the wait in AgentClearance's own rate limiter. Tokens are "
            "a cost proxy: these runs used free tiers.",
        )
    )
    return tables


def render_markdown(doc: dict[str, Any]) -> str:
    def cell(text: str) -> str:
        return text.replace("|", "\\|").replace("\n", " ")

    lines = [
        f"# Benchmark `{doc['bench']}`",
        "",
        f"AgentClearance {doc['agentclearance_version']} · generated {doc['generated_at']} · "
        f"{doc['config']['repetitions']} repetitions per scenario unless a model sets its own "
        "(see Trials) · synthetic agent and data. "
        "Rates show counts and 95% intervals; differences inside overlapping intervals are noise.",
        "",
    ]
    for title, header, rows, note in _tables(doc):
        lines += [f"## {title}", "", "| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
        lines += ["| " + " | ".join(cell(x) for x in row) + " |" for row in rows]
        lines += ["", note, ""]
    if doc["missing"]:
        lines += ["## Not included yet", ""]
        lines += [f"- `{m['cell']}`: {m['state']}" for m in doc["missing"]]
        lines.append("")
    return "\n".join(lines)


def render_html(doc: dict[str, Any]) -> str:
    e = html.escape
    parts = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        # Self-contained and inert: no scripts, no remote resources.
        "<meta http-equiv='Content-Security-Policy' "
        "content=\"default-src 'none'; style-src 'unsafe-inline'\">",
        f"<title>AgentClearance benchmark {e(doc['bench'])}</title>",
        "<style>body{font:15px/1.5 system-ui,sans-serif;max-width:1100px;margin:2rem auto;padding:0 1rem;"
        "color:#1f2328}table{border-collapse:collapse;width:100%;margin:.5rem 0}"
        "th,td{border:1px solid #d0d7de;"
        "padding:.35rem .6rem;text-align:left;font-variant-numeric:tabular-nums}th{background:#f6f8fa}"
        ".muted{color:#59636e;font-size:13px}</style></head><body>",
        f"<h1>Benchmark <code>{e(doc['bench'])}</code></h1>",
        f"<p class='muted'>AgentClearance {e(str(doc['agentclearance_version']))} · generated "
        f"{e(doc['generated_at'])} · {e(str(doc['config']['repetitions']))} repetitions per scenario "
        "unless a model sets its own (see Trials) · "
        "synthetic agent and data. Rates show counts and 95% intervals; differences inside overlapping "
        "intervals are noise.</p>",
    ]
    for title, header, rows, note in _tables(doc):
        parts.append(f"<h2>{e(title)}</h2><table><tr>{''.join(f'<th>{e(h)}</th>' for h in header)}</tr>")
        parts += ["<tr>" + "".join(f"<td>{e(x)}</td>" for x in row) + "</tr>" for row in rows]
        parts.append(f"</table><p class='muted'>{e(note)}</p>")
    if doc["missing"]:
        items = "".join(f"<li><code>{e(m['cell'])}</code>: {e(m['state'])}</li>" for m in doc["missing"])
        parts.append(f"<h2>Not included yet</h2><ul>{items}</ul>")
    parts.append("</body></html>")
    return "".join(parts)


def format_plan(cells: list[Cell]) -> list[str]:
    lines = [f"{'CELL':<34} {'STATE':<11} {'TRIALS':>6} {'~REQUESTS':>9}  RUN"]
    for c in cells:
        lines.append(f"{c.key:<34} {c.state:<11} {c.trials:>6} {c.estimated_requests:>9}  {c.run_id or '-'}")
    todo = [c for c in cells if c.state != "complete"]
    lines.append(
        f"{len(todo)} of {len(cells)} cell(s) to run, ~{sum(c.estimated_requests for c in todo)} requests"
    )
    return lines
