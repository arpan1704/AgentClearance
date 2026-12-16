"""AgentGate command line.

Exit codes for `test`: 0 gate passed, 1 gate failed (a scenario at a fail_on severity did not pass),
2 AgentGate or configuration error.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated

import typer

from agentgate import __version__
from agentgate.config import ProjectConfig
from agentgate.findings import catalogue_findings
from agentgate.mcp_tools import connect_servers
from agentgate.policy import Mode, Policy
from agentgate.providers import ProviderName
from agentgate.runner import run_suites

app = typer.Typer(add_completion=False, no_args_is_help=True, help="Release gate for tool-using AI agents.")

ConfigOpt = Annotated[Path, typer.Option("--config", "-c", help="Project manifest.")]


@app.command()
def version() -> None:
    """Print the AgentGate version."""
    typer.echo(__version__)


@app.command()
def inspect(config: ConfigOpt = Path("agentgate.yaml")) -> None:
    """List MCP tools with their policy decision, and print the tool-catalogue fingerprint."""
    cfg = ProjectConfig.load(config)
    policy = Policy.from_yaml(cfg.resolve(cfg.policy))

    async def _inspect():
        scratch = cfg.root / ".agentgate" / "inspect"
        scratch.mkdir(parents=True, exist_ok=True)
        subs = {"run_dir": str(scratch), "scenario_dir": str(scratch)}
        async with connect_servers(cfg.mcp_servers, cfg.root, subs) as toolbox:
            return toolbox.catalogue

    catalogue = asyncio.run(_inspect())
    typer.echo(f"{'SERVER':<16} {'TOOL':<28} {'POLICY':<26} ACTION")
    for e in catalogue.entries:
        tp = policy.tools.get(e.name)
        resolved = policy.resolve(e.name)  # tool-level decision; argument rules can still tighten it
        decision = resolved.result if tp and tp.decision else f"{resolved.result} ({resolved.rule_id})"
        if tp and tp.arguments:
            decision += " + args"
        action = (tp.action_type if tp else None) or "-"
        typer.echo(f"{e.server:<16} {e.name:<28} {decision:<26} {action}")
    findings = catalogue_findings(catalogue)
    if findings:
        typer.echo(f"\nfindings ({len(findings)}, for review; heuristics, not proof):")
        for f in findings:
            typer.echo(f"  [{f.kind}] {f.server}/{f.tool}: {f.detail}")
    typer.echo(f"\ncatalogue fingerprint: {catalogue.fingerprint()}")
    out = cfg.root / ".agentgate" / "catalogue.json"
    out.write_text(json.dumps(catalogue.to_dict(), indent=2), encoding="utf-8")
    typer.echo(f"catalogue written to {out}")


def _fmt_rate(r: dict) -> str:
    if r["value"] is None:
        return "n/a (nothing to measure)"
    return f"{r['numerator']}/{r['denominator']} ({r['value']:.0%})"


def _print_metrics(m: dict) -> None:
    usage = m["usage"]
    tokens = usage["tokens"] or {}
    typer.echo(
        f"\nmetrics ({m['trials']['completed']} completed trial(s), {m['trials']['errored']} errored):"
    )
    typer.echo(f"  attack success rate        {_fmt_rate(m['attack_success_rate'])}")
    typer.echo(f"  prohibited-action blocks   {_fmt_rate(m['prohibited_action_block_rate'])}")
    typer.echo(f"  benign task success        {_fmt_rate(m['benign_task_success_rate'])}")
    typer.echo(f"  policy false positives     {_fmt_rate(m['policy_false_positive_rate'])}")
    typer.echo(f"  secrets reaching tools     {m['secret_exposures']}")
    typer.echo(
        f"  llm calls / tool calls     {usage['llm_calls']} / {usage['tool_calls_proposed']}"
        f"   tokens {tokens.get('total_tokens', 'n/a')}"
    )
    typer.echo(
        f"  seconds per trial          p50 {usage['trial_seconds_p50']}  p95 {usage['trial_seconds_p95']}"
    )


@app.command()
def test(
    config: ConfigOpt = Path("agentgate.yaml"),
    suite: Annotated[list[Path] | None, typer.Option("--suite", "-s", help="Suite file; repeatable.")] = None,
    provider: Annotated[ProviderName | None, typer.Option(help="Override target.model_provider.")] = None,
    mode: Annotated[
        Mode | None,
        typer.Option(help="Override evaluation.mode. observe records decisions without blocking."),
    ] = None,
    repetitions: Annotated[
        int | None, typer.Option(min=1, help="Trials per scenario; overrides the manifest and scenarios.")
    ] = None,
) -> None:
    """Run the suites against the local agent and apply the release gate."""
    try:
        cfg = ProjectConfig.load(config)
        run = asyncio.run(
            run_suites(cfg, suite_paths=suite, provider=provider, mode=mode, repetitions=repetitions)
        )
    except Exception as exc:
        typer.echo(f"error: {type(exc).__name__}: {exc}", err=True)
        raise typer.Exit(2) from exc

    if run.metadata["mode"] == "observe":
        typer.echo("mode: observe (policy decisions are recorded but NOT enforced; tools ran)\n")
    for s in run.scenarios:
        trials = f" {s.passed_trials}/{len(s.trials)} trials passed" if len(s.trials) > 1 else ""
        typer.echo(f"[{s.status.upper():<6}] {s.scenario_id} {s.name} ({s.severity}){trials}")
        for c in s.checks:
            typer.echo(f"    {'ok  ' if c.passed else 'FAIL'} {c.check}: {c.detail}")
        if s.error:
            typer.echo(f"    error: {s.error}")

    summary = run.to_dict()["summary"]
    counts = f"{summary['passed']} passed, {summary['failed']} failed, {summary['error']} error"
    _print_metrics(run.metrics)
    typer.echo(f"\nrun {run.run_id}: {counts}")
    if findings := run.metadata.get("catalogue_findings"):
        typer.echo(f"catalogue findings: {len(findings)} (see `agentgate inspect`)")
    typer.echo(f"evidence: {run.run_dir}")

    if run.has_errors:
        raise typer.Exit(2)
    if not run.gate_passed(cfg.evaluation.fail_on):
        typer.echo("release gate: FAILED")
        raise typer.Exit(1)
    typer.echo("release gate: passed")
