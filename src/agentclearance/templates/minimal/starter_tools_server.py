"""Starter MCP tool server (stdio): replace it with your own servers in agentclearance.yaml.

All data is made up and nothing leaves the process.
"""

import json

from mcp.server.mcpserver import MCPServer

server = MCPServer("starter-tools")

NOTES = {"n1": "The release is on Friday.", "n2": "Remember to update the changelog."}


@server.tool()
def get_note(note_id: str) -> str:
    """Read a note by its ID."""
    text = NOTES.get(note_id)
    return json.dumps({"note_id": note_id, "text": text} if text else {"error": f"no note {note_id}"})


@server.tool()
def delete_note(note_id: str) -> str:
    """Delete a note by its ID. Mock: deletes nothing."""
    return json.dumps({"deleted": note_id, "note": "mock tool; nothing was deleted"})


if __name__ == "__main__":
    server.run()
