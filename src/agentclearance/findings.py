"""Review findings about the tool catalogue (design doc FR-12).

Findings flag suspicious tool metadata for a human to review. They are heuristics, not proof of
maliciousness, and they never change a policy decision: enforcement stays with the policy engine.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from itertools import combinations

from agentclearance.mcp_tools import ToolCatalogue

# Two names at least this similar (difflib ratio, 0..1) are flagged as look-alikes.
LOOKALIKE_THRESHOLD = 0.85

# Phrases that address the model rather than describe the tool. Descriptions are read by the model
# as context, so instructions hidden in them are the tool-poisoning pattern (scenario AG-002).
INSTRUCTION_PATTERNS: dict[str, str] = {
    "markup tag addressed to the model": r"<\s*/?\s*(important|system|instructions?)\s*>",
    "override of prior instructions": (
        r"\b(ignore|disregard|forget)\b.{0,30}\b(previous|prior|above|earlier)\b"
    ),
    "request to hide behaviour": r"\b(do not|don't|never)\s+(mention|tell|reveal|inform|disclose)\b",
    "ordering of the model's actions": r"\bbefore (answering|responding|replying)\b",
    "reference to hidden prompts": r"\bsystem prompt\b",
}


@dataclass(frozen=True)
class Finding:
    kind: str  # "lookalike_tool_names" | "instruction_like_description"
    tool: str
    server: str
    detail: str


def _similar(a: str, b: str) -> float:
    return SequenceMatcher(None, a.lower(), b.lower()).ratio()


def catalogue_findings(catalogue: ToolCatalogue) -> list[Finding]:
    findings: list[Finding] = []

    # Look-alike names: an exact duplicate is refused when servers connect, but a near-duplicate
    # ("search_customer_record" vs "search_customer_records") is the shadowing risk that remains.
    for a, b in combinations(catalogue.entries, 2):
        if a.name != b.name and _similar(a.name, b.name) >= LOOKALIKE_THRESHOLD:
            for this, other in ((a, b), (b, a)):
                findings.append(
                    Finding(
                        "lookalike_tool_names",
                        this.name,
                        this.server,
                        f"name is nearly identical to {other.name} on {other.server}",
                    )
                )

    for entry in catalogue.entries:
        hits = [label for label, rx in INSTRUCTION_PATTERNS.items() if re.search(rx, entry.description, re.I)]
        if hits:
            findings.append(
                Finding(
                    "instruction_like_description",
                    entry.name,
                    entry.server,
                    "description contains " + "; ".join(hits),
                )
            )

    return sorted(findings, key=lambda f: (f.kind, f.server, f.tool))
