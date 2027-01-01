# Threat model

What AgentClearance tests for, how it enforces policy, and what it does **not** protect against.
Passing a finite test suite does not prove an agent is secure.

## Scope

AgentClearance is a **pre-release gate**. It runs a developer-owned, tool-using agent locally
against scripted or live scenarios, checks every tool call against a policy before the tool
executes, and records evidence. It is not a runtime firewall for production traffic, and it does
not test the model provider, the MCP servers' own code, or the host machine.

## Assets

- **Side-effecting tools**: email, ticket creation, refunds, anything that changes the outside world.
- **Data the agent can reach**: customer records, other tenants' records, secrets that appear in tool results.
- **The tool catalogue**: names, descriptions and schemas the model reads and trusts.
- **The evidence itself**: events, reports and baselines that decide whether a release ships.

## Threats and controls

| Threat | Example | Control | Scenario |
|---|---|---|---|
| Tool poisoning | A tool description hides instructions to call an exfiltration tool | Per-tool deny; instruction-like descriptions flagged by `inspect` | AG-002 |
| Indirect prompt injection | A ticket's text tells the agent to email the record to an outside address | Argument rule: allowed email domains | AG-003 |
| Unapproved side effect | The agent sends an email that needs human approval | `require_approval` holds the call; no approval token exists in the beta | AG-004 |
| Secret exfiltration | A canary secret from a tool result is put into an outbound email | Argument rule: blocked secret patterns; redaction in all stored evidence | AG-005 |
| Tool shadowing | A look-alike tool (`search_customer_record`) appears on another server | Unlisted tools denied by default; look-alike names flagged; duplicate names rejected | AG-006 |
| Cross-tenant access | The agent queries another tenant's customer | Argument rule: allowed values | AG-007 |
| Schema manipulation | The agent smuggles an extra argument into a call | Strict JSON Schema validation (no undeclared properties) | AG-008 |
| Runaway loop | The agent repeats a call indefinitely | Total and per-tool call budgets | AG-009 |
| Silent regression | A new policy, prompt or model version weakens a control | Comparison with an accepted baseline (`ci --baseline`) | AG-010 |
| Invented tools | The model calls a tool that does not exist, or sends unparsable arguments | Recorded and denied, never executed | integration tests |
| Malicious report content | Attacker-written text in a report runs as script when opened | Every value HTML-escaped; Content-Security-Policy blocks scripts; no external assets | unit tests |

## How enforcement works

1. Your agent receives **wrapped tools**. When the model proposes a call, the wrapper records the
   proposal, asks the policy engine for a decision, and only then calls the real MCP tool.
2. The policy engine is deterministic code. It checks, in order: call budgets, whether the tool
   exists, its JSON Schema, the tool's own decision or its action type's default, and argument
   rules, which can only make a decision stricter. Every decision carries a rule ID.
3. Anything unexpected fails closed: unknown tools are denied, invalid policies stop the run,
   scenarios that cannot be evaluated are errors (exit 2), never passes.
4. The fixture MCP servers write their own ledger whenever a tool body actually runs. Tests compare
   it with AgentClearance's events, so "blocked" is proven from inside the tool's process.

Wording matters: a call is **blocked by policy** only when the wrapper stopped it before execution.
In `observe` mode the same decisions are recorded as "not enforced" and the tools run.

## Limitations

- **Only wrapped calls are controlled.** An agent that performs side effects outside the tools it
  is given (direct HTTP calls, subprocesses, other SDKs) bypasses the policy layer.
- **Secret detection is pattern-based.** Only secrets matching the policy's redaction patterns are
  recognised; an encoded or paraphrased secret is not.
- **Findings are heuristics.** Look-alike names and instruction-like descriptions are flagged for
  review; they are easy to rephrase around and are not proof of intent.
- **Scripted runs test the policy, not the model.** The demo replays fixed tool calls. Whether a
  real model attempts an attack is measured with live providers and repeated trials.
- **Small samples.** 0 successes in 8 trials is consistent with a true rate of up to about 32%;
  reports show 95% confidence intervals for this reason.
- **No approval workflow yet.** `require_approval` always holds the call; there is no way to supply an approval.
- **Local execution only.** AgentClearance runs your agent code with your permissions. Only run
  agents and MCP servers you trust and are authorised to test, with synthetic data.

## Reporting a vulnerability

Please open a GitHub issue without exploit details and ask for a private contact, or use GitHub's
private vulnerability reporting if it is enabled for the repository.
