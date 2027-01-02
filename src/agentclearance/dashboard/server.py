"""`agentclearance-server`: run and administer the hosted dashboard (pip install 'agentclearance[server]').

The database comes from the DATABASE_URL environment variable only, never from an option, so the
password doesn't end up in shell history or in the process list.

    agentclearance-server migrate                       create or update the tables
    agentclearance-server create-key ci-upload --scope write
    agentclearance-server create-key me --scope read
    agentclearance-server list-keys
    agentclearance-server revoke-key ci-upload
    agentclearance-server serve --host 0.0.0.0 --port $PORT
"""

from __future__ import annotations

import functools
import os
from typing import Annotated

import typer

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Run and administer the hosted AgentClearance dashboard. The database comes from DATABASE_URL.",
)


def _database_errors(command):
    """One clear line for a database problem, instead of a driver traceback."""

    @functools.wraps(command)
    def run(*args, **kwargs):
        from sqlalchemy.exc import OperationalError

        from agentclearance.dashboard.sql_store import SchemaError

        try:
            return command(*args, **kwargs)
        except SchemaError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
        except OperationalError as exc:
            # The driver's own first line names the problem (host, port, user), never the password.
            detail = str(exc.orig or exc).strip().splitlines()[0]
            typer.echo(f"error: can't use the database: {detail}", err=True)
            lowered = detail.lower()
            if "resolve host" in lowered or "name or service not known" in lowered:
                hint = "check the host in DATABASE_URL; a new Neon database can take a minute to be found"
            elif "password authentication failed" in lowered:
                hint = "check the user and password in DATABASE_URL"
            elif "timeout" in lowered or "timed out" in lowered:
                hint = "the database didn't answer; check the network, or that the database is running"
            else:
                hint = "check DATABASE_URL and that the database accepts connections"
            typer.echo(f"hint: {hint}", err=True)
            raise typer.Exit(2) from None

    return run


def _store():
    from agentclearance.dashboard.sql_store import SqlRunStore, make_engine

    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        typer.echo("error: set DATABASE_URL (for example the Neon connection string)", err=True)
        raise typer.Exit(2)
    return SqlRunStore(make_engine(url))


@app.command()
@_database_errors
def migrate() -> None:
    """Create the tables, or bring them up to date. Safe to run on every start."""
    from agentclearance.dashboard.sql_store import migrate as run_migrations

    version = run_migrations(_store().engine)
    typer.echo(f"database schema at version {version}")


@app.command("create-key")
@_database_errors
def create_key(
    name: Annotated[str, typer.Argument(help="A unique name, e.g. ci-upload or laptop.")],
    scope: Annotated[str, typer.Option(help="read: view runs. write: upload runs.")] = "read",
) -> None:
    """Create an API key. It's shown once: store it now (e.g. as a GitHub Actions secret)."""
    if scope not in ("read", "write"):
        typer.echo("error: --scope is read or write", err=True)
        raise typer.Exit(2)
    from sqlalchemy.exc import IntegrityError

    try:
        key = _store().create_key(name, scope)  # type: ignore[arg-type]
    except IntegrityError:
        typer.echo(f"error: a key named {name!r} already exists", err=True)
        raise typer.Exit(2) from None
    typer.echo(key)
    typer.echo(f"{scope} key {name!r} created. It won't be shown again.", err=True)


@app.command("revoke-key")
@_database_errors
def revoke_key(name: Annotated[str, typer.Argument(help="The key's name.")]) -> None:
    """Revoke a key: it stops working at once."""
    if not _store().revoke_key(name):
        typer.echo(f"error: no active key named {name!r}", err=True)
        raise typer.Exit(2)
    typer.echo(f"revoked {name!r}")


@app.command("list-keys")
@_database_errors
def list_keys() -> None:
    """Key names, scopes and dates; never the keys themselves."""
    for k in _store().list_keys():
        state = f"revoked {k['revoked_at']:%Y-%m-%d}" if k["revoked_at"] else "active"
        typer.echo(f"{k['name']:<24} {k['scope']:<6} created {k['created_at']:%Y-%m-%d}  {state}")


@app.command()
@_database_errors
def serve(
    host: Annotated[str, typer.Option(help="0.0.0.0 on a hosting service; default: this machine only.")] = (
        "127.0.0.1"
    ),
    port: Annotated[int, typer.Option(min=1, max=65535, envvar="PORT", help="Port (or $PORT).")] = 8765,
) -> None:
    """Serve the hosted dashboard: the web UI and the API, with API keys required."""
    import uvicorn

    from agentclearance.dashboard.api import create_app

    store = _store()
    store.check_schema()  # fail at start, not on the first request
    typer.echo(f"AgentClearance hosted dashboard on {host}:{port}")
    # proxy_headers: Render terminates TLS in front of the app.
    uvicorn.run(create_app(store, keys=store), host=host, port=port, log_level="info", proxy_headers=True)
