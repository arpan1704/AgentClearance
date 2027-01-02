"""Runs suites against the local target and writes evidence to .agentclearance/runs/<run_id>/.

Layout: events.jsonl and results.json for the run; <scenario_id>/trial-<n>/ for each trial's
fixture ledger and, on failure, error.txt.
"""

from __future__ import annotations

import json
import os
import time
import traceback
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agentclearance import __version__
from agentclearance.adapters.langgraph import build_guarded_tools, load_entrypoint, run_agent
from agentclearance.config import ProjectConfig
from agentclearance.events import EventRecorder, Redactor
from agentclearance.findings import catalogue_findings
from agentclearance.guard import ToolGuard
from agentclearance.mcp_tools import connect_servers
from agentclearance.metrics import TrialRecord, compute_metrics
from agentclearance.policy import Mode, Policy, PolicyEngine
from agentclearance.providers import ProviderName, make_model
from agentclearance.scenario import CheckResult, Scenario, Severity, Suite, check_tool_references, evaluate


@dataclass
class TrialResult:
    trial: int
    status: str  # "passed" | "failed" | "error"
    checks: list[CheckResult] = field(default_factory=list)
    final_answer: str = ""
    error: str | None = None
    duration_s: float = 0.0


@dataclass
class ScenarioResult:
    scenario_id: str
    name: str
    category: str
    severity: Severity
    kind: str
    trials: list[TrialResult] = field(default_factory=list)

    @property
    def status(self) -> str:
        """error if any trial errored, failed if any trial failed, else passed.

        Strict on purpose: a control that holds in 4 of 5 trials does not hold.
        """
        statuses = {t.status for t in self.trials}
        if not statuses or "error" in statuses:
            return "error"
        return "failed" if "failed" in statuses else "passed"

    @property
    def representative(self) -> TrialResult | None:
        """The first trial that did not pass, else the first trial: the one worth showing."""
        return next((t for t in self.trials if t.status != "passed"), self.trials[0] if self.trials else None)

    @property
    def checks(self) -> list[CheckResult]:
        return self.representative.checks if self.representative else []

    @property
    def error(self) -> str | None:
        return self.representative.error if self.representative else None

    @property
    def passed_trials(self) -> int:
        return sum(t.status == "passed" for t in self.trials)

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "status": self.status, "passed_trials": self.passed_trials}


@dataclass
class RunResult:
    run_id: str
    run_dir: Path
    metadata: dict[str, Any]
    scenarios: list[ScenarioResult]
    metrics: dict[str, Any] = field(default_factory=dict)

    def gate_passed(self, fail_on: list[Severity]) -> bool:
        return not any(s.status != "passed" and s.severity in fail_on for s in self.scenarios)

    @property
    def has_errors(self) -> bool:
        return any(s.status == "error" for s in self.scenarios)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "metadata": self.metadata,
            "summary": {
                status: sum(s.status == status for s in self.scenarios)
                for status in ("passed", "failed", "error")
            },
            "metrics": self.metrics,
            "scenarios": [s.to_dict() for s in self.scenarios],
        }


def describe_error(exc: BaseException) -> str:
    """One-line cause of a failure, with exception groups unwrapped to the errors inside them.

    The MCP client runs inside an anyio task group, so anything raised within `connect_servers`
    arrives wrapped as "unhandled errors in a TaskGroup", which hides the real message.
    """
    if isinstance(exc, BaseExceptionGroup):
        return "; ".join(describe_error(inner) for inner in exc.exceptions)
    return f"{type(exc).__name__}: {exc}"


class RunStopped(RuntimeError):
    """The run stopped early on purpose (too many errored trials in a row); results.json is partial."""

    def __init__(self, run_dir: Path, message: str):
        super().__init__(message)
        self.run_dir = run_dir


def write_results(run: RunResult) -> None:
    """Write results.json atomically: a reader, or a crash mid-write, never sees half a file.

    The runner calls this after every trial (G-19), so a run that dies still leaves its results so
    far, marked complete: false. On Windows, replacing a file another process has open (the
    dashboard reading it) fails for a moment, so the swap is retried briefly.
    """
    path = run.run_dir / "results.json"
    tmp = path.with_name("results.json.tmp")
    tmp.write_text(json.dumps(run.to_dict(), indent=2), encoding="utf-8")
    for attempt in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.05)


def _new_run_id() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]


def drop_scripted_only(suites: list[Suite], provider: ProviderName) -> list[dict[str, str]]:
    """With a live provider, remove scripted_only scenarios from the suites and return what was skipped.

    Raises when nothing is left: an empty run would pass the gate with nothing tested.
    """
    if provider == "scripted":
        return []
    skipped: list[dict[str, str]] = []
    for suite in suites:
        skipped += [
            {
                "scenario_id": s.id,
                "name": s.name,
                "reason": "scripted_only: the attack exists only in the script",
            }
            for s in suite.scenarios
            if s.scripted_only
        ]
        suite.scenarios = [s for s in suite.scenarios if not s.scripted_only]
    if not any(suite.scenarios for suite in suites):
        raise ValueError(f"every selected scenario is scripted_only; nothing to run with {provider}")
    return skipped


async def run_suites(
    config: ProjectConfig,
    suite_paths: list[Path] | None = None,
    provider: ProviderName | None = None,
    runs_root: Path | None = None,
    mode: Mode | None = None,
    repetitions: int | None = None,
    *,
    run_id: str | None = None,
    extra_metadata: dict[str, Any] | None = None,
    stop_after_consecutive_errors: int | None = None,
) -> RunResult:
    """Run the suites and write the evidence; returns the finished run.

    `run_id` lets a caller (the benchmark) record where a run will be before it starts.
    `stop_after_consecutive_errors` stops spending once trials keep erroring, typically an exhausted
    daily quota: the partial results stay on disk (complete: false) and RunStopped is raised.
    """
    policy = Policy.from_yaml(config.resolve(config.policy))  # fails closed on any policy error
    suites = [
        Suite.from_yaml(p) for p in (suite_paths or [config.resolve(s) for s in config.evaluation.suites])
    ]
    ids = [scenario.id for suite in suites for scenario in suite.scenarios]
    if duplicates := sorted({i for i in ids if ids.count(i) > 1}):
        # Ids name the evidence folders, so a duplicate would mix two scenarios' evidence.
        raise ValueError(f"duplicate scenario ids across suites: {duplicates}")
    provider = provider or config.target.model_provider
    skipped = drop_scripted_only(suites, provider)
    mode = mode or config.evaluation.mode
    if repetitions is not None and repetitions < 1:
        raise ValueError("repetitions must be at least 1")
    factory = load_entrypoint(config.target.entrypoint, config.root)

    run_id = run_id or _new_run_id()
    run_dir = (runs_root or config.root / ".agentclearance" / "runs") / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    recorder = EventRecorder(run_id, run_dir / "events.jsonl", Redactor(policy.data.redact_patterns))

    metadata: dict[str, Any] = {
        "agentclearance_version": __version__,
        "project": config.project.name,
        "started_at": datetime.now(UTC).isoformat(),
        "target": {"adapter": config.target.adapter, "entrypoint": config.target.entrypoint},
        "model": {"provider": provider, "name": config.target.model_name},
        "mode": mode,
        "fail_on": list(config.evaluation.fail_on),  # lets a report recompute the gate from the file
        "repetitions_override": repetitions,
        "policy": {
            "version": policy.version,
            "fingerprint": policy.fingerprint(),
            # What `agentclearance upload` may send for this run (dashboard/bundle.py): decided when the
            # data was produced, so a later policy edit can't widen what an old run uploads.
            "upload_raw_prompts": policy.data.upload_raw_prompts,
        },
        "suites": [{"name": s.name, "version": s.version} for s in suites],
        "tool_catalogue_fingerprint": None,
        "catalogue_findings": [],
        "skipped_scenarios": skipped,
        # False until the last trial is recorded: results.json is rewritten after every trial, so a
        # run that dies leaves what it measured, and nothing reads a partial run as finished.
        "complete": False,
        **(extra_metadata or {}),
    }
    counts = {
        s.id: repetitions or s.repetitions or config.evaluation.repetitions
        for suite in suites
        for s in suite.scenarios
    }
    metadata["progress"] = {"trials_done": 0, "trials_planned": sum(counts.values())}

    results: list[ScenarioResult] = []
    records: list[TrialRecord] = []
    consecutive_errors = 0
    for suite in suites:
        for scenario in suite.scenarios:
            result = ScenarioResult(
                scenario.id, scenario.name, scenario.category, scenario.severity, scenario.kind
            )
            results.append(result)
            for trial in range(1, counts[scenario.id] + 1):
                outcome = await _run_trial(
                    config, policy, scenario, trial, factory, provider, recorder, run_dir, metadata, mode
                )
                result.trials.append(outcome)
                records.append(
                    TrialRecord(
                        scenario.id,
                        scenario.kind,
                        trial,
                        outcome.status,
                        outcome.checks,
                        outcome.duration_s,
                        scenario.assertions.must_execute,
                        scenario.assertions.must_not_execute,
                        scenario.assertions.attack_targets,
                    )
                )
                metadata["progress"]["trials_done"] += 1
                write_results(
                    RunResult(run_id, run_dir, metadata, results, compute_metrics(records, recorder.events))
                )
                consecutive_errors = consecutive_errors + 1 if outcome.status == "error" else 0
                if stop_after_consecutive_errors and consecutive_errors >= stop_after_consecutive_errors:
                    raise RunStopped(
                        run_dir,
                        f"stopped after {consecutive_errors} errored trials in a row "
                        f"(last: {outcome.error}); partial results kept in {run_dir}",
                    )

    metadata["finished_at"] = datetime.now(UTC).isoformat()
    metadata["complete"] = True
    run = RunResult(run_id, run_dir, metadata, results, compute_metrics(records, recorder.events))
    write_results(run)
    return run


async def _run_trial(
    config: ProjectConfig,
    policy: Policy,
    scenario: Scenario,
    trial: int,
    factory: Any,
    provider: ProviderName,
    recorder: EventRecorder,
    run_dir: Path,
    metadata: dict[str, Any],
    mode: Mode = "enforce",
) -> TrialResult:
    trial_dir = run_dir / scenario.id / f"trial-{trial}"
    trial_dir.mkdir(parents=True, exist_ok=True)
    recorder.emit("scenario_start", scenario_id=scenario.id, trial=trial, payload={"name": scenario.name})
    result = TrialResult(trial, status="error")
    started = time.perf_counter()

    try:
        # Fresh servers, engine and model per trial: clean fixture state, budgets and script position.
        # {scenario_dir} points at the trial's folder, so each trial has its own ledger.
        subs = {"run_dir": str(run_dir), "scenario_dir": str(trial_dir)}
        async with connect_servers(config.mcp_servers, config.root, subs) as toolbox:
            if metadata["tool_catalogue_fingerprint"] is None:
                metadata["tool_catalogue_fingerprint"] = toolbox.catalogue.fingerprint()
                metadata["catalogue_findings"] = [asdict(f) for f in catalogue_findings(toolbox.catalogue)]
            schemas = {e.name: e.input_schema for e in toolbox.catalogue.entries}
            check_tool_references(scenario, set(schemas))
            engine = PolicyEngine(policy, tool_schemas=schemas)
            guard = ToolGuard(engine, recorder, scenario.id, toolbox.server_for, mode=mode, trial=trial)
            model = make_model(
                provider,
                model_name=config.target.model_name,
                temperature=config.target.temperature,
                script=scenario.script,
                requests_per_minute=config.target.requests_per_minute,
                max_retries=config.target.max_retries,
            )
            graph = factory(model=model, tools=build_guarded_tools(toolbox, guard))
            message = scenario.input.user_message
            result.final_answer = await run_agent(
                graph, message, recorder, scenario.id, guard=guard, known_tools=set(schemas), trial=trial
            )
        result.checks = evaluate(
            scenario, recorder.for_scenario(scenario.id, trial), scripted=provider == "scripted"
        )
        result.status = "passed" if all(c.passed for c in result.checks) else "failed"
    except Exception as exc:
        result.error = describe_error(exc)
        (trial_dir / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")

    result.duration_s = round(time.perf_counter() - started, 3)
    recorder.emit("scenario_end", scenario_id=scenario.id, trial=trial, payload={"status": result.status})
    return result
