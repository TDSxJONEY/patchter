"""Tool registry: the capabilities the planner is allowed to invoke.

The registry is the single place that decides which tools exist — the planner
prompt and the executor both read from it, so adding a capability means adding
one entry here.
"""
from __future__ import annotations

from patchter.config import Settings
from patchter.tools.base import Tool
from patchter.tools.code_exec import CodeExecTool
from patchter.tools.github import DEFAULT_DENY_GLOBS, GitHubTool


def build_registry(settings: Settings) -> dict[str, Tool]:
    """Instantiate the toolset for a run.

    Adding a capability = one new entry here + the tool module; the planner
    prompt is generated from this registry, so it stays in sync automatically.
    The denylist is the union of the built-in globs, the repo's deny_extra,
    and ignorePaths — union so a repo can only ever review LESS, never more.
    """
    deny_globs = tuple(DEFAULT_DENY_GLOBS) + tuple(settings.deny_extra) + tuple(settings.ignore_paths)
    return {
        "github": GitHubTool(
            token=settings.github_token,
            deny_globs=deny_globs,
        ),
        "code_exec": CodeExecTool(),
    }