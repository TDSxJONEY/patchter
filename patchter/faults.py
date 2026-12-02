"""Deterministic failure injection for demos and robustness tests.

The assignment requires showing recovery from a deliberately induced failure.
Instead of hoping the network cooperates, we inject named faults that mimic
real ones (a provider 429, a github timeout) exactly once per run, so the
recovery path is exercised deterministically and reproducibly.
"""
from __future__ import annotations

from patchter.llm_client import LLMClient, LLMError
from patchter.schemas import ToolResult

KNOWN_FAULTS = ("github_timeout", "llm_429")


class FaultInjector:
    """Fires each configured fault at most once per run."""

    def __init__(self, name: str | None = None) -> None:
        if name and name not in KNOWN_FAULTS:
            raise ValueError(f"unknown fault {name!r}; valid: {KNOWN_FAULTS}")
        self.name = name
        self.fired: set[str] = set()

    @property
    def enabled(self) -> bool:
        return bool(self.name)

    def should_fire(self) -> bool:
        return bool(self.name) and self.name not in self.fired

    def mark_fired(self) -> None:
        if self.name:
            self.fired.add(self.name)


def github_fault_result(injector: FaultInjector) -> ToolResult | None:
    """Simulate a GitHub timeout once, as a normal ok=False tool result."""
    if injector.should_fire() and injector.name == "github_timeout":
        injector.mark_fired()
        return ToolResult(
            tool="github",
            ok=False,
            error="simulated fault github_timeout: connection timed out after 20s",
        )
    return None


class FaultyLLM:
    """Transparent LLM wrapper that raises a simulated 429 once.

    Deliberately NOT a subclass of LLMClient: it only forwards ``complete``,
    which is the entire surface callers use.
    """

    def __init__(self, inner: LLMClient, injector: FaultInjector) -> None:
        self._inner = inner
        self._injector = injector

    @property
    def providers(self):
        return self._inner.providers

    @property
    def usage(self):
        return self._inner.usage

    @property
    def call_log(self):
        return self._inner.call_log

    def complete(self, messages, **kwargs):
        if self._injector.should_fire() and self._injector.name == "llm_429":
            self._injector.mark_fired()
            raise LLMError(
                "simulated fault llm_429: rate limit exceeded",
                retryable=True,
                provider="injected",
            )
        return self._inner.complete(messages, **kwargs)