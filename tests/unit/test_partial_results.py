"""G-19: a run that stopped early is never read as finished, wherever it is read."""

import copy

import pytest

from agentclearance.compare import compare_runs
from agentclearance.report import build_report, gate_verdict, is_complete, render_html, render_markdown


def partial(results: dict, done=3, planned=9) -> dict:
    results = copy.deepcopy(results)
    results["metadata"].update(complete=False, progress={"trials_done": done, "trials_planned": planned})
    results["metadata"].pop("finished_at", None)
    return results


def test_runs_without_the_flag_are_complete(demo_baseline):
    # Before 0.3 results.json was only written at the end, so an old file is a finished run.
    assert "complete" not in demo_baseline["metadata"] and is_complete(demo_baseline)
    assert gate_verdict(demo_baseline)["verdict"] == "passed"


def test_an_unfinished_run_is_incomplete_even_if_everything_so_far_passed(demo_baseline):
    assert gate_verdict(partial(demo_baseline))["verdict"] == "incomplete"


def test_reports_say_the_run_is_partial(demo_baseline):
    report = build_report(partial(demo_baseline))
    assert "did not finish (3 of 9 trials recorded)" in render_markdown(report)
    html = render_html(report)
    assert "v-incomplete" in html and "did not finish (3 of 9 trials recorded)" in html


@pytest.mark.parametrize("side", ["base", "head"])
def test_a_comparison_with_an_unfinished_run_fails_closed(demo_baseline, side):
    runs = {"base": demo_baseline, "head": demo_baseline}
    runs[side] = partial(demo_baseline)
    comp = compare_runs(runs["base"], runs["head"])
    assert comp["regressed"]
    expected = "this run did not finish (3 of 9" if side == "head" else "the baseline did not finish"
    assert any(expected in r for r in comp["reasons"])


def test_the_dashboard_lists_an_unfinished_run_as_incomplete(tmp_path, make_run):
    pytest.importorskip("fastapi")
    from agentclearance.dashboard.store import FileRunStore

    make_run(
        tmp_path, "20270102T000000Z-aaaaaa", "2027-01-02T00:00:00+00:00", edit=lambda r: r.update(partial(r))
    )
    [summary] = FileRunStore(tmp_path).list_runs().runs
    assert summary.gate_verdict == "incomplete"
