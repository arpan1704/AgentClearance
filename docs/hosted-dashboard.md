# Hosted dashboard

The hosted dashboard keeps your CI runs in one place and shows them behind an API key. It is the same
web UI as `agentclearance dashboard`, served by `agentclearance-server` from a Postgres database.
Runs get there with `agentclearance upload`. Nothing is ever uploaded unless you run that command.

The setup below costs nothing: a free [Render](https://render.com) web service and a free
[Neon](https://neon.tech) Postgres database. See the [design](design/dashboard.md) for why these two,
and check each provider's current free-tier terms before you rely on them.

## What gets uploaded

Each run's evidence is redacted, but it still contains free text: user inputs, tool arguments and
results, and model answers. The policy decides what leaves your machine:

| Policy `data.upload_raw_prompts` | Uploaded |
|---|---|
| `false` (default) | the results and every event's type, time, tool, decision, rule ID, outcome and links. Free text is replaced by `{"omitted": true, "chars": N}`, and the final answers are removed. The dashboard marks such runs "content omitted". |
| `true` | the redacted events as they are |

The setting is recorded in each run when it's made (0.2.0 and later), so changing the policy later
doesn't change what an old run uploads. Runs from earlier versions upload at the metadata level.
`--content-level metadata` always lowers the level. The server also removes free text from a
metadata-level upload itself, so it doesn't depend on the client having done so.

See exactly what would be sent, without sending it:

```bash
agentclearance upload latest --dry-run --out bundle.json
```

## Set it up

You need a GitHub account, and you create two free accounts (Neon and Render). About 20 minutes.

### 1. The database (Neon)

1. Sign up at neon.tech and create a project (any name, the region nearest to you).
2. Copy the connection string (**Connect** → the `postgresql://...` URL, with `sslmode=require`). It
   contains a password: keep it out of files, chat and the repository.

### 2. Tables and keys (on your machine)

Install the server extra, then give the connection string to this terminal only:

```bash
pip install 'agentclearance[server]'
# macOS/Linux:  export DATABASE_URL='postgresql://...'
# PowerShell:   $env:DATABASE_URL = 'postgresql://...'
agentclearance-server migrate
agentclearance-server create-key ci-upload --scope write   # for CI: prints the key once
agentclearance-server create-key me --scope read           # for you, to view the runs
```

Each key is shown once and stored only as a SHA-256 hash. A write key can only upload, and a read
key can only read. `agentclearance-server list-keys` shows names and dates. `revoke-key NAME`
revokes a key immediately.

### 3. The service (Render)

1. Sign up at render.com with GitHub and allow access to the repository.
2. **New → Blueprint**, pick the repository. Render reads [render.yaml](../render.yaml): one free web
   service built from [deploy/Dockerfile](../deploy/Dockerfile).
3. When it asks for `DATABASE_URL`, paste the Neon connection string.
4. Wait for the first deploy (several minutes), then open `https://<service>.onrender.com/api/v1/health`.

Every start runs `agentclearance-server migrate` (safe to repeat), then serves on Render's `$PORT`.
A free service sleeps after about 15 idle minutes and takes about a minute to wake. `upload` waits
for it and retries.

### 4. Upload from CI

In the GitHub repository settings:

- **Secrets and variables → Actions → Secrets**: `AGENTCLEARANCE_API_KEY` = the write key.
- **Variables**: `AGENTCLEARANCE_URL` = `https://<service>.onrender.com`.

In a workflow, after `agentclearance test` or `ci`:

```yaml
- name: Upload the run to the hosted dashboard
  env:
    AGENTCLEARANCE_URL: ${{ vars.AGENTCLEARANCE_URL }}
    AGENTCLEARANCE_API_KEY: ${{ secrets.AGENTCLEARANCE_API_KEY }}
  run: agentclearance upload latest
```

Uploading is idempotent: the same run again answers "already uploaded", so a retried job is safe.
An upload that reuses a stored run ID with different content is refused (409).

### 5. View

Open `https://<service>.onrender.com` and enter the read key. It's kept in that browser tab only.
Use **Forget key** to remove it sooner.

## Security notes

- Keys go only over HTTPS. `upload` refuses `http://` except to this machine.
- Every read needs a read key, and every upload needs a write key. Each key is rate-limited
  (300 reads a minute, 30 uploads per 10 minutes).
- Uploads are limited to 5 MB. They are validated (run ID format, event ownership, SHA-256 of the
  content, and a report that renders) before anything is stored.
- The pages use the same strict Content-Security-Policy as the local dashboard. Tool results contain
  attack text by design, and the UI shows all of it as text.
- The server never executes uploaded content. `DATABASE_URL` lives only in Render's settings.
