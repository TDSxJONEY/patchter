"""Environment-driven settings for Patchter.

All configuration comes from environment variables (optionally seeded from a
local gitignored ``.env``). This keeps the agent provider-agnostic: switching
between NVIDIA NIM, OpenRouter, and the offline ``mock`` provider is a config
change, never a code change.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


class ConfigError(Exception):
    """Raised when configuration is missing or invalid."""


# Provider table: name -> OpenAI-compatible endpoint + which env var holds the key.
# "mock" needs no key and is used by the offline test-suite.
PROVIDER_TABLE: dict[str, dict[str, str]] = {
    "nvidia": {
        "base_url": "https://integrate.api.nvidia.com/v1",
        "api_key_env": "NVIDIA_API_KEY",
    },
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "api_key_env": "OPENROUTER_API_KEY",
    },
    "mock": {"base_url": "", "api_key_env": ""},
}

DEFAULT_MODELS: dict[str, str] = {
    # Verified live (Phase 3) to return real content on both providers.
    # NOTE: "reasoning" models (nemotron-*-reasoning, step-5, mistral-large)
    # burn max_tokens on reasoning_content and return content=None - unusable
    # for JSON planning until that changes.
    "nvidia": "nvidia/nemotron-3-ultra-550b-a55b",
    "openrouter": "nvidia/nemotron-3-ultra-550b-a55b:free",
    "mock": "mock-model",
}


def load_dotenv_file(path: Path) -> dict[str, str]:
    """Minimal .env parser: KEY=VALUE lines, '#' comments, optional quotes."""
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            values[key] = value
    return values


def _as_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc


def _as_float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc


def _as_list(env: Mapping[str, str], name: str) -> tuple:
    raw = env.get(name, "").strip()
    if not raw:
        return ()
    return tuple(part.strip() for part in raw.split(",") if part.strip())


@dataclass(frozen=True)
class ProviderSpec:
    """A fully resolved LLM endpoint: where to call, with which key and model."""

    name: str
    kind: str  # "openai_compatible" | "mock"
    base_url: str
    api_key: str
    model: str


@dataclass(frozen=True)
class Settings:
    llm_provider: str
    llm_model: str
    llm_fallback_provider: str | None
    llm_fallback_model: str | None
    nvidia_api_key: str
    openrouter_api_key: str
    github_token: str
    llm_max_retries: int
    llm_backoff_base_seconds: float
    llm_timeout_seconds: float
    strictness: str
    ignore_paths: tuple
    deny_extra: tuple
    custom_instructions: str
    max_steps: int
    max_llm_calls: int
    max_diff_lines_per_file: int

    # ---------- construction ----------

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        dotenv_path: Path | None = None,
    ) -> Settings:
        """Build settings from ``environ`` (defaults to os.environ).

        A local ``.env`` file (default: ./.env) seeds any variable that is not
        already set; real environment variables always win so CI can override.
        """
        env: dict[str, str] = dict(os.environ if environ is None else environ)
        if dotenv_path is None and environ is None:
            # Real runs seed from ./.env; callers passing an explicit
            # environment get exactly what they passed (tests, CI).
            dotenv_path = Path(".env")
        if dotenv_path is not None and dotenv_path.exists():
            for key, value in load_dotenv_file(dotenv_path).items():
                env.setdefault(key, value)

        provider = _require_provider(env.get("LLM_PROVIDER", "nvidia"), "LLM_PROVIDER")
        fallback_raw = (env.get("LLM_FALLBACK_PROVIDER") or "").strip().lower()
        fallback_provider: str | None = None
        if fallback_raw:
            fallback_provider = _require_provider(fallback_raw, "LLM_FALLBACK_PROVIDER")
            if fallback_provider == provider:
                # A fallback identical to the primary adds a retry, not a
                # fallback; collapse it so the client chain stays meaningful.
                fallback_provider = None
                fallback_raw = ""

        model = (env.get("LLM_MODEL") or "").strip() or DEFAULT_MODELS[provider]
        fallback_model: str | None = None
        if fallback_provider:
            fallback_model = (
                (env.get("LLM_FALLBACK_MODEL") or "").strip()
                or DEFAULT_MODELS[fallback_provider]
            )

        return cls(
            llm_provider=provider,
            llm_model=model,
            llm_fallback_provider=fallback_provider,
            llm_fallback_model=fallback_model,
            nvidia_api_key=(env.get("NVIDIA_API_KEY") or "").strip(),
            openrouter_api_key=(env.get("OPENROUTER_API_KEY") or "").strip(),
            github_token=(env.get("GITHUB_TOKEN") or "").strip(),
            llm_max_retries=_as_int(env, "LLM_MAX_RETRIES", 3),
            llm_backoff_base_seconds=_as_float(env, "LLM_BACKOFF_BASE_SECONDS", 1.5),
            llm_timeout_seconds=_as_float(env, "LLM_TIMEOUT_SECONDS", 120),
            strictness=_as_strictness(env.get("AGENT_STRICTNESS", "balanced")),
            ignore_paths=_as_list(env, "AGENT_IGNORE_PATHS"),
            deny_extra=_as_list(env, "AGENT_DENY_EXTRA"),
            custom_instructions=(env.get("AGENT_CUSTOM_INSTRUCTIONS") or "").strip(),
            max_steps=_as_int(env, "AGENT_MAX_STEPS", 12),
            max_llm_calls=_as_int(env, "AGENT_MAX_LLM_CALLS", 20),
            max_diff_lines_per_file=_as_int(env, "AGENT_MAX_DIFF_LINES_PER_FILE", 300),
        )

    # ---------- derived accessors ----------

    def provider_spec(self, name: str | None = None) -> ProviderSpec:
        """Resolve a provider name to an endpoint/key/model triple."""
        name = name or self.llm_provider
        if name not in PROVIDER_TABLE:
            raise ConfigError(f"unknown provider {name!r}; valid: {sorted(PROVIDER_TABLE)}")
        entry = PROVIDER_TABLE[name]
        api_key = {
            "NVIDIA_API_KEY": self.nvidia_api_key,
            "OPENROUTER_API_KEY": self.openrouter_api_key,
        }.get(entry["api_key_env"], "")
        if name == self.llm_provider:
            model = self.llm_model
        elif name == self.llm_fallback_provider and self.llm_fallback_model:
            model = self.llm_fallback_model
        else:
            model = DEFAULT_MODELS[name]
        kind = "mock" if name == "mock" else "openai_compatible"
        return ProviderSpec(
            name=name, kind=kind, base_url=entry["base_url"], api_key=api_key, model=model
        )

    def provider_chain(self) -> list:
        """Ordered [primary, fallback?] providers to attempt."""
        chain = [self.llm_provider]
        if self.llm_fallback_provider:
            chain.append(self.llm_fallback_provider)
        return chain

    def validate_for_use(self) -> None:
        """Fail fast with an actionable message if a needed key is missing."""
        missing = []
        for name in self.provider_chain():
            spec = self.provider_spec(name)
            if spec.kind != "mock" and not spec.api_key:
                missing.append(PROVIDER_TABLE[name]["api_key_env"])
        if missing:
            raise ConfigError(
                "missing required API key(s): " + ", ".join(missing) + " (set in .env or env)"
            )


def _require_provider(raw: str, var_name: str) -> str:
    name = (raw or "").strip().lower()
    if name not in PROVIDER_TABLE:
        raise ConfigError(f"{var_name}={raw!r} invalid; valid: {sorted(PROVIDER_TABLE)}")
    return name


VALID_STRICTNESS = ("relaxed", "balanced", "strict")


def _as_strictness(raw: str) -> str:
    value = (raw or "").strip().lower()
    if value not in VALID_STRICTNESS:
        raise ConfigError(f"AGENT_STRICTNESS={raw!r} invalid; valid: {list(VALID_STRICTNESS)}")
    return value