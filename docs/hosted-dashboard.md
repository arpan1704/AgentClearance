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

You need a GitHub account, and you create two free accounts (Neon and Render). About 20 minutes,
most of it waiting for the first build. Render deploys from a GitHub repository you own, so **fork
this repository first** (or use your own copy of it).

### 1. The database (Neon)

1. Sign up at neon.tech and create a project: any name, and the region nearest to you. If it offers
   extras (auth, storage, functions, AI gateway, realtime), choose **Just Postgres**: the dashboard
   needs nothing else.
2. Copy the connection string (**Connect**, or **Copy connection string** during onboarding). It
   looks like `postgresql://user:password@ep-....neon.tech/neondb?sslmode=require...`.
   - If the host part contains **`-pooler`**, delete just `-pooler` to get the direct connection.
     It's the simplest choice for one small server (pooling off, if the dialog offers a toggle).
   - It contains the password: keep it out of files, chat and the repository. Don't use an
     onboarding option that writes it into your project (such as an `.env` file).

### 2. Tables and keys (on your machine)

Install the server extra (0.2.0 or later), then give the connection string to this terminal only.
From a clone of the repository, run the same commands with `uv run` in front
(`uv run agentclearance-server migrate`), from the repository folder.

```bash
pip install 'agentclearance[server]'
# macOS/Linux:  export DATABASE_URL='postgresql://...'
# PowerShell:   $env:DATABASE_URL = 'postgresql://...'
agentclearance-server migrate
agentclearance-server create-key ci-upload --scope write   # for CI: prints the key once
agentclearance-server create-key me --scope read           # for you, to view the runs
```

`migrate` prints `database schema at version 1`. If it says it can't resolve the host right after
you created the database, wait a minute and try again (on Windows, `ipconfig /flushdns` first): a new
Neon host can take a moment to be found.

Each key is shown once and stored only as a SHA-256 hash. Save both somewhere private, such as a
password manager. A write key can only upload, and a read
key can only read. `agentclearance-server list-keys` shows names and dates. `revoke-key NAME`
revokes a key immediately.

### 3. The service (Render)

1. Sign up at render.com with GitHub. When GitHub asks which repositories Render may see, choose
   only your fork.
2. If onboarding asks where to start, choose **New project** (not "migrate"). Then **New →
   Blueprint** and pick the repository. Render reads [render.yaml](../render.yaml): one free web
   service built from [deploy/Dockerfile](../deploy/Dockerfile). Don't fill in a plain "Web Service"
   form instead: the blueprint sets Docker, the free plan, the health check and the prompt below.
3. When it asks for `DATABASE_URL`, paste the same connection string as in step 2.
4. Wait for the first deploy (several minutes). The log ends with `database schema at version 1`
   and `AgentClearance hosted dashboard on 0.0.0.0:...`. Then open
   `https://<service>.onrender.com/api/v1/health`: it answers `{"status": "ok", ...}`, and
   `/api/v1/runs` answers `auth_required`.

Every start runs `agentclearance-server migrate` (safe to repeat), then serves on Render's `$PORT`.
A free service sleeps after about 15 idle minutes and takes about a minute to wake. `upload` waits
for it and retries.

### 4. Upload from CI

In the GitHub repository settings, or with the GitHub CLI (`gh secret set` asks for the value
without showing it):

```bash
gh variable set AGENTCLEARANCE_URL --body "https://<service>.onrender.com"
gh secret set AGENTCLEARANCE_API_KEY   # paste the write key
```

Or in the browser:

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

- Keys go only over HTTPS. `upload` refuses `http://` except to this machine, and the hosted pages
  send `Strict-Transport-Security`, so browsers never fall back to plain HTTP.
- Every read needs a read key, and every upload needs a write key. Each key is rate-limited
  (300 reads a minute, 30 uploads per 10 minutes).
- Uploads are limited to 5 MB. They are validated (run ID format, event ownership, SHA-256 of the
  content, and a report that renders) before anything is stored.
- The pages use the same strict Content-Security-Policy as the local dashboard. Tool results contain
  attack text by design, and the UI shows all of it as text.
- The server never executes uploaded content. `DATABASE_URL` lives only in Render's settings.
