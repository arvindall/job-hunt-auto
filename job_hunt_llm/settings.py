"""Environment-driven provider and model-tier settings."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
import os
from pathlib import Path
from typing import Mapping

ALLOWED_EFFORTS = ("low", "medium", "high", "xhigh", "max")


class ConfigError(ValueError):
    """Invalid local configuration. Messages name variables and never echo their values."""


class ModelTier(str, Enum):
    CHEAP = "cheap"
    STANDARD = "standard"
    STRONG = "strong"


class ModelRole(str, Enum):
    PRIMARY = "primary"
    ESCALATION = "escalation"
    FALLBACK = "fallback"


@dataclass(frozen=True)
class ModelConfig:
    """One tier's primary model plus optional escalation and fallback models.

    Escalation is tried once after the primary model keeps returning invalid output.
    Fallback is used only when the primary's provider fails with a retryable error.
    Both share the tier's provider, effort and token limit.
    """

    provider: str
    model: str
    temperature: float | None = None
    max_tokens: int = 1_024
    effort: str | None = None
    escalation_model: str | None = None
    fallback_model: str | None = None

    def validate(self) -> None:
        if not self.provider:
            raise ConfigError("provider must be configured")
        if not self.model:
            raise ConfigError("model must be configured")
        if self.temperature is not None:
            if not 0 <= self.temperature <= 2:
                raise ConfigError("temperature must be between 0 and 2")
            if self.provider == "anthropic":
                raise ConfigError(
                    "current Claude models reject temperature; leave it unset for "
                    "anthropic tiers and control depth with effort"
                )
        if self.max_tokens < 1:
            raise ConfigError("max_tokens must be positive")
        if self.effort is not None and self.effort not in ALLOWED_EFFORTS:
            raise ConfigError(f"effort must be one of: {', '.join(ALLOWED_EFFORTS)}")

    def for_role(self, role: ModelRole) -> "ModelConfig | None":
        """Return the config used to call the model for `role`, or None if unconfigured."""
        if role is ModelRole.PRIMARY:
            return self
        model = (
            self.escalation_model
            if role is ModelRole.ESCALATION
            else self.fallback_model
        )
        if not model or model == self.model:
            return None
        return replace(self, model=model, escalation_model=None, fallback_model=None)


@dataclass(frozen=True)
class _TierDefaults:
    provider: str
    temperature: float | None
    max_tokens: int
    effort: str


# max_tokens bounds reasoning/thinking tokens plus the answer on both providers, so the
# defaults leave generous headroom. A tier's default temperature is dropped whenever its provider
# is anthropic (Claude 5.x rejects it), whichever tier is routed there.
_TIER_DEFAULTS = {
    ModelTier.CHEAP: _TierDefaults("groq", 0.1, 4_096, "low"),
    ModelTier.STANDARD: _TierDefaults("anthropic", None, 8_192, "medium"),
    ModelTier.STRONG: _TierDefaults("anthropic", None, 16_000, "medium"),
}


@dataclass(frozen=True)
class ToolkitSettings:
    tiers: dict[ModelTier, ModelConfig]
    cache_path: Path
    ledger_path: Path
    max_validation_attempts: int = 2
    escalation_attempts: int = 1

    def model_for(self, tier: ModelTier) -> ModelConfig:
        if self.max_validation_attempts < 1:
            raise ConfigError("max_validation_attempts must be positive")
        if self.escalation_attempts < 1:
            raise ConfigError("escalation_attempts must be positive")
        config = self.tiers[tier]
        config.validate()
        return config

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        project_root: Path | None = None,
    ) -> "ToolkitSettings":
        values = os.environ if environ is None else environ
        root = Path.cwd() if project_root is None else project_root

        tiers: dict[ModelTier, ModelConfig] = {}
        for tier in ModelTier:
            prefix = f"LLM_{tier.name}"
            defaults = _TIER_DEFAULTS[tier]
            effort = _text(values, f"{prefix}_EFFORT")
            provider = _text(values, f"{prefix}_PROVIDER") or defaults.provider
            tiers[tier] = ModelConfig(
                provider=provider,
                model=_text(values, f"{prefix}_MODEL") or "",
                temperature=_optional_float(
                    values,
                    f"{prefix}_TEMPERATURE",
                    None if provider == "anthropic" else defaults.temperature,
                ),
                max_tokens=_integer(
                    values, f"{prefix}_MAX_TOKENS", defaults.max_tokens
                ),
                effort=effort.lower() if effort else defaults.effort,
                escalation_model=_text(values, f"{prefix}_ESCALATION_MODEL"),
                fallback_model=_text(values, f"{prefix}_FALLBACK_MODEL"),
            )
        return cls(
            tiers=tiers,
            cache_path=root / "logs" / "llm-cache.json",
            ledger_path=root / "logs" / "llm-ledger.jsonl",
            max_validation_attempts=_integer(values, "LLM_MAX_VALIDATION_ATTEMPTS", 2),
            escalation_attempts=_integer(values, "LLM_ESCALATION_MAX_ATTEMPTS", 1),
        )


def _text(values: Mapping[str, str], name: str) -> str | None:
    raw = values.get(name)
    if raw is None:
        return None
    stripped = raw.strip()
    return stripped or None


def _integer(values: Mapping[str, str], name: str, default: int) -> int:
    raw = _text(values, name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be an integer") from None


def _optional_float(
    values: Mapping[str, str], name: str, default: float | None
) -> float | None:
    raw = _text(values, name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a number") from None
