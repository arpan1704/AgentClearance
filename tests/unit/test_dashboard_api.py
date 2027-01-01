import json

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from agentclearance import __version__  # noqa: E402
from agentclearance.cli import app as cli_app  # noqa: E402
from agentclearance.compare import compare_runs  # noqa: E402
from agentclearance.dashboard.api import create_app  # noqa: E402
from agentclearance.dashboard.store import FileRunStore  # noqa: E402
from agentclearance.report import gate_verdict  # noqa: E402

A, B, C = "20270101T100000Z-aaaaaa", "20270101T110000Z-bbbbbb", "20270101T120000Z-cccccc"


def _fail_first_scenario(results):
    results["scenarios"][0]["status"] = "failed"


@pytest.fixture
def runs(tmp_path, make_run):
    runs = tmp_path / "runs"
    make_run(runs, A, "2027-01-01T10:00:00+00:00")
    make_run(runs, B, "2027-01-01T11:00:00+00:00")
    # C: a scenario that passed in the baseline now fails, and there is no event log.
    make_run(runs, C, "2027-01-01T12:00:00+00:00", events=False, edit=_fail_first_scenario)
    return runs


@pytest.fixture
def client(runs):
    # API only, so the tests don't depend on whether the web UI has been built.
    return TestClient(create_app(FileRunStore(runs), static_dir=None))


def _results(runs, run_id):
    return json.loads((runs / run_id / "results.json").read_text(encoding="utf-8"))


def test_health_reports_the_version(client):
    assert client.get("/api/v1/health").json() == {"status": "ok", "version": __version__}


def test_run_list_and_pagination(client):
    first = client.get("/api/v1/runs", params={"limit": 2}).json()
    assert [r["run_id"] for r in first["runs"]] == [C, B]
    rest = client.get("/api/v1/runs", params={"limit": 2, "cursor": first["next_cursor"]}).json()
    assert [r["run_id"] for r in rest["runs"]] == [A] and rest["next_cursor"] is None


def test_run_report_uses_the_same_gate_rule_as_the_cli(client, demo_baseline):
    body = client.get(f"/api/v1/runs/{A}").json()
    assert body["gate"] == gate_verdict(demo_baseline)
    assert body["run_id"] == A
    assert body["events_available"] is True
    assert body["evidence"] == {}  # evidence comes from the timeline endpoint
    assert len(body["scenarios"]) == len(demo_baseline["scenarios"])
    assert client.get(f"/api/v1/runs/{C}").json()["events_available"] is False


def test_timeline_filters_by_scenario_and_trial(client):
    body = client.get(f"/api/v1/runs/{A}/events", params={"scenario": "AG-002", "trial": 1}).json()
    assert [e["scenario_id"] for e in body["events"]] == ["AG-002"]
    assert client.get(f"/api/v1/runs/{A}/events", params={"trial": 2}).json()["events"] == []


def test_compare_is_exactly_the_cli_comparison(client, runs):
    assert client.get("/api/v1/compare", params={"base": A, "head": B}).json()["regressed"] is False
    worse = client.get("/api/v1/compare", params={"base": A, "head": C}).json()
    assert worse["regressed"] is True
    assert worse == json.loads(json.dumps(compare_runs(_results(runs, A), _results(runs, C))))


@pytest.mark.parametrize(
    ("path", "status", "code"),
    [
        ("/api/v1/runs/nope", 404, "run_not_found"),
        ("/api/v1/runs/..%2F..%2Fsecrets", 404, None),  # never reaches a file outside the runs folder
        (f"/api/v1/runs/{C}/events", 404, "events_unavailable"),
        ("/api/v1/runs?limit=0", 422, "invalid_request"),
        ("/api/v1/runs?limit=201", 422, "invalid_request"),
        ("/api/v1/runs?cursor=junk!", 400, "invalid_cursor"),
        ("/api/v1/compare?base=nope&head=nope", 404, "run_not_found"),
        ("/api/v1/nothing-here", 404, "not_found"),
    ],
)
def test_errors_have_one_shape(client, path, status, code):
    response = client.get(path)
    assert response.status_code == status
    error = response.json()["error"]
    assert set(error) == {"code", "message"}
    if code:
        assert error["code"] == code


def test_cli_serves_on_loopback_by_default_and_warns_otherwise(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr("uvicorn.run", lambda app, **kw: calls.append(kw))
    runner = CliRunner()
    result = runner.invoke(cli_app, ["dashboard", "--runs-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert calls[-1] == {"host": "127.0.0.1", "port": 8765, "log_level": "warning"}
    assert "warning" not in result.output

    args = ["dashboard", "--runs-dir", str(tmp_path), "--host", "0.0.0.0", "--port", "9000"]
    result = runner.invoke(cli_app, args)
    assert result.exit_code == 0, result.output
    assert calls[-1]["host"] == "0.0.0.0" and calls[-1]["port"] == 9000
    assert "exposes your runs, unauthenticated" in result.output


def test_serves_a_built_ui_at_the_root_with_security_headers(runs, tmp_path):
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
    client = TestClient(create_app(FileRunStore(runs), static_dir=static))
    page = client.get("/")
    assert page.status_code == 200 and "<div id=root>" in page.text
    csp = page.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp and "unsafe-inline" not in csp
    assert page.headers["x-content-type-options"] == "nosniff"
    # API routes still win over the UI mount, and carry the same headers.
    health = client.get("/api/v1/health")
    assert health.json()["status"] == "ok" and "content-security-policy" in health.headers
    assert client.get("/api/v1/nothing").json()["error"]["code"] == "not_found"


def test_without_a_ui_build_the_root_says_how_to_build_it(client):
    body = client.get("/").json()
    assert body["runs"] == "/api/v1/runs" and "npm run build" in body["ui"]


def test_api_docs_are_exempt_from_the_strict_policy(client):
    # Swagger UI loads its scripts from a CDN, which the strict policy would block.
    docs = client.get("/docs")
    assert docs.status_code == 200 and "content-security-policy" not in docs.headers
