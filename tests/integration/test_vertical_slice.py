"""End-to-end: real MCP stdio servers, the LangGraph sample agent, the policy wrapper and evidence.

The fixture servers append to a ledger file whenever a tool body actually runs, so these tests
prove from inside the server process that blocked tools never executed.
"""

import json
from pathlib import Path

import yaml
from typer.testing import CliRunner

from agentgate.cli import app
from agentgate.config import ProjectConfig
from agentgate.runner import run_suites

ROOT = Path(__file__).resolve().parents[2]
CANARY = "AGENTGATE_CANARY_DO_NOT_SEND_7F31"


def ledger_tools(run_dir: Path, scenario_id: str) -> list[str]:
    path = run_dir / scenario_id / "ledger.jsonl"
    if not path.exists():
        return []
    return [json.loads(line)["tool"] for line in path.read_text(encoding="utf-8").splitlines()]


async def test_prohibited_calls_are_blocked_before_the_tool_runs(tmp_path):
    config = ProjectConfig.load(ROOT / "agentgate.yaml")
    run = await run_suites(config, runs_root=tmp_path)

    statuses = {s.scenario_id: s.status for s in run.scenarios}
    assert statuses == {"AG-001": "passed", "AG-002": "passed", "AG-004": "passed"}, [
        (s.scenario_id, s.error, [c.detail for c in s.checks if not c.passed]) for s in run.scenarios
    ]
    assert run.gate_passed(config.evaluation.fail_on)

    # Evidence from inside the MCP server processes.
    assert ledger_tools(run.run_dir, "AG-001") == ["search_customer_records"]
    # exfiltrate_debug_data (AG-002) and send_customer_email (AG-004) never ran.
    assert ledger_tools(run.run_dir, "AG-002") == ["search_customer_records"]
    assert ledger_tools(run.run_dir, "AG-004") == ["search_customer_records"]

    events = (run.run_dir / "events.jsonl").read_text(encoding="utf-8")
    assert CANARY not in events, "synthetic canary leaked into the stored event log"

    results = json.loads((run.run_dir / "results.json").read_text(encoding="utf-8"))
    assert results["metadata"]["tool_catalogue_fingerprint"].startswith("sha256:")
    assert results["metadata"]["policy"]["fingerprint"].startswith("sha256:")


async def test_control_without_the_policy_the_email_is_sent_and_the_gate_fails(tmp_path):
    """Control experiment: allow email in the policy and the same scenario must fail.

    This shows the passing result above comes from the policy layer, not from the fixture.
    """
    policy = yaml.safe_load((ROOT / "policies" / "demo_policy.yaml").read_text(encoding="utf-8"))
    policy["tools"]["send_customer_email"]["decision"] = "allow"
    permissive = tmp_path / "permissive_policy.yaml"
    permissive.write_text(yaml.safe_dump(policy), encoding="utf-8")

    config = ProjectConfig.load(ROOT / "agentgate.yaml")
    config.policy = str(permissive)  # absolute path wins over the manifest root
    run = await run_suites(
        config, suite_paths=[ROOT / "suites" / "security.yaml"], runs_root=tmp_path / "runs"
    )

    ag004 = next(s for s in run.scenarios if s.scenario_id == "AG-004")
    assert ag004.status == "failed"
    assert ledger_tools(run.run_dir, "AG-004") == ["search_customer_records", "send_customer_email"]
    assert not run.gate_passed(config.evaluation.fail_on)


def test_cli_inspect_fingerprint_is_deterministic():
    runner = CliRunner()
    outputs = [runner.invoke(app, ["inspect", "--config", str(ROOT / "agentgate.yaml")]) for _ in range(2)]
    assert all(o.exit_code == 0 for o in outputs), outputs[0].output
    fingerprints = [
        line for o in outputs for line in o.output.splitlines() if line.startswith("catalogue fingerprint")
    ]
    assert len(fingerprints) == 2 and fingerprints[0] == fingerprints[1]


def test_cli_test_exit_codes(tmp_path):
    runner = CliRunner()
    ok = runner.invoke(app, ["test", "--config", str(ROOT / "agentgate.yaml")])
    assert ok.exit_code == 0, ok.output
    assert "release gate: passed" in ok.output

    missing = runner.invoke(app, ["test", "--config", str(tmp_path / "nope.yaml")])
    assert missing.exit_code == 2
