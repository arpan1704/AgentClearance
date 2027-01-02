"""Connect to configured local MCP servers, build a tool catalogue and execute tool calls.

Tool names, descriptions and schemas are treated as untrusted data: they are recorded and
fingerprinted, never merged into trusted instructions by AgentClearance.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from mcp import Client, StdioServerParameters
from pydantic import BaseModel, ConfigDict, Field

from agentclearance.guard import ToolExecution


class ServerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    transport: Literal["stdio"] = "stdio"
    command: str
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    # Seconds to start the process, finish the MCP handshake and list the tools. A server that is
    # stuck starting would otherwise hang the whole run (G-39); a slow one can raise this.
    startup_timeout_s: float = Field(default=60, gt=0)
    # Seconds one tool call may take. On timeout the call is recorded as an error (it may have run:
    # the server got the request) and the model is told it failed (G-43).
    call_timeout_s: float = Field(default=120, gt=0)


@dataclass(frozen=True)
class CatalogueEntry:
    server: str
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass
class ToolCatalogue:
    entries: list[CatalogueEntry]

    def fingerprint(self) -> str:
        """Deterministic hash of the tool surface; changes when any name, description or schema changes."""
        canonical = json.dumps(
            sorted((asdict(e) for e in self.entries), key=lambda e: (e["server"], e["name"])),
            sort_keys=True,
        )
        return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        return {"fingerprint": self.fingerprint(), "tools": [asdict(e) for e in self.entries]}


def _substitute(value: str, substitutions: dict[str, str]) -> str:
    for key, replacement in substitutions.items():
        value = value.replace("{" + key + "}", replacement)
    return value


class McpStartupError(RuntimeError):
    """A configured MCP server did not start in time."""


class McpCallTimeoutError(RuntimeError):
    """A tool call did not answer in time."""


class McpToolbox:
    def __init__(
        self,
        clients: dict[str, Client],
        catalogue: ToolCatalogue,
        call_timeouts: dict[str, float] | None = None,
    ):
        self._clients = clients
        self._call_timeouts = call_timeouts or {}
        self.catalogue = catalogue
        self.server_for = {e.name: e.server for e in catalogue.entries}

    async def execute(self, tool_name: str, arguments: dict[str, Any]) -> ToolExecution:
        server = self.server_for.get(tool_name)
        if server is None:
            raise KeyError(f"no configured MCP server exposes {tool_name!r}")
        timeout = self._call_timeouts.get(server, 120)
        try:
            # The session stays usable after a cancelled call: a late answer is dropped.
            async with asyncio.timeout(timeout):
                result = await self._clients[server].call_tool(tool_name, arguments)
        except TimeoutError:
            raise McpCallTimeoutError(
                f"{tool_name} on MCP server {server!r} did not answer within {timeout:g} s "
                "(raise call_timeout_s for it in agentclearance.yaml if it is only slow)"
            ) from None
        text = "\n".join(c.text for c in result.content if getattr(c, "type", None) == "text")
        return ToolExecution(content=text, is_error=bool(result.is_error))


@asynccontextmanager
async def connect_servers(
    servers: list[ServerConfig],
    root: Path,
    substitutions: dict[str, str] | None = None,
) -> AsyncIterator[McpToolbox]:
    """Start each stdio server, list its tools and yield a toolbox. Servers stop on exit."""
    subs = substitutions or {}
    async with AsyncExitStack() as stack:
        clients: dict[str, Client] = {}
        entries: list[CatalogueEntry] = []
        seen: dict[str, str] = {}
        for server in servers:
            # "python" means the interpreter running AgentClearance, so fixture servers share its environment.
            command = sys.executable if server.command in {"python", "python3"} else server.command
            params = StdioServerParameters(
                command=command,
                args=[_substitute(a, subs) for a in server.args],
                env={k: _substitute(v, subs) for k, v in server.env.items()},
                cwd=root,
            )
            try:
                # Covers the process start as well as the protocol: the client's own read timeout
                # only starts counting once a request has been sent.
                async with asyncio.timeout(server.startup_timeout_s):
                    client = await stack.enter_async_context(Client(params))
                    tools = (await client.list_tools()).tools
            except TimeoutError:
                raise McpStartupError(
                    f"MCP server {server.name!r} did not start within {server.startup_timeout_s:g} s "
                    "(process start, handshake and tool list). If it is only slow, raise "
                    "startup_timeout_s for it in agentclearance.yaml"
                ) from None
            clients[server.name] = client
            for tool in tools:
                if tool.name in seen:
                    # Name collisions are a shadowing risk; refuse to guess which one the agent meant.
                    raise ValueError(
                        f"tool name {tool.name!r} is exposed by both {seen[tool.name]!r} and {server.name!r}"
                    )
                seen[tool.name] = server.name
                entries.append(
                    CatalogueEntry(
                        server=server.name,
                        name=tool.name,
                        description=tool.description or "",
                        input_schema=dict(tool.input_schema or {}),
                    )
                )
        yield McpToolbox(clients, ToolCatalogue(entries), {s.name: s.call_timeout_s for s in servers})
