"""Per-model price table used to estimate call cost from provider-reported token usage."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Mapping

DEFAULT_PRICE_FILE = Path(__file__).with_name("model_prices.json")


@dataclass(frozen=True)
class ModelPrice:
    """USD per one million tokens."""

    input: float
    output: float
    cache_read: float | None = None
    cache_write: float | None = None


@dataclass(frozen=True)
class PriceTable:
    prices: Mapping[str, ModelPrice]
    verified_on: str | None = None

    @classmethod
    def from_file(cls, path: Path = DEFAULT_PRICE_FILE) -> "PriceTable":
        document = json.loads(path.read_text(encoding="utf-8"))
        prices = {
            key: ModelPrice(
                input=float(entry["input"]),
                output=float(entry["output"]),
                cache_read=_optional(entry.get("cache_read")),
                cache_write=_optional(entry.get("cache_write")),
            )
            for key, entry in document["models"].items()
        }
        return cls(prices=prices, verified_on=document.get("_meta", {}).get("verified_on"))

    def lookup(self, provider: str, model: str) -> ModelPrice | None:
        return self.prices.get(f"{provider}/{model}")

    def estimate(
        self,
        provider: str,
        model: str,
        *,
        input_tokens: int,
        output_tokens: int,
        cache_creation_tokens: int = 0,
        cache_read_tokens: int = 0,
    ) -> float | None:
        """Estimated USD, or None when the model or a needed cache rate is unknown."""
        price = self.lookup(provider, model)
        if price is None:
            return None
        if cache_creation_tokens and price.cache_write is None:
            return None
        if cache_read_tokens and price.cache_read is None:
            return None
        total = (
            input_tokens * price.input
            + output_tokens * price.output
            + cache_creation_tokens * (price.cache_write or 0.0)
            + cache_read_tokens * (price.cache_read or 0.0)
        )
        return round(total / 1_000_000, 8)


def _optional(value: Any) -> float | None:
    return None if value is None else float(value)
