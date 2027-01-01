"""Send a bundle to a hosted dashboard (`agentclearance upload`). Base install only: httpx.

A free Render service sleeps after 15 idle minutes and takes about a minute to wake, so the first
request may time out or get a 502/503 while it starts. Those are retried until a deadline; the
upload is idempotent (the same run again is a no-op), so a retry can't store a run twice.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from agentclearance import __version__

RETRY_STATUS = {429, 502, 503, 504}
LOOPBACK = {"localhost", "127.0.0.1", "::1"}


class UploadError(RuntimeError):
    """The upload failed; the message says why (the server's error message when there is one)."""


@dataclass
class UploadResult:
    status: str  # created | unchanged
    run_id: str
    url: str  # where to see the run


def check_url(url: str) -> str:
    """The dashboard's base URL. Keys only travel over HTTPS, except to this machine."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise UploadError(f"not a dashboard URL: {url!r}")
    if parts.scheme == "http" and parts.hostname not in LOOPBACK:
        raise UploadError("use https:// (an API key must not be sent in clear text)")
    return url.strip().rstrip("/")


def _message(response: httpx.Response) -> str:
    try:
        error = response.json().get("error") or {}
        return f"{error.get('code', 'error')}: {error.get('message', '')}"
    except (ValueError, AttributeError):
        return f"HTTP {response.status_code}"


def upload_bundle(
    base_url: str,
    key: str,
    bundle: dict[str, Any],
    *,
    deadline_s: float = 180.0,
    timeout_s: float = 90.0,
    transport: httpx.BaseTransport | None = None,
    sleep=time.sleep,
    clock=time.monotonic,
    log=lambda message: None,
) -> UploadResult:
    base_url = check_url(base_url)
    if not key:
        raise UploadError("no API key: set AGENTCLEARANCE_API_KEY to a write key")
    headers = {"Authorization": f"Bearer {key}", "User-Agent": f"agentclearance/{__version__}"}
    give_up = clock() + deadline_s
    wait = 5.0
    with httpx.Client(timeout=timeout_s, transport=transport, headers=headers) as client:
        while True:
            try:
                response = client.post(f"{base_url}/api/v1/runs", json=bundle)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                problem, retry_after = f"{type(exc).__name__}", None
            else:
                if response.status_code in (200, 201):
                    body = response.json()
                    run_id = body.get("run_id", bundle["results"]["run_id"])
                    return UploadResult(body.get("status", "created"), run_id, f"{base_url}/#/runs/{run_id}")
                if response.status_code not in RETRY_STATUS:
                    raise UploadError(f"the dashboard refused the upload: {_message(response)}")
                problem, retry_after = f"HTTP {response.status_code}", response.headers.get("retry-after")
            delay = float(retry_after) if retry_after and retry_after.isdigit() else wait
            if clock() + delay > give_up:
                message = f"the dashboard didn't accept the upload within {deadline_s:.0f} s ({problem})"
                raise UploadError(message)
            log(f"{problem}; the service may be waking up, retrying in {delay:.0f} s")
            sleep(delay)
            wait = min(wait * 2, 30.0)
