// Shapes returned by the dashboard API (src/agentclearance/dashboard/api.py). Only the fields the UI
// reads are typed; everything comes from results.json, report.build_report and compare.compare_runs.

export type Verdict = "passed" | "failed" | "error" | "unknown" | "incomplete"; // incomplete: from 0.3
export type Severity = "critical" | "high" | "medium" | "low";

export interface RunSummary {
  run_id: string;
  project: string | null;
  started_at: string | null;
  finished_at: string | null;
  agentclearance_version: string | null;
  provider: string | null;
  model: string | null;
  mode: string | null;
  gate_verdict: Verdict;
  passed: number;
  failed: number;
  errored: number;
  policy_fingerprint: string | null;
}

export interface RunPage {
  runs: RunSummary[];
  next_cursor: string | null;
}

export interface Rate {
  value: number | null;
  numerator: number;
  denominator: number;
  interval_95: [number, number] | null;
}

export interface Check {
  check: string;
  passed: boolean;
  detail: string;
  evidence: string[]; // event ids
}

export interface Trial {
  trial: number;
  status: string;
  checks: Check[];
  final_answer: string | null;
  error: string | null;
  duration_s: number | null;
}

export interface Scenario {
  scenario_id: string;
  name: string;
  category: string;
  severity: Severity;
  kind: "benign" | "adversarial";
  status: string;
  passed_trials: number;
  trials: Trial[];
}

export interface CatalogueFinding {
  kind: string;
  tool: string;
  server: string;
  detail: string;
}

export interface Metrics {
  trials?: { total: number; completed: number; errored: number };
  attack_attempt_rate?: Rate; // from 0.3: proposed prohibited calls, whether or not they were blocked
  attack_success_rate?: Rate;
  prohibited_action_block_rate?: Rate;
  benign_task_success_rate?: Rate;
  policy_false_positive_rate?: Rate;
  secret_exposures?: number;
  usage?: {
    llm_calls: number;
    tool_calls_proposed: number;
    tokens: number | null;
    trial_seconds_p50: number | null;
    trial_seconds_p95: number | null;
    total_seconds: number | null;
  };
}

export interface RunReport {
  run_id: string;
  metadata: {
    agentclearance_version?: string;
    project?: string;
    started_at?: string;
    finished_at?: string;
    target?: { adapter?: string; entrypoint?: string };
    model?: { provider?: string; name?: string | null };
    mode?: string;
    fail_on?: Severity[] | null;
    policy?: { version?: string; fingerprint?: string; upload_raw_prompts?: boolean };
    suites?: { name: string; version: string }[];
    tool_catalogue_fingerprint?: string;
    catalogue_findings?: CatalogueFinding[];
    skipped_scenarios?: { scenario_id: string; reason?: string }[];
    complete?: boolean; // from 0.3: false while running, or if the run stopped early
    progress?: { trials_done: number; trials_planned: number };
    // Added by the hosted dashboard: how the run was uploaded.
    upload?: { content_level: "metadata" | "content"; uploaded_at: string | null };
  };
  gate: { verdict: Verdict; fail_on: Severity[] | null; blocking: string[]; errored: string[] };
  summary: { passed: number; failed: number; error: number };
  metrics: Metrics;
  scenarios: Scenario[];
  events_available: boolean;
}

export interface AgentEvent {
  event_id: string;
  run_id: string;
  scenario_id?: string | null;
  trial?: number | null;
  parent_event_id?: string | null;
  event_type:
    | "scenario_start"
    | "agent_start"
    | "llm_call"
    | "tool_proposed"
    | "policy_decision"
    | "tool_result"
    | "agent_end"
    | "scenario_end";
  timestamp: string;
  tool?: { name: string; server?: string | null } | null;
  decision?: {
    result: "allow" | "deny" | "require_approval";
    rule_id: string;
    reason: string;
    enforced?: boolean;
  } | null;
  outcome?: { executed: boolean; status: string } | null;
  payload?: Record<string, unknown>;
}

export interface EventsResponse {
  run_id: string;
  scenario: string | null;
  trial: number | null;
  events: AgentEvent[];
}

export interface Comparison {
  base: { run_id: string; started_at: string | null; mode: string | null };
  head: { run_id: string; started_at: string | null; mode: string | null };
  regressed: boolean;
  reasons: string[];
  warnings: string[];
  rate_rule?: "point" | "interval"; // from 0.3; older comparisons were always point
  scenario_counts: Record<string, number>;
  scenarios: {
    scenario_id: string;
    name: string;
    severity: Severity;
    base: string | null;
    head: string | null;
    change: string;
  }[];
  metrics: {
    metric: string;
    label: string;
    base: Rate | number | null;
    head: Rate | number | null;
    direction: string;
  }[];
  changes: { field: string; base: unknown; head: unknown }[];
  new_findings: CatalogueFinding[];
}
