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

// The public demo: the same responses, exported as files by `agentclearance dashboard export`
// (src/agentclearance/dashboard/export.py has the layout). There is no server, so there are no
// query parameters: every view is a file, and the run list is a single page.
export class StaticSource implements DataSource {
  constructor(private readonly base = "api/v1") {}

  listRuns(): Promise<RunPage> {
    return getJson(`${this.base}/runs.json`);
  }

  getRun(runId: string): Promise<RunReport> {
    return this.file(`runs/${encodeURIComponent(runId)}.json`, `run ${runId}`);
  }

  getEvents(runId: string, scenario: string, trial: number): Promise<EventsResponse> {
    const path = `runs/${encodeURIComponent(runId)}/events/${encodeURIComponent(scenario)}/${trial}.json`;
    return this.file(path, `the timeline of ${scenario} trial ${trial}`);
  }

  compare(base: string, head: string): Promise<Comparison> {
    const path = `compare/${encodeURIComponent(base)}..${encodeURIComponent(head)}.json`;
    return this.file(path, "this comparison (the demo compares each run with newer runs only)");
  }

  private async file<T>(path: string, what: string): Promise<T> {
    try {
      return await getJson<T>(`${this.base}/${path}`);
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) {
        throw new ApiError(404, "not_in_demo", `The demo export doesn't include ${what}.`);
      }
      throw error;
    }
  }
}

export interface DemoInfo {
  generated_at?: string;
  agentclearance_version?: string;
  link?: string | null;
  built_from?: string | null;
}

/** Static when the site has a config.json saying so (an export), otherwise the live API. */
export async function chooseSource(): Promise<{ source: DataSource; demo: DemoInfo | null }> {
  try {
    const response = await fetch("config.json", { headers: { Accept: "application/json" } });
    if (response.ok) {
      const config = (await response.json()) as { source?: string } & DemoInfo;
      if (config.source === "static") return { source: new StaticSource(), demo: config };
    }
  } catch {
    // No config (the local server answers 404 or non-JSON): use the API.
  }
  return { source: new ApiSource(), demo: null };
}

