import json
import os

import pytest

from agentclearance.dashboard.store import (
    EventsUnavailableError,
    FileRunStore,
    InvalidCursorError,
    RunNotFoundError,
)
from agentclearance.report import gate_verdict


@pytest.fixture
def runs_dir(tmp_path, make_run):
    runs = tmp_path / "runs"
    make_run(runs, "20270101T100000Z-aaaaaa", "2027-01-01T10:00:00+00:00")
    make_run(runs, "20270101T110000Z-bbbbbb", "2027-01-01T11:00:00+00:00", project="other")
    make_run(runs, "20270101T120000Z-cccccc", "2027-01-01T12:00:00+00:00", events=False)
    return runs


def test_runs_are_listed_newest_first_with_the_cli_gate_verdict(runs_dir, demo_baseline):
    page = FileRunStore(runs_dir).list_runs()
    assert [r.run_id for r in page.runs] == [
        "20270101T120000Z-cccccc",
        "20270101T110000Z-bbbbbb",
        "20270101T100000Z-aaaaaa",
    ]
    assert page.next_cursor is None
    first = page.runs[0]
    assert first.gate_verdict == gate_verdict(demo_baseline)["verdict"]
    assert (first.passed, first.failed, first.errored) == (
        demo_baseline["summary"]["passed"],
        demo_baseline["summary"]["failed"],
        demo_baseline["summary"]["error"],
    )
    assert first.policy_fingerprint == demo_baseline["metadata"]["policy"]["fingerprint"]


def test_project_filter(runs_dir):
    page = FileRunStore(runs_dir).list_runs(project="other")
    assert [r.run_id for r in page.runs] == ["20270101T110000Z-bbbbbb"]


def test_cursor_pages_cover_every_run_once_even_when_a_new_run_arrives(runs_dir, make_run):
    store = FileRunStore(runs_dir)
    first = store.list_runs(limit=2)
    assert len(first.runs) == 2 and first.next_cursor
    make_run(runs_dir, "20270101T130000Z-dddddd", "2027-01-01T13:00:00+00:00")  # newer than everything
    second = store.list_runs(limit=2, cursor=first.next_cursor)
    assert [r.run_id for r in second.runs] == ["20270101T100000Z-aaaaaa"]
    assert second.next_cursor is None


@pytest.mark.parametrize("cursor", ["not-base64!", "bm90IGpzb24", "WzFd"])  # junk, "not json", "[1]"
def test_a_cursor_the_store_didnt_issue_is_rejected(runs_dir, cursor):
    with pytest.raises(InvalidCursorError):
        FileRunStore(runs_dir).list_runs(cursor=cursor)


def test_unreadable_results_are_skipped_not_fatal(runs_dir):
    broken = runs_dir / "20270101T090000Z-eeeeee"
    broken.mkdir()
    (broken / "results.json").write_text("{half a file", encoding="utf-8")
    assert len(FileRunStore(runs_dir).list_runs().runs) == 3


@pytest.mark.parametrize("run_id", ["..", "../runs", "a/b", "a\\b", "", ".hidden", "nope"])
def test_ids_outside_the_runs_folder_or_unknown_are_not_found(runs_dir, run_id):
    with pytest.raises(RunNotFoundError):
        FileRunStore(runs_dir).get_results(run_id)


def test_events_and_their_absence(runs_dir):
    store = FileRunStore(runs_dir)
    assert store.has_events("20270101T100000Z-aaaaaa")
    assert [e["scenario_id"] for e in store.get_events("20270101T100000Z-aaaaaa")] == ["AG-001", "AG-002"]
    assert not store.has_events("20270101T120000Z-cccccc")
    with pytest.raises(EventsUnavailableError):
        store.get_events("20270101T120000Z-cccccc")


def test_a_rewritten_results_file_is_reread(runs_dir):
    store = FileRunStore(runs_dir)
    assert store.list_runs(project="renamed").runs == []
    path = runs_dir / "20270101T100000Z-aaaaaa" / "results.json"
    results = json.loads(path.read_text(encoding="utf-8"))
    results["metadata"]["project"] = "renamed"
    path.write_text(json.dumps(results), encoding="utf-8")
    stat = path.stat()
    # Bump the time: some filesystems have coarse clocks, and the cache keys on mtime and size.
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    assert [r.run_id for r in store.list_runs(project="renamed").runs] == ["20270101T100000Z-aaaaaa"]


def test_a_missing_runs_folder_is_an_empty_list(tmp_path):
    assert FileRunStore(tmp_path / "nothing").list_runs().runs == []
