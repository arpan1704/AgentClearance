"""Export runs and the web UI as static files: the public demo, hostable anywhere (GitHub Pages).

The files mirror the read API's paths with a .json suffix, and their content comes from the same
functions as the API (dashboard.views), so the UI shows exactly what the live dashboard would:

    index.html, assets/...                          the built web UI
    config.json                                     {"source": "static", ...}: tells the UI to read files
    api/v1/runs.json                                every exported run, newest first, one page
    api/v1/runs/<run>.json                          each run's report
    api/v1/runs/<run>/events/<scenario>/<trial>.json  each trial's timeline
    api/v1/compare/<older>..<newer>.json            every pair of exported runs, older run as the baseline
"""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agentclearance import __version__
from agentclearance.dashboard import STATIC_DIR
from agentclearance.dashboard.store import RunPage, RunStore, RunSummary
from agentclearance.dashboard.views import comparison, run_report, trial_events

# Every id becomes a path segment, and a results.json could come from anywhere: only plain names.
_SAFE_SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
MAX_RUNS = 30  # every pair is compared: 30 runs → 435 comparison files; more is not a demo


@dataclass
class ExportSummary:
    runs: int
    timelines: int
    comparisons: int


def _segment(value: Any) -> str:
    text = str(value)
    if not _SAFE_SEGMENT.fullmatch(text) or ".." in text:
        raise ValueError(f"refusing to export an id that isn't a plain name: {text!r}")
    return text


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def _all_runs(store: RunStore) -> list[RunSummary]:
    runs: list[RunSummary] = []
    cursor: str | None = None
    while True:
        page = store.list_runs(limit=200, cursor=cursor)
        runs.extend(page.runs)
        if not (cursor := page.next_cursor):
            return runs


def export_site(
    store: RunStore,
    out: Path,
    run_ids: list[str] | None = None,
    *,
    static_dir: Path | None = None,
    link: str | None = None,
    built_from: str | None = None,
) -> ExportSummary:
    """Write the UI and the selected runs (default: all) into `out`, which must be empty or missing.

    Everything is computed and checked first, then written: a refused id leaves nothing behind.
    """
    static_dir = static_dir or STATIC_DIR
    if not (static_dir / "index.html").is_file():
        raise FileNotFoundError("the web UI isn't built (cd web && npm ci && npm run build)")
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise FileExistsError(f"{out} is not an empty folder; export into a new or empty one")

    available = _all_runs(store)
    if run_ids:
        by_id = {r.run_id: r for r in available}
        for run_id in run_ids:
            store.get_results(run_id)  # raises RunNotFoundError for an unknown or invalid id
        selected = [by_id[r] for r in dict.fromkeys(run_ids) if r in by_id]
    else:
        selected = available
    if not selected:
        raise ValueError("no runs to export; run agentclearance test first")
    if len(selected) > MAX_RUNS:
        raise ValueError(f"{len(selected)} runs selected; a demo export takes at most {MAX_RUNS}")
    selected.sort(key=lambda r: (r.started_at or "", r.run_id), reverse=True)  # as the API lists them

    files: dict[Path, Any] = {}  # relative to api/v1
    files[Path("runs.json")] = RunPage(runs=selected, next_cursor=None).model_dump(mode="json")
    timelines = 0
    for summary in selected:
        run_id = _segment(summary.run_id)
        report = run_report(store, run_id)
        files[Path("runs", f"{run_id}.json")] = report
        if not report["events_available"]:
            continue
        for scenario in report["scenarios"]:
            for trial in scenario.get("trials", []):
                sid, number = _segment(scenario["scenario_id"]), int(trial["trial"])
                files[Path("runs", run_id, "events", sid, f"{number}.json")] = trial_events(
                    store, run_id, sid, number
                )
                timelines += 1

    oldest_first = list(reversed(selected))
    comparisons = 0
    for i, base in enumerate(oldest_first):
        for head in oldest_first[i + 1 :]:
            name = f"{_segment(base.run_id)}..{_segment(head.run_id)}.json"
            files[Path("compare", name)] = comparison(store, base.run_id, head.run_id)
            comparisons += 1

    shutil.copytree(static_dir, out, dirs_exist_ok=True)
    for relative, data in files.items():
        _write(out / "api" / "v1" / relative, data)
    _write(
        out / "config.json",
        {
            "source": "static",
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "agentclearance_version": __version__,
            "link": link,
            "built_from": built_from,
        },
    )
    (out / ".nojekyll").write_text("", encoding="utf-8")  # serve files as they are on GitHub Pages
    return ExportSummary(runs=len(selected), timelines=timelines, comparisons=comparisons)
