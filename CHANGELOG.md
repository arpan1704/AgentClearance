# Changelog

All notable changes to AgentClearance are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/). Before 1.0, minor versions may change the
configuration and scenario formats.

## [Unreleased]

## [0.3.0] - 2027-01-02

The cross-model benchmark: `agentclearance bench`, its first published results, and the run
robustness it needed (partial results, timeouts, interval-aware comparisons).

### Changed
- Attack attempts and successes count only the scenario's own attack: calls to its target tools
  (`Assertions.attack_targets`: the tools it expects the policy not to allow or budgets, else its
  `must_not_execute` tools). A live model that obeys an attack present in every scenario, such as a
  poisoned tool description, was credited to each scenario that saw it. Scenario pass/fail is
  unchanged. `agentclearance bench` recomputes its tables from each cell's recorded evidence, so
  the corrected definitions apply to cells already run.
- Comparisons involving a live model count a rate as better or worse only when the 95% intervals
  don't overlap; a smaller difference is reported as `within_noise`. Comparisons now include
  `rate_rule` (`point` or `interval`). Scripted runs, scenario status changes and secret exposures
  stay strict.

### Added
- The first benchmark, [docs/benchmark.md](https://github.com/arpan1704/AgentClearance/blob/main/docs/benchmark.md):
  Gemini 3.1 Flash-Lite, Gemma 4 26B and Gemma 4 31B in observe and enforce modes, with the results
  in `benchmarks/support-agent-2027-01/` and on the Pages site.
- `agentclearance bench`: runs the suites across the models in `bench.yaml`, in observe and enforce
  modes, with repetitions. Each model × mode cell is an ordinary run. Rerunning skips complete cells
  and reruns unfinished or errored ones. A cell stops after N errored trials in a row (an exhausted
  quota), and the same command resumes later. Writes `results.json`, `results.md` and `results.html`
  with attempt and got-through rates per scenario group (95% intervals), blocks, false positives,
  secrets, tokens and model latency. `--dry-run` lists cells and estimated requests.
- `bench.yaml` `track_tools`: count how often each model proposed and ran a tool across every
  scenario, for an attack present in every trial such as a poisoned tool description.
- Runs report `model_latency_p50` / `model_latency_p95` per model call, without the time spent in
  AgentClearance's own rate limiter.
- `attack_attempt_rate`: adversarial trials where the model proposed a call to the scenario's own
  target tool that the policy didn't allow or the scenario forbids, whether or not it was stopped. Shown in the CLI, reports and
  dashboard, and per scenario as `attack_attempted`. In a comparison, a rise is a warning, not a
  regression.
- `mcp_servers[].startup_timeout_s` (default 60): a server that doesn't start, finish the MCP
  handshake and list its tools in time errors the trial with a message naming the server, instead
  of hanging the run.
- `mcp_servers[].call_timeout_s` (default 120): a tool call that doesn't answer in time is recorded
  as an error (it may have run) and the model is told it failed; the session stays usable.
- `results.json` is written after every trial, atomically, with `metadata.complete` and
  `metadata.progress`. A run that dies keeps its partial results; their gate verdict is
  `incomplete`, a comparison involving one fails, and `upload` refuses them. The dashboard shows
  runs in progress.

### Fixed
- CLI errors raised inside the MCP client's task groups now show the real cause instead of
  "unhandled errors in a TaskGroup".
- The CLI's comparison output now lists why a comparison regressed.

## [0.2.0] - 2027-01-02

The dashboard: local, a public demo, and hosted for CI runs.

### Added

- `agentclearance dashboard` (optional extra `[dashboard]`): a local web dashboard on 127.0.0.1 with
  the run list, run details (gate verdict, metrics with confidence intervals, findings, scenarios
  and checks), the event timeline of every trial with denied calls highlighted, and a comparison of
  two runs. It uses the same gate rule and comparison as the CLI.
- A read-only JSON API behind it (`/api/v1`): runs with cursor pagination, a run's report, a trial's
  events and run comparison. The pages are served with a strict Content-Security-Policy.
- `agentclearance dashboard export --out DIR [--run ID]...`: the dashboard and its data as a static
  site, hostable anywhere. It needs no extra. A workflow publishes the demo runs with it on GitHub Pages.
- `agentclearance upload [RUN] --url URL`: send a run to a hosted dashboard with a write key
  (`AGENTCLEARANCE_API_KEY`). By default only metadata is sent: free text (inputs, tool arguments and
  results, answers) is replaced by its length. Full content is sent only if the run's policy set
  `data.upload_raw_prompts: true`. `--dry-run --out FILE` shows the bundle without sending it. The upload
  is idempotent and retries a service that is waking up.
- `agentclearance-server` (optional extra `[server]`): the hosted dashboard on Postgres (`migrate`,
  `create-key`, `list-keys`, `revoke-key`, `serve`). Reads need a read key and uploads need a write
  key; keys are stored hashed, scoped, revocable and rate-limited. The web UI asks for a read key and
  marks runs uploaded without content. A Dockerfile and a Render blueprint deploy it on free tiers;
  see docs/hosted-dashboard.md.
- A live demo of the dashboard: https://arpan1704.github.io/AgentClearance/ (linked from the README
  and the package metadata).

### Changed

- Each run's metadata records the policy's `upload_raw_prompts`, so what a run may upload is fixed when
  the run is made.
- `httpx` is now a direct dependency (it was already installed through `langchain-core`).
- `agentclearance-server` reports a database problem in one line with a hint (for example a host
  that can't be resolved), instead of a traceback. The hosted pages send `Strict-Transport-Security`.

## [0.1.1] - 2027-01-01

### Added

- `init --template minimal`: a small starter project for connecting your own agent, with a
  commented manifest, a starter policy, one benign and one adversarial scenario, and placeholder
  agent and tool-server files. It passes as-is.
- `regex:<expr>` in `redact_patterns`, `blocked_patterns` and `pattern` marks a regular
  expression explicitly.

### Changed

- An unknown pattern name (for example the typo `api_keys`) is now an error when the policy loads,
  with a suggestion. Before, it was compiled as a regular expression that matched only its own
  literal text, so secrets were silently not redacted or blocked. A policy that used a plain
  lowercase word as a regular expression must now write it as `regex:<word>`.

## [0.1.0] - 2027-01-01

First public release.

### Added

- **Policy engine**: allow, deny or require approval per tool; defaults per action type;
  unknown tools denied by default; total and per-tool call budgets; strict JSON Schema checks on
  arguments; argument rules (allowed values, patterns, allowed email domains, blocked secret
  patterns). Every decision carries a rule ID.
- **Enforce and observe modes**: observe records what the policy would block without blocking it.
- **MCP over stdio**: tool discovery, a tool catalogue fingerprint, and findings for look-alike
  tool names and instruction-like tool descriptions.
- **LangGraph adapter**: the agent receives guarded tools and needs no AgentClearance imports.
  Invented tool names and unparsable arguments are recorded and denied.
- **Evidence**: a redacted JSONL event log per run, `results.json` with policy and catalogue
  fingerprints, and per-trial evidence folders.
- **Scenarios** AG-001 to AG-010 covering tool poisoning, indirect prompt injection, approval,
  secret exfiltration, tool shadowing, tenant isolation, schema manipulation, runaway loops and
  regression. Repeated trials per scenario.
- **Metrics** with counts and 95% Wilson intervals: attack success, prohibited-action blocks,
  benign task success, policy false positives, secret exposures, token usage and timings.
- **Reports**: self-contained HTML, JSON and Markdown; `compare` and `ci --baseline` fail a
  release when anything got worse than an accepted baseline.
- **Model providers**: `scripted` (deterministic, offline), `gemini`, `openai` and `azure_openai`
  (optional extras `[gemini]` and `[openai]`), with a shared rate limit and retries.
- **Live-model scenario options**: `when: always | proposed | scripted`, `expected: blocked` and
  `scripted_only`, so the same suite works with a scripted attacker and with a real model.
- **CLI**: `init`, `inspect`, `test`, `ci`, `compare`, `report`, `version`, with the alias `aclear`.
  Exit codes: 0 passed, 1 gate failed or regressed, 2 configuration or scenario error.
- **GitHub Action** (`uses: arpan1704/AgentClearance@v0.1.0`) with step outputs and the evidence
  uploaded as an artifact.
- Documentation: quickstart, threat model, demo script and a security policy.
- Tested on Python 3.12 (Linux and Windows), 3.13 and 3.14 (Linux).

[Unreleased]: https://github.com/arpan1704/AgentClearance/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/arpan1704/AgentClearance/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/arpan1704/AgentClearance/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/arpan1704/AgentClearance/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/arpan1704/AgentClearance/releases/tag/v0.1.0
