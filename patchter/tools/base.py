"""Tool contract: every tool the planner can invoke implements this."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from patchter.schemas import ToolResult


class Tool(ABC):
    """A capability the agent can plan around.

    ``run`` always returns a ToolResult instead of raising for *expected*
    failures (404, timeouts, bad input) — the executor decides retries. Only
    programming errors are allowed to escape.
    """

    name: str = ""
    description: str = ""

    @abstractmethod
    def run(self, **inputs: Any) -> ToolResult:
        """Execute the tool with keyword inputs."""

    def spec(self) -> dict[str, Any]:
        """Planner-facing description: what it does and what it accepts."""
        return {"name": self.name, "description": self.description}

    @staticmethod
    def require(inputs: dict[str, Any], *keys: str) -> None:
        """Raise a clear ValueError when planned inputs are missing keys."""
        missing = [key for key in keys if not inputs.get(key)]
        if missing:
            raise ValueError(f"missing required inputs: {', '.join(missing)}")