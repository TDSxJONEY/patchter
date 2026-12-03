"""Tests for env-driven settings (offline: no network, no real keys)."""

import pytest

from patchter.config import ConfigError, Settings, load_dotenv_file

BASE_ENV = {"LLM_PROVIDER": "nvidia", "NVIDIA_API_KEY": "nv-test", "GITHUB_TOKEN": "gh-test"}


def settings(env, tmp_path):
    return Settings.from_env(environ=env, dotenv_path=tmp_path / "none.env")


def test_defaults_resolve_provider_and_model(tmp_path):
    s = settings(BASE_ENV, tmp_path)
    assert s.llm_provider == "nvidia"
    assert s.llm_model  # default model is non-empty
    assert s.provider_spec().kind == "openai_compatible"
    assert s.provider_spec().base_url == "https://integrate.api.nvidia.com/v1"
    assert s.provider_spec().api_key == "nv-test"
    # Fallback is opt-in, never auto-defaulted.
    assert s.llm_fallback_provider is None


def test_fallback_chain(tmp_path):
    env = dict(BASE_ENV, LLM_FALLBACK_PROVIDER="openrouter", OPENROUTER_API_KEY="or-test")
    s = settings(env, tmp_path)
    assert s.provider_chain() == ["nvidia", "openrouter"]
    assert s.provider_spec("openrouter").api_key == "or-test"


def test_fallback_identical_to_primary_is_collapsed(tmp_path):
    env = dict(BASE_ENV, LLM_FALLBACK_PROVIDER="nvidia")
    s = settings(env, tmp_path)
    assert s.llm_fallback_provider is None
    assert s.provider_chain() == ["nvidia"]


def test_unknown_provider_raises_with_valid_names(tmp_path):
    with pytest.raises(ConfigError) as exc:
        settings(dict(BASE_ENV, LLM_PROVIDER="gpt4free"), tmp_path)
    assert "nvidia" in str(exc.value) and "openrouter" in str(exc.value)


def test_bad_int_raises(tmp_path):
    with pytest.raises(ConfigError) as exc:
        settings(dict(BASE_ENV, AGENT_MAX_STEPS="lots"), tmp_path)
    assert "AGENT_MAX_STEPS" in str(exc.value)


def test_mock_provider_needs_no_key(tmp_path):
    s = settings({"LLM_PROVIDER": "mock"}, tmp_path)
    assert s.provider_spec().kind == "mock"
    s.validate_for_use()  # must not raise


def test_validate_for_use_lists_missing_keys(tmp_path):
    s = settings({"LLM_PROVIDER": "nvidia", "LLM_FALLBACK_PROVIDER": "openrouter"}, tmp_path)
    with pytest.raises(ConfigError) as exc:
        s.validate_for_use()
    assert "NVIDIA_API_KEY" in str(exc.value)
    assert "OPENROUTER_API_KEY" in str(exc.value)


def test_dotenv_file_seeds_but_real_env_wins(tmp_path):
    dotenv = tmp_path / ".env"
    dotenv.write_text("LLM_PROVIDER=mock\nNVIDIA_API_KEY=from-dotenv\n", encoding="utf-8")
    parsed = load_dotenv_file(dotenv)
    assert parsed == {"LLM_PROVIDER": "mock", "NVIDIA_API_KEY": "from-dotenv"}

    # Only from_env applies the file: unset values are seeded...
    s = Settings.from_env(environ={}, dotenv_path=dotenv)
    assert s.llm_provider == "mock"
    assert s.nvidia_api_key == "from-dotenv"

    # ...and pre-set environment variables are never overridden by the file.
    s2 = Settings.from_env(environ={"LLM_PROVIDER": "openrouter"}, dotenv_path=dotenv)
    assert s2.llm_provider == "openrouter"


def test_review_rules_defaults(tmp_path):
    s = Settings.from_env(environ={"LLM_PROVIDER": "mock"}, dotenv_path=tmp_path / "none.env")
    assert s.strictness == "balanced"
    assert s.ignore_paths == ()
    assert s.deny_extra == ()
    assert s.custom_instructions == ""


def test_review_rules_from_env(tmp_path):
    s = Settings.from_env(
        environ={
            "LLM_PROVIDER": "mock",
            "AGENT_STRICTNESS": "strict",
            "AGENT_IGNORE_PATHS": "docs/**, *.md",
            "AGENT_DENY_EXTRA": "poetry.lock",
            "AGENT_CUSTOM_INSTRUCTIONS": "  flag TODO comments  ",
        },
        dotenv_path=tmp_path / "none.env",
    )
    assert s.strictness == "strict"
    assert s.ignore_paths == ("docs/**", "*.md")
    assert s.deny_extra == ("poetry.lock",)
    assert s.custom_instructions == "flag TODO comments"


def test_invalid_strictness_rejected(tmp_path):
    with pytest.raises(ConfigError, match="AGENT_STRICTNESS"):
        Settings.from_env(
            environ={"LLM_PROVIDER": "mock", "AGENT_STRICTNESS": "ferocious"},
            dotenv_path=tmp_path / "none.env",
        )