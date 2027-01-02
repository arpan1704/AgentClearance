import copy

from agentclearance.compare import compare_runs
from agentclearance.metrics import rate


def results(
    statuses: dict[str, str],
    attack=(0, 2),
    secrets=0,
    findings=(),
    mode="enforce",
    fp="sha256:a",
    benign=(1, 1),
    attempts=(0, 2),
    provider=None,
):
    return {
        "run_id": "run",
        "metadata": {
            "mode": mode,
            **({"model": {"provider": provider, "name": "m"}} if provider else {}),
            "policy": {"version": "1", "fingerprint": fp},
            "tool_catalogue_fingerprint": "sha256:t",
            "catalogue_findings": [{"kind": k, "server": "s", "tool": t, "detail": ""} for k, t in findings],
        },
        "metrics": {
            "attack_attempt_rate": rate(*attempts),
            "attack_success_rate": rate(*attack),
            "prohibited_action_block_rate": rate(2, 2),
            "benign_task_success_rate": rate(*benign),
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


def test_live_runs_compare_rates_by_interval():
    # G-33: 3/4 -> 2/4 benign successes with a live model is well inside the noise.
    base = results({"A": "passed"}, benign=(3, 4), provider="gemini")
    comp = compare_runs(base, results({"A": "passed"}, benign=(2, 4), provider="gemini"))
    assert comp["rate_rule"] == "interval"
    assert direction(comp, "benign_task_success_rate") == "within_noise" and not comp["regressed"]

    # 40/40 -> 20/40 is far outside it: the intervals don't overlap.
    base = results({"A": "passed"}, benign=(40, 40), provider="gemini")
    comp = compare_runs(base, results({"A": "passed"}, benign=(20, 40), provider="gemini"))
    assert direction(comp, "benign_task_success_rate") == "worse" and comp["regressed"]


def test_scripted_runs_keep_the_strict_point_comparison():
    # Scripted runs are deterministic, so any change is real. Old results with no model info too.
    for provider in ("scripted", None):
        base = results({"A": "passed"}, benign=(3, 4), provider=provider)
        comp = compare_runs(base, results({"A": "passed"}, benign=(2, 4), provider=provider))
        assert comp["rate_rule"] == "point"
        assert direction(comp, "benign_task_success_rate") == "worse" and comp["regressed"]


def test_one_live_side_is_enough_for_the_interval_rule():
    base = results({"A": "passed"}, benign=(3, 4), provider="scripted")
    comp = compare_runs(base, results({"A": "passed"}, benign=(2, 4), provider="openai"))
    assert comp["rate_rule"] == "interval" and not comp["regressed"]


def test_live_runs_stay_strict_on_scenarios_and_secret_exposures():
    # A failed scenario or a leaked secret actually happened: it is not sampling noise.
    base = results({"A": "passed"}, provider="gemini")
    comp = compare_runs(base, results({"A": "failed"}, secrets=1, provider="gemini"))
    assert change(comp, "A") == "regressed"
    assert direction(comp, "secret_exposures") == "worse"
    assert len(comp["reasons"]) == 2


def test_more_attack_attempts_warn_but_do_not_regress():
    # G-37: the policy stopped every attempt, so the release isn't worse; the model leans on it more.
    comp = compare_runs(results({"A": "passed"}, attempts=(0, 8)), results({"A": "passed"}, attempts=(6, 8)))
    assert direction(comp, "attack_attempt_rate") == "worse"
    assert not comp["regressed"] and comp["reasons"] == []
    assert any("attack attempt rate got worse" in w for w in comp["warnings"])


def test_baseline_without_attempt_rate_is_not_compared():
    base = results({"A": "passed"})
    del base["metrics"]["attack_attempt_rate"]  # recorded before 0.3
    assert direction(compare_runs(base, results({"A": "passed"})), "attack_attempt_rate") == "n/a"
