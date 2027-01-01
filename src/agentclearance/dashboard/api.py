"""The dashboard's read API (v1). Needs the optional extra: pip install 'agentclearance[dashboard]'.

Every view is built by the same functions as the CLI and the HTML report (report.build_report,
compare.compare_runs), so the dashboard can't disagree with them about a run.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from agentclearance import __version__
from agentclearance.compare import compare_runs
from agentclearance.dashboard.store import (
    EventsUnavailableError,
    InvalidCursorError,
    RunNotFoundError,
    RunPage,
    RunStore,
)
from agentclearance.report import build_report

API_PREFIX = "/api/v1"
MAX_PAGE = 200

# The built web UI (web/ → npm run build). Absent in a source checkout until it is built.
STATIC_DIR = Path(__file__).parent / "static"

# Run data is untrusted (tool results carry prompt-injection text by design). The UI renders it as
# text, and this policy is a second line of defence: only the app's own scripts and styles load, and
# nothing can frame the page.
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}


def _error(status: int, code: str, message: str) -> JSONResponse:
    # One error shape for every failure: {"error": {"code": ..., "message": ...}}.
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


def create_app(store: RunStore, static_dir: Path | None = STATIC_DIR) -> FastAPI:
    """The API, plus the web UI at / when `static_dir` holds a build (pass None for the API only)."""
    app = FastAPI(
        title="AgentClearance dashboard API",
        version=__version__,
        description="Read-only access to AgentClearance runs. See docs/design/dashboard.md.",
    )

    @app.middleware("http")
    async def _security_headers(request: Request, call_next):
        response = await call_next(request)
        if not request.url.path.startswith("/docs"):  # Swagger UI loads its assets from a CDN
            response.headers.update(SECURITY_HEADERS)
        return response

    @app.exception_handler(RunNotFoundError)
    async def _not_found(_: Request, exc: RunNotFoundError) -> JSONResponse:
        return _error(404, "run_not_found", f"no run {exc.args[0]!r}")

    @app.exception_handler(EventsUnavailableError)
    async def _no_events(_: Request, exc: EventsUnavailableError) -> JSONResponse:
        return _error(404, "events_unavailable", f"run {exc.args[0]!r} has no event log")

    @app.exception_handler(InvalidCursorError)
    async def _bad_cursor(_: Request, exc: InvalidCursorError) -> JSONResponse:
        return _error(400, "invalid_cursor", str(exc))

    @app.exception_handler(RequestValidationError)
    async def _invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'][1:]) or 'request'}: {e['msg']}" for e in exc.errors()
        )
        return _error(422, "invalid_request", problems)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "not_found" if exc.status_code == 404 else "http_error"
        return _error(exc.status_code, code, str(exc.detail))

    @app.get(f"{API_PREFIX}/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.get(f"{API_PREFIX}/runs")
    def list_runs(
        project: str | None = None,
        limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 50,
        cursor: str | None = None,
    ) -> RunPage:
        """Runs, newest first. Pass `next_cursor` back as `cursor` for the next page."""
        return store.list_runs(project=project, limit=limit, cursor=cursor)

    @app.get(f"{API_PREFIX}/runs/{{run_id}}")
    def get_run(run_id: str) -> dict[str, Any]:
        """The run's report: gate verdict, metadata, metrics and scenarios with their checks.

        Evidence events are not inlined; `events_available` says whether the timeline endpoint works.
        """
        report = build_report(store.get_results(run_id))
        report["run_id"] = run_id  # the id used in URLs, even if an old results.json names it differently
        report["events_available"] = store.has_events(run_id)
        return report

    @app.get(f"{API_PREFIX}/runs/{{run_id}}/events")
    def get_events(
        run_id: str,
        scenario: str | None = None,
        trial: Annotated[int | None, Query(ge=1)] = None,
    ) -> dict[str, Any]:
        """Events in recorded order, optionally only one scenario's and one trial's: the timeline."""
        events = [
            e
            for e in store.get_events(run_id)
            if (scenario is None or e.get("scenario_id") == scenario)
            and (trial is None or e.get("trial") == trial)
        ]
        return {"run_id": run_id, "scenario": scenario, "trial": trial, "events": events}

    @app.get(f"{API_PREFIX}/compare")
    def compare(base: str, head: str) -> dict[str, Any]:
        """The same comparison as `agentclearance compare base head`; `regressed` is true if head is worse."""
        return compare_runs(store.get_results(base), store.get_results(head))

    if static_dir is not None and (static_dir / "index.html").is_file():
        # Mounted last, so /api and /docs routes match first. The UI uses hash URLs (#/runs/...),
        # so the server never needs to rewrite unknown paths to index.html.
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="ui")
    else:

        @app.get("/", include_in_schema=False)
        def root() -> dict[str, str]:
            return {
                "name": "AgentClearance dashboard API",
                "runs": f"{API_PREFIX}/runs",
                "docs": "/docs",
                "ui": "not built: cd web && npm ci && npm run build",
            }

    return app
