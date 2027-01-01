"""What each dashboard endpoint returns, with no web framework involved.

The API (api.py) and the static export (export.py) both call these functions, so the public demo's
JSON files are exactly what the live API would return for the same runs.
"""

from __future__ import annotations

from typing import Any

from agentclearance.compare import compare_runs
from agentclearance.dashboard.store import RunStore
from agentclearance.report import build_report


def run_report(store: RunStore, run_id: str) -> dict[str, Any]:
    """The run's report: gate verdict, metadata, metrics and scenarios with their checks.

    Evidence events are not inlined; `events_available` says whether the timeline works.
    """
    report = build_report(store.get_results(run_id))
    report["run_id"] = run_id  # the id used in URLs, even if an old results.json names it differently
    report["events_available"] = store.has_events(run_id)
    return report


def trial_events(
    store: RunStore, run_id: str, scenario: str | None = None, trial: int | None = None
) -> dict[str, Any]:
    """Events in recorded order, optionally only one scenario's and one trial's: the timeline."""
    events = [
        e
        for e in store.get_events(run_id)
        if (scenario is None or e.get("scenario_id") == scenario)
        and (trial is None or e.get("trial") == trial)
    ]
    return {"run_id": run_id, "scenario": scenario, "trial": trial, "events": events}


def comparison(store: RunStore, base: str, head: str) -> dict[str, Any]:
    """The same comparison as `agentclearance compare base head`; `regressed` is true if head is worse."""
    return compare_runs(store.get_results(base), store.get_results(head))
