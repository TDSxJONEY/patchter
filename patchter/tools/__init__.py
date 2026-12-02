"""Tool registry: the capabilities the planner is allowed to invoke.

The registry is the single place that decides which tools exist — the planner
prompt and the executor both read from it, so adding a capability means adding
one entry here.
"""
from __future__ import annotations

from patchter.config import Settings
from patchter.tools.base import Tool
from patchter.tools.github import GitHubTool


def build_registry(settings: Settings) -> dict[str, Tool]:
    """Instantiate the toolset for a run."""
    return {
        "github": GitHubTool(token=settings.github_token),
    }