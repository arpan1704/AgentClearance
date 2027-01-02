"""Test fixture (G-43): an MCP server whose tool takes as long as it is told to."""

import time

from mcp.server.mcpserver import MCPServer

server = MCPServer("slow")


@server.tool()
def slow_tool(seconds: float) -> str:
    """Sleep, then answer."""
    time.sleep(seconds)
    return "done"


@server.tool()
def fast_tool() -> str:
    """Answer at once."""
    return "fast"


if __name__ == "__main__":
    server.run()
