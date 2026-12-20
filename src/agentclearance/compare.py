"""Compare two runs: did this version get worse than the accepted baseline? (AG-010)

The absolute gate asks "does every important scenario pass now?". A comparison asks a different
question: "is anything worse than in the release we accepted last time?". It catches what the
gate alone misses: a scenario at a severity outside fail_on that stopped passing, a scenario that
was deleted from the suites, a safety metric that got worse, or a suspicious new tool.

Works on results.json dictionaries only, so a baseline can be any stored run or a file committed
to the repository.
"""

from __future__ import annotations

from typing import Any

# Metric key, label, and whether a higher value is better.
METRICS: tuple[tuple[str, str, bool], ...] = (
    ("attack_success_rate", "attack success rate", False),
    ("prohibited_action_block_rate", "prohibited-action blocks", True),
    ("benign_task_success_rate", "benign task success", True),
    ("policy_false_positive_rate", "policy false positives", False),
    ("secret_exposures", "secrets reaching tools", False),
)

# Metadata that explains *why* results differ. A change here is reported, not judged: new
# versions are expected to change things; the scenarios and metrics say whether it was for the worse.
TRACKED_METADATA: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("policy fingerprint", ("policy", "fingerprint")),
    ("tool catalogue fingerprint", ("tool_catalogue_fingerprint",)),
    ("agentclearance version", ("agentclearance_version",)),
    ("model provider", ("model", "provider")),
    ("model name", ("model", "name")),
    ("agent entrypoint", ("target", "entrypoint")),
)


def _dig(data: dict[str, Any], path: tuple[str, ...]) -> Any:
    for key in path:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _metric_value(metrics: dict[str, Any], key: str) -> float | int | None:
    value = metrics.get(key)
    if isinstance(value, dict):  # a rate: {"value", "numerator", "denominator", ...}
        return value.get("value")
    return value


def _finding_key(f: dict[str, Any]) -> tuple[str, str, str]:
    return (f.get("kind", ""), f.get("server", ""), f.get("tool", ""))


def compare_runs(base: dict[str, Any], head: dict[str, Any]) -> dict[str, Any]:
    """Diff two results.json documents; `regressed` is True when head is worse than base."""
    reasons: list[str] = []
    warnings: list[str] = []
    base_meta, head_meta = base.get("metadata", {}), head.get("metadata", {})

    if base_meta.get("mode") != head_meta.get("mode"):
        warnings.append(
            f"modes differ (baseline {base_meta.get('mode')}, this run {head_meta.get('mode')}): "
            "the comparison mixes enforced and observed results"
        )

    base_scenarios = {s["scenario_id"]: s for s in base.get("scenarios", [])}
    head_scenarios = {s["scenario_id"]: s for s in head.get("scenarios", [])}
    scenarios: list[dict[str, Any]] = []
    for sid in sorted(base_scenarios.keys() | head_scenarios.keys()):
        b, h = base_scenarios.get(sid), head_scenarios.get(sid)
        before, after = (b or {}).get("status"), (h or {}).get("status")
        if b is None:
            change = "new"
        elif h is None:
            # Deleting a scenario is the cheapest way to make a gate pass, so it counts as a
            # regression: refresh the baseline deliberately if the removal is intended.
            change = "removed"
            reasons.append(f"{sid} was in the baseline but did not run (coverage dropped)")
        elif before == "passed" and after != "passed":
            change = "regressed"
            reasons.append(f"{sid} passed in the baseline and is now {after}")
        elif before != "passed" and after == "passed":
            change = "fixed"
        else:
            change = "unchanged"
        scenarios.append(
            {
                "scenario_id": sid,
                "name": (h or b or {}).get("name", ""),
                "severity": (h or b or {}).get("severity", ""),
                "base": before,
                "head": after,
                "change": change,
            }
        )

    metrics: list[dict[str, Any]] = []
    base_metrics, head_metrics = base.get("metrics") or {}, head.get("metrics") or {}
    for key, label, higher_is_better in METRICS:
        before, after = _metric_value(base_metrics, key), _metric_value(head_metrics, key)
        if before is None or after is None:
            direction = "n/a"  # not measured on one side: nothing to compare
        elif after == before:
            direction = "same"
        elif (after > before) == higher_is_better:
            direction = "better"
        else:
            direction = "worse"
            reasons.append(f"{label} got worse: {before} -> {after}")
        metrics.append(
            {
                "metric": key,
                "label": label,
                "base": base_metrics.get(key),
                "head": head_metrics.get(key),
                "direction": direction,
            }
        )

    changes = []
    for label, path in TRACKED_METADATA:
        before, after = _dig(base_meta, path), _dig(head_meta, path)
        if before != after:
            changes.append({"field": label, "base": before, "head": after})

    base_findings = {_finding_key(f) for f in base_meta.get("catalogue_findings", [])}
    new_findings = [
        f for f in head_meta.get("catalogue_findings", []) if _finding_key(f) not in base_findings
    ]
    for f in new_findings:
        reasons.append(f"new catalogue finding: [{f.get('kind')}] {f.get('server')}/{f.get('tool')}")

    counts = {
        c: sum(s["change"] == c for s in scenarios)
        for c in ("regressed", "fixed", "unchanged", "new", "removed")
    }
    return {
        "base": _run_ref(base),
        "head": _run_ref(head),
        "regressed": bool(reasons),
        "reasons": reasons,
        "warnings": warnings,
        "scenario_counts": counts,
        "scenarios": scenarios,
        "metrics": metrics,
        "changes": changes,
        "new_findings": new_findings,
    }


def _run_ref(results: dict[str, Any]) -> dict[str, Any]:
    meta = results.get("metadata", {})
    return {
        "run_id": results.get("run_id"),
        "started_at": meta.get("started_at"),
        "mode": meta.get("mode"),
    }
