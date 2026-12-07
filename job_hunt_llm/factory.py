"""Build a ready-to-use toolkit from local configuration without exposing credentials."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Mapping

from .core import LLMToolkit
from .envfile import default_env_paths, load_env
from .pricing import PriceTable
from .providers import AnthropicProvider, GroqProvider, LLMProvider
from .settings import ConfigError, ModelTier, ToolkitSettings

ProviderBuilder = Callable[[str, Mapping[str, str]], LLMProvider]


@dataclass(frozen=True)
class ProviderSpec:
    """How to build one provider: which variable holds its key, and a builder."""

    key_variable: str | None
    build: ProviderBuilder


def _build_groq(api_key: str, environ: Mapping[str, str]) -> LLMProvider:
    json_mode = environ.get("LLM_GROQ_JSON_MODE", "").strip() or "json_object"
    try:
        return GroqProvider(api_key, json_mode=json_mode)
    except ValueError:
        raise ConfigError(
            "LLM_GROQ_JSON_MODE must be json_object, json_schema or json_schema_strict"
        ) from None


def anthropic_structured_output_enabled(environ: Mapping[str, str]) -> bool:
    """Opt-in switch for sending output schemas to Claude (`output_config.format`)."""
    value = environ.get("LLM_ANTHROPIC_STRUCTURED_OUTPUT", "")
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _build_anthropic(api_key: str, environ: Mapping[str, str]) -> LLMProvider:
    return AnthropicProvider(
        api_key, structured_output=anthropic_structured_output_enabled(environ)
    )


DEFAULT_PROVIDERS: dict[str, ProviderSpec] = {
    "groq": ProviderSpec("GROQ_API_KEY", _build_groq),
    "anthropic": ProviderSpec("ANTHROPIC_API_KEY", _build_anthropic),
}


def build_providers(
    settings: ToolkitSettings,
    environ: Mapping[str, str],
    *,
    tiers: Iterable[ModelTier] | None = None,
    specs: Mapping[str, ProviderSpec] | None = None,
) -> dict[str, LLMProvider]:
    """Build only the providers the selected tiers use. Errors name variables, not values."""
    registry = DEFAULT_PROVIDERS if specs is None else specs
    needed: list[str] = []
    for tier in tuple(tiers) if tiers else tuple(ModelTier):
        provider = settings.model_for(tier).provider
        if provider not in needed:
            needed.append(provider)

    providers: dict[str, LLMProvider] = {}
    for name in needed:
        spec = registry.get(name)
        if spec is None:
            raise ConfigError(
                f"unknown provider {name!r}; supported: {', '.join(sorted(registry))}"
            )
        api_key = ""
        if spec.key_variable is not None:
            api_key = environ.get(spec.key_variable, "").strip()
            if not api_key:
                raise ConfigError(f"{spec.key_variable} is not set")
        providers[name] = spec.build(api_key, environ)
    return providers


def build_toolkit(
    *,
    project_root: Path,
    environ: Mapping[str, str] | None = None,
    tiers: Iterable[ModelTier] | None = None,
    prices: PriceTable | None = None,
    providers: Mapping[str, LLMProvider] | None = None,
) -> LLMToolkit:
    """Load `.env` files (unless `environ` is given), then wire settings and providers."""
    values = (
        load_env(default_env_paths(project_root)) if environ is None else environ
    )
    settings = ToolkitSettings.from_env(values, project_root)
    resolved = (
        providers
        if providers is not None
        else build_providers(settings, values, tiers=tiers)
    )
    return LLMToolkit(settings=settings, providers=resolved, prices=prices)
