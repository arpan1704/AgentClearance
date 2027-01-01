# Security policy

AgentClearance is a testing and policy-enforcement tool for AI agents, so a flaw in it can give
users false confidence in their own agents. Reports are very welcome.

## Supported versions

AgentClearance is alpha software. Only the latest release receives security fixes.

| Version | Supported |
|---|---|
| latest 0.x release | yes |
| older releases | no |

## Reporting a vulnerability

Please **do not open a public issue** for a security problem.

Report it privately through GitHub:
[Security → Report a vulnerability](https://github.com/arpan1704/AgentClearance/security/advisories/new).

Please include:

- the AgentClearance version (`agentclearance version`), Python version and operating system;
- what you found and its impact, for example a tool call that bypasses the policy, an event
  that is recorded incorrectly, a secret that is not redacted, or a report that shows a pass
  for a run that should fail;
- the smallest policy, scenario or manifest that reproduces it, with synthetic data only.

This is a project maintained on a best-effort basis. You will get an acknowledgement as soon as
possible, and fixed issues will be credited in the release notes unless you prefer otherwise.

## Scope

In scope: the AgentClearance package, its CLI, the GitHub Action (`action.yml`) and the release
workflow in this repository.

Out of scope:

- weaknesses in the agent, model or MCP servers you test with AgentClearance. Finding those is
  what the tool is for;
- the bundled demo agent and fixture servers under `examples/`, which are deliberately vulnerable
  or hostile;
- limits the [threat model](https://github.com/arpan1704/AgentClearance/blob/main/docs/threat-model.md)
  already documents, for example that passing a finite test suite does not prove an agent is secure.
