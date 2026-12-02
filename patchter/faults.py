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


class FaultyLLMClient(LLMClient):
    """LLMClient subclass that fires a simulated 429 once, INSIDE the retry
    loop — so the client's own backoff/fallback policy handles it exactly like
    a real rate limit. (A wrapper that raises outside ``complete`` would bypass
    the retry logic entirely and prove nothing about recovery.)"""

    def __init__(self, *args, injector: FaultInjector, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._injector = injector

    @classmethod
    def from_settings(cls, settings, *, injector: FaultInjector, on_event=None) -> FaultyLLMClient:
        from patchter.config import Settings  # local import: avoids circulars

        assert isinstance(settings, Settings)
        providers = [settings.provider_spec(name) for name in settings.provider_chain()]
        return cls(
            providers,
            max_retries=settings.llm_max_retries,
            backoff_base=settings.llm_backoff_base_seconds,
            timeout_seconds=settings.llm_timeout_seconds,
            injector=injector,
            on_event=on_event,
        )

    def _call(self, provider, messages, *, attempt_number, purpose, want_json,
              temperature, max_tokens):
        if self._injector.name == "llm_429" and self._injector.should_fire():
            self._injector.mark_fired()
            raise LLMError(
                "simulated fault llm_429: rate limit exceeded",
                retryable=True,
                provider=provider.name,
            )
        return super()._call(
            provider,
            messages,
            attempt_number=attempt_number,
            purpose=purpose,
            want_json=want_json,
            temperature=temperature,
            max_tokens=max_tokens,
        )


def build_client(settings, injector: FaultInjector, on_event=None) -> LLMClient:
    """Pick the right client class for the requested fault profile."""
    if injector.enabled and injector.name == "llm_429":
        return FaultyLLMClient.from_settings(settings, injector=injector, on_event=on_event)
    return LLMClient.from_settings(settings, on_event=on_event)