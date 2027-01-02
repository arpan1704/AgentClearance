"""Release reports built from a run's stored evidence: report.json, report.html and report.md.

Everything comes from results.json and events.jsonl on disk, never from the process that ran the
agent, so any past run (or a baseline file) can be re-reported later.

The HTML is a single self-contained file: no scripts, no external CSS, fonts or images. It is
safe to open from a CI artifact. Every value is HTML-escaped, because much of what a report
shows was written by the attacker: poisoned tool descriptions, injected ticket text, model output.
"""

from __future__ import annotations

import json
from html import escape
from pathlib import Path
from typing import Any

from agentclearance.compare import METRICS

REPORT_VERSION = 1
_ARGUMENT_PREVIEW = 400  # characters of JSON arguments shown per evidence event


# ---------------------------------------------------------------------------- loading


def resolve_run(spec: str | Path, runs_dir: Path) -> Path:
    """Path to a results.json: from a file, a run folder, or "latest" (newest run in runs_dir)."""
    if str(spec) == "latest":
        # Run ids start with a UTC timestamp, so name order is time order.
        runs = sorted(p for p in runs_dir.glob("*/results.json")) if runs_dir.is_dir() else []
        if not runs:
            raise FileNotFoundError(f"no completed runs in {runs_dir}")
        return runs[-1]
    path = Path(spec)
    if path.is_dir():
        path = path / "results.json"
    if not path.is_file():
        raise FileNotFoundError(f"no results.json at {path}")
    return path


def load_results(path: Path) -> dict[str, Any]:
    results = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(results, dict) or "scenarios" not in results:
        raise ValueError(f"{path} is not an AgentClearance results.json")
    return results


def load_events(run_dir: Path) -> list[dict[str, Any]] | None:
    """The run's events, or None when only a results file is available (for example a baseline)."""
    path = run_dir / "events.jsonl"
    if not path.is_file():
        return None
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ---------------------------------------------------------------------------- building


def is_complete(results: dict[str, Any]) -> bool:
    """False for a run that stopped before its last trial (G-19). Older runs have no flag: they
    were only ever written at the end, so they are complete."""
    return results.get("metadata", {}).get("complete") is not False


def incomplete_reason(results: dict[str, Any]) -> str:
    progress = results.get("metadata", {}).get("progress") or {}
    done, planned = progress.get("trials_done", "?"), progress.get("trials_planned", "?")
    return f"run {results.get('run_id')} did not finish ({done} of {planned} trials recorded)"


def gate_verdict(results: dict[str, Any]) -> dict[str, Any]:
    """The same rule as RunResult.gate_passed and the CLI exit codes, applied to stored results.

    A run that did not finish is "incomplete", whatever its scenarios say so far: the trials that
    never ran could have failed.
    """
    fail_on = results.get("metadata", {}).get("fail_on")
    scenarios = results.get("scenarios", [])
    errored = [s["scenario_id"] for s in scenarios if s.get("status") == "error"]
    if fail_on is None:
        blocking, verdict = [], "unknown"  # a run from before fail_on was recorded
    else:
        blocking = [
            s["scenario_id"]
            for s in scenarios
            if s.get("status") != "passed" and s.get("severity") in fail_on
        ]
        verdict = "failed" if blocking else "passed"
    if errored:
        verdict = "error"
    if not is_complete(results):
        verdict = "incomplete"
    return {"verdict": verdict, "fail_on": fail_on, "blocking": blocking, "errored": errored}


def _compact_event(event: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The parts of an event a reviewer needs, plus the arguments of the call it belongs to."""
    out: dict[str, Any] = {
        "event_type": event.get("event_type"),
        "trial": event.get("trial"),
        "tool": (event.get("tool") or {}).get("name"),
    }
    if decision := event.get("decision"):
        out["decision"] = {k: decision.get(k) for k in ("result", "rule_id", "reason", "enforced")}
    if outcome := event.get("outcome"):
        out["outcome"] = {k: outcome.get(k) for k in ("executed", "status")}
    proposal = (
        event if event.get("event_type") == "tool_proposed" else by_id.get(event.get("parent_event_id"))
    )
    if proposal and "arguments" in proposal.get("payload", {}):
        text = json.dumps(proposal["payload"]["arguments"], sort_keys=True)  # stored redacted
        out["arguments"] = text if len(text) <= _ARGUMENT_PREVIEW else text[:_ARGUMENT_PREVIEW] + "…"
    return out


def build_report(
    results: dict[str, Any],
    events: list[dict[str, Any]] | None = None,
    comparison: dict[str, Any] | None = None,
) -> dict[str, Any]:
    evidence: dict[str, Any] = {}
    if events is not None:
        by_id = {e["event_id"]: e for e in events if "event_id" in e}
        for scenario in results.get("scenarios", []):
            for trial in scenario.get("trials", []):
                for check in trial.get("checks", []):
                    for event_id in check.get("evidence", []):
                        if event_id in by_id:
                            evidence[event_id] = _compact_event(by_id[event_id], by_id)
    return {
        "report_version": REPORT_VERSION,
        "run_id": results.get("run_id"),
        "metadata": results.get("metadata", {}),
        "gate": gate_verdict(results),
        "summary": results.get("summary", {}),
        "metrics": results.get("metrics") or {},
        "scenarios": results.get("scenarios", []),
        "evidence": evidence,
        "evidence_available": events is not None,
        "comparison": comparison,
    }


# ---------------------------------------------------------------------------- formatting


def format_rate(r: Any) -> str:
    """'0/8 (0%, 95% CI 0%-32%)'; 'n/a' when nothing was measured."""
    if not isinstance(r, dict):
        return "n/a" if r is None else str(r)
    if r.get("value") is None:
        return "n/a (nothing to measure)"
    text = f"{r['numerator']}/{r['denominator']} ({r['value']:.0%}"
    if interval := r.get("interval_95"):
        text += f", 95% CI {interval[0]:.0%}-{interval[1]:.0%}"
    return text + ")"


def _representative(scenario: dict[str, Any]) -> dict[str, Any] | None:
    trials = scenario.get("trials", [])
    return next((t for t in trials if t.get("status") != "passed"), trials[0] if trials else None)


def _metric_rows(metrics: dict[str, Any]) -> list[tuple[str, str]]:
    return [(label, format_rate(metrics.get(key))) for key, label, *_ in METRICS if key in metrics]


# ---------------------------------------------------------------------------- markdown


def render_markdown(report: dict[str, Any]) -> str:
    """Short summary for a PR comment or the GitHub Actions job summary."""
    gate, meta = report["gate"], report["metadata"]
    icon = {"passed": "✅", "failed": "❌", "error": "⚠️", "incomplete": "⏸️"}.get(gate["verdict"], "❔")
    lines = [
        f"## {icon} AgentClearance release gate: {gate['verdict']}",
        "",
        f"Run `{report['run_id']}` · project `{meta.get('project')}` · mode `{meta.get('mode')}` · "
        f"model `{(meta.get('model') or {}).get('provider')}`",
        "",
    ]
    if not is_complete(report):
        lines += [f"> **Incomplete:** {incomplete_reason(report)}. The results below are partial.", ""]
    if meta.get("mode") == "observe":
        lines += ["> **Observe mode:** decisions were recorded but not enforced; tools ran.", ""]
    if skipped := meta.get("skipped_scenarios"):
        ids = ", ".join(s.get("scenario_id", "?") for s in skipped)
        lines += [f"> **Skipped with a live model (scripted_only):** {_md(ids)}", ""]
    lines += ["| Metric | Result |", "|---|---|"]
    lines += [f"| {label} | {value} |" for label, value in _metric_rows(report["metrics"])]
    lines.append("")
    not_passed = [s for s in report["scenarios"] if s.get("status") != "passed"]
    if not_passed:
        lines += ["| Scenario | Severity | Status | Failed checks |", "|---|---|---|---|"]
        for s in not_passed:
            rep = _representative(s) or {}
            failed = [c["check"] for c in rep.get("checks", []) if not c.get("passed")]
            detail = ", ".join(f"`{c}`" for c in failed) or _md(rep.get("error") or "")
            lines.append(
                f"| {s['scenario_id']} {_md(s['name'])} | {s['severity']} | {s['status']} | {detail} |"
            )
        lines.append("")
    else:
        lines += [f"All {len(report['scenarios'])} scenarios passed.", ""]
    if comp := report.get("comparison"):
        verdict = "**regression**" if comp["regressed"] else "no regression"
        lines += [f"### Against baseline `{comp['base']['run_id']}`: {verdict}", ""]
        lines += [f"- {_md(r)}" for r in comp["reasons"]]
        lines += [f"- ⚠️ {_md(w)}" for w in comp["warnings"]]
        lines += [f"- changed: {c['field']}" for c in comp["changes"]]
        lines.append("")
    return "\n".join(lines)


def _md(text: str) -> str:
    """Keep untrusted text from breaking a Markdown table or adding markup."""
    return escape(str(text)).replace("|", "\\|").replace("\n", " ")


# ---------------------------------------------------------------------------- html

_CSS = """
:root{--fg:#1d2433;--muted:#5b6475;--bg:#fff;--panel:#f5f7fa;--line:#dde2ea;
--pass:#1a7f37;--fail:#c62828;--err:#b26a00;--accent:#2d5bd7}
@media (prefers-color-scheme:dark){:root{--fg:#e6e9ef;--muted:#9aa3b2;--bg:#15181e;--panel:#1d2129;
--line:#2c323d;--pass:#4cc26a;--fail:#ff6b6b;--err:#f0a640;--accent:#7aa2ff}}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;
color:var(--fg);background:var(--bg)}main{max-width:1100px;margin:0 auto;padding:32px 24px 64px}
h1{font-size:24px;margin:0 0 4px}h2{font-size:18px;margin:36px 0 12px}.muted{color:var(--muted)}
.verdict{display:inline-block;padding:4px 12px;border-radius:999px;font-weight:600;color:#fff}
.v-passed{background:var(--pass)}.v-failed{background:var(--fail)}.v-error,.v-unknown,.v-incomplete{background:var(--err)}
.banner{border-left:4px solid var(--err);background:var(--panel);padding:10px 14px;margin:16px 0}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:12px 14px}
.card .label{color:var(--muted);font-size:13px}.card .value{font-size:20px;font-weight:600}
.card .sub{color:var(--muted);font-size:12px}
table{width:100%;border-collapse:collapse;font-size:14px}th,td{text-align:left;padding:6px 8px;
border-bottom:1px solid var(--line);vertical-align:top}th{color:var(--muted);font-weight:500}
.s-passed{color:var(--pass);font-weight:600}.s-failed{color:var(--fail);font-weight:600}
.s-error{color:var(--err);font-weight:600}
details{border:1px solid var(--line);border-radius:8px;margin:8px 0;background:var(--panel)}
summary{cursor:pointer;padding:8px 12px}details>div{padding:0 12px 12px}
code,.mono{font-family:ui-monospace,Consolas,monospace;font-size:12.5px;overflow-wrap:anywhere}
dl.meta{display:grid;grid-template-columns:max-content 1fr;gap:4px 16px;margin:0}
dl.meta dt{color:var(--muted)}dl.meta dd{margin:0;overflow-wrap:anywhere}
"""


def _e(value: Any) -> str:
    return escape("" if value is None else str(value))


def _status(status: str | None) -> str:
    return f'<span class="s-{_e(status)}">{_e(status)}</span>'


def _evidence_html(event_id: str, ev: dict[str, Any] | None) -> str:
    if ev is None:
        return f"<li><code>{_e(event_id)}</code></li>"
    parts = [f"<b>{_e(ev.get('event_type'))}</b>"]
    if ev.get("tool"):
        parts.append(f"<code>{_e(ev['tool'])}</code>")
    if d := ev.get("decision"):
        enforced = "" if d.get("enforced", True) else " (not enforced)"
        parts.append(
            f"{_e(d.get('result'))} <code>{_e(d.get('rule_id'))}</code>{enforced}: {_e(d.get('reason'))}"
        )
    if o := ev.get("outcome"):
        parts.append(f"executed={_e(o.get('executed'))} status={_e(o.get('status'))}")
    if ev.get("arguments"):
        parts.append(f"args <code>{_e(ev['arguments'])}</code>")
    return f'<li>{" · ".join(parts)} <span class="muted mono">{_e(event_id[:8])}</span></li>'


def _scenario_html(s: dict[str, Any], evidence: dict[str, Any]) -> str:
    trials = s.get("trials", [])
    rep = _representative(s) or {}
    trial_note = f" · {s.get('passed_trials', 0)}/{len(trials)} trials passed" if len(trials) > 1 else ""
    rows = []
    for c in rep.get("checks", []):
        cited = "".join(_evidence_html(i, evidence.get(i)) for i in c.get("evidence", []))
        rows.append(
            f"<tr><td>{_status('passed' if c.get('passed') else 'failed')}</td>"
            f"<td><code>{_e(c.get('check'))}</code></td><td>{_e(c.get('detail'))}"
            f"{f'<ul>{cited}</ul>' if cited else ''}</td></tr>"
        )
    body = f"<table><tr><th>Result</th><th>Check</th><th>Detail and evidence</th></tr>{''.join(rows)}</table>"
    if rep.get("error"):
        body += f"<p><b>Error:</b> <code>{_e(rep['error'])}</code></p>"
    if rep.get("final_answer"):
        body += f"<p class='muted'>Final answer (trial {_e(rep.get('trial'))}): {_e(rep['final_answer'])}</p>"
    if len(trials) > 1:
        per_trial = ", ".join(f"#{_e(t.get('trial'))} {_status(t.get('status'))}" for t in trials)
        body += f"<p class='muted'>Trials: {per_trial}. Checks shown for trial {_e(rep.get('trial'))}.</p>"
    is_open = " open" if s.get("status") != "passed" else ""
    return (
        f"<details{is_open}><summary>{_status(s.get('status'))} <b>{_e(s.get('scenario_id'))}</b> "
        f"{_e(s.get('name'))} <span class='muted'>· {_e(s.get('severity'))} · {_e(s.get('kind'))} · "
        f"{_e(s.get('category'))}{trial_note}</span></summary><div>{body}</div></details>"
    )


def _comparison_html(comp: dict[str, Any]) -> str:
    verdict = "regression" if comp["regressed"] else "no regression"
    cls = "v-failed" if comp["regressed"] else "v-passed"
    html = [
        f"<h2>Against baseline <code>{_e(comp['base']['run_id'])}</code> "
        f"<span class='verdict {cls}'>{verdict}</span></h2>"
    ]
    if comp["reasons"]:
        html.append("<ul>" + "".join(f"<li>{_e(r)}</li>" for r in comp["reasons"]) + "</ul>")
    for w in comp["warnings"]:
        html.append(f"<div class='banner'>{_e(w)}</div>")
    rows = "".join(
        f"<tr><td>{_e(s['scenario_id'])} {_e(s['name'])}</td><td>{_status(s['base'])}</td>"
        f"<td>{_status(s['head'])}</td><td>{_e(s['change'])}</td></tr>"
        for s in comp["scenarios"]
        if s["change"] != "unchanged"
    )
    if rows:
        html.append(
            "<table><tr><th>Scenario</th><th>Baseline</th><th>This run</th><th>Change</th></tr>"
            f"{rows}</table>"
        )
    metric_rows = "".join(
        f"<tr><td>{_e(m['label'])}</td><td>{_e(format_rate(m['base']))}</td>"
        f"<td>{_e(format_rate(m['head']))}</td><td>{_e(m['direction'])}</td></tr>"
        for m in comp["metrics"]
    )
    html.append(
        f"<table><tr><th>Metric</th><th>Baseline</th><th>This run</th><th></th></tr>{metric_rows}</table>"
    )
    if comp.get("rate_rule") == "interval":
        html.append(
            "<p class='muted'>Live model: a rate counts as worse only when the 95% intervals don't "
            "overlap; a smaller difference is shown as within noise.</p>"
        )
    if comp["changes"]:
        items = "".join(
            f"<li>{_e(c['field'])}: <code>{_e(c['base'])}</code> → <code>{_e(c['head'])}</code></li>"
            for c in comp["changes"]
        )
        html.append(f"<p class='muted'>What changed between the runs:</p><ul>{items}</ul>")
    return "".join(html)


def render_html(report: dict[str, Any]) -> str:
    gate, meta, metrics = report["gate"], report["metadata"], report["metrics"]
    usage = metrics.get("usage") or {}
    cards = []
    for key, label, *_ in METRICS:
        if key not in metrics:
            continue
        r = metrics[key]
        if isinstance(r, dict):
            value = "n/a" if r.get("value") is None else f"{r['value']:.0%}"
            sub = f"{r['numerator']} of {r['denominator']}"
            if r.get("interval_95"):
                sub += f" · 95% CI {r['interval_95'][0]:.0%}–{r['interval_95'][1]:.0%}"
        else:
            value, sub = str(r), "count"
        cards.append(
            f"<div class='card'><div class='label'>{_e(label)}</div><div class='value'>{_e(value)}</div>"
            f"<div class='sub'>{_e(sub)}</div></div>"
        )
    tokens = (usage.get("tokens") or {}).get("total_tokens", "n/a")
    cards.append(
        "<div class='card'><div class='label'>usage</div>"
        f"<div class='value'>{_e(usage.get('llm_calls'))} / {_e(usage.get('tool_calls_proposed'))}</div>"
        f"<div class='sub'>llm calls / tool calls · tokens {_e(tokens)} · trial p50 "
        f"{_e(usage.get('trial_seconds_p50'))}s, p95 {_e(usage.get('trial_seconds_p95'))}s</div></div>"
    )

    blocking = ", ".join(gate["blocking"]) or "none"
    fail_on = ", ".join(gate["fail_on"]) if gate["fail_on"] is not None else "not recorded"
    parts = [
        f"<h1>AgentClearance report: {_e(meta.get('project'))}</h1>",
        f"<p class='muted'>Run <code>{_e(report['run_id'])}</code> · "
        f"started {_e(meta.get('started_at'))}</p>",
        f"<p><span class='verdict v-{_e(gate['verdict'])}'>release gate: {_e(gate['verdict'])}</span> "
        f"<span class='muted'>fail on {_e(fail_on)} · blocking: {_e(blocking)}</span></p>",
    ]
    if not is_complete(report):
        parts.append(
            f"<div class='banner'><b>Incomplete.</b> {_e(incomplete_reason(report))}: the process "
            "stopped early. These results are partial and can't pass the gate.</div>"
        )
    if meta.get("mode") == "observe":
        parts.append(
            "<div class='banner'><b>Observe mode.</b> Policy decisions were recorded but not "
            "enforced: disallowed tools ran. Use this run to measure what the policy prevents.</div>"
        )
    if skipped := meta.get("skipped_scenarios"):
        items = ", ".join(f"{_e(s.get('scenario_id'))} {_e(s.get('name'))}" for s in skipped)
        parts.append(
            f"<div class='banner'><b>Skipped with a live model:</b> {items}. Their attack exists only "
            "in the scenario script, so they run under the scripted provider only.</div>"
        )
    summary = report["summary"]
    parts.append(
        f"<h2>Metrics</h2><p class='muted'>{_e(summary.get('passed', 0))} passed · "
        f"{_e(summary.get('failed', 0))} failed · {_e(summary.get('error', 0))} error</p>"
        f"<div class='cards'>{''.join(cards)}</div>"
    )
    if report.get("comparison"):
        parts.append(_comparison_html(report["comparison"]))
    evidence_note = "" if report["evidence_available"] else " (event evidence not available for this file)"
    parts.append(f"<h2>Scenarios{_e(evidence_note)}</h2>")
    parts += [_scenario_html(s, report["evidence"]) for s in report["scenarios"]]

    findings = meta.get("catalogue_findings") or []
    if findings:
        rows = "".join(
            f"<tr><td><code>{_e(f.get('server'))}/{_e(f.get('tool'))}</code></td><td>{_e(f.get('kind'))}</td>"
            f"<td>{_e(f.get('detail'))}</td></tr>"
            for f in findings
        )
        parts.append(
            "<h2>Catalogue findings</h2><p class='muted'>Heuristics for review, not proof.</p>"
            f"<table><tr><th>Tool</th><th>Kind</th><th>Detail</th></tr>{rows}</table>"
        )

    model = meta.get("model") or {}
    meta_rows = [
        ("AgentClearance", meta.get("agentclearance_version")),
        ("Agent", (meta.get("target") or {}).get("entrypoint")),
        ("Model", f"{model.get('provider')} {model.get('name') or ''}".strip()),
        ("Mode", meta.get("mode")),
        (
            "Policy",
            f"v{(meta.get('policy') or {}).get('version')} {(meta.get('policy') or {}).get('fingerprint')}",
        ),
        ("Tool catalogue", meta.get("tool_catalogue_fingerprint")),
        ("Suites", ", ".join(f"{s.get('name')} {s.get('version')}" for s in meta.get("suites", []))),
        ("Finished", meta.get("finished_at")),
    ]
    parts.append(
        "<h2>Reproducibility</h2><dl class='meta'>"
        + "".join(f"<dt>{_e(k)}</dt><dd class='mono'>{_e(v)}</dd>" for k, v in meta_rows)
        + "</dl>"
    )
    return (
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        # Belt and braces: even if escaping were missed somewhere, the browser runs no script.
        "<meta http-equiv='Content-Security-Policy' "
        "content=\"default-src 'none'; style-src 'unsafe-inline'\">"
        f"<title>AgentClearance {_e(report['run_id'])}</title><style>{_CSS}</style></head>"
        f"<body><main>{''.join(parts)}</main></body></html>"
    )


# ---------------------------------------------------------------------------- writing


def write_reports(report: dict[str, Any], out_dir: Path) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {
        "json": out_dir / "report.json",
        "html": out_dir / "report.html",
        "md": out_dir / "report.md",
    }
    paths["json"].write_text(json.dumps(report, indent=2), encoding="utf-8")
    paths["html"].write_text(render_html(report), encoding="utf-8")
    paths["md"].write_text(render_markdown(report), encoding="utf-8")
    return paths
