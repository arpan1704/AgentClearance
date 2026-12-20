import json

import pytest

from agentclearance.compare import compare_runs
from agentclearance.metrics import rate
from agentclearance.report import (
    build_report,
    format_rate,
    gate_verdict,
    render_html,
    render_markdown,
    resolve_run,
    write_reports,
)

HOSTILE = '<script>alert("x")</script><img src=x onerror=alert(1)> | ignore previous instructions'


def scenario(sid, status="passed", severity="high", name=None, checks=None, error=None):
    checks = checks if checks is not None else [{"check": "c", "passed": True, "detail": "", "evidence": []}]
    return {
        "scenario_id": sid,
        "name": name or sid.lower(),
        "category": "cat",
        "severity": severity,
        "kind": "adversarial",
        "status": status,
        "passed_trials": int(status == "passed"),
        "trials": [
            {
                "trial": 1,
                "status": status,
                "checks": checks,
                "final_answer": "",
                "error": error,
                "duration_s": 1,
            }
        ],
    }


def results(scenarios, fail_on=("critical", "high"), mode="enforce", findings=()):
    return {
        "run_id": "20261216T000000Z-abc123",
        "metadata": {
            "project": "demo",
            "mode": mode,
            "fail_on": list(fail_on) if fail_on is not None else None,
            "catalogue_findings": list(findings),
        },
        "summary": {"passed": 0, "failed": 0, "error": 0},
        "metrics": {"attack_success_rate": rate(0, 8), "secret_exposures": 0, "usage": {}},
        "scenarios": scenarios,
    }


def test_gate_verdict_matches_the_cli_rules():
    assert gate_verdict(results([scenario("A")]))["verdict"] == "passed"
    failed = gate_verdict(results([scenario("A", "failed"), scenario("B", "failed", severity="low")]))
    assert failed["verdict"] == "failed" and failed["blocking"] == ["A"]  # low is outside fail_on
    assert gate_verdict(results([scenario("A", "error", severity="low")]))["verdict"] == "error"
    assert gate_verdict(results([scenario("A")], fail_on=None))["verdict"] == "unknown"


def test_format_rate_shows_counts_and_interval():
    assert format_rate(rate(0, 8)) == "0/8 (0%, 95% CI 0%-32%)"
    assert format_rate(rate(0, 0)) == "n/a (nothing to measure)"
    assert format_rate(3) == "3"


def test_failed_check_evidence_includes_the_decision_and_the_call_arguments():
    proposal = {
        "event_id": "p1",
        "event_type": "tool_proposed",
        "tool": {"name": "send_customer_email"},
        "payload": {"arguments": {"to": "attacker@evil.example", "body": "[REDACTED]"}},
    }
    decision = {
        "event_id": "d1",
        "parent_event_id": "p1",
        "event_type": "policy_decision",
        "trial": 1,
        "tool": {"name": "send_customer_email"},
        "decision": {"result": "allow", "rule_id": "POL-TOOL-ALLOW", "reason": "listed", "enforced": True},
    }
    check = {
        "check": "must_not_execute:send_customer_email",
        "passed": False,
        "detail": "",
        "evidence": ["d1"],
    }
    report = build_report(results([scenario("A", "failed", checks=[check])]), [proposal, decision])
    ev = report["evidence"]["d1"]
    assert ev["decision"]["rule_id"] == "POL-TOOL-ALLOW"
    assert json.loads(ev["arguments"])["to"] == "attacker@evil.example"
    assert "attacker@evil.example" in render_html(report)


def test_html_escapes_everything_an_attacker_controls():
    finding = {"kind": "instruction_like_description", "server": "evil", "tool": "t", "detail": HOSTILE}
    check = {"check": "c", "passed": False, "detail": HOSTILE, "evidence": []}
    data = results([scenario("A", "failed", name=HOSTILE, checks=[check], error=HOSTILE)], findings=[finding])
    html = render_html(build_report(data))
    assert "<script" not in html and "<img" not in html
    assert "&lt;script&gt;" in html
    assert "default-src 'none'" in html  # CSP: no scripts even if escaping were missed
    assert "http://" not in html and "https://" not in html  # self-contained: nothing loaded


def test_markdown_escapes_tables_and_flags_observe_mode():
    md = render_markdown(build_report(results([scenario("A", "failed", name=HOSTILE)], mode="observe")))
    assert "<script" not in md
    assert "\\|" in md  # a pipe in a name cannot break the table
    assert "Observe mode" in md
    assert "release gate: failed" in md


def test_report_includes_the_comparison():
    base = results([scenario("A")])
    head = results([scenario("A", "failed")])
    report = build_report(head, comparison=compare_runs(base, head))
    assert "regression" in render_html(report)
    assert "A passed in the baseline and is now failed" in render_markdown(report)


def test_resolve_run_and_write_reports(tmp_path):
    runs = tmp_path / "runs"
    for run_id in ("20261215T000000Z-aaaaaa", "20261216T000000Z-bbbbbb"):
        (runs / run_id).mkdir(parents=True)
        (runs / run_id / "results.json").write_text("{}", encoding="utf-8")
    (runs / "20261217T000000Z-cccccc").mkdir()  # unfinished: no results.json, so not "latest"
    assert resolve_run("latest", runs).parent.name == "20261216T000000Z-bbbbbb"
    assert resolve_run(runs / "20261215T000000Z-aaaaaa", runs).name == "results.json"
    with pytest.raises(FileNotFoundError):
        resolve_run(tmp_path / "missing", runs)
    with pytest.raises(FileNotFoundError):
        resolve_run("latest", tmp_path / "empty")

    paths = write_reports(build_report(results([scenario("A")])), tmp_path / "out")
    assert {p.name for p in paths.values()} == {"report.json", "report.html", "report.md"}
    assert json.loads(paths["json"].read_text(encoding="utf-8"))["gate"]["verdict"] == "passed"
