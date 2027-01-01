# Dashboard design (v0.2.0)

Status: proposed · Target release: v0.2.0 · Hosting budget: $0

This document designs the AgentClearance dashboard: a web view of runs (history, the event timeline,
findings and run comparison) that works locally with no setup and as a hosted service on free tiers.
It follows the product design doc (sections 6, 8, 12.1 and 13) and narrows it to what one part-time
developer can ship in about two weeks.

## 1. Goals and non-goals

**Goals**

1. Browse runs: gate verdict, metrics with confidence intervals, scenario results.
2. Explain a result: the ordered timeline of one trial (user input, model calls, proposed tool calls,
   policy decisions with rule IDs, tool results, final answer) and the evidence behind each check.
3. Compare two runs: the same comparison as `agentclearance compare`, shown visually.
4. A **public demo URL** that always loads instantly and never expires or sleeps.
5. A **hosted upload path** (`agentclearance upload`) so CI runs appear in a hosted dashboard.
6. Everything costs $0 to run.

**Non-goals (beta)**

- Running agents, MCP servers or any user code on the server. The server only stores and serves results.
- Multi-tenancy, roles, SSO or a custom login system.
- Editing policies or scenarios in the UI. They stay in version control.
- Live streaming of a run in progress.
- Replacing the local HTML report. Everything in the dashboard stays available in `report.html`.

## 2. Architecture

```text
                  local machine / CI                                  free hosting
  ┌──────────────────────────────────────────────┐
  │ agentclearance test / ci                     │
  │   └─ .agentclearance/runs/<run_id>/          │
  │        results.json, events.jsonl            │
  │                                              │   agentclearance upload      ┌─────────────────────┐
  │ agentclearance dashboard ───► FileRunStore   │ ───────────────────────────► │ API (FastAPI)       │
  │   (FastAPI + bundled SPA on localhost)       │   HTTPS, write key           │ Render free service │
  │                                              │                              │   └─ SqlRunStore ───┼─► Neon Postgres
  │ agentclearance dashboard export ──► site/    │                              └─────────▲───────────┘
  └──────────────────────┬───────────────────────┘                                        │ read key
                         │ GitHub Actions                                                 │
                         ▼                                                                │
               GitHub Pages: SPA + static JSON  ◄── public demo URL (no key, no server)   │
               the same SPA, pointed at the API ◄── private hosted view ───────────────────┘
```

Three ways to run **one** web app (a Vite + React + TypeScript single-page app):

| Mode | Data source | Who it's for | Cost |
|---|---|---|---|
| Local: `agentclearance dashboard` | FastAPI on localhost reading `.agentclearance/runs/` | developers, testers | none |
| Public demo | static JSON files exported next to the SPA on GitHub Pages | recruiters, readers of the README | $0, never sleeps |
| Hosted | FastAPI on Render, runs in Neon Postgres, uploaded from CI | the owner's CI history | $0 on free tiers |

The key design decision: **one read API, two storage backends, and a static export of the same API**.
The SPA doesn't know which one it's talking to.

### 2.1 Storage interface

```python
class RunStore(Protocol):
    def list_runs(self, project: str | None, limit: int, cursor: str | None) -> RunPage: ...
    def get_results(self, run_id: str) -> dict: ...  # results.json
    def get_events(self, run_id: str) -> list[dict]: ...  # events.jsonl, already redacted
    def put_run(self, bundle: UploadBundle) -> PutResult: ...  # SqlRunStore only
```

- `FileRunStore` reads the run folders that `test` and `ci` already write. It is read-only.
- `SqlRunStore` uses SQLAlchemy Core with Postgres (Neon) in production and SQLite in tests.

All views the SPA needs (report, evidence, comparison) are computed from `results.json` and events by
the existing `report.build_report` and `compare.compare_runs`, so the CLI, the HTML report and the
dashboard can't disagree.

### 2.2 Code layout

No repository restructure. The design doc's multi-package layout (gap G-14) isn't needed for this.

```text
src/agentclearance/dashboard/
    api.py          # FastAPI app factory: create_app(store, static_dir, *, keys, limiter)
    store.py        # RunStore, FileRunStore
    sql_store.py    # SqlRunStore and API keys ([server] extra)
    views.py        # the response bodies, shared by the API and the export
    bundle.py       # UploadBundle model, content levels, size limits
    upload.py       # the upload client (retries a sleeping service)
    server.py       # agentclearance-server: migrate, keys, serve
    export.py       # static export for GitHub Pages
    static/         # built SPA (build output, not committed)
web/                # Vite + React + TypeScript source of the SPA
deploy/Dockerfile   # the hosted image: UI build + server
render.yaml         # Render blueprint (Render looks for it at the repository root)
```

Optional extras keep the core install light:

- `agentclearance[dashboard]`: `fastapi`, `uvicorn` (the local dashboard)
- `agentclearance[server]`: the above plus `sqlalchemy`, `psycopg[binary]` (the hosted API)

`agentclearance upload` needs neither extra. It uses `httpx`, which is already installed through
`langchain-core`; PR 4 declares it as a direct dependency so the upload doesn't rely on another package's dependency.

## 3. API (v1)

All responses are JSON. The paths are versioned, so a later v2 can coexist.

| Method and path | Purpose | Auth (hosted) |
|---|---|---|
| `GET /api/v1/health` | liveness, version | none |
| `GET /api/v1/runs?project=&limit=&cursor=` | run list, newest first: id, project, started_at, provider/model, mode, gate verdict, passed/failed/error, policy fingerprint | read |
| `GET /api/v1/runs/{run_id}` | the report: `build_report(results)` without evidence | read |
| `GET /api/v1/runs/{run_id}/events?scenario=&trial=` | the timeline events of one trial | read |
| `GET /api/v1/compare?base={id}&head={id}` | `compare_runs(base, head)` | read |
| `POST /api/v1/runs` | upload a bundle (section 4) | write |

- Locally, `agentclearance dashboard` binds to `127.0.0.1` only and needs no keys.
- Pagination uses a cursor on `(started_at, run_id)`, so new uploads don't shift the pages.
- Errors use one shape: `{"error": {"code": "...", "message": "..."}}`.

### 3.1 Static export (the public demo)

`agentclearance dashboard export --out site/ [--run <id>]...` (all runs by default, at most 30)
writes the same responses as files:

```text
site/index.html, site/assets/...          # the SPA
site/api/v1/runs.json                     # the list, one page
site/api/v1/runs/<id>.json                # each report
site/api/v1/runs/<id>/events/<scenario>/<trial>.json
site/api/v1/compare/<older>..<newer>.json # every pair of exported runs, older run as the baseline
site/config.json                          # {"source": "static", "generated_at", "link", ...}
site/.nojekyll                            # GitHub Pages serves the files as they are
```

The SPA reads `config.json` at startup and picks a `StaticSource` or an `ApiSource`; both implement the
same TypeScript interface. A contract test checks that exported files equal the API responses for
the same runs. The export computes every file before writing any, refuses an id that isn't a plain
name (a `results.json` is just a file), and only writes into a new or empty folder. It needs no web
dependencies. GitHub Pages can't send headers, so the build puts the same Content-Security-Policy in
a `<meta>` tag.

The `pages` workflow runs the demo three ways on each push to `main` (enforce, observe, and the
loosened policy, so the comparison shows a regression), exports them and deploys them to GitHub
Pages. It's scripted, so it's offline and free, and it reads no secrets. Later it will also export
the benchmark runs. GitHub Pages needs no new account and has nothing to expire.

## 4. Upload

```bash
agentclearance upload latest --url https://<service>.onrender.com   # key from AGENTCLEARANCE_API_KEY
agentclearance upload latest --dry-run --out bundle.json             # see exactly what would be sent
```

**Opt-in only.** Nothing is ever uploaded by `test` or `ci`. Upload is a separate command, or an
optional input of the GitHub Action in a later step.

### 4.1 What is sent: content levels

`events.jsonl` is redacted by the policy's `redact_patterns`, but it still contains free text: the
user input, tool results and final answers. These can hold real customer data in a real project.
The policy field `data.upload_raw_prompts`, reserved for this since week 3, decides what leaves the machine:

| `upload_raw_prompts` | Sent | Not sent |
|---|---|---|
| `false` (default) | results.json without the trials' final answers; every event's type, time, tool, decision, rule ID, outcome and check links; payloads replaced by `{"omitted": true, "chars": N}`, except structural fields (scenario name, requested tool names, end status) | user input, tool arguments and results, model answers |
| `true` | the above plus payloads, **after redaction** | nothing else |

The timeline still shows the full decision path at the default level (what the model proposed, which rule
decided, and whether it ran); only the text is hidden. The bundle records its level, and the
dashboard shows a "content omitted" badge.

### 4.2 Bundle format

```json
{
  "bundle_version": 1,
  "content_level": "metadata",
  "client": {"agentclearance_version": "0.2.0"},
  "results": { "...": "results.json" },
  "events": [ { "...": "events, filtered to the content level" } ],
  "sha256": "of results + events, canonical JSON"
}
```

- Validated with Pydantic. Rejected: unknown `bundle_version` major, more than 5 MB, or events whose `run_id` differs from the results.
- Idempotent: the same `run_id` with the same `sha256` returns 200; a different `sha256` returns 409. A retry after
  a timeout is therefore safe.
- The server never trusts the client's content level. At the metadata level it drops payloads itself as well.

## 5. Data model (Postgres)

Two tables. A run is about 30 KB, so storing documents as JSONB is simpler than normalising events into rows,
and it fits the free tier: 1 GB holds roughly 30,000 runs.

```sql
CREATE TABLE projects (
    project_id   BIGSERIAL PRIMARY KEY,
    name         TEXT NOT NULL UNIQUE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE runs (
    run_id                 TEXT PRIMARY KEY,           -- e.g. 20270101T122951Z-b34956
    project_id             BIGINT NOT NULL REFERENCES projects,
    started_at             TIMESTAMPTZ NOT NULL,
    finished_at            TIMESTAMPTZ,
    agentclearance_version TEXT NOT NULL,
    provider               TEXT NOT NULL,
    model                  TEXT,
    mode                   TEXT NOT NULL,              -- enforce | observe
    gate_verdict           TEXT NOT NULL,              -- passed | failed | error
    passed INT NOT NULL, failed INT NOT NULL, errored INT NOT NULL,
    policy_fingerprint     TEXT NOT NULL,
    catalogue_fingerprint  TEXT,
    content_level          TEXT NOT NULL,              -- metadata | content
    results                JSONB NOT NULL,
    events                 JSONB NOT NULL,
    sha256                 TEXT NOT NULL,
    uploaded_at            TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX runs_project_started ON runs (project_id, started_at DESC, run_id DESC);

CREATE TABLE api_keys (
    key_id     BIGSERIAL PRIMARY KEY,
    name       TEXT NOT NULL,
    scope      TEXT NOT NULL CHECK (scope IN ('read', 'write')),
    key_hash   TEXT NOT NULL UNIQUE,                   -- sha256 of the key; the key itself is never stored
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ
);
```

The columns duplicated out of `results` exist only for listing and filtering. Migrations are plain
SQL files applied in order by a small `agentclearance-server migrate` command. Alembic isn't needed for three tables.

## 6. Screens

Priorities from the product design doc (section 12.1): run details, findings and reports first.

1. **Runs.** A table of runs: date, project, provider/model, mode, gate verdict, passed/failed/error,
   policy fingerprint (short). Filter by project and verdict; select two runs to compare.
2. **Run details.** A header with the gate verdict and the reason, a metadata snapshot (versions, fingerprints,
   model, mode) and metric cards with counts and 95% intervals. Below it, the scenario table (severity, kind,
   status, passed trials).
3. **Trial timeline.** Opened from a scenario. Events in order, with the check that used each
   event linked to it:
   `user input → model call → tool proposed (args) → policy decision (rule ID, reason) → executed / blocked → final answer`.
   A deny is the visual centre of the screen: that's the product's core claim.
4. **Findings.** Catalogue findings (look-alike names, instruction-like descriptions) and failed checks,
   grouped by severity and category.
5. **Compare.** Metric deltas with intervals, scenario status changes, fingerprint changes and the
   regression verdict, the same output as `agentclearance compare`.

Deferred: project overview, tool inventory, policy view, suite view. The **benchmark table** (week 8)
gets its own page later and reuses the metric components.

## 7. Security

- **No code execution on the server.** It accepts JSON, validates it and stores it.
- **Untrusted text everywhere.** Tool results contain attack text by design (AG-002 and AG-003 carry prompt injections).
  The SPA renders all content as text: no `dangerouslySetInnerHTML`, no Markdown rendering of event content.
- **API keys.** Random 32-byte keys shown once at creation, stored only as SHA-256 hashes, with `read` and
  `write` scopes and revocation. The write key lives in a GitHub Actions secret. The private hosted view
  asks for a read key and keeps it in `sessionStorage`. A managed login provider is deferred until there is more than one user
  (see section 10).
- **Limits.** 5 MB per upload and a per-key rate limit. No CORS: the hosted service serves its own UI, so
  every request is same-origin, and other sites' pages can't read its responses.
- **Secrets** (`DATABASE_URL`) only in Render's environment settings, never in the repo.
- **Local mode** binds to 127.0.0.1, so a developer's runs aren't exposed on the network.
- **Public demo** contains only synthetic demo and benchmark runs, exported deliberately.

## 8. Free-tier budget

| Service | Free allowance (checked 2027-01-01, from 2026 pages) | Our use | Watch out for |
|---|---|---|---|
| GitHub Pages | static hosting for public repositories | SPA + demo JSON, a few MB | none |
| Render free web service | 750 instance hours a month; sleeps after 15 min idle, about 1 min to wake | API | cold start: `upload` waits up to 90 s and retries; local files are lost on sleep, which is fine because state lives in Neon |
| Neon free | 1 GB storage per project, 100 compute-hours a month, writes blocked at the cap (no billing) | runs, about 30 KB each | storage cap: a future `agentclearance-server prune --keep N` |

Not used: Render's free Postgres, which expires after 30 days, and a Supabase database, which pauses after
7 days idle. Re-check every allowance on the provider's pricing page before deploying.

## 9. Testing and CI

- API: `TestClient` tests against `FileRunStore` (fixture run folders) and `SqlRunStore` on SQLite.
- Contract: the static export equals the API responses for the same runs.
- Upload: content-level filtering (no payload text leaves at the default), idempotency (200 / 409), size limit, scopes.
- Security: an event containing `<script>` and injection text renders as literal text (component test).
- SPA: TypeScript type check and component tests with Vitest. One Playwright smoke test against the local server if time allows.
- CI: a `web` job builds the SPA. The package job builds the wheel with the SPA inside and checks that
  `agentclearance dashboard` serves `index.html` and `/api/v1/runs` from a clean install.

## 10. Decisions and alternatives

| Decision | Chosen | Alternatives and why not |
|---|---|---|
| Public demo hosting | static export on GitHub Pages | the API on Render: a recruiter would wait about a minute for a cold start |
| Database | Neon Postgres | Render Postgres expires in 30 days; Supabase pauses after 7 days idle; SQLite on Render is lost when the service sleeps |
| Auth | scoped API keys | managed login (Clerk, Supabase Auth): more setup for one user; revisit for multi-user |
| Event storage | JSONB per run | one row per event: more queries for no benefit at this size |
| Frontend | Vite + React + TypeScript (product design doc) | server-rendered HTML: no static export, and weaker as a portfolio piece |
| Package layout | a subpackage with optional extras | multi-package repo (design doc section 18): more release work, no user benefit yet |

## 11. Delivery plan

| PR | Scope | Exit check |
|---|---|---|
| 1 | `RunStore` + `FileRunStore`, read API, `agentclearance dashboard` (API only) | API tests green; `curl localhost/api/v1/runs` lists local runs |
| 2 | SPA: runs, run details, trial timeline, findings, compare; bundled into the wheel; CI `web` job | clean install serves the UI; the injection-text test passes |
| 3 | static export + Pages workflow | **public demo URL live** |
| 4 | bundle + content levels, `SqlRunStore`, `POST /runs`, API keys, `agentclearance upload`, Render blueprint, Neon | a CI run of this repo uploads and appears in the hosted view |
| 5 | docs, CHANGELOG, v0.2.0 release | `pip install agentclearance[dashboard]==0.2.0` works from PyPI |

Scope rule (from the product design doc): if time runs short, cut PR 4's hosted view before the public demo, and cut
dashboard screens before anything in the benchmark.

## 12. Open questions

1. Upload from the GitHub Action: an `upload` input in PR 4, or a later release?
2. Retention: prune old runs automatically, or only with a command?
3. Should the public demo also show a live-model run (Gemini) next to the scripted one? It's more convincing,
   but it isn't reproducible.

Answered in PR 4: (1) no Action input yet; a workflow step runs `agentclearance upload` (see
[hosted-dashboard.md](../hosted-dashboard.md)), and this repository's `pages` workflow uploads its demo
runs. (2) Still open.

## 13. As built (PR 4): where the implementation differs from the plan

| Planned | Built | Why |
|---|---|---|
| results.json uploaded in full at the metadata level | final answers removed too | they're model output, the same free text as `agent_end` |
| the upload level read from the policy at upload time | `policy.upload_raw_prompts` recorded in each run's metadata | the decision belongs to the run; a later policy edit can't widen what an old run sends. Older runs: metadata only |
| `started_at TIMESTAMPTZ` plus one column per summary field | `started_at` as the runner's ISO 8601 text, plus the summary row as JSON | pagination then compares exactly as the file store does, so a cursor means the same in both, and listing never loads documents |
| plain SQL migration files | SQLAlchemy `create_all` plus a `schema_version` table; `serve` refuses an unmigrated database | one schema for Postgres and SQLite (tests); a later change adds a numbered step |
| `api_keys.key_hash` | the same, plus unique key names, which makes `revoke-key NAME` possible | keys are 256-bit random, so a plain SHA-256 is enough (no password hashing needed) |
| CORS for the Pages origin | no CORS; the Render service serves the UI itself | same-origin only is a smaller attack surface, and the public demo never calls the API |
| a native Python service on Render | a Docker image (deploy/Dockerfile) | the UI build needs Node; the image pins the dependencies from uv.lock, runs as non-root, and CI builds and smoke-tests the same file |
| a read key in sessionStorage | as planned, sent only in the Authorization header, with a "Forget key" button | keys never appear in URLs, history or Referer headers |
