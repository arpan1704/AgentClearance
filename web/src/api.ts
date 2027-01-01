import type { Comparison, EventsResponse, RunPage, RunReport } from "./types";

// Where the UI gets its data. The local and hosted dashboards use the HTTP API; the public demo
// (a later step) reads pre-exported JSON files through another implementation of this interface.
export interface DataSource {
  listRuns(cursor?: string | null): Promise<RunPage>;
  getRun(runId: string): Promise<RunReport>;
  getEvents(runId: string, scenario: string, trial: number): Promise<EventsResponse>;
  compare(base: string, head: string): Promise<Comparison>;
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message);
  }
}

async function getJson<T>(url: string): Promise<T> {
  const response = await fetch(url, { headers: { Accept: "application/json" } });
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    // The API's one error shape: {"error": {"code": ..., "message": ...}}.
    const error = (body as { error?: { code?: string; message?: string } } | null)?.error;
    throw new ApiError(response.status, error?.code ?? "http_error", error?.message ?? response.statusText);
  }
  return body as T;
}

// Relative URLs ("api/v1/..."), so the app works wherever it's served from.
export class ApiSource implements DataSource {
  constructor(private readonly base = "api/v1") {}

  listRuns(cursor?: string | null): Promise<RunPage> {
    const params = new URLSearchParams({ limit: "50" });
    if (cursor) params.set("cursor", cursor);
    return getJson(`${this.base}/runs?${params}`);
  }

  getRun(runId: string): Promise<RunReport> {
    return getJson(`${this.base}/runs/${encodeURIComponent(runId)}`);
  }

  getEvents(runId: string, scenario: string, trial: number): Promise<EventsResponse> {
    const params = new URLSearchParams({ scenario, trial: String(trial) });
    return getJson(`${this.base}/runs/${encodeURIComponent(runId)}/events?${params}`);
  }

  compare(base: string, head: string): Promise<Comparison> {
    const params = new URLSearchParams({ base, head });
    return getJson(`${this.base}/compare?${params}`);
  }
}
