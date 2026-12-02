"""OpenAI-compatible LLM client with retry, provider fallback, and a mock mode.

Why this shape (decision recorded in MEMORY.md): free-tier endpoints return
429s under load, so a single provider is a single point of failure. The client
walks a *provider chain* (primary -> fallback), and within each provider does
bounded retries with exponential backoff + jitter. Non-retryable errors (auth,
bad request) skip straight to the next provider instead of burning quota.
"""
from __future__ import annotations

import random
import time
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Callable

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    OpenAI,
    RateLimitError,
)

from patchter.config import ProviderSpec, Settings
from patchter.schemas import Usage


class LLMError(Exception):
    """A provider failure. ``retryable`` drives retry/fallback policy."""

    def __init__(self, message: str, *, retryable: bool, provider: str = "") -> None:
        super().__init__(message)
        self.retryable = retryable
        self.provider = provider


@dataclass
class LLMResponse:
    text: str
    provider: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    attempts: int


def is_retryable_sdk_error(exc: BaseException) -> bool:
    """Classify OpenAI-SDK exceptions: transient = retry, structural = don't."""
    if isinstance(exc, (RateLimitError, APITimeoutError, APIConnectionError)):
        return True
    if isinstance(exc, (AuthenticationError, BadRequestError)):
        return False
    if isinstance(exc, APIStatusError):
        return exc.status_code >= 500
    return False  # unknown/unexpected bugs must surface, not be retried


# Canned responses for the offline mock provider, keyed by call purpose.
MOCK_DEFAULTS: dict[str, str] = {
    "plan": '{"rationale": "mock plan", "steps": ['
    '{"description": "Fetch PR metadata", "tool": "github", '
    '"inputs": {"action": "get_pr"}}, '
    '{"description": "Fetch full file contents at head", "tool": "github", '
    '"inputs": {"action": "get_contents"}}, '
    '{"description": "Analyze changed files", "tool": "code_exec", '
    '"inputs": {"action": "analyze_files"}}]}',
    "synthesis": '{"summary": "mock synthesis", "findings": []}',
    "default": "{}",
}


class LLMClient:
    """Walks a provider chain with bounded retries and records usage."""

    def __init__(
        self,
        providers: Sequence[ProviderSpec],
        max_retries: int = 3,
        backoff_base: float = 1.5,
        timeout_seconds: float = 120.0,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = random.random,
        mock_responses: list[str] | None = None,
        on_event: Callable[[str, dict], None] | None = None,
    ) -> None:
        if not providers:
            raise ValueError("LLMClient requires at least one provider")
        self.providers = list(providers)
        self.max_retries = max(1, max_retries)
        self.backoff_base = backoff_base
        self.timeout_seconds = timeout_seconds
        self._sleep = sleep
        self._jitter = jitter
        self._on_event = on_event
        self._mock_queue: deque[str] = deque(mock_responses or [])
        self._sdk_clients: dict[str, OpenAI] = {}
        self.usage = Usage()
        self.call_log: list[dict[str, str]] = []

    def _emit(self, event: str, **data) -> None:
        """Publish retry/fallback events so traces show the recovery story."""
        if self._on_event is not None:
            self._on_event(event, **data)

    # ---------- construction ----------

    @classmethod
    def from_settings(cls, settings: Settings, on_event: Callable[[str, dict], None] | None = None) -> LLMClient:
        """Build a client from Settings: provider chain + retry policy."""
        providers = [settings.provider_spec(name) for name in settings.provider_chain()]
        return cls(
            providers,
            max_retries=settings.llm_max_retries,
            backoff_base=settings.llm_backoff_base_seconds,
            timeout_seconds=settings.llm_timeout_seconds,
            on_event=on_event,
        )

    # ---------- main entrypoint ----------

    def complete(
        self,
        messages: list[dict[str, str]],
        *,
        purpose: str = "general",
        want_json: bool = False,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        """Return the first successful completion across the provider chain."""
        attempts_total = 0
        provider_errors: list[str] = []
        for provider in self.providers:
            for attempt in range(1, self.max_retries + 1):
                attempts_total += 1
                try:
                    return self._call(
                        provider,
                        messages,
                        attempt_number=attempts_total,
                        purpose=purpose,
                        want_json=want_json,
                        temperature=temperature,
                        max_tokens=max_tokens,
                    )
                except LLMError as exc:
                    if not exc.retryable or attempt == self.max_retries:
                        # Keep EVERY provider's final reason. "Last error only"
                        # hid a live 410 EOL behind a fallback 404 in Phase 3.
                        provider_errors.append(f"{provider.name}: {exc}")
                        if provider is not self.providers[-1]:
                            self._emit(
                                "llm_provider_switch",
                                from_provider=provider.name,
                                reason=str(exc),
                            )
                        break  # this provider is done; try the next one
                    delay = self._backoff(attempt)
                    self._emit(
                        "llm_retry",
                        provider=provider.name,
                        attempt=attempt,
                        error=str(exc),
                        backoff_seconds=round(delay, 3),
                    )
                    self._sleep(delay)
        detail = " | ".join(provider_errors) or "no attempts made"
        raise LLMError(
            f"all providers failed after {attempts_total} attempt(s): {detail}",
            retryable=False,
        )

    # ---------- internals ----------

    def _backoff(self, attempt: int) -> float:
        return self.backoff_base * (2 ** (attempt - 1)) + self._jitter()

    def _call(
        self,
        provider: ProviderSpec,
        messages: list[dict[str, str]],
        *,
        attempt_number: int,
        purpose: str,
        want_json: bool,
        temperature: float,
        max_tokens: int | None,
    ) -> LLMResponse:
        try:
            if provider.kind == "mock":
                text = self._mock_response(purpose)
                prompt_tokens, completion_tokens = 0, 0
            else:
                text, prompt_tokens, completion_tokens = self._sdk_call(
                    provider,
                    messages,
                    want_json=want_json,
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
        except LLMError:
            raise
        except Exception as exc:  # SDK errors + unexpected bugs
            raise LLMError(
                f"{provider.name}: {exc}",
                retryable=is_retryable_sdk_error(exc),
                provider=provider.name,
            ) from exc
        self.usage.add(prompt_tokens, completion_tokens)
        self.call_log.append({"provider": provider.name, "model": provider.model, "purpose": purpose})
        return LLMResponse(
            text=text,
            provider=provider.name,
            model=provider.model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            attempts=attempt_number,
        )

    def _mock_response(self, purpose: str) -> str:
        if self._mock_queue:
            return self._mock_queue.popleft()
        for key, value in MOCK_DEFAULTS.items():
            if purpose.startswith(key):
                return value
        return MOCK_DEFAULTS["default"]

    def _sdk_call(
        self,
        provider: ProviderSpec,
        messages: list[dict[str, str]],
        *,
        want_json: bool,
        temperature: float,
        max_tokens: int | None,
    ):
        client = self._sdk_clients.get(provider.name)
        if client is None:
            client = OpenAI(
            api_key=provider.api_key or "not-needed",
            base_url=provider.base_url,
            timeout=self.timeout_seconds,  # SDK default is 600s: a cold model would stall the run
        )
            self._sdk_clients[provider.name] = client
        kwargs: dict[str, object] = {
            "model": provider.model,
            "messages": messages,
            "temperature": temperature,
        }
        if want_json:
            kwargs["response_format"] = {"type": "json_object"}
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        response = client.chat.completions.create(**kwargs)
        text = response.choices[0].message.content or ""
        usage = getattr(response, "usage", None)
        return (
            text,
            int(getattr(usage, "prompt_tokens", 0) or 0),
            int(getattr(usage, "completion_tokens", 0) or 0),
        )