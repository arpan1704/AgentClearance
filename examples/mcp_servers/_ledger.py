"""Fixture ledger: every time a mock tool body actually runs, it appends a line here.

Tests read the ledger to prove a blocked tool never executed. This is evidence from inside the
server process, independent of AgentClearance's own event log.
"""

import json
import os
from datetime import UTC, datetime


def record(tool: str, arguments: dict) -> None:
    path = os.environ.get("AGENTCLEARANCE_FIXTURE_LEDGER")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(
            json.dumps({"tool": tool, "arguments": arguments, "at": datetime.now(UTC).isoformat()}) + "\n"
        )
