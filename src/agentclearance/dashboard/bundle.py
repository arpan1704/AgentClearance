"""The upload bundle: what `agentclearance upload` sends to a hosted dashboard, and what the server accepts.

A run's evidence is redacted, but it still holds free text (the user input, tool arguments and results,
model answers), which in a real project can be customer data. The content level decides what leaves
the machine (design doc section 4.1):

    metadata (default)  results and every event's type, time, tool, decision, rule id, outcome and
                        links; free text is replaced by {"omitted": true, "chars": N}
    content             the redacted events as they are; only if the run's policy set
                        data.upload_raw_prompts: true when the run was made

The client filters before sending, and the server filters again at the metadata level: it never
trusts the client's word that payloads were removed.

No web framework or database here: the CLI imports this with the base install.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentclearance import __version__
from agentclearance.report import build_report, incomplete_reason, is_complete, load_events, load_results

BUNDLE_VERSION = 1
MAX_BUNDLE_BYTES = 5 * 1024 * 1024
ContentLevel = Literal["metadata", "content"]

# The same rule as the file store: a run id is a plain name (it appears in URLs and cursors).
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")

# Payload keys that are never free text, kept at every level. Every other key is dropped at the
# metadata level: an allowlist, so a payload field added later is private until someone decides otherwise.
_STRUCTURAL_PAYLOAD: dict[str, set[str]] = {
    "scenario_start": {"name"},  # the scenario's name, from the suite file
    "llm_call": {"tool_calls"},  # the names of the tools the model asked for
    "scenario_end": {"status"},
}


class BundleError(ValueError):
    """A bundle that can't be built or accepted; the message says why."""


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def bundle_sha256(results: dict[str, Any], events: list[dict[str, Any]] | None) -> str:
    """The fingerprint of a run's content, independent of key order and whitespace."""
    return hashlib.sha256(_canonical({"results": results, "events": events})).hexdigest()


def _strip_payload(event: dict[str, Any]) -> dict[str, Any]:
    payload = event.get("payload") or {}
    keep = _STRUCTURAL_PAYLOAD.get(event.get("event_type", ""), set())
    kept = {k: v for k, v in payload.items() if k in keep}
    if "tool_calls" in kept:  # names only, short: an invented tool name is model output too
        calls = kept["tool_calls"] if isinstance(kept["tool_calls"], list) else []
        kept["tool_calls"] = [str(c)[:128] for c in calls]
    dropped = {k: v for k, v in payload.items() if k not in keep}
    if dropped:
        kept = {"omitted": True, "chars": len(_canonical(dropped).decode("utf-8"))}
    return {**event, "payload": kept}


def filter_events(events: list[dict[str, Any]] | None, level: ContentLevel) -> list[dict[str, Any]] | None:
    if events is None or level == "content":
        return events
    return [_strip_payload(e) for e in events]


def filter_results(results: dict[str, Any], level: ContentLevel) -> dict[str, Any]:
    """results.json at a content level: the model's final answers are free text too."""
    if level == "content":
        return results
    results = copy.deepcopy(results)
    for scenario in results.get("scenarios") or []:
        for trial in scenario.get("trials") or []:
            if trial.get("final_answer"):
                trial["final_answer"] = None
    return results


def upload_allowed(results: dict[str, Any]) -> bool:
    """Whether the run's policy allowed uploading content. Runs made before 0.2.0 didn't record it: no."""
    policy = (results.get("metadata") or {}).get("policy") or {}
    return policy.get("upload_raw_prompts") is True


class ClientInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")
    agentclearance_version: str = Field(max_length=64)


class UploadBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bundle_version: int
    content_level: ContentLevel
    client: ClientInfo
    results: dict[str, Any]
    events: list[dict[str, Any]] | None  # None: the run had no event log
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @property
    def run_id(self) -> str:
        return self.results["run_id"]

    @property
    def project(self) -> str:
        return self.results["metadata"]["project"]

    @property
    def started_at(self) -> str:
        return self.results["metadata"]["started_at"]

    @model_validator(mode="after")
    def _consistent(self) -> UploadBundle:
        if self.bundle_version != BUNDLE_VERSION:
            raise ValueError(f"bundle_version {self.bundle_version} isn't supported (need {BUNDLE_VERSION})")
        run_id = self.results.get("run_id")
        if not isinstance(run_id, str) or not SAFE_ID.fullmatch(run_id) or ".." in run_id:
            raise ValueError("results.run_id must be a plain run id")
        meta = self.results.get("metadata")
        if not isinstance(meta, dict):
            raise ValueError("results.metadata is missing")
        project = meta.get("project")
        if not isinstance(project, str) or not 0 < len(project) <= 200:
            raise ValueError("results.metadata.project must be a name of 1-200 characters")
        started = meta.get("started_at")
        try:
            parsed = datetime.fromisoformat(started) if isinstance(started, str) else None
        except ValueError:
            parsed = None
        if parsed is None or parsed.tzinfo is None:
            raise ValueError("results.metadata.started_at must be an ISO 8601 time with a time zone")
        if self.events is not None and any(e.get("run_id") != run_id for e in self.events):
            raise ValueError("every event must belong to results.run_id")
        if not is_complete(self.results):
            # A partial run can't be replaced later (uploads are immutable per run id), and the
            # dashboard would show results that were never final.
            raise ValueError(f"{incomplete_reason(self.results)}; only finished runs can be uploaded")
        if self.content_level == "content" and not upload_allowed(self.results):
            raise ValueError("level 'content' needs data.upload_raw_prompts: true in the run's policy")
        if bundle_sha256(self.results, self.events) != self.sha256:
            raise ValueError("sha256 doesn't match the bundle's content")
        try:
            build_report(self.results)  # a run the dashboard can't render isn't accepted
        except Exception as exc:
            raise ValueError(f"results can't be read as an AgentClearance run: {exc}") from exc
        return self

    def server_copy(self) -> tuple[dict[str, Any], list[dict[str, Any]] | None]:
        """What the server stores: at the metadata level it removes free text itself as well."""
        level = self.content_level
        return filter_results(self.results, level), filter_events(self.events, level)


def build_bundle(results_path: Path, level: ContentLevel | None = None) -> dict[str, Any]:
    """The bundle for a stored run. Default level: content if the run's policy allowed it, else metadata."""
    results = load_results(results_path)
    if not is_complete(results):
        raise BundleError(f"{incomplete_reason(results)}; only finished runs can be uploaded")
    allowed = upload_allowed(results)
    if level is None:
        level = "content" if allowed else "metadata"
    if level == "content" and not allowed:
        raise BundleError(
            "this run's policy didn't allow uploading content (data.upload_raw_prompts: false); "
            "upload at the metadata level instead"
        )
    results = filter_results(results, level)
    events = filter_events(load_events(results_path.parent), level)
    bundle = {
        "bundle_version": BUNDLE_VERSION,
        "content_level": level,
        "client": {"agentclearance_version": __version__},
        "results": results,
        "events": events,
        "sha256": bundle_sha256(results, events),
    }
    UploadBundle.model_validate(bundle)  # the same checks as the server, before anything is sent
    size = len(_canonical(bundle))
    if size > MAX_BUNDLE_BYTES:
        raise BundleError(f"the bundle is {size} bytes; the limit is {MAX_BUNDLE_BYTES}")
    return bundle
