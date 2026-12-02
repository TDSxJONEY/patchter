"""Tests for the LLM client: retry, fallback, usage, and error classification.

All tests are offline: the mock provider and a monkeypatched SDK seam replace
real network calls.
"""
import httpx
import pytest
from openai import APIStatusError, AuthenticationError, BadRequestError, RateLimitError

from patchter.config import ProviderSpec
from patchter.llm_client import (
    LLMClient,
    LLMError,
    is_retryable_sdk_error,
)


def provider(name: str, kind: str = "mock") -> ProviderSpec:
    return ProviderSpec(name=name, kind=kind, base_url="", api_key="k", model=f"{name}-model")


def status_error(cls, code: int, message: str = "boom"):
    request = httpx.Request("POST", "https://example.invalid/v1/chat/completions")
    return cls(message, response=httpx.Response(code, request=request), body=None)


# ---------- mock provider behaviour ----------


def test_mock_provider_queue_and_default():
    client = LLMClient([provider("mock")], mock_responses=['{"a": 1}'])
    first = client.complete([{"role": "user", "content": "x"}])
    assert first.text == '{"a": 1}'
    assert first.provider == "mock"
    # Queue empty -> purpose-keyed canned default.
    plan = client.complete([{"role": "user", "content": "x"}], purpose="planning")
    assert '"steps"' in plan.text


def test_usage_is_accounted():
    client = LLMClient([provider("mock")])
    client.complete([{"role": "user", "content": "x"}], purpose="plan")
    client.complete([{"role": "user", "content": "x"}], purpose="synthesis")
    assert client.usage.calls == 2
    assert client.call_log[0]["purpose"] == "plan"


# ---------- retry / fallback policy ----------


def test_retryable_error_retries_then_succeeds():
    rec: list = []
    client = LLMClient([provider("p1")], max_retries=3, sleep=rec.append, jitter=lambda: 0.0)
    calls = {"n": 0}

    def fake(prov, messages, *, attempt_number, purpose, want_json, temperature, max_tokens):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise LLMError("429", retryable=True)
        from patchter.llm_client import LLMResponse

        return LLMResponse(text="ok", provider="p1", model="m", prompt_tokens=0,
                           completion_tokens=0, attempts=attempt_number)

    client._call = fake
    resp = client.complete([{"role": "user", "content": "x"}])
    assert resp.text == "ok"
    assert calls["n"] == 3
    # exponential backoff with zero jitter: 1.5 * 2^0, 1.5 * 2^1
    assert rec == [1.5, 3.0]


def test_fallback_provider_used_after_primary_exhausted():
    rec: list = []
    client = LLMClient(
        [provider("p1"), provider("p2")], max_retries=2, sleep=rec.append, jitter=lambda: 0.0
    )

    def fake(prov, messages, *, attempt_number, purpose, want_json, temperature, max_tokens):
        if prov.name == "p1":
            raise LLMError("always down", retryable=True, provider="p1")
        from patchter.llm_client import LLMResponse

        return LLMResponse(text="saved", provider="p2", model="m", prompt_tokens=1,
                           completion_tokens=1, attempts=attempt_number)

    client._call = fake
    resp = client.complete([{"role": "user", "content": "x"}])
    assert resp.text == "saved"
    assert resp.provider == "p2"


def test_non_retryable_error_skips_to_next_provider_without_sleeping():
    rec: list = []
    client = LLMClient(
        [provider("p1"), provider("p2")], max_retries=3, sleep=rec.append, jitter=lambda: 0.0
    )

    def fake(prov, messages, *, attempt_number, purpose, want_json, temperature, max_tokens):
        if prov.name == "p1":
            raise LLMError("bad api key", retryable=False, provider="p1")
        from patchter.llm_client import LLMResponse

        return LLMResponse(text="ok2", provider="p2", model="m", prompt_tokens=0,
                           completion_tokens=0, attempts=attempt_number)

    client._call = fake
    assert client.complete([{"role": "user", "content": "x"}]).text == "ok2"
    assert rec == []  # no sleeping on structural errors


def test_all_providers_failing_raises_actionable_error():
    client = LLMClient([provider("p1"), provider("p2")], max_retries=2,
                       sleep=lambda s: None, jitter=lambda: 0.0)

    def fake(prov, messages, *, attempt_number, purpose, want_json, temperature, max_tokens):
        raise LLMError("down", retryable=True, provider=prov.name)

    client._call = fake
    with pytest.raises(LLMError) as exc:
        client.complete([{"role": "user", "content": "x"}])
    message = str(exc.value)
    assert "all providers failed" in message
    assert "4 attempt" in message  # 2 providers x 2 retries
    # every provider's reason must survive (a live 410 was once hidden here)
    assert "p1: down" in message and "p2: down" in message


def test_empty_chain_is_rejected():
    with pytest.raises(ValueError):
        LLMClient([])


def test_retry_and_provider_switch_events_are_emitted():
    events: list = []
    client = LLMClient(
        [provider("p1"), provider("p2")], max_retries=2,
        sleep=lambda s: None, jitter=lambda: 0.0,
        on_event=lambda event, **data: events.append((event, data)),
    )

    def fake(prov, messages, *, attempt_number, purpose, want_json, temperature, max_tokens):
        if prov.name == "p1":
            raise LLMError("rate limited", retryable=True, provider="p1")
        from patchter.llm_client import LLMResponse

        return LLMResponse(text="ok", provider="p2", model="m", prompt_tokens=0,
                           completion_tokens=0, attempts=attempt_number)

    client._call = fake
    assert client.complete([{"role": "user", "content": "x"}]).text == "ok"
    kinds = [event for event, _ in events]
    assert kinds == ["llm_retry", "llm_provider_switch"]
    retry_event = dict(events[0][1])
    assert retry_event["provider"] == "p1" and retry_event["attempt"] == 1
    assert dict(events[1][1])["from_provider"] == "p1"


# ---------- SDK exception classification ----------


@pytest.mark.parametrize(
    "exc,retryable",
    [
        (status_error(RateLimitError, 429), True),
        (status_error(APIStatusError, 503), True),
        (status_error(BadRequestError, 400), False),
        (status_error(AuthenticationError, 401), False),
        (status_error(APIStatusError, 404), False),
    ],
)
def test_sdk_error_classification(exc, retryable):
    assert is_retryable_sdk_error(exc) is retryable


def test_unknown_exception_is_not_retried():
    assert is_retryable_sdk_error(KeyError("bug in our code")) is False