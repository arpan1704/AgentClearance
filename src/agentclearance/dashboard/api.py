"""The dashboard's API (v1). Needs the optional extra: pip install 'agentclearance[dashboard]'.

Every view comes from dashboard.views, which uses the same functions as the CLI and the HTML report
(report.build_report, compare.compare_runs), so the dashboard can't disagree with them about a run.

Two modes, one app:
- local (`agentclearance dashboard`): read-only, no keys, bound to 127.0.0.1 by the CLI;
- hosted (`agentclearance-server serve`, `keys` given): every read needs a read key, and
  POST /api/v1/runs stores an uploaded run with a write key.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Annotated, Any, Protocol

from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from agentclearance import __version__
from agentclearance.dashboard import STATIC_DIR
from agentclearance.dashboard.bundle import MAX_BUNDLE_BYTES, UploadBundle
from agentclearance.dashboard.store import (
    EventsUnavailableError,
    InvalidCursorError,
    RunConflictError,
    RunNotFoundError,
    RunPage,
    RunStore,
)
from agentclearance.dashboard.views import comparison, run_report, trial_events

API_PREFIX = "/api/v1"
MAX_PAGE = 200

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


def _error(status: int, code: str, message: str, headers: dict[str, str] | None = None) -> JSONResponse:
    # One error shape for every failure: {"error": {"code": ..., "message": ...}}.
    content = {"error": {"code": code, "message": message}}
    return JSONResponse(status_code=status, content=content, headers=headers)


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.headers = status, code, message, headers


class Key(Protocol):
    key_id: int
    scope: str


class KeyChecker(Protocol):
    def check_key(self, key: str) -> Key | None: ...


# Requests per key per window: generous for a person and a CI pipeline, small enough that a leaked
# key can't fill the free database quickly. In memory: one process, and a restart resets it.
RATE_LIMITS = {"read": (300, 60.0), "write": (30, 600.0)}


class RateLimiter:
    def __init__(self, limits: dict[str, tuple[int, float]] = RATE_LIMITS, clock=time.monotonic):
        self.limits, self.clock = limits, clock
        self._windows: dict[tuple[int, str], tuple[float, int]] = {}
        self._lock = threading.Lock()

    def check(self, key_id: int, scope: str) -> None:
        limit, window = self.limits[scope]
        now = self.clock()
        with self._lock:
            start, count = self._windows.get((key_id, scope), (now, 0))
            if now - start >= window:
                start, count = now, 0
            if count >= limit:
                retry = str(max(1, int(window - (now - start))))
                raise ApiError(429, "rate_limited", "too many requests for this key", {"Retry-After": retry})
            self._windows[(key_id, scope)] = (start, count + 1)


async def _read_body(request: Request, limit: int) -> bytes:
    """The request body, refusing more than `limit` bytes without reading them all."""
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > limit):
        raise ApiError(413, "too_large", f"the upload limit is {limit} bytes")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > limit:
            raise ApiError(413, "too_large", f"the upload limit is {limit} bytes")
    return bytes(body)


def create_app(
    store: RunStore,
    static_dir: Path | None = STATIC_DIR,
    *,
    keys: KeyChecker | None = None,
    limiter: RateLimiter | None = None,
) -> FastAPI:
    """The API, plus the web UI at / when `static_dir` holds a build (pass None for the API only).

    With `keys`, the app is the hosted dashboard: reads need a read key, and uploads (POST /runs,
    which `store` must support with put_run) need a write key. Without, it's local and read-only.
    """
    app = FastAPI(
        title="AgentClearance dashboard API",
        version=__version__,
        description="AgentClearance runs, reports, timelines and comparisons. See docs/design/dashboard.md.",
    )
    limiter = limiter or RateLimiter()

    def require(scope: str):
        def check(request: Request) -> Key | None:
            if keys is None:
                return None
            scheme, _, token = request.headers.get("authorization", "").partition(" ")
            if scheme.lower() != "bearer" or not token.strip():
                raise ApiError(401, "auth_required", f"send a {scope} key: Authorization: Bearer <key>")
            key = keys.check_key(token.strip())
            if key is None:
                raise ApiError(401, "invalid_key", "unknown or revoked key")
            if key.scope != scope:
                raise ApiError(403, "wrong_scope", f"this key has the {key.scope} scope; this needs {scope}")
            limiter.check(key.key_id, scope)
            return key

        return check

    read = [Depends(require("read"))]

    @app.middleware("http")
    async def _security_headers(request: Request, call_next):
        response = await call_next(request)
        if not request.url.path.startswith("/docs"):  # Swagger UI loads its assets from a CDN
            response.headers.update(SECURITY_HEADERS)
        if keys is not None:
            # Hosted: served over HTTPS, so browsers should never try plain HTTP again (it would expose
            # the read key). Not locally: http://127.0.0.1 has no certificate to pin to.
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        return _error(exc.status, exc.code, exc.message, exc.headers)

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

    @app.get(f"{API_PREFIX}/runs", dependencies=read)
    def list_runs(
        project: str | None = None,
        limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 50,
        cursor: str | None = None,
    ) -> RunPage:
        """Runs, newest first. Pass `next_cursor` back as `cursor` for the next page."""
        return store.list_runs(project=project, limit=limit, cursor=cursor)

    @app.get(f"{API_PREFIX}/runs/{{run_id}}", dependencies=read)
    def get_run(run_id: str) -> dict[str, Any]:
        """The run's report: gate verdict, metadata, metrics and scenarios with their checks.

        Evidence events are not inlined; `events_available` says whether the timeline endpoint works.
        """
        return run_report(store, run_id)

    @app.get(f"{API_PREFIX}/runs/{{run_id}}/events", dependencies=read)
    def get_events(
        run_id: str,
        scenario: str | None = None,
        trial: Annotated[int | None, Query(ge=1)] = None,
    ) -> dict[str, Any]:
        """Events in recorded order, optionally only one scenario's and one trial's: the timeline."""
        return trial_events(store, run_id, scenario, trial)

    @app.get(f"{API_PREFIX}/compare", dependencies=read)
    def compare(base: str, head: str) -> dict[str, Any]:
        """The same comparison as `agentclearance compare base head`; `regressed` is true if head is worse."""
        return comparison(store, base, head)

    if keys is not None:
        write = require("write")

        @app.post(f"{API_PREFIX}/runs", status_code=201)
        # The dependency is a default value, not in Annotated: with postponed annotations FastAPI
        # would have to resolve the local name `write` from a string, and it can't.
        async def upload(request: Request, response: Response, key: Key = Depends(write)) -> dict:  # noqa: B008
            """Store a run uploaded by `agentclearance upload`. 201 stored, 200 already stored (same
            content), 409 the id is stored with different content."""
            body = await _read_body(request, MAX_BUNDLE_BYTES)
            try:
                data = json.loads(body)
            except ValueError as exc:
                raise ApiError(400, "invalid_json", "the body isn't JSON") from exc
            try:
                bundle = await run_in_threadpool(UploadBundle.model_validate, data)
            except ValidationError as exc:
                problems = "; ".join(
                    f"{'.'.join(str(p) for p in e['loc']) or 'bundle'}: {e['msg']}" for e in exc.errors()[:5]
                )
                raise ApiError(422, "invalid_bundle", problems) from exc
            try:
                status = await run_in_threadpool(store.put_run, bundle, key.key_id)  # type: ignore[attr-defined]
            except RunConflictError as exc:
                message = f"run {bundle.run_id!r} is already stored with different content"
                raise ApiError(409, "run_conflict", message) from exc
            if status == "unchanged":
                response.status_code = 200
            return {"run_id": bundle.run_id, "status": status, "content_level": bundle.content_level}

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
