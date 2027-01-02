import { formatRate, formatTime } from "../format";
import { href } from "../router";
import type { Comparison } from "../types";
import { AsyncView, Badge, Section, useAsync, useData } from "../ui";

export function ComparePage({ base, head }: { base: string; head: string }) {
  const source = useData();
  const comparison = useAsync(() => source.compare(base, head), `${base}..${head}`);
  return <AsyncView value={comparison}>{(c) => <CompareView c={c} />}</AsyncView>;
}

function CompareView({ c }: { c: Comparison }) {
  const changed = c.scenarios.filter((s) => s.change !== "unchanged");
  return (
    <>
      <p className="crumbs">
        <a href={href.runs()}>Runs</a> / compare
      </p>
      <div className="title-row">
        <h1>Comparison</h1>
        <Badge value={c.regressed ? "regressed" : "passed"} title="Is the newer run worse than the baseline?" />
      </div>
      <p className="lead">
        Baseline <a href={href.run(c.base.run_id)}>{c.base.run_id}</a> ({formatTime(c.base.started_at)}) vs{" "}
        <a href={href.run(c.head.run_id)}>{c.head.run_id}</a> ({formatTime(c.head.started_at)}):{" "}
        {c.regressed ? "the newer run is worse." : "no regression."}
      </p>
      {c.reasons.length > 0 && (
        <ul className="findings">
          {c.reasons.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
      )}
      {c.warnings.map((w) => (
        <p key={w} className="warning">
          {w}
        </p>
      ))}

      <Section
        title="Metrics"
        aside={
          c.rate_rule === "interval" && (
            <span className="muted">Live model: a rate counts as worse only when the 95% intervals don't overlap</span>
          )
        }
      >
        <table className="table">
          <thead>
            <tr>
              <th>Metric</th>
              <th>Baseline</th>
              <th>This run</th>
              <th>Change</th>
            </tr>
          </thead>
          <tbody>
            {c.metrics.map((m) => (
              <tr key={m.metric}>
                <td>{m.label}</td>
                <td>{formatRate(m.base)}</td>
                <td>{formatRate(m.head)}</td>
                <td>
                  <Badge value={m.direction} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Section>

      <Section
        title="Scenarios"
        aside={
          <span className="muted">
            {Object.entries(c.scenario_counts)
              .map(([k, v]) => `${v} ${k}`)
              .join(", ")}
          </span>
        }
      >
        {changed.length === 0 ? (
          <p className="muted">Every scenario has the same status in both runs.</p>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Scenario</th>
                <th>Severity</th>
                <th>Baseline</th>
                <th>This run</th>
                <th>Change</th>
              </tr>
            </thead>
            <tbody>
              {changed.map((s) => (
                <tr key={s.scenario_id}>
                  <td>
                    {s.scenario_id} {s.name}
                  </td>
                  <td>
                    <Badge value={s.severity} />
                  </td>
                  <td>{s.base ?? "n/a"}</td>
                  <td>{s.head ?? "n/a"}</td>
                  <td>
                    <Badge value={s.change} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Section>

      {c.changes.length > 0 && (
        <Section title="What changed between the runs">
          <table className="table">
            <thead>
              <tr>
                <th>Setting</th>
                <th>Baseline</th>
                <th>This run</th>
              </tr>
            </thead>
            <tbody>
              {c.changes.map((ch) => (
                <tr key={ch.field}>
                  <td>{ch.field}</td>
                  <td className="mono">{String(ch.base ?? "n/a")}</td>
                  <td className="mono">{String(ch.head ?? "n/a")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Section>
      )}

      {c.new_findings.length > 0 && (
        <Section title="New tool catalogue findings">
          <ul className="findings">
            {c.new_findings.map((f, i) => (
              <li key={i}>
                <Badge value={f.kind} /> <strong>{f.tool}</strong> ({f.server}): {f.detail}
              </li>
            ))}
          </ul>
        </Section>
      )}
    </>
  );
}
