"""The hosted dashboard's store: runs and API keys in a SQL database (Postgres on Neon; SQLite in tests).

Needs the optional extra: pip install 'agentclearance[server]'. Implements the same RunStore interface as
FileRunStore, so the read API and the web UI work unchanged, and adds what only a server needs:
storing uploaded runs and checking API keys.

A run is one row with its results and events as JSON documents (JSONB on Postgres). A run is about
30 KB and is always read whole, so normalising events into rows would add queries and gain nothing.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Table,
    Text,
    create_engine,
    func,
    insert,
    select,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from agentclearance.dashboard.bundle import SAFE_ID, UploadBundle
from agentclearance.dashboard.store import (
    EventsUnavailableError,
    RunConflictError,
    RunNotFoundError,
    RunPage,
    RunSummary,
    decode_cursor,
    encode_cursor,
    summarize,
)

SCHEMA_VERSION = 1
MIGRATE_HINT = "run `agentclearance-server migrate`"
Scope = Literal["read", "write"]

# BIGINT ids on Postgres; SQLite only auto-increments a column declared INTEGER PRIMARY KEY.
_Id = BigInteger().with_variant(Integer(), "sqlite")
# none_as_null: a run without an event log stores SQL NULL, not the JSON value null.
_Doc = JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql")

metadata = MetaData()

projects = Table(
    "projects",
    metadata,
    Column("project_id", _Id, primary_key=True, autoincrement=True),
    Column("name", Text, nullable=False, unique=True),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

api_keys = Table(
    "api_keys",
    metadata,
    Column("key_id", _Id, primary_key=True, autoincrement=True),
    Column("name", Text, nullable=False, unique=True),
    Column("scope", Text, CheckConstraint("scope IN ('read', 'write')", name="key_scope"), nullable=False),
    # sha256 of the key; the key itself is never stored
    Column("key_hash", Text, nullable=False, unique=True),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("revoked_at", DateTime(timezone=True)),
)

runs = Table(
    "runs",
    metadata,
    Column("run_id", Text, primary_key=True),
    Column("project_id", _Id, ForeignKey("projects.project_id"), nullable=False),
    # The ISO 8601 text the runner wrote. Pagination compares it as text, exactly as the file store
    # does, so a cursor means the same thing in both stores.
    Column("started_at", Text, nullable=False),
    Column("gate_verdict", Text, nullable=False),
    Column("content_level", Text, nullable=False),
    Column("summary", _Doc, nullable=False),  # the run-list row, so listing never loads documents
    Column("results", _Doc, nullable=False),
    Column("events", _Doc),  # NULL: the run had no event log
    Column("sha256", Text, nullable=False),
    Column("uploaded_by", _Id, ForeignKey("api_keys.key_id")),
    Column("uploaded_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)
Index("runs_started", runs.c.started_at.desc(), runs.c.run_id.desc())
Index("runs_project_started", runs.c.project_id, runs.c.started_at.desc(), runs.c.run_id.desc())

schema_version = Table(
    "schema_version",
    metadata,
    Column("version", Integer, primary_key=True),
    Column("applied_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)


class SchemaError(RuntimeError):
    """The database isn't migrated to the version this code expects."""


@dataclass(frozen=True)
class ApiKey:
    key_id: int
    name: str
    scope: Scope


def database_url(url: str) -> str:
    """Accept the URL as Neon and Render print it (postgres://, postgresql://); use the psycopg 3 driver."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url


def make_engine(url: str) -> Engine:
    # pool_pre_ping: Neon suspends idle compute and drops connections; test each one before use.
    return create_engine(database_url(url), pool_pre_ping=True, future=True)


def hash_key(key: str) -> str:
    # A plain hash is enough for a random 256-bit key: there's nothing to guess, unlike a password.
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def migrate(engine: Engine) -> int:
    """Create the tables if they don't exist and record the schema version. Safe to run on every start."""
    metadata.create_all(engine)
    with engine.begin() as conn:
        current = conn.execute(select(func.max(schema_version.c.version))).scalar()
        if current is None:
            conn.execute(insert(schema_version).values(version=SCHEMA_VERSION))
            current = SCHEMA_VERSION
        elif current > SCHEMA_VERSION:
            raise SchemaError(f"the database is at schema {current}; this version knows {SCHEMA_VERSION}")
    return current


class SqlRunStore:
    def __init__(self, engine: Engine):
        self.engine = engine

    def check_schema(self) -> None:
        with self.engine.connect() as conn:
            try:
                current = conn.execute(select(func.max(schema_version.c.version))).scalar()
            except Exception as exc:
                raise SchemaError(f"the database has no tables yet: {MIGRATE_HINT}") from exc
        if current != SCHEMA_VERSION:
            raise SchemaError(f"schema {current}, expected {SCHEMA_VERSION}: {MIGRATE_HINT}")

    # ------------------------------------------------------------------ reading (RunStore)

    def list_runs(self, project: str | None = None, limit: int = 50, cursor: str | None = None) -> RunPage:
        query = select(runs.c.summary).order_by(runs.c.started_at.desc(), runs.c.run_id.desc())
        if project is not None:
            query = query.join(projects).where(projects.c.name == project)
        if cursor is not None:
            started_at, run_id = decode_cursor(cursor)
            query = query.where(tuple_(runs.c.started_at, runs.c.run_id) < tuple_(started_at, run_id))
        with self.engine.connect() as conn:
            rows = conn.execute(query.limit(limit + 1)).scalars().all()
        page = [RunSummary.model_validate(row) for row in rows[:limit]]
        more = len(rows) > limit
        return RunPage(runs=page, next_cursor=encode_cursor(page[-1]) if more and page else None)

    def _row(self, run_id: str, *columns: Any) -> Any:
        if not SAFE_ID.fullmatch(run_id):
            raise RunNotFoundError(run_id)
        with self.engine.connect() as conn:
            row = conn.execute(select(*columns).where(runs.c.run_id == run_id)).first()
        if row is None:
            raise RunNotFoundError(run_id)
        return row

    def get_results(self, run_id: str) -> dict[str, Any]:
        row = self._row(run_id, runs.c.results, runs.c.content_level, runs.c.uploaded_at)
        results, level, uploaded_at = dict(row.results), row.content_level, row.uploaded_at
        # Tells the UI why the timeline has no text ("content omitted"); not part of the uploaded run.
        results["metadata"] = {
            **results.get("metadata", {}),
            "upload": {
                "content_level": level,
                "uploaded_at": uploaded_at.isoformat() if uploaded_at else None,
            },
        }
        return results

    def has_events(self, run_id: str) -> bool:
        (has,) = self._row(run_id, runs.c.events.is_not(None))
        return bool(has)

    def get_events(self, run_id: str) -> list[dict[str, Any]]:
        (events,) = self._row(run_id, runs.c.events)
        if events is None:
            raise EventsUnavailableError(run_id)
        return events

    # ------------------------------------------------------------------ writing

    def _project_id(self, conn: Any, name: str) -> int:
        found = conn.execute(select(projects.c.project_id).where(projects.c.name == name)).scalar()
        if found is not None:
            return found
        try:
            with conn.begin_nested():  # another upload may create the same project at the same moment
                created = insert(projects).values(name=name).returning(projects.c.project_id)
                return conn.execute(created).scalar_one()
        except IntegrityError:
            return conn.execute(select(projects.c.project_id).where(projects.c.name == name)).scalar_one()

    def put_run(self, bundle: UploadBundle, key_id: int | None = None) -> Literal["created", "unchanged"]:
        """Store an uploaded run. The same run again is a no-op, so a retry after a timeout is safe."""
        results, events = bundle.server_copy()
        summary = summarize(bundle.run_id, results)
        row = {
            "run_id": bundle.run_id,
            "started_at": bundle.started_at,
            "gate_verdict": summary.gate_verdict,
            "content_level": bundle.content_level,
            "summary": summary.model_dump(mode="json"),
            "results": results,
            "events": events,
            "sha256": bundle.sha256,
            "uploaded_by": key_id,
        }
        stored_sha = select(runs.c.sha256).where(runs.c.run_id == bundle.run_id)
        with self.engine.begin() as conn:
            existing = conn.execute(stored_sha).scalar()
            if existing is None:
                try:
                    with conn.begin_nested():
                        project_id = self._project_id(conn, bundle.project)
                        conn.execute(insert(runs).values(project_id=project_id, **row))
                    return "created"
                except IntegrityError:  # the same run uploaded twice at once: compare with the winner
                    existing = conn.execute(stored_sha).scalar()
                    if existing is None:
                        raise  # not a duplicate run: a real error
        if existing == bundle.sha256:
            return "unchanged"
        raise RunConflictError(bundle.run_id)

    # ------------------------------------------------------------------ API keys

    def create_key(self, name: str, scope: Scope) -> str:
        """A new key, returned once; only its hash is stored."""
        key = "acl_" + secrets.token_urlsafe(32)
        with self.engine.begin() as conn:
            conn.execute(insert(api_keys).values(name=name, scope=scope, key_hash=hash_key(key)))
        return key

    def check_key(self, key: str) -> ApiKey | None:
        if not key.startswith("acl_") or len(key) > 100:
            return None
        query = select(api_keys.c.key_id, api_keys.c.name, api_keys.c.scope).where(
            api_keys.c.key_hash == hash_key(key), api_keys.c.revoked_at.is_(None)
        )
        with self.engine.connect() as conn:
            row = conn.execute(query).first()
        return ApiKey(row.key_id, row.name, row.scope) if row else None

    def revoke_key(self, name: str) -> bool:
        with self.engine.begin() as conn:
            done = conn.execute(
                update(api_keys)
                .where(api_keys.c.name == name, api_keys.c.revoked_at.is_(None))
                .values(revoked_at=datetime.now(UTC))
            )
        return done.rowcount > 0

    def list_keys(self) -> list[dict[str, Any]]:
        query = select(api_keys.c.name, api_keys.c.scope, api_keys.c.created_at, api_keys.c.revoked_at)
        with self.engine.connect() as conn:
            return [dict(r._mapping) for r in conn.execute(query.order_by(api_keys.c.key_id))]
