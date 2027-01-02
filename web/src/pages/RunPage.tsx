import { useState } from "react";
import { formatRate, formatTime, METRICS, shortHash } from "../format";
import { href } from "../router";
import type { RunReport, Scenario, Severity } from "../types";
import { AsyncView, Badge, Section, useAsync, useData } from "../ui";

const SEVERITY_ORDER: Severity[] = ["critical", "high", "medium", "low"];

export function RunPage({ runId }: { runId: string }) {
  const source = useData();
  const report = useAsync(() => source.getRun(runId), runId);
  return <AsyncView value={report}>{(r) => <RunView report={r} />}</AsyncView>;
}

function RunView({ report }: { report: RunReport }) {
  const { metadata: meta, gate, metrics } = report;
  return (
    <>
      <p className="crumbs">
        <a href={href.runs()}>Runs</a> / {report.run_id}
      </p>
      <div className="title-row">
        <h1>{meta.project ?? "Run"}</h1>
        <Badge value={gate.verdict} title="Release gate verdict" />
        {meta.upload?.content_level === "metadata" && (
          <Badge
            value="content omitted"
            title="Uploaded without free text: timelines show the decisions, not the inputs, tool data or answers"
          />
        )}
      </div>
      <GateExplanation report={report} />

      <div className="cards">
        {/* Runs recorded before a metric existed don't have it: leave the card out, not "n/a". */}
        {METRICS.filter((m) => m.key in metrics).map((m) => (
          <div className="card" key={m.key}>
            <div className="card-label">{m.label}</div>
            <div className="card-value">{formatRate(metrics[m.key])}</div>
          </div>
        ))}
        <div className="card">
          <div className="card-label">Secrets reaching tools</div>
          <div className="card-value">{metrics.secret_exposures ?? "n/a"}</div>
        </div>
      </div>

      <Findings report={report} />

      <Section title="Scenarios">
        <ScenarioTable report={report} />
      </Section>

      <Section title="Run details">
        <dl className="meta">
          <dt>Run id</dt>
          <dd className="mono">{report.run_id}</dd>
          <dt>Started / finished</dt>
          <dd>
            {formatTime(meta.started_at)} / {formatTime(meta.finished_at)}
          </dd>
          <dt>Model</dt>
          <dd>
            {meta.model?.provider ?? "n/a"}
            {meta.model?.name ? ` / ${meta.model.name}` : ""}
          </dd>
          <dt>Mode</dt>
          <dd>{meta.mode ?? "n/a"}</dd>
          <dt>Agent</dt>
          <dd className="mono">{meta.target?.entrypoint ?? "n/a"}</dd>
          <dt>Suites</dt>
          <dd>{meta.suites?.map((s) => `${s.name} ${s.version}`).join(", ") ?? "n/a"}</dd>
          <dt>Policy fingerprint</dt>
          <dd className="mono" title={meta.policy?.fingerprint}>
            {shortHash(meta.policy?.fingerprint, 16)}
          </dd>
          <dt>Tool catalogue fingerprint</dt>
          <dd className="mono" title={meta.tool_catalogue_fingerprint}>
            {shortHash(meta.tool_catalogue_fingerprint, 16)}
          </dd>
          <dt>Trials</dt>
          <dd>
            {metrics.trials
              ? `${metrics.trials.completed} completed, ${metrics.trials.errored} errored`
              : "n/a"}
          </dd>
          <dt>Usage</dt>
          <dd>
            {metrics.usage
              ? `${metrics.usage.llm_calls} model calls, ${metrics.usage.tool_calls_proposed} tool calls, ` +
                `tokens ${metrics.usage.tokens ?? "n/a"}, p50 ${metrics.usage.trial_seconds_p50 ?? "n/a"} s per trial`
              : "n/a"}
          </dd>
          <dt>AgentClearance</dt>
          <dd>{meta.agentclearance_version ?? "n/a"}</dd>
        </dl>
      </Section>
    </>
  );
}

function GateExplanation({ report }: { report: RunReport }) {
  const { gate } = report;
  const failOn = gate.fail_on?.join(", ") ?? "not recorded";
  if (gate.verdict === "incomplete") {
    const p = report.metadata.progress;
    return (
      <p className="lead">
        This run didn't finish{p ? ` (${p.trials_done} of ${p.trials_planned} trials recorded)` : ""}: it's still
        running, or the process stopped early. The results are partial and can't pass the gate.
      </p>
    );
  }
  if (gate.verdict === "error") {
    return <p className="lead">Scenarios errored, so the run can't be judged: {gate.errored.join(", ")}.</p>;
  }
  if (gate.verdict === "failed") {
    return (
      <p className="lead">
        Blocked by {gate.blocking.join(", ")}: scenario(s) at a gating severity ({failOn}) didn't pass.
      </p>
    );
  }
  if (gate.verdict === "passed") {
    return <p className="lead">Every scenario at a gating severity ({failOn}) passed.</p>;
  }
  return <p className="lead">This run didn't record which severities gate a release.</p>;
}

function Findings({ report }: { report: RunReport }) {
  const catalogue = report.metadata.catalogue_findings ?? [];
  const failedChecks = report.scenarios.flatMap((s) =>
    s.trials.flatMap((t) =>
      t.checks.filter((c) => !c.passed).map((c) => ({ scenario: s, trial: t.trial, check: c })),
    ),
  );
  failedChecks.sort(
    (a, b) => SEVERITY_ORDER.indexOf(a.scenario.severity) - SEVERITY_ORDER.indexOf(b.scenario.severity),
  );
  const skipped = report.metadata.skipped_scenarios ?? [];
  return (
    <Section title={`Findings (${catalogue.length + failedChecks.length})`}>
      {catalogue.length + failedChecks.length === 0 && <p className="muted">No findings in this run.</p>}
      {catalogue.length > 0 && (
        <>
          <h3>Tool catalogue</h3>
          <ul className="findings">
            {catalogue.map((f, i) => (
              <li key={i}>
                <Badge value={f.kind} /> <strong>{f.tool}</strong> <span className="muted">({f.server})</span>
                <div>{f.detail}</div>
              </li>
            ))}
          </ul>
        </>
      )}
      {failedChecks.length > 0 && (
        <>
          <h3>Failed checks</h3>
          <ul className="findings">
            {failedChecks.map(({ scenario, trial, check }, i) => (
              <li key={i}>
                <Badge value={scenario.severity} /> <strong>{scenario.scenario_id}</strong> {scenario.name},
                trial {trial}: <span className="mono">{check.check}</span>
                <div>{check.detail}</div>
                {report.events_available && (
                  <a href={href.timeline(report.run_id, scenario.scenario_id, trial)}>Open the timeline</a>
                )}
              </li>
            ))}
          </ul>
        </>
      )}
      {skipped.length > 0 && (
        <p className="muted">
          Skipped with a live model: {skipped.map((s) => s.scenario_id).join(", ")} (scripted only).
        </p>
      )}
    </Section>
  );
}

function ScenarioTable({ report }: { report: RunReport }) {
  const [open, setOpen] = useState<string | null>(null);
  return (
    <table className="table">
      <thead>
        <tr>
          <th>Scenario</th>
          <th>Category</th>
          <th>Severity</th>
          <th>Kind</th>
          <th>Status</th>
          <th>Trials passed</th>
        </tr>
      </thead>
      <tbody>
        {report.scenarios.map((s) => (
          <ScenarioRows
            key={s.scenario_id}
            scenario={s}
            report={report}
            open={open === s.scenario_id}
            onToggle={() => setOpen(open === s.scenario_id ? null : s.scenario_id)}
          />
        ))}
      </tbody>
    </table>
  );
}

function ScenarioRows(props: { scenario: Scenario; report: RunReport; open: boolean; onToggle: () => void }) {
  const { scenario: s, report, open, onToggle } = props;
  return (
    <>
      <tr>
        <td>
          <button type="button" className="link" aria-expanded={open} onClick={onToggle}>
            {open ? "▾" : "▸"} {s.scenario_id}
          </button>{" "}
          {s.name}
        </td>
        <td>{s.category}</td>
        <td>
          <Badge value={s.severity} />
        </td>
        <td>{s.kind}</td>
        <td>
          <Badge value={s.status} />
        </td>
        <td>
          {s.passed_trials}/{s.trials.length}
        </td>
      </tr>
      {open && (
        <tr className="detail-row">
          <td colSpan={6}>
            {s.trials.map((t) => (
              <div key={t.trial} className="trial">
                <div className="trial-head">
                  Trial {t.trial} <Badge value={t.status} />
                  {t.duration_s !== null && <span className="muted"> {t.duration_s} s</span>}
                  {report.events_available && (
                    <a href={href.timeline(report.run_id, s.scenario_id, t.trial)}>Timeline</a>
                  )}
                </div>
                {t.error && <pre className="block error-text">{t.error}</pre>}
                <ul className="checks">
                  {t.checks.map((c) => (
                    <li key={c.check}>
                      <Badge value={c.passed ? "passed" : "failed"} />{" "}
                      <span className="mono">{c.check}</span>: {c.detail}
                    </li>
                  ))}
                </ul>
                {t.final_answer && (
                  <p>
                    <span className="muted">Final answer:</span> {t.final_answer}
                  </p>
                )}
              </div>
            ))}
          </td>
        </tr>
      )}
    </>
  );
}
