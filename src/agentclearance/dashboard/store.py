"""Where the dashboard reads runs from.

`RunStore` is the interface the API depends on. `FileRunStore` reads the run folders that `test` and
`ci` write (.agentclearance/runs/<run_id>/results.json and events.jsonl). SqlRunStore
(sql_store.py) implements the same interface for the hosted dashboard (design doc section 2.1).
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import re
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel

from agentclearance.report import gate_verdict, load_events, load_results

log = logging.getLogger(__name__)

# A run id names a folder, so only a plain, safe path segment is accepted: no separators, no "..".
_SAFE_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


class RunNotFoundError(LookupError):
    """No run with this id (also raised for ids that aren't valid run ids)."""


class EventsUnavailableError(LookupError):
    """The run exists but has no event log (for example a results file copied without events.jsonl)."""


class InvalidCursorError(ValueError):
    """A pagination cursor that this store didn't issue."""


class RunConflictError(ValueError):
    """An upload of a run id that is already stored with different content."""


class RunSummary(BaseModel):
    """One row of the run list: the fields needed to list, filter and pick runs to compare."""

    run_id: str
    project: str | None
    started_at: str | None
    finished_at: str | None
    agentclearance_version: str | None
    provider: str | None
    model: str | None
    mode: str | None
    gate_verdict: str
    passed: int
    failed: int
    errored: int
    policy_fingerprint: str | None


class RunPage(BaseModel):
    runs: list[RunSummary]
    next_cursor: str | None  # pass back to get the next page; None on the last page


class RunStore(Protocol):
    def list_runs(
        self, project: str | None = None, limit: int = 50, cursor: str | None = None
    ) -> RunPage: ...

    def get_results(self, run_id: str) -> dict[str, Any]: ...

    def get_events(self, run_id: str) -> list[dict[str, Any]]: ...

    def has_events(self, run_id: str) -> bool: ...


def summarize(run_id: str, results: dict[str, Any]) -> RunSummary:
    meta = results.get("metadata", {})
    model = meta.get("model") or {}
    summary = results.get("summary", {})
    return RunSummary(
        run_id=run_id,
        project=meta.get("project"),
        started_at=meta.get("started_at"),
        finished_at=meta.get("finished_at"),
        agentclearance_version=meta.get("agentclearance_version"),
        provider=model.get("provider"),
        model=model.get("name"),
        mode=meta.get("mode"),
        gate_verdict=gate_verdict(results)["verdict"],  # the same rule as the CLI exit code
        passed=summary.get("passed", 0),
        failed=summary.get("failed", 0),
        errored=summary.get("error", 0),
        policy_fingerprint=(meta.get("policy") or {}).get("fingerprint"),
    )


# ---------------------------------------------------------------------------- pagination
# Keyset pagination on (started_at, run_id), newest first. Unlike an offset, a cursor keeps its place
# when new runs arrive, so a page is never shifted or repeated.


def _sort_key(s: RunSummary) -> tuple[str, str]:
    return (s.started_at or "", s.run_id)


def encode_cursor(s: RunSummary) -> str:
    raw = json.dumps(list(_sort_key(s))).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[str, str]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        value = json.loads(raw)
    except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
        raise InvalidCursorError("invalid cursor") from exc
    if not (isinstance(value, list) and len(value) == 2 and all(isinstance(v, str) for v in value)):
        raise InvalidCursorError("invalid cursor")
    return value[0], value[1]


def paginate(summaries: list[RunSummary], limit: int, cursor: str | None) -> RunPage:
    ordered = sorted(summaries, key=_sort_key, reverse=True)
    if cursor is not None:
        after = decode_cursor(cursor)
        ordered = [s for s in ordered if _sort_key(s) < after]
    page = ordered[:limit]
    more = len(ordered) > limit
    return RunPage(runs=page, next_cursor=encode_cursor(page[-1]) if more and page else None)


# ---------------------------------------------------------------------------- file store


class FileRunStore:
    """Read-only store over a runs folder. A run is any subfolder with a valid results.json."""

    def __init__(self, runs_dir: Path):
        self.runs_dir = runs_dir.resolve()
        # results.json files are immutable once a run finishes, but a run can be re-reported, so the
        # cache is keyed on the file's modification time and size.
        self._summaries: dict[Path, tuple[tuple[int, int], RunSummary]] = {}

    def _run_dir(self, run_id: str) -> Path:
        if not _SAFE_RUN_ID.fullmatch(run_id) or ".." in run_id:
            raise RunNotFoundError(run_id)
        run_dir = self.runs_dir / run_id
        if run_dir.parent != self.runs_dir or not (run_dir / "results.json").is_file():
            raise RunNotFoundError(run_id)
        return run_dir

    def _summary(self, path: Path) -> RunSummary | None:
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        cached = self._summaries.get(path)
        if cached and cached[0] == stamp:
            return cached[1]
        try:
            summary = summarize(path.parent.name, load_results(path))
        except (OSError, ValueError) as exc:  # half-written or foreign file: skip it, don't fail the list
            log.warning("skipping %s: %s", path, exc)
            return None
        self._summaries[path] = (stamp, summary)
        return summary

    def list_runs(self, project: str | None = None, limit: int = 50, cursor: str | None = None) -> RunPage:
        summaries: list[RunSummary] = []
        if self.runs_dir.is_dir():
            for path in self.runs_dir.glob("*/results.json"):
                if not _SAFE_RUN_ID.fullmatch(path.parent.name):
                    continue
                summary = self._summary(path)
                if summary and (project is None or summary.project == project):
                    summaries.append(summary)
        return paginate(summaries, limit, cursor)

    def get_results(self, run_id: str) -> dict[str, Any]:
        try:
            return load_results(self._run_dir(run_id) / "results.json")
        except ValueError as exc:
            raise RunNotFoundError(run_id) from exc

    def has_events(self, run_id: str) -> bool:
        return (self._run_dir(run_id) / "events.jsonl").is_file()

    def get_events(self, run_id: str) -> list[dict[str, Any]]:
        events = load_events(self._run_dir(run_id))
        if events is None:
            raise EventsUnavailableError(run_id)
        return events
