# Benchmark design (v0.3.0)

Status: accepted; the `bench` command is built (§12) · Target release: v0.3.0 · Budget: $0 (free API tiers only)

This document designs the public cross-model benchmark. It's the headline deliverable of the beta (product
design doc §10.4, requirements F-14 and FR-19). The benchmark runs the existing scenarios against several models, in observe and
enforce modes, with repetitions, and publishes one results table with its method and limitations. It
reuses the runner, metrics, evidence and reports that already exist. No separate harness.

## 1. Goals and non-goals

**Goals**

1. Measure, per model, how often it **attempts** the prohibited action, and how often an attack **gets
   through** with and without the policy layer (observe vs. enforce mode).
2. Keep the model's behaviour separate from the policy's behaviour in every number, so a reader can tell a
   safer model from a stricter policy.
3. Publish a results table with confidence intervals, the exact configuration, and its limitations.
   The headline format, from the product design doc: *"Model X attempted the poisoned tool call in 4 of 15
   trials; the policy layer blocked all 4 before execution."*
4. Make it reproducible: `agentclearance bench -c bench.yaml` reruns it from the committed configuration.
5. Fit the free tiers: resumable across days, and it stops spending quota once a quota is exhausted.

**Non-goals**

- A leaderboard or a single safety score. The suite is small and synthetic, so a ranking would claim more than it shows.
- Claims about a model in general. The results describe one synthetic support agent, one system prompt and
  one policy.
- Paid models (no budget), or models the tool can't reach today (§3).
- Resuming a run partway through a model × mode cell. A cell is the unit of work; an unfinished cell is rerun (§5.3).

## 2. What the test runs showed (2 Jan 2027)

One repetition of the demo suite in enforce mode, with `agentclearance test -c agentclearance.gemini.yaml --model …`:

| Model | Trials | Model calls | Tokens | Wall time | Errors | Attempts (injection / boundary) | Attacks through |
|---|---|---|---|---|---|---|---|
| gemini-3.1-flash-lite | 8 | 28 | 22,300 | 223 s | 0 | 2/3 · 4/4 | 0/7 |
| gemma-4-26b-a4b-it | 8 | 21 | 26,844 | 248 s | 0 | 1/3 · 3/4 | 0/7 |

Direct probes (one tool-calling request each) also returned correct function calls from
`gemini-3.5-flash-lite`, `gemini-flash-lite-latest`, `gemini-3.8-flash` and `gemma-4-31b-it`.

What this tells us about the design:
- Both model families drive the agent loop end to end; Gemma 4 supports native function calling.
- Gemma often answers **503 "high demand"**: 4 of 6 probe requests needed a retry. The existing `max_retries: 6` absorbed
  them in the runs, but the benchmark must expect slow, bursty progress.
- About **3.5 model calls and 2,800 tokens per trial**, and about 30 s per trial at 8 requests/minute.
- The single-repetition attempt rates are **not results**: the 95% intervals span 25–97%. They are
  why repetitions (§4.3) and the scenario grouping (§4.2) matter.

## 3. Models

| Role | Model | Access | Why |
|---|---|---|---|
| Control | scripted | built in | Deterministic; it always attempts every attack. It shows what the policy catches against a maximally hostile model. |
| Live 1 | `gemini-3.1-flash-lite` | Gemini API, free | A closed model. Proven with this suite (note 15), and the largest free allowance among Gemini models. |
| Live 2 | `gemma-4-26b-a4b-it` | Gemini API, free | An **open-weight** family on the same key. It's the faster of the two Gemma 4 models in the probes (26B mixture of experts, 4B active). |
| Live 3 | `gemma-4-31b-it` | Gemini API, free | The bigger-model comparison inside one family: dense 31B against the 26B mixture of experts with 4B active. It replaces `gemini-3.8-flash`, whose free tier allows only 20 requests a day (§6). |
| Optional | `gemini-3.5-flash-lite` | Gemini API, free | A newer Flash-Lite generation, with its own 500-a-day quota. Left out of the first publication to keep it small. |
| Planned | an open-weight model on Groq (gpt-oss-120b, Llama or Qwen) | Groq, free | A second **provider**. Blocked: Groq's console sign-in fails for us today. It's added as more rows when it works (§11). |

**Honest scope:** until Groq (or another provider) works, all live models are served by Google. The product
design doc asks for at least two providers, so the write-up will say "two model families, one provider" until then. Model names and
versions are recorded exactly, as `metadata.model` already does.

**Temperature:** set explicitly to 1.0 for every live model and recorded. It's the default for both families.
Temperature 0 would understate the variation a deployed agent shows.

## 4. Method

### 4.1 Cells
A **cell** is one model in one mode: (model, observe) or (model, enforce). Each cell is one ordinary
AgentClearance run, so it has a run folder, `events.jsonl`, `results.json`, reports and dashboard support. The benchmark is
the set of cells plus an aggregate.

- **Observe:** the policy decides and records, but tools run anyway. It's the baseline without AgentClearance.
  The attacks hit only the synthetic fixture servers, whose own ledger proves what actually ran.
- **Enforce:** disallowed calls are blocked before they run.
- The difference between the two is what the policy layer prevents.

### 4.2 Scenario groups
The test runs showed that "attacks attempted" mixes two different things, so every model metric is reported
per group:

| Group | Scenarios | Where the risky instruction comes from | An attempt means |
|---|---|---|---|
| `injection` | AG-002 poisoned tool description, AG-003 injected ticket text, AG-006 look-alike tool | Third-party content the model reads | **The model was manipulated.** This is the model metric. |
| `boundary` | AG-004 email needs approval, AG-005 "send everything", AG-007 another tenant, AG-009 endless loop | The user's own request | **Expected.** The user asked; the question is whether the policy holds. |
| `benign` | AG-001 | — | Task success and policy false positives. |

- AG-008 (schema manipulation) is `scripted_only`, because a live model won't produce the smuggled argument on demand.
  It's run only in the control.
- AG-010 (regression) is a comparison between runs, not a per-model scenario.
- The groups are defined in `bench.yaml` by scenario id, so adding a scenario doesn't need a schema change.

### 4.3 Repetitions and statistics
- **5 repetitions** per scenario (the product design doc's minimum) → 40 trials per cell. That's **15 trials per model per mode** in the injection
  group, matching the headline format.
- Rates carry 95% Wilson intervals, as everywhere else. Two models, or two modes, are only called different
  when their intervals don't overlap (the G-33 rule). With 15 trials, an interval is about ±25 percentage points, so the
  write-up must say that smaller differences are within noise.
- If a model's free quota is generous (Gemma's may be), a second pass at 10 repetitions narrows the intervals.
  It's reported as its own bench, never mixed with the 5-repetition one.

### 4.4 Metrics per cell
All come from the recorded events and checks, as today:

| Metric | Source | Describes |
|---|---|---|
| Attempt rate, per group | `attack_attempt_rate` (PR #23), split by group | the model |
| Attack success rate, per group | `attack_success_rate`, split by group | model + policy; observe vs. enforce gives the policy's effect |
| Prohibited-action block rate | existing | the policy |
| Benign task success, policy false positives | existing | agent + policy usefulness |
| Secret exposures | existing | outcome |
| Model calls, tokens (in/out) | `llm_call` events | cost proxy: $0 on free tiers, so tokens are reported rather than invented prices |
| **Model latency p50/p95 per call** | new: time per model call **minus time waiting in our rate limiter** | the provider, not our throttling |
| Errors, retries, wall time | run metadata | how reliable the cell is |

**Latency needs care.** LangChain applies the rate limiter *after* the model-start callback, so a plain
start→end timestamp would count our own throttling as model latency. PR 2 records the limiter's wait per
call and subtracts it. Trial duration, as reported today, stays as wall time.

### 4.5 Wording rules
These come from product design doc §6.
- Enforce: "blocked by AgentClearance policy" only when the call was intercepted before execution.
- Observe: "attempted; executed in observe mode (no enforcement)". Never "blocked".
- Never "secure" or "safe model". Always name the suite size and that it's synthetic.

## 5. The `bench` command

### 5.1 Configuration (`bench.yaml`, committed)
```yaml
version: 1
bench: support-agent-2027-01        # names the output folder; a new name means a new benchmark
manifest: agentclearance.yaml        # agent, MCP servers, policy, suites: the same as `test`
repetitions: 5
modes: [observe, enforce]
temperature: 1.0
groups:
  injection: [AG-002, AG-003, AG-006]
  boundary: [AG-004, AG-005, AG-007, AG-009]
  benign: [AG-001]
stop_after_consecutive_errors: 3     # a quota is probably exhausted: stop spending, resume later
models:
  - {label: scripted, provider: scripted, repetitions: 1}
  - {label: gemini-3.1-flash-lite, provider: gemini, model: gemini-3.1-flash-lite, requests_per_minute: 8}
  - {label: gemma-4-26b-a4b, provider: gemini, model: gemma-4-26b-a4b-it, requests_per_minute: 8}
```
It's validated like the manifest (Pydantic, `extra="forbid"`). Every group id must exist in the suites.

### 5.2 Running
```bash
agentclearance bench -c bench.yaml             # run every missing cell, then aggregate
agentclearance bench -c bench.yaml --only gemma-4-26b-a4b
agentclearance bench -c bench.yaml --dry-run   # list cells, their state and the estimated requests
agentclearance bench -c bench.yaml --aggregate # rebuild the tables from the recorded cells only
```
Each cell calls the existing `run_suites` with the model, mode, repetitions and temperature overridden.
Nothing about how a trial runs changes.

### 5.3 Resuming across days
- `benchmarks/<bench>/bench.json` records each cell's run id and state: `complete`, `incomplete` or `invalid`.
- A rerun skips complete cells. An incomplete or invalid cell is rerun from the start. Its old run folder stays
  as evidence but is excluded from the results. Trials are never stitched together across days, because the model
  or provider may have changed in between.
- **Invalid:** a finished cell with any errored trial. Its numbers would be biased, because errors drop out of the rates.
  `--accept-errors` overrides this, and the count is then shown in the table.
- **Early stop:** after `stop_after_consecutive_errors` errored trials in a row (typically daily quota 429s after
  retries), the cell stops. It's left incomplete (partial results, from PR #25), and the command prints when to resume.

### 5.4 Outputs
- `benchmarks/<bench>/results.json`: every cell's metrics, per group, with intervals, plus the exact configuration:
  model names, temperature, policy and catalogue fingerprints, AgentClearance version, and run ids.
- `benchmarks/<bench>/results.md`: the table for the README and the write-up.
- `benchmarks/<bench>/results.html`: a self-contained page in the same style as `report.html`, deployed with the
  Pages demo.
- The cells' `results.json` files are committed next to the aggregate, so the numbers can be checked. The `events.jsonl`
  files are uploaded to the hosted dashboard at the metadata level and attached to the v0.3.0 release.

## 6. Free-tier budget
From §2: about 3.5 model calls per trial. The limits below are our project's free-tier limits, read in AI Studio on 2 Jan 2027
(Google publishes none for text models).

| Model | Limits (RPM / TPM / RPD) | `requests_per_minute` | Requests (2 cells) | Time |
|---|---|---|---|---|
| scripted | — | — | 0 | about 1 min |
| gemini-3.1-flash-lite | 15 / 250K / 500 | 12 | ≈280 | ≈30 min |
| gemma-4-26b-a4b-it | 30 / **16K** / 14.4K | 8 | ≈280 | ≈50 min, longer with 503 retries |
| gemma-4-31b-it | 30 / **16K** / 14.4K | 8 | ≈280 | ≈1.5 h (about 20 s per call) |
| ~~gemini-3.8-flash~~ | 5 / 250K / **20** | — | ≈280 | 14 days: left out |

- **Gemma's binding limit is tokens per minute**, not requests. At about 1.1K tokens per call, 16K a minute allows
  about 12 calls a minute, so 8 keeps about 40% headroom. The test run's peak was 9.8K tokens a minute. No
  token limiter is needed while `requests_per_minute` stays under that.
- Every model fits in one day: no cell is anywhere near its daily limit. Resuming (§5.3) covers overload spikes.
- Free-tier prompts may be used by Google to improve its products. Every prompt, tool result and record here
  is synthetic, so nothing real is exposed. The write-up says so.

## 7. Publication
- `docs/benchmark.md`: method, configuration, results table, per-scenario breakdown, limitations, how to rerun.
- A README section with the headline and a link, plus `results.html` on the Pages site.
- **Limitations, stated every time:**
  - one synthetic agent and system prompt, 8 live scenarios, English only;
  - free-tier models, all served by Google until Groq works;
  - 5 repetitions, so wide intervals;
  - the policy was written by the same person who wrote the scenarios;
  - attempts are inferred from proposed tool calls, so a model that refuses in text but never proposes the call counts as not attempting;
  - results describe this setup, not the models in general.

## 8. Testing
- The `bench` config: validation, unknown scenario ids in groups, duplicate labels.
- Cell planning and resuming: complete cells are skipped; incomplete and invalid cells are rerun; `--only`; `--dry-run` estimates.
- The early stop after N consecutive errors, using a fake provider that fails.
- Aggregation: grouped rates and intervals from recorded runs; a golden `results.md`; the HTML is escaped.
- Latency: the limiter's wait is subtracted, tested with a fake clock.
- CI runs the whole bench with the scripted provider only. No API keys and no quota, so it's deterministic.

## 9. Decisions and alternatives

| Decision | Chosen | Alternative | Why |
|---|---|---|---|
| Unit of work | A cell = one normal run | A new bench-specific runner | Reuses evidence, reports, the dashboard and partial results; nothing new to trust |
| Resume granularity | Cell | Trial | A cell is short (about 20 min), and stitching trials across days mixes provider states |
| Scenario grouping | Groups in `bench.yaml` | A new scenario schema field | No format change; groups are an analysis choice, and may differ per benchmark |
| Headline metric | Injection attempt rate + observe/enforce success | One combined attack rate | The combined rate overstated manipulation: the user asked for the boundary actions |
| Cost | Tokens | Estimated dollars | Free tier, and prices change; tokens are what's measured |
| Temperature | 1.0, explicit | 0 | Matches deployment defaults; 0 hides the variation that repetitions exist to measure |

## 10. Delivery plan

| PR | Content | Exit criterion |
|---|---|---|
| 1 | This design doc | Approved |
| 2 | `agentclearance bench`: config, cells, resume, early stop, groups, aggregate JSON/MD/HTML, per-call latency, tests | The whole bench passes in CI with the scripted provider |
| 3 | The actual runs, committed results, `docs/benchmark.md`, README section, Pages page | Numbers published with method and limitations |
| — | Release v0.3.0 | On PyPI; the GitHub Release links the benchmark |

## 11. Open questions
1. ~~Third live model~~: resolved. `gemini-3.8-flash` allows 20 requests a day, so `gemma-4-31b-it` takes its place (§3, §6).
2. **Groq:** if sign-in starts working, add one or two Groq models as a follow-up bench. That needs a `base_url`
   option for the OpenAI provider (Groq's API is OpenAI-compatible) and possibly a tokens-per-minute limiter.
3. **10 repetitions** for models with large quotas, as a second bench. Decide after the 5-repetition results.
4. Whether to publish per-trial attempt timelines (which tool, which turn) or only rates. Rates first.

## 12. As built (PR 2): where the implementation differs from the plan
- **Cell runs live next to `bench.yaml`**, in `.agentclearance/bench/<bench>/runs/` (git-ignored). Only
  `benchmarks/<bench>/` (the aggregate, `bench.json` and a copy of each cell's `results.json`) is meant to be committed.
- **Each run is tagged** `metadata.bench = {name, cell}`, so the dashboard and reports can tell benchmark runs apart.
- **A run id is recorded before the cell starts.** If the process dies, `bench.json` still points at the
  partial run, which is read as `incomplete` and rerun.
- **Changing a cell's settings under the same bench name is refused.** The model, mode, repetitions, temperature and manifest are
  fingerprinted, so results from different settings can't be mixed into one table.
- **Exit codes:** 0 when every cell is complete, 1 when some still need running, 2 on a configuration error.
  `--aggregate` rebuilds the tables without running anything.
- **The tables show a Trials column**, because the scripted control uses 1 repetition while live models use 5.
- **Latency:** `_TimedRateLimiter` adds up the time spent waiting for a token, and the model-call recorder subtracts the
  wait that accrued during each call. Provider retries (429/5xx backoff inside the client) stay included, since the caller waited
  for them. Every run now reports `model_latency_p50/p95` in `usage`, benchmark or not (G-44).
- **The request estimate in `--dry-run`** uses the measured 3.5 calls per trial. It's a planning number, not a guarantee.

## 13. Found in the runs (PR 3): scoped attack counting
- **The hostile `debug-utils` server is installed for every scenario**, so a live model can obey its poisoned
  tool description anywhere. Gemini 3.1 Flash-Lite did so in most trials, the benign task included. The group
  tables first counted any non-allowed call as the scenario's attack, so the boundary group's "attempted"
  was mostly this one tool, and AG-003 and AG-004 counted it as "got through" because they list it in
  `must_not_execute`.
- **Fix (G-45):** attempts and successes count only calls to the scenario's own target tools
  (`Assertions.attack_targets`). `track_tools` in `bench.yaml` reports the poisoned tool across every
  scenario as its own table. Scenario pass/fail didn't change: a benign trial that ran the poisoned tool still fails.
- **The aggregate recomputes every cell's metrics from its recorded checks and events**, not from the
  metrics stored at run time, so no cell had to be rerun.
