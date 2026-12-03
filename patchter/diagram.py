"""On-demand Mermaid diagrams: `@patchter diagram`.

Generated only when explicitly requested — never forced on every PR (a diagram
on every review is noise; on demand it's a feature). The LLM is constrained to
emit a single ```mermaid fence; validation is intentionally shallow (the render
surfaces real syntax errors, and the client falls back to the raw fence).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

DIAGRAM_SYSTEM_PROMPT = """You are the reviewer of Patchter, an autonomous pull-request \
review agent. A reviewer asked for a Mermaid diagram of THIS pull request. Produce ONE \
diagram that best explains the change's flow or structure.

Output ONLY a JSON object:
{"diagram_type": "sequenceDiagram|flowchart TD|classDiagram|erDiagram", "mermaid": "<the \
mermaid source, no fences>"}

Rules:
- Mermaid syntax must be valid: no unescaped parentheses inside node labels, quoted labels
  when in doubt, `end` on every branch, no stray semilons.
- Prefer `flowchart TD` for module/data flow, `sequenceDiagram` for request flows.
- Keep it under 30 nodes; label edges with verbs.
- Base every node/edge on the actual diff. Do not invent components.
"""

MermaidBlock = re.compile(r"```(?:mermaid)?\s*(.*?)```", re.DOTALL)


@dataclass
class DiagramResult:
    mermaid: str = ""
    diagram_type: str = ""
    llm_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    error: str = ""


def generate_diagram(
    client: Any,
    *,
    pr: dict[str, Any],
    files: list[dict[str, Any]],
) -> DiagramResult:
    """Ask the LLM for one Mermaid diagram for this PR."""
    payload = {
        "pr": {k: pr.get(k) for k in ("title", "body", "head_ref", "base_ref")},
        "files": files[:12],
    }
    messages = [
        {"role": "system", "content": DIAGRAM_SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)[:60_000]},
    ]
    try:
        response = client.complete(messages, purpose="diagram")
    except Exception as exc:  # noqa: BLE001 - provider failure must become a readable reply, not a crash
        return DiagramResult(error=f"Patchter could not draw a diagram ({exc}).")
    mermaid = extract_mermaid(response.text)
    if not mermaid:
        return DiagramResult(error="Patchter could not extract a valid diagram. Try again.")
    diagram_type = "flowchart TD"
    try:
        parsed = json.loads(response.text)
        if isinstance(parsed, dict) and parsed.get("diagram_type"):
            diagram_type = str(parsed["diagram_type"])
    except (json.JSONDecodeError, ValueError):
        pass
    return DiagramResult(
        mermaid=mermaid,
        diagram_type=diagram_type,
        llm_calls=1,
        prompt_tokens=response.prompt_tokens,
        completion_tokens=response.completion_tokens,
    )


def extract_mermaid(text: str) -> str:
    """Pull mermaid source out of a fenced block or raw JSON response."""
    if not text:
        return ""
    fenced = MermaidBlock.search(text)
    if fenced:
        return fenced.group(1).strip()
    try:
        data = json.loads(text)
        if isinstance(data, dict) and data.get("mermaid"):
            return str(data["mermaid"]).strip()
    except (json.JSONDecodeError, ValueError):
        pass
    return ""