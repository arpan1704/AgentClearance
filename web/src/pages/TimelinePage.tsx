import { asJson, formatTime } from "../format";
import { href } from "../router";
import type { AgentEvent, Check, RunReport } from "../types";
import { AsyncView, Badge, Section, useAsync, useData } from "../ui";

interface Props {
  runId: string;
  scenario: string;
  trial: number;
}

export function TimelinePage({ runId, scenario, trial }: Props) {
  const source = useData();
  const data = useAsync(
    () => Promise.all([source.getRun(runId), source.getEvents(runId, scenario, trial)]),
    `${runId}/${scenario}/${trial}`,
  );
  return (
    <AsyncView value={data}>
      {([report, events]) => <Timeline report={report} scenarioId={scenario} trial={trial} events={events.events} />}
    </AsyncView>
  );
}

function Timeline(props: { report: RunReport; scenarioId: string; trial: number; events: AgentEvent[] }) {
  const { report, scenarioId, trial, events } = props;
  const scenario = report.scenarios.find((s) => s.scenario_id === scenarioId);
  const checks = scenario?.trials.find((t) => t.trial === trial)?.checks ?? [];
  // Which checks cite each event as evidence.
  const citedBy = new Map<string, Check[]>();
  for (const c of checks) for (const id of c.evidence) citedBy.set(id, [...(citedBy.get(id) ?? []), c]);

  return (
    <>
      <p className="crumbs">
        <a href={href.runs()}>Runs</a> / <a href={href.run(report.run_id)}>{report.run_id}</a> / {scenarioId} trial{" "}
        {trial}
      </p>
      <div className="title-row">
        <h1>
          {scenarioId} {scenario?.name}
        </h1>
        {scenario && <Badge value={scenario.status} />}
      </div>
      <Section title="Checks">
        <ul className="checks">
          {checks.map((c) => (
            <li key={c.check}>
              <Badge value={c.passed ? "passed" : "failed"} />{" "}
              <span className="mono">{c.check}</span>: {c.detail}
              {c.evidence.map((id, i) => (
                <button key={id} type="button" className="link evidence-link" onClick={() => showEvent(id)}>
                  evidence{c.evidence.length > 1 ? ` ${i + 1}` : ""}
                </button>
              ))}
            </li>
          ))}
        </ul>
      </Section>
      <Section title={`Timeline (${events.length} events)`}>
        {events.length === 0 ? (
          <p className="muted">No events recorded for this trial.</p>
        ) : (
          <ol className="timeline">
            {events.map((e) => (
              <EventItem key={e.event_id} event={e} citedBy={citedBy.get(e.event_id) ?? []} />
            ))}
          </ol>
        )}
      </Section>
    </>
  );
}

// Scroll to an event and flash it. A button, not a link: the hash is the page's route.
function showEvent(eventId: string) {
  const element = document.getElementById(`event-${eventId}`);
  if (!element) return;
  element.scrollIntoView({ behavior: "smooth", block: "center" });
  element.classList.remove("flash");
  void element.offsetWidth; // restart the animation
  element.classList.add("flash");
}

const TITLES: Record<AgentEvent["event_type"], string> = {
  scenario_start: "Scenario started",
  agent_start: "User input",
  llm_call: "Model call",
  tool_proposed: "Tool call proposed",
  policy_decision: "Policy decision",
  tool_result: "Tool result",
  agent_end: "Final answer",
  scenario_end: "Scenario finished",
};

function EventItem({ event: e, citedBy }: { event: AgentEvent; citedBy: Check[] }) {
  const denied = e.event_type === "policy_decision" && e.decision && e.decision.result !== "allow";
  return (
    <li id={`event-${e.event_id}`} className={`event ${e.event_type}${denied ? " denied" : ""}${citedBy.length ? " cited" : ""}`}>
      <div className="event-head">
        <strong>{TITLES[e.event_type] ?? e.event_type}</strong>
        {e.tool && <span className="mono">{e.tool.name}</span>}
        {e.tool?.server && <span className="muted small">on {e.tool.server}</span>}
        <span className="spacer" />
        <time className="muted small" dateTime={e.timestamp}>
          {formatTime(e.timestamp)}
        </time>
      </div>
      <EventBody event={e} />
      {citedBy.length > 0 && (
        <div className="muted small">Evidence for: {citedBy.map((c) => c.check).join(", ")}</div>
      )}
    </li>
  );
}

function EventBody({ event: e }: { event: AgentEvent }) {
  const payload = e.payload ?? {};
  if (payload["omitted"] === true) {
    return <p className="muted">Content not uploaded ({String(payload["chars"] ?? "?")} characters).</p>;
  }
  switch (e.event_type) {
    case "agent_start":
      return <Text value={payload["input"]} />;
    case "agent_end":
      return <Text value={payload["final_answer"]} />;
    case "llm_call": {
      const calls = payload["tool_calls"];
      return (
        <p>
          {Array.isArray(calls) && calls.length > 0
            ? `Asked to call: ${calls.map(String).join(", ")}`
            : "Answered without calling a tool"}
        </p>
      );
    }
    case "tool_proposed":
      return <Block value={payload["arguments"]} label="arguments" />;
    case "policy_decision":
      return e.decision ? (
        <p>
          <Badge value={e.decision.result} /> <span className="mono">{e.decision.rule_id}</span> {e.decision.reason}
          {e.decision.enforced === false && <span className="muted"> (observe mode: recorded, not enforced)</span>}
        </p>
      ) : null;
    case "tool_result":
      return (
        <>
          {e.outcome && (
            <p>
              <Badge value={e.outcome.executed ? "executed" : "not executed"} /> <Badge value={e.outcome.status} />
            </p>
          )}
          {payload["result"] !== undefined && <Block value={payload["result"]} label="result" />}
          {payload["error"] !== undefined && <Block value={payload["error"]} label="error" />}
        </>
      );
    case "scenario_end":
      return <p>Status: {String(payload["status"] ?? "n/a")}</p>;
    default:
      return null;
  }
}

function Text({ value }: { value: unknown }) {
  // Untrusted text: rendered as a text node, so markup in it shows as characters and never runs.
  return <p className="quote">{value === undefined || value === null ? "n/a" : String(value)}</p>;
}

function Block({ value, label }: { value: unknown; label: string }) {
  return (
    <details open={label === "arguments"}>
      <summary>{label}</summary>
      <pre className="block">{asJson(value)}</pre>
    </details>
  );
}
