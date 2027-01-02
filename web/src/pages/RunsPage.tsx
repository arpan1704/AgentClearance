import { useEffect, useMemo, useState } from "react";
import { formatTime, shortHash } from "../format";
import { href } from "../router";
import type { RunSummary } from "../types";
import { Badge, ErrorBox, Loading, useData } from "../ui";

export function RunsPage() {
  const source = useData();
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "more">("loading");
  const [error, setError] = useState<Error | null>(null);
  const [project, setProject] = useState("");
  const [verdict, setVerdict] = useState("");
  const [selected, setSelected] = useState<string[]>([]);

  const load = (after: string | null) => {
    setState(after ? "more" : "loading");
    source.listRuns(after).then(
      (page) => {
        setRuns((previous) => (after ? [...previous, ...page.runs] : page.runs));
        setCursor(page.next_cursor);
        setState("ready");
      },
      (e: Error) => {
        setError(e);
        setState("ready");
      },
    );
  };
  useEffect(() => load(null), []); // once, on mount

  const projects = useMemo(() => [...new Set(runs.map((r) => r.project ?? ""))].sort(), [runs]);
  const shown = runs.filter((r) => (!project || r.project === project) && (!verdict || r.gate_verdict === verdict));

  const toggle = (runId: string) =>
    setSelected((s) => (s.includes(runId) ? s.filter((x) => x !== runId) : [...s, runId].slice(-2)));
  // Compare the older selected run (base) with the newer one (head).
  const pair = [...selected].sort(
    (a, b) => runs.findIndex((r) => r.run_id === b) - runs.findIndex((r) => r.run_id === a),
  );

  if (state === "loading") return <Loading />;
  return (
    <>
      <h1>Runs</h1>
      {error && <ErrorBox error={error} />}
      <div className="toolbar">
        <label>
          Project{" "}
          <select value={project} onChange={(e) => setProject(e.target.value)}>
            <option value="">all</option>
            {projects.map((p) => (
              <option key={p} value={p}>
                {p || "(none)"}
              </option>
            ))}
          </select>
        </label>
        <label>
          Gate{" "}
          <select value={verdict} onChange={(e) => setVerdict(e.target.value)}>
            <option value="">all</option>
            <option value="passed">passed</option>
            <option value="failed">failed</option>
            <option value="error">error</option>
            <option value="incomplete">incomplete</option>
          </select>
        </label>
        <span className="spacer" />
        {pair.length === 2 && pair[0] && pair[1] ? (
          <a className="button" href={href.compare(pair[0], pair[1])}>
            Compare selected
          </a>
        ) : (
          <span className="muted">Select two runs to compare</span>
        )}
      </div>
      {shown.length === 0 && !error ? (
        <p className="muted">
          No runs yet. Run <code>agentclearance test</code> in your project, then reload.
        </p>
      ) : (
        <table className="table">
          <thead>
            <tr>
              <th aria-label="select" />
              <th>Started</th>
              <th>Project</th>
              <th>Model</th>
              <th>Mode</th>
              <th>Gate</th>
              <th>Passed / failed / error</th>
              <th>Policy</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((r) => (
              <tr key={r.run_id}>
                <td>
                  <input
                    type="checkbox"
                    aria-label={`select ${r.run_id}`}
                    checked={selected.includes(r.run_id)}
                    onChange={() => toggle(r.run_id)}
                  />
                </td>
                <td>
                  <a href={href.run(r.run_id)}>{formatTime(r.started_at)}</a>
                  <div className="muted small">{r.run_id}</div>
                </td>
                <td>{r.project ?? "n/a"}</td>
                <td>
                  {r.provider ?? "n/a"}
                  {r.model ? ` / ${r.model}` : ""}
                </td>
                <td>{r.mode ?? "n/a"}</td>
                <td>
                  <Badge value={r.gate_verdict} />
                </td>
                <td>
                  {r.passed} / {r.failed} / {r.errored}
                </td>
                <td className="mono" title={r.policy_fingerprint ?? undefined}>
                  {shortHash(r.policy_fingerprint)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {cursor && (
        <button type="button" onClick={() => load(cursor)} disabled={state === "more"}>
          {state === "more" ? "Loading…" : "Load more"}
        </button>
      )}
    </>
  );
}
