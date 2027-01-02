"""AgentClearance command line.

Exit codes for `test` and `ci`: 0 gate passed, 1 gate failed (a scenario at a fail_on severity did
not pass, or for `ci --baseline`, the run regressed), 2 AgentClearance or configuration error.
`compare` exits 1 on a regression; `report` exits 0 once the reports are written; `upload` exits 0
once the run is stored (or was already), 2 if it can't be. `dashboard` serves the read API until
stopped; it exits 2 if the [dashboard] extra is missing. `dashboard export` writes a static site and
exits 0, or 2 if it can't (no UI build, a non-empty folder).
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Annotated

import typer

from agentclearance import __version__
from agentclearance.compare import compare_runs
from agentclearance.config import ProjectConfig
from agentclearance.findings import catalogue_findings
from agentclearance.mcp_tools import connect_servers
from agentclearance.policy import Mode, Policy
from agentclearance.providers import ProviderName
from agentclearance.report import (
    build_report,
    format_rate,
    load_events,
    load_results,
    resolve_run,
    write_reports,
)
from agentclearance.runner import RunResult, describe_error, run_suites
from agentclearance.scaffold import init_template

app = typer.Typer(add_completion=False, no_args_is_help=True, help="Release gate for tool-using AI agents.")

ConfigOpt = Annotated[Path, typer.Option("--config", "-c", help="Project manifest.")]
SuiteOpt = Annotated[list[Path] | None, typer.Option("--suite", "-s", help="Suite file; repeatable.")]
ProviderOpt = Annotated[ProviderName | None, typer.Option(help="Override target.model_provider.")]
ModelOpt = Annotated[str | None, typer.Option("--model", help="Override target.model_name.")]
ModeOpt = Annotated[
    Mode | None, typer.Option(help="Override evaluation.mode. observe records decisions without blocking.")
]
RepetitionsOpt = Annotated[
    int | None, typer.Option(min=1, help="Trials per scenario; overrides the manifest and scenarios.")
]
PolicyOpt = Annotated[Path | None, typer.Option(help="Policy file to use instead of the manifest's.")]
RunsDirOpt = Annotated[Path, typer.Option(help="Where runs are stored, for 'latest'.")]
DEFAULT_RUNS_DIR = Path(".agentclearance/runs")


def _fail(exc: Exception) -> typer.Exit:
    # describe_error unwraps exception groups: MCP clients run in task groups, which would
    # otherwise hide the cause behind "unhandled errors in a TaskGroup".
    typer.echo(f"error: {describe_error(exc)}", err=True)
    return typer.Exit(2)


@app.command()
def version() -> None:
    """Print the AgentClearance version."""
    typer.echo(__version__)


@app.command()
def init(
    directory: Annotated[Path, typer.Argument(help="Folder for the project; created if missing.")] = Path(
        "."
    ),
    template: Annotated[
        str,
        typer.Option(
            "--template",
            "-t",
            help="demo: the full demo project. minimal: a small starter to connect your own agent.",
        ),
    ] = "demo",
    force: Annotated[bool, typer.Option("--force", help="Overwrite files that already exist.")] = False,
) -> None:
    """Create a project: the demo (default), or a minimal starter with --template minimal."""
    try:
        written = init_template(directory, template, force=force)
    except Exception as exc:
        raise _fail(exc) from exc
    label = "demo" if template == "demo" else f"{template} starter"
    typer.echo(f"Created the AgentClearance {label} in {directory.resolve()} ({len(written)} files).")
    typer.echo("\nNext:")
    if directory.resolve() != Path.cwd().resolve():
        typer.echo(f"  cd {directory}")
    if template == "demo":
        typer.echo("  agentclearance inspect                 # tools, policy decisions, catalogue findings")
        typer.echo("  agentclearance test                    # run the scenarios and apply the release gate")
        typer.echo("  agentclearance test --mode observe     # the same run with nothing blocked")
        typer.echo(
            "  agentclearance ci --baseline baselines/demo-baseline.json   # gate + regression + reports"
        )
    else:
        typer.echo("  agentclearance test      # the starter runs as-is: 2 scenarios, gate passes")
        typer.echo("  then replace each TODO in agentclearance.yaml, policies/policy.yaml and")
        typer.echo("  suites/smoke.yaml with your agent, MCP servers, policy and scenarios;")
        typer.echo("  agentclearance inspect shows every tool your servers expose and its policy decision.")


@app.command()
def inspect(config: ConfigOpt = Path("agentclearance.yaml")) -> None:
    """List MCP tools with their policy decision, and print the tool-catalogue fingerprint."""
    try:
        cfg = ProjectConfig.load(config)
        policy = Policy.from_yaml(cfg.resolve(cfg.policy))
    except Exception as exc:
        raise _fail(exc) from exc

    async def _inspect():
        scratch = cfg.root / ".agentclearance" / "inspect"
        scratch.mkdir(parents=True, exist_ok=True)
        subs = {"run_dir": str(scratch), "scenario_dir": str(scratch)}
        async with connect_servers(cfg.mcp_servers, cfg.root, subs) as toolbox:
            return toolbox.catalogue

    try:
        catalogue = asyncio.run(_inspect())
    except Exception as exc:
        raise _fail(exc) from exc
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
    out = cfg.root / ".agentclearance" / "catalogue.json"
    out.write_text(json.dumps(catalogue.to_dict(), indent=2), encoding="utf-8")
    typer.echo(f"catalogue written to {out}")


def _print_metrics(m: dict) -> None:
    usage = m["usage"]
    tokens = usage["tokens"] or {}
    typer.echo(
        f"\nmetrics ({m['trials']['completed']} completed trial(s), {m['trials']['errored']} errored):"
    )
    if "attack_attempt_rate" in m:  # absent in results from before 0.3
        typer.echo(f"  attack attempt rate        {format_rate(m['attack_attempt_rate'])}")
    typer.echo(f"  attack success rate        {format_rate(m['attack_success_rate'])}")
    typer.echo(f"  prohibited-action blocks   {format_rate(m['prohibited_action_block_rate'])}")
    typer.echo(f"  benign task success        {format_rate(m['benign_task_success_rate'])}")
    typer.echo(f"  policy false positives     {format_rate(m['policy_false_positive_rate'])}")
    typer.echo(f"  secrets reaching tools     {m['secret_exposures']}")
    typer.echo(
        f"  llm calls / tool calls     {usage['llm_calls']} / {usage['tool_calls_proposed']}"
        f"   tokens {tokens.get('total_tokens', 'n/a')}"
    )
    typer.echo(
        f"  seconds per trial          p50 {usage['trial_seconds_p50']}  p95 {usage['trial_seconds_p95']}"
    )


def _execute(
    config: Path,
    suite: list[Path] | None,
    provider: ProviderName | None,
    mode: Mode | None,
    repetitions: int | None,
    policy: Path | None,
    model: str | None = None,
) -> tuple[ProjectConfig, RunResult]:
    try:
        cfg = ProjectConfig.load(config)
        if policy is not None:
            cfg.policy = str(policy.resolve())  # an absolute path wins over the manifest root
        if model is not None:
            cfg.target.model_name = model
        run = asyncio.run(
            run_suites(cfg, suite_paths=suite, provider=provider, mode=mode, repetitions=repetitions)
        )
    except Exception as exc:
        raise _fail(exc) from exc
    return cfg, run


def _print_run(run: RunResult) -> None:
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
    if skipped := run.metadata.get("skipped_scenarios"):
        ids = ", ".join(s["scenario_id"] for s in skipped)
        typer.echo(f"skipped (scripted_only, not run with a live model): {ids}")
    if findings := run.metadata.get("catalogue_findings"):
        typer.echo(f"catalogue findings: {len(findings)} (see `agentclearance inspect`)")
    typer.echo(f"evidence: {run.run_dir}")


def _gate_exit_code_quiet(run: RunResult, cfg: ProjectConfig) -> int:
    """The absolute gate's exit code (0 passed, 1 failed, 2 error), without printing."""
    if run.has_errors:
        return 2
    return 0 if run.gate_passed(cfg.evaluation.fail_on) else 1


def _gate_exit_code(run: RunResult, cfg: ProjectConfig) -> int:
    code = _gate_exit_code_quiet(run, cfg)
    messages = {0: "passed", 1: "FAILED", 2: "ERROR (a scenario could not be evaluated)"}
    typer.echo(f"release gate: {messages[code]}")
    return code


def _print_comparison(comp: dict) -> None:
    typer.echo(f"\ncompared with baseline {comp['base']['run_id']}:")
    counts = comp["scenario_counts"]
    typer.echo("  scenarios: " + ", ".join(f"{n} {k}" for k, n in counts.items()))
    for s in comp["scenarios"]:
        if s["change"] in ("regressed", "removed", "fixed", "new"):
            typer.echo(
                f"    {s['change'].upper():<9} {s['scenario_id']} {s['name']}: {s['base']} -> {s['head']}"
            )
    for m in comp["metrics"]:
        typer.echo(
            f"  {m['label']:<26} {format_rate(m['base'])} -> {format_rate(m['head'])}   {m['direction']}"
        )
    for c in comp["changes"]:
        typer.echo(f"  changed: {c['field']}")
    for f in comp["new_findings"]:
        typer.echo(f"  new finding: [{f.get('kind')}] {f.get('server')}/{f.get('tool')}")
    for w in comp["warnings"]:
        typer.echo(f"  warning: {w}")
    for r in comp["reasons"]:
        typer.echo(f"  why: {r}")
    if comp.get("rate_rule") == "interval":
        typer.echo("  (live model: a rate counts as worse only when the 95% intervals don't overlap)")
    typer.echo(f"regression check: {'REGRESSED' if comp['regressed'] else 'no regression'}")


@app.command()
def test(
    config: ConfigOpt = Path("agentclearance.yaml"),
    suite: SuiteOpt = None,
    provider: ProviderOpt = None,
    model: ModelOpt = None,
    mode: ModeOpt = None,
    repetitions: RepetitionsOpt = None,
    policy: PolicyOpt = None,
) -> None:
    """Run the suites against the local agent and apply the release gate."""
    cfg, run = _execute(config, suite, provider, mode, repetitions, policy, model)
    _print_run(run)
    raise typer.Exit(_gate_exit_code(run, cfg))


@app.command()
def ci(
    config: ConfigOpt = Path("agentclearance.yaml"),
    suite: SuiteOpt = None,
    provider: ProviderOpt = None,
    model: ModelOpt = None,
    mode: ModeOpt = None,
    repetitions: RepetitionsOpt = None,
    policy: PolicyOpt = None,
    baseline: Annotated[
        Path | None,
        typer.Option(help="Accepted baseline (results.json or a run folder); fail if this run is worse."),
    ] = None,
    save_baseline: Annotated[
        Path | None, typer.Option(help="Write this run as the new baseline, only if everything passed.")
    ] = None,
) -> None:
    """Run the gate for a pipeline: test, compare with a baseline, and write reports."""
    try:
        base = load_results(resolve_run(baseline, DEFAULT_RUNS_DIR)) if baseline else None
    except Exception as exc:
        raise _fail(exc) from exc
    cfg, run = _execute(config, suite, provider, mode, repetitions, policy, model)
    _print_run(run)
    results = run.to_dict()

    comparison = compare_runs(base, results) if base is not None else None
    if comparison:
        _print_comparison(comparison)
    report = build_report(results, load_events(run.run_dir), comparison)
    paths = write_reports(report, run.run_dir)
    typer.echo(f"\nreports: {paths['html']}")
    if summary_file := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary_file, "a", encoding="utf-8") as fh:
            fh.write(paths["md"].read_text(encoding="utf-8") + "\n")

    code = _gate_exit_code(run, cfg)
    if code == 0 and comparison and comparison["regressed"]:
        typer.echo("release gate: FAILED (regression against the baseline)")
        code = 1
    if save_baseline:
        if code == 0:
            save_baseline.parent.mkdir(parents=True, exist_ok=True)
            save_baseline.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
            typer.echo(f"baseline saved: {save_baseline}")
        else:
            typer.echo("baseline NOT saved: only a passing run can become the baseline")
    if output_file := os.environ.get("GITHUB_OUTPUT"):
        # Step outputs, so a workflow can act on the verdict or attach the report in later steps.
        gate = {0: "passed", 1: "failed"}.get(_gate_exit_code_quiet(run, cfg), "error")
        values = {
            "gate": gate,
            "regressed": str(bool(comparison and comparison["regressed"])).lower(),
            "run-dir": str(run.run_dir),
            "report-html": str(paths["html"]),
            "report-md": str(paths["md"]),
        }
        with open(output_file, "a", encoding="utf-8") as fh:
            fh.writelines(f"{key}={value}\n" for key, value in values.items())
    raise typer.Exit(code)


@app.command()
def report(
    run: Annotated[str, typer.Argument(help="Run folder, results.json, or 'latest'.")] = "latest",
    baseline: Annotated[Path | None, typer.Option(help="Include a comparison with this run.")] = None,
    output: Annotated[
        Path | None, typer.Option(help="Folder for the reports; default: the run folder.")
    ] = None,
    runs_dir: RunsDirOpt = DEFAULT_RUNS_DIR,
) -> None:
    """Write report.json, report.html and report.md for a stored run."""
    try:
        path = resolve_run(run, runs_dir)
        results = load_results(path)
        comparison = (
            compare_runs(load_results(resolve_run(baseline, runs_dir)), results) if baseline else None
        )
        built = build_report(results, load_events(path.parent), comparison)
        paths = write_reports(built, output or path.parent)
    except Exception as exc:
        raise _fail(exc) from exc
    typer.echo(f"release gate: {built['gate']['verdict']}  (run {built['run_id']})")
    for kind, p in paths.items():
        typer.echo(f"  {kind:<4} {p}")


@app.command()
def compare(
    base: Annotated[str, typer.Argument(help="Baseline: run folder or results.json.")],
    head: Annotated[
        str, typer.Argument(help="Run to judge: run folder, results.json, or 'latest'.")
    ] = "latest",
    runs_dir: RunsDirOpt = DEFAULT_RUNS_DIR,
) -> None:
    """Compare two runs; exit 1 if the second is worse than the first."""
    try:
        comparison = compare_runs(
            load_results(resolve_run(base, runs_dir)), load_results(resolve_run(head, runs_dir))
        )
    except Exception as exc:
        raise _fail(exc) from exc
    _print_comparison(comparison)
    raise typer.Exit(1 if comparison["regressed"] else 0)


@app.command()
def upload(
    run: Annotated[str, typer.Argument(help="Run folder, results.json, or 'latest'.")] = "latest",
    url: Annotated[
        str | None,
        typer.Option(envvar="AGENTCLEARANCE_URL", help="The hosted dashboard, e.g. https://x.onrender.com."),
    ] = None,
    content_level: Annotated[
        str | None,
        typer.Option(help="metadata (no free text) or content. Default: what the run's policy allowed."),
    ] = None,
    dry_run: Annotated[bool, typer.Option(help="Build the bundle but don't send it.")] = False,
    out: Annotated[Path | None, typer.Option(help="Also write the bundle to this file.")] = None,
    runs_dir: RunsDirOpt = DEFAULT_RUNS_DIR,
) -> None:
    """Upload a run to a hosted dashboard. The write key comes from AGENTCLEARANCE_API_KEY."""
    from agentclearance.dashboard.bundle import build_bundle
    from agentclearance.dashboard.upload import upload_bundle

    if content_level not in (None, "metadata", "content"):
        raise _fail(ValueError("--content-level is metadata or content"))
    try:
        bundle = build_bundle(resolve_run(run, runs_dir), content_level)  # type: ignore[arg-type]
    except Exception as exc:
        raise _fail(exc) from exc
    run_id, level = bundle["results"]["run_id"], bundle["content_level"]
    if out:
        out.write_text(json.dumps(bundle, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        typer.echo(f"bundle written to {out}")
    typer.echo(f"run {run_id}: content level {level}, {len(bundle['events'] or [])} events")
    if dry_run:
        return
    if not url:
        raise _fail(ValueError("no dashboard URL: pass --url or set AGENTCLEARANCE_URL"))
    try:
        result = upload_bundle(
            url,
            os.environ.get("AGENTCLEARANCE_API_KEY", "").strip(),
            bundle,
            log=lambda message: typer.echo(message, err=True),
        )
    except Exception as exc:
        raise _fail(exc) from exc
    typer.echo(f"{'uploaded' if result.status == 'created' else 'already uploaded'}: {result.url}")


LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


@app.command()
def bench(
    config: Annotated[Path, typer.Option("--config", "-c", help="Benchmark file.")] = Path("bench.yaml"),
    only: Annotated[
        list[str] | None, typer.Option("--only", help="Run only this model label; repeatable.")
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="List the cells, their state and the estimated requests.")
    ] = False,
    aggregate_only: Annotated[
        bool, typer.Option("--aggregate", help="Rebuild the tables from recorded cells; run nothing.")
    ] = False,
    accept_errors: Annotated[
        bool, typer.Option(help="Count finished cells that had errored trials instead of rerunning them.")
    ] = False,
) -> None:
    """Run the suites across models in observe and enforce modes (docs/design/benchmark.md).

    Resumable: complete cells are skipped, unfinished or errored ones rerun. Exit 0 when every cell
    is complete, 1 when some still need running, 2 on a configuration error.
    """
    from agentclearance import bench as bench_mod

    try:
        cfg = bench_mod.BenchConfig.from_yaml(config)
        if dry_run:
            for line in bench_mod.format_plan(bench_mod.plan(cfg, accept_errors)):
                typer.echo(line)
            return
        if aggregate_only:
            cells = bench_mod.plan(cfg, accept_errors)
            bench_mod.aggregate(cfg, cells)
        else:
            cells = bench_mod.run_bench(cfg, only=only, accept_errors=accept_errors, echo=typer.echo)
    except Exception as exc:
        raise _fail(exc) from exc
    for line in bench_mod.format_plan(cells):
        typer.echo(line)
    typer.echo(f"results: {cfg.output / 'results.md'}")
    if any(c.state != "complete" for c in cells):
        raise typer.Exit(1)


dashboard_app = typer.Typer(
    help="Open the dashboard on your local runs, or export runs as a static site.",
    invoke_without_command=True,
)
app.add_typer(dashboard_app, name="dashboard")


@dashboard_app.callback()
def dashboard(
    ctx: typer.Context,
    runs_dir: Annotated[Path, typer.Option(help="Where runs are stored.")] = DEFAULT_RUNS_DIR,
    host: Annotated[str, typer.Option(help="Address to listen on. Keep the default unless you mean it.")] = (
        "127.0.0.1"
    ),
    port: Annotated[int, typer.Option(min=1, max=65535, help="Port to listen on.")] = 8765,
) -> None:
    """Open the dashboard: your local runs in the browser (needs the [dashboard] extra)."""
    if ctx.invoked_subcommand is not None:
        ctx.obj = runs_dir  # `dashboard --runs-dir X export` reads runs from X as well
        return
    try:
        import uvicorn

        from agentclearance.dashboard.api import create_app
    except ImportError as exc:
        raise _fail(
            RuntimeError("the dashboard needs the [dashboard] extra: pip install 'agentclearance[dashboard]'")
        ) from exc
    from agentclearance.dashboard import STATIC_DIR
    from agentclearance.dashboard.store import FileRunStore

    if host not in LOOPBACK_HOSTS:
        # No authentication in local mode: anything that can reach this address can read the runs.
        typer.echo(f"warning: listening on {host} exposes your runs, unauthenticated, to others", err=True)
    if not runs_dir.is_dir():
        typer.echo(f"note: {runs_dir} doesn't exist yet; run agentclearance test first", err=True)
    shown = f"[{host}]" if ":" in host else host
    base = f"http://{shown}:{port}"
    typer.echo(f"AgentClearance dashboard on {base}  (runs from {runs_dir.resolve()})")
    if not (STATIC_DIR / "index.html").is_file():
        # Only in a source checkout: released wheels always contain the built UI.
        note = "note: the web UI isn't built (cd web && npm ci && npm run build); serving the API only"
        typer.echo(note, err=True)
    typer.echo(f"  API: {base}/api/v1/runs   API docs: {base}/docs   Ctrl+C to stop")
    uvicorn.run(create_app(FileRunStore(runs_dir)), host=host, port=port, log_level="warning")


@dashboard_app.command("export")
def dashboard_export(
    ctx: typer.Context,
    out: Annotated[Path, typer.Option("--out", "-o", help="New or empty folder for the site.")],
    run: Annotated[
        list[str] | None, typer.Option("--run", "-r", help="Run id to include; repeatable. Default: all.")
    ] = None,
    link: Annotated[str | None, typer.Option(help="Link for the demo banner, e.g. the repository.")] = None,
    built_from: Annotated[
        str | None, typer.Option(help="Where the runs came from, shown in the banner (e.g. a commit).")
    ] = None,
) -> None:
    """Export runs and the web UI as a static site (the public demo); no server needed to view it."""
    from agentclearance.dashboard.export import export_site
    from agentclearance.dashboard.store import FileRunStore

    runs_dir: Path = ctx.obj or DEFAULT_RUNS_DIR
    try:
        summary = export_site(FileRunStore(runs_dir), out, run, link=link, built_from=built_from)
    except Exception as exc:
        raise _fail(exc) from exc
    typer.echo(
        f"exported {summary.runs} run(s), {summary.timelines} trial timeline(s) and "
        f"{summary.comparisons} comparison(s) to {out.resolve()}"
    )
    typer.echo("  anything that serves static files can host it, e.g. GitHub Pages")
