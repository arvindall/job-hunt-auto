"""Local-first LLM primitives shared by the job-hunt automations."""

from .contracts import ContractViolation, FieldSpec, JSONContract
from .core import ExtractionResult, LLMToolkit
from .envfile import default_env_paths, load_env, parse_env_text
from .factory import DEFAULT_PROVIDERS, ProviderSpec, build_providers, build_toolkit
from .guards import GuardConfig, InputGuardError, RateLimiter
from .pricing import ModelPrice, PriceTable
from .providers import (
    AnthropicProvider,
    GroqProvider,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    ProviderError,
)
from .settings import ConfigError, ModelConfig, ModelRole, ModelTier, ToolkitSettings

__all__ = [
    "AnthropicProvider",
    "ConfigError",
    "ContractViolation",
    "DEFAULT_PROVIDERS",
    "ExtractionResult",
    "FieldSpec",
    "GroqProvider",
    "GuardConfig",
    "InputGuardError",
    "JSONContract",
    "LLMProvider",
    "LLMRequest",
    "LLMResponse",
    "LLMToolkit",
    "ModelConfig",
    "ModelPrice",
    "ModelRole",
    "ModelTier",
    "PriceTable",
    "ProviderError",
    "ProviderSpec",
    "RateLimiter",
    "ToolkitSettings",
    "build_providers",
    "build_toolkit",
    "default_env_paths",
    "load_env",
    "parse_env_text",
]
