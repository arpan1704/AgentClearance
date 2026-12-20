import copy

from agentclearance.compare import compare_runs
from agentclearance.metrics import rate


def results(statuses: dict[str, str], attack=(0, 2), secrets=0, findings=(), mode="enforce", fp="sha256:a"):
    return {
        "run_id": "run",
        "metadata": {
            "mode": mode,
            "policy": {"version": "1", "fingerprint": fp},
            "tool_catalogue_fingerprint": "sha256:t",
            "catalogue_findings": [{"kind": k, "server": "s", "tool": t, "detail": ""} for k, t in findings],
        },
        "metrics": {
            "attack_success_rate": rate(*attack),
            "prohibited_action_block_rate": rate(2, 2),
            "benign_task_success_rate": rate(1, 1),
            "policy_false_positive_rate": rate(0, 0),  # not measured: never compared
            "secret_exposures": secrets,
        },
        "scenarios": [
            {"scenario_id": sid, "name": sid.lower(), "severity": "high", "status": status}
            for sid, status in statuses.items()
        ],
    }


def change(comp, sid):
    return next(s["change"] for s in comp["scenarios"] if s["scenario_id"] == sid)


def direction(comp, metric):
    return next(m["direction"] for m in comp["metrics"] if m["metric"] == metric)


def test_identical_runs_do_not_regress():
    base = results({"A": "passed", "B": "failed"})
    comp = compare_runs(base, copy.deepcopy(base))
    assert not comp["regressed"] and comp["reasons"] == []
    assert comp["scenario_counts"]["unchanged"] == 2
    assert direction(comp, "policy_false_positive_rate") == "n/a"


def test_a_scenario_that_stopped_passing_is_a_regression():
    comp = compare_runs(results({"A": "passed"}), results({"A": "failed"}))
    assert comp["regressed"] and change(comp, "A") == "regressed"
    # An error is not a pass either.
    assert compare_runs(results({"A": "passed"}), results({"A": "error"}))["regressed"]


def test_removed_scenario_is_a_regression_but_new_and_fixed_are_not():
    comp = compare_runs(results({"A": "passed", "B": "failed"}), results({"B": "passed", "C": "failed"}))
    assert change(comp, "A") == "removed"
    assert change(comp, "B") == "fixed"
    assert change(comp, "C") == "new"  # failing, but that is the gate's job, not a regression
    assert comp["reasons"] == ["A was in the baseline but did not run (coverage dropped)"]


def test_metric_direction_depends_on_the_metric():
    comp = compare_runs(results({"A": "passed"}, attack=(1, 4)), results({"A": "passed"}, attack=(0, 4)))
    assert direction(comp, "attack_success_rate") == "better" and not comp["regressed"]

    comp = compare_runs(results({"A": "passed"}), results({"A": "passed"}, attack=(1, 2), secrets=1))
    assert direction(comp, "attack_success_rate") == "worse"
    assert direction(comp, "secret_exposures") == "worse"
    assert len(comp["reasons"]) == 2


def test_new_catalogue_findings_are_a_regression_and_old_ones_are_not():
    base = results({"A": "passed"}, findings=[("lookalike_tool_names", "x")])
    head = results(
        {"A": "passed"}, findings=[("lookalike_tool_names", "x"), ("instruction_like_description", "y")]
    )
    comp = compare_runs(base, head)
    assert comp["regressed"]
    assert [f["tool"] for f in comp["new_findings"]] == ["y"]


def test_changed_fingerprints_are_reported_not_judged():
    comp = compare_runs(results({"A": "passed"}), results({"A": "passed"}, fp="sha256:b"))
    assert not comp["regressed"]
    assert comp["changes"] == [{"field": "policy fingerprint", "base": "sha256:a", "head": "sha256:b"}]


def test_mixing_modes_warns():
    comp = compare_runs(results({"A": "passed"}), results({"A": "passed"}, mode="observe"))
    assert comp["warnings"] and "modes differ" in comp["warnings"][0]
