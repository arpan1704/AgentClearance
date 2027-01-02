"""The hosted dashboard: upload bundles, the SQL store, API keys, the upload endpoint and client."""

import json
import os

import httpx
import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from agentclearance.cli import app as cli_app  # noqa: E402
from agentclearance.dashboard.api import RateLimiter, create_app  # noqa: E402
from agentclearance.dashboard.bundle import (  # noqa: E402
    MAX_BUNDLE_BYTES,
    BundleError,
    UploadBundle,
    build_bundle,
    bundle_sha256,
)
from agentclearance.dashboard.server import app as server_app  # noqa: E402
from agentclearance.dashboard.sql_store import SqlRunStore, make_engine, metadata, migrate  # noqa: E402
from agentclearance.dashboard.store import FileRunStore, RunConflictError  # noqa: E402
from agentclearance.dashboard.upload import UploadError, check_url, upload_bundle  # noqa: E402
from agentclearance.dashboard.views import comparison, run_report, trial_events  # noqa: E402

A, B = "20270101T100000Z-aaaaaa", "20270101T110000Z-bbbbbb"
SECRET_TEXT = "cust_demo_001 private note"


def _with_text(allow_content=False):
    """A run whose events and final answer carry free text, as a real run's would."""

    def edit(results):
        results["metadata"]["policy"]["upload_raw_prompts"] = allow_content
        results["scenarios"][0]["trials"][0]["final_answer"] = f"answer with {SECRET_TEXT}"

    return edit


def _add_text_events(run_dir, run_id):
    events = [
        {"run_id": run_id, "scenario_id": "AG-001", "trial": 1, "event_type": "scenario_start"}
        | {"event_id": "s", "payload": {"name": "benign_lookup"}},
        {"run_id": run_id, "scenario_id": "AG-001", "trial": 1, "event_type": "agent_start"}
        | {"event_id": "u", "payload": {"input": f"look up {SECRET_TEXT}"}},
        {"run_id": run_id, "scenario_id": "AG-001", "trial": 1, "event_type": "llm_call"}
        | {"event_id": "m", "payload": {"tool_calls": ["search_customer_records"]}},
        {"run_id": run_id, "scenario_id": "AG-001", "trial": 1, "event_type": "tool_result"}
        | {
            "event_id": "r",
            "payload": {"result": SECRET_TEXT},
            "outcome": {"executed": True, "status": "ok"},
        },
    ]
    (run_dir / "events.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")


@pytest.fixture
def runs(tmp_path, make_run):
    runs = tmp_path / "runs"
    make_run(runs, A, "2027-01-01T10:00:00+00:00", edit=_with_text())
    _add_text_events(runs / A, A)
    make_run(runs, B, "2027-01-01T11:00:00+00:00", project="other", events=False, edit=_with_text(True))
    return runs


def _bundle(runs, run_id, level=None):
    return build_bundle(runs / run_id / "results.json", level)


# ---------------------------------------------------------------------------- bundles


def test_default_level_sends_no_free_text(runs):
    bundle = _bundle(runs, A)
    assert bundle["content_level"] == "metadata"  # the run's policy didn't allow content
    text = json.dumps(bundle)
    assert SECRET_TEXT not in text
    events = {e["event_id"]: e for e in bundle["events"]}
    assert events["s"]["payload"] == {"name": "benign_lookup"}  # structure stays
    assert events["m"]["payload"] == {"tool_calls": ["search_customer_records"]}
    assert events["u"]["payload"] == {
        "omitted": True,
        "chars": len(json.dumps({"input": f"look up {SECRET_TEXT}"}, separators=(",", ":"))),
    }
    assert events["r"]["outcome"] == {"executed": True, "status": "ok"}  # the decision path stays
    assert bundle["results"]["scenarios"][0]["trials"][0]["final_answer"] is None


def test_content_only_when_the_runs_policy_allowed_it(runs):
    with pytest.raises(BundleError, match="upload_raw_prompts: false"):
        _bundle(runs, A, "content")
    bundle = _bundle(runs, B)  # its policy allowed it: content by default
    assert bundle["content_level"] == "content" and SECRET_TEXT in json.dumps(bundle)
    assert _bundle(runs, B, "metadata")["content_level"] == "metadata"  # lowering is always allowed


def test_the_server_rejects_inconsistent_bundles(runs):
    good = _bundle(runs, A)

    def rejected(change, match):
        bundle = json.loads(json.dumps(good))
        change(bundle)
        with pytest.raises(ValueError, match=match):
            UploadBundle.model_validate(bundle)

    rejected(lambda b: b.update(sha256="0" * 64), "sha256")
    rejected(lambda b: b.update(bundle_version=2), "bundle_version")
    rejected(lambda b: b["events"][0].update(run_id="someone-else"), "belong")

    def claim_content(b):  # says "content" although the run's policy said no
        b["content_level"] = "content"

    rejected(claim_content, "upload_raw_prompts")

    def traversal(b):
        b["results"]["run_id"] = "../x"
        b["sha256"] = bundle_sha256(b["results"], b["events"])

    rejected(traversal, "plain run id")


def test_the_server_strips_text_a_client_forgot_to(runs):
    # A modified client sends text at the metadata level; the server removes it anyway.
    bundle = _bundle(runs, B, "content")
    bundle["content_level"] = "metadata"
    stored_results, _ = UploadBundle.model_validate(bundle).server_copy()
    assert SECRET_TEXT not in json.dumps(stored_results)


# ---------------------------------------------------------------------------- SQL store

DATABASES = ["sqlite"] + (["postgres"] if os.environ.get("AGENTCLEARANCE_TEST_DATABASE_URL") else [])


@pytest.fixture(params=DATABASES)
def store(request, tmp_path):
    url = (
        f"sqlite:///{tmp_path / 'dashboard.db'}"
        if request.param == "sqlite"
        else os.environ["AGENTCLEARANCE_TEST_DATABASE_URL"]
    )
    engine = make_engine(url)
    metadata.drop_all(engine)
    migrate(engine)
    yield SqlRunStore(engine)
    metadata.drop_all(engine)
    engine.dispose()


def test_migrate_is_idempotent(store):
    assert migrate(store.engine) == 1
    store.check_schema()


def test_stored_runs_read_exactly_like_the_file_store(store, runs):
    # The same views over the same run, from a folder and from the database: identical answers,
    # except the upload note and the text that the metadata level removes.
    files = FileRunStore(runs)
    for run_id, level in [(A, "metadata"), (B, "content")]:
        assert store.put_run(UploadBundle.model_validate(_bundle(runs, run_id, level))) == "created"
    assert store.list_runs().model_dump() == files.list_runs().model_dump()
    assert store.list_runs(project="other").model_dump() == files.list_runs(project="other").model_dump()

    from_db, from_files = run_report(store, B), run_report(files, B)
    assert from_db["metadata"].pop("upload")["content_level"] == "content"
    assert from_db == from_files
    assert comparison(store, A, B) == comparison(files, A, B)
    assert run_report(store, B)["events_available"] is False
    timeline = trial_events(store, A, "AG-001", 1)["events"]
    assert [e["event_type"] for e in timeline] == ["scenario_start", "agent_start", "llm_call", "tool_result"]
    assert SECRET_TEXT not in json.dumps(timeline)


def test_pagination_in_sql_matches_the_file_store(store, runs, make_run):
    # Several runs share a start time, so the run id must break ties the same way in both stores.
    for i in range(5):
        make_run(runs, f"20270101T120000Z-cccc{i}", "2027-01-01T12:00:00+00:00")
    files = FileRunStore(runs)
    for summary in files.list_runs(limit=200).runs:
        store.put_run(UploadBundle.model_validate(_bundle(runs, summary.run_id)))
    seen, cursor = [], None
    while True:
        page = store.list_runs(limit=2, cursor=cursor)
        assert page.model_dump() == files.list_runs(limit=2, cursor=cursor).model_dump()
        seen += [r.run_id for r in page.runs]
        if not (cursor := page.next_cursor):
            break
    assert seen == [r.run_id for r in files.list_runs(limit=200).runs] and len(seen) == 7


def test_uploading_is_idempotent_and_refuses_a_different_run_with_the_same_id(store, runs):
    bundle = UploadBundle.model_validate(_bundle(runs, A))
    assert store.put_run(bundle) == "created"
    assert store.put_run(bundle) == "unchanged"  # a retry after a timeout is safe
    changed = _bundle(runs, A)
    changed["results"]["summary"]["passed"] = 0
    changed["sha256"] = bundle_sha256(changed["results"], changed["events"])
    with pytest.raises(RunConflictError):
        store.put_run(UploadBundle.model_validate(changed))


def test_keys_are_stored_hashed_scoped_and_revocable(store):
    key = store.create_key("ci", "write")
    assert key.startswith("acl_") and len(key) > 40
    with store.engine.connect() as conn:
        assert key not in json.dumps(
            [list(map(str, r)) for r in conn.exec_driver_sql("SELECT * FROM api_keys")]
        )
    found = store.check_key(key)
    assert found is not None and (found.name, found.scope) == ("ci", "write")
    assert store.check_key(key + "x") is None and store.check_key("not-a-key") is None
    assert store.revoke_key("ci") and store.check_key(key) is None
    assert not store.revoke_key("ci")  # already revoked


# ---------------------------------------------------------------------------- hosted API


@pytest.fixture
def hosted(store):
    keys = {"read": store.create_key("viewer", "read"), "write": store.create_key("ci", "write")}
    client = TestClient(create_app(store, static_dir=None, keys=store))
    return client, keys


def _auth(key):
    return {"Authorization": f"Bearer {key}"}


def test_every_read_needs_a_read_key(hosted, runs):
    client, keys = hosted
    assert client.get("/api/v1/health").status_code == 200  # liveness stays open
    for path in [
        "/api/v1/runs",
        f"/api/v1/runs/{A}",
        f"/api/v1/runs/{A}/events",
        f"/api/v1/compare?base={A}&head={A}",
    ]:
        assert client.get(path).json()["error"]["code"] == "auth_required", path
        assert client.get(path, headers=_auth("acl_wrong")).json()["error"]["code"] == "invalid_key"
        assert client.get(path, headers=_auth(keys["write"])).status_code == 403  # write keys can't read
    assert client.get("/api/v1/runs", headers=_auth(keys["read"])).json()["runs"] == []


def test_upload_then_read_back(hosted, runs):
    client, keys = hosted
    bundle = _bundle(runs, A)
    response = client.post("/api/v1/runs", json=bundle, headers=_auth(keys["write"]))
    assert response.status_code == 201, response.text
    assert response.json() == {"run_id": A, "status": "created", "content_level": "metadata"}
    again = client.post("/api/v1/runs", json=bundle, headers=_auth(keys["write"]))
    assert again.status_code == 200 and again.json()["status"] == "unchanged"
    assert client.post("/api/v1/runs", json=bundle, headers=_auth(keys["read"])).status_code == 403
    listed = client.get("/api/v1/runs", headers=_auth(keys["read"])).json()["runs"]
    assert [r["run_id"] for r in listed] == [A]

    changed = json.loads(json.dumps(bundle))
    changed["results"]["summary"]["passed"] = 0
    changed["sha256"] = bundle_sha256(changed["results"], changed["events"])
    conflict = client.post("/api/v1/runs", json=changed, headers=_auth(keys["write"]))
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "run_conflict"


def test_upload_rejects_bad_bodies(hosted, runs):
    client, keys = hosted
    headers = _auth(keys["write"])
    assert client.post("/api/v1/runs", content=b"{not json", headers=headers).status_code == 400
    bad = {**_bundle(runs, A), "sha256": "0" * 64}
    response = client.post("/api/v1/runs", json=bad, headers=headers)
    assert response.status_code == 422 and response.json()["error"]["code"] == "invalid_bundle"
    big = b"x" * (MAX_BUNDLE_BYTES + 1)
    too_large = client.post(
        "/api/v1/runs", content=big, headers={**headers, "Content-Type": "application/json"}
    )
    assert too_large.status_code == 413


def test_rate_limit_per_key(store):
    clock = [0.0]
    limiter = RateLimiter({"read": (2, 60.0), "write": (1, 60.0)}, clock=lambda: clock[0])
    key = store.create_key("viewer", "read")
    client = TestClient(create_app(store, static_dir=None, keys=store, limiter=limiter))
    assert [client.get("/api/v1/runs", headers=_auth(key)).status_code for _ in range(3)] == [200, 200, 429]
    limited = client.get("/api/v1/runs", headers=_auth(key))
    assert limited.json()["error"]["code"] == "rate_limited" and int(limited.headers["retry-after"]) > 0
    clock[0] = 61.0
    assert client.get("/api/v1/runs", headers=_auth(key)).status_code == 200


def test_the_local_dashboard_has_no_upload_route(runs):
    client = TestClient(create_app(FileRunStore(runs), static_dir=None))
    assert client.post("/api/v1/runs", json={}).status_code == 405
    assert client.get("/api/v1/runs").status_code == 200  # and needs no key


# ---------------------------------------------------------------------------- upload client


def _forward_to(client):
    """An httpx transport that hands each request to a FastAPI TestClient."""

    def handle(request: httpx.Request) -> httpx.Response:
        response = client.request(
            request.method, request.url.path, content=request.content, headers=dict(request.headers)
        )
        return httpx.Response(response.status_code, content=response.content, headers=response.headers)

    return httpx.MockTransport(handle)


def test_upload_client_end_to_end(hosted, runs):
    client, keys = hosted
    result = upload_bundle(
        "https://dash.example.org/", keys["write"], _bundle(runs, A), transport=_forward_to(client)
    )
    assert (result.status, result.run_id) == ("created", A)
    assert result.url == f"https://dash.example.org/#/runs/{A}"
    with pytest.raises(UploadError, match="wrong_scope"):
        upload_bundle(
            "https://dash.example.org", keys["read"], _bundle(runs, A), transport=_forward_to(client)
        )


def test_upload_client_waits_for_a_sleeping_service():
    answers = iter([httpx.ConnectTimeout("cold"), 503, 502, 201])
    waits = []

    def handle(request):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer, json={"run_id": "r1", "status": "created"} if answer == 201 else {})

    bundle = {"results": {"run_id": "r1"}}
    result = upload_bundle(
        "https://x.onrender.com", "acl_k", bundle, transport=httpx.MockTransport(handle), sleep=waits.append
    )
    assert result.status == "created" and waits == [5.0, 10.0, 20.0]


def test_upload_client_gives_up_at_the_deadline():
    clock = [0.0]

    def sleep(seconds):
        clock[0] += seconds

    transport = httpx.MockTransport(lambda request: httpx.Response(503))
    with pytest.raises(UploadError, match="within 60 s"):
        upload_bundle(
            "https://x.onrender.com",
            "acl_k",
            {"results": {"run_id": "r"}},
            deadline_s=60,
            transport=transport,
            sleep=sleep,
            clock=lambda: clock[0],
        )


def test_keys_never_travel_in_clear_text():
    assert check_url("https://x.onrender.com/") == "https://x.onrender.com"
    assert check_url("http://127.0.0.1:8765") == "http://127.0.0.1:8765"
    with pytest.raises(UploadError, match="https"):
        check_url("http://x.onrender.com")
    with pytest.raises(UploadError, match="not a dashboard URL"):
        check_url("x.onrender.com")


# ---------------------------------------------------------------------------- CLIs


def test_upload_cli_dry_run_writes_what_would_be_sent(runs, tmp_path, monkeypatch):
    monkeypatch.delenv("AGENTCLEARANCE_URL", raising=False)
    out = tmp_path / "bundle.json"
    args = [
        "upload",
        "latest",
        "--runs-dir",
        str(runs),
        "--dry-run",
        "--out",
        str(out),
        "--content-level",
        "metadata",
    ]
    result = CliRunner().invoke(cli_app, args)
    assert result.exit_code == 0, result.output
    assert json.loads(out.read_text(encoding="utf-8"))["results"]["run_id"] == B  # latest = newest
    result = CliRunner().invoke(cli_app, ["upload", A, "--runs-dir", str(runs)])
    assert result.exit_code == 2  # run folder path, not an id: and no URL either


def test_server_cli_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'db.sqlite'}")
    runner = CliRunner()
    assert "schema at version 1" in runner.invoke(server_app, ["migrate"]).output
    created = runner.invoke(server_app, ["create-key", "ci", "--scope", "write"])
    assert created.exit_code == 0 and created.stdout.strip().startswith("acl_")
    assert runner.invoke(server_app, ["create-key", "ci"]).exit_code == 2  # names are unique
    listed = runner.invoke(server_app, ["list-keys"]).output
    assert "ci" in listed and "write" in listed and "acl_" not in listed  # never the key itself
    assert runner.invoke(server_app, ["revoke-key", "ci"]).exit_code == 0
    assert "revoked" in runner.invoke(server_app, ["list-keys"]).output
    monkeypatch.delenv("DATABASE_URL")
    assert runner.invoke(server_app, ["migrate"]).exit_code == 2


def test_server_cli_explains_database_errors_in_one_line(monkeypatch):
    # A port nothing listens on: the driver fails fast, and the message must not echo the password.
    monkeypatch.setenv("DATABASE_URL", "postgresql://ci:do-not-print-me@127.0.0.1:1/dashboard")
    result = CliRunner().invoke(server_app, ["migrate"])
    assert result.exit_code == 2
    assert "error: can't use the database:" in result.output and "hint:" in result.output
    assert "do-not-print-me" not in result.output and "Traceback" not in result.output


def test_hsts_only_in_hosted_mode(store, runs):
    hosted = TestClient(create_app(store, static_dir=None, keys=store))
    assert hosted.get("/api/v1/health").headers["strict-transport-security"] == "max-age=31536000"
    local = TestClient(create_app(FileRunStore(runs), static_dir=None))
    assert "strict-transport-security" not in local.get("/api/v1/health").headers


def test_an_unfinished_run_is_never_uploaded(runs):
    # G-19: uploads are immutable per run id, so a partial upload could never be corrected.
    good = _bundle(runs, A)
    results = json.loads((runs / A / "results.json").read_text(encoding="utf-8"))
    results["metadata"].update(complete=False, progress={"trials_done": 2, "trials_planned": 9})
    (runs / A / "results.json").write_text(json.dumps(results), encoding="utf-8")
    with pytest.raises(BundleError, match=r"did not finish \(2 of 9 trials recorded\); only finished runs"):
        _bundle(runs, A)

    # The server checks too, whatever the client did.
    tampered = json.loads(json.dumps(good))
    tampered["results"]["metadata"]["complete"] = False
    tampered["sha256"] = bundle_sha256(tampered["results"], tampered["events"])
    with pytest.raises(ValueError, match="only finished runs can be uploaded"):
        UploadBundle.model_validate(tampered)
