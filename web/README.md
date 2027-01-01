# AgentClearance dashboard UI

The web UI that `agentclearance dashboard` serves: a React + TypeScript single-page app built with
Vite. The design is in [docs/design/dashboard.md](../docs/design/dashboard.md).

```bash
npm ci
npm run build       # type check, then build into ../src/agentclearance/dashboard/static/
npm test            # Vitest + Testing Library
npm run dev         # dev server with hot reload; proxies /api to a running `agentclearance dashboard`
```

- The build output is git-ignored and shipped in the wheel (hatch `artifacts` in pyproject.toml).
  CI and the release workflow build it before `uv build` and fail if the wheel has no UI.
- Hash routes (`#/runs/<id>`) need no server rewrites, so the same build works on static hosting.
- Run data is untrusted: tool results contain prompt-injection text by design. Render it only as
  React text children, never with `dangerouslySetInnerHTML` or a Markdown renderer. The server's
  Content-Security-Policy (`script-src 'self'`) is the second line of defence, so no inline scripts
  or styles either.
