"""Append-only, content-free LLM usage records stored locally."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
from pathlib import Path

from .pricing import PriceTable
from .providers import LLMResponse
from .settings import ModelConfig, ModelRole


@dataclass(frozen=True)
class LedgerEntry:
    timestamp: str
    provider: str
    model: str
    role: str
    prompt_version: str
    content_hash: str
    attempt: int
    local_cache_hit: bool
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int
    cache_read_input_tokens: int
    estimated_cost_usd: float | None
    price_table_verified_on: str | None
    stop_reason: str | None
    outcome: str
    detail: str | None = None


class UsageLedger:
    def __init__(self, path: Path, prices: PriceTable | None = None) -> None:
        self.path = path
        self.prices = prices if prices is not None else PriceTable({})

    def record(
        self,
        *,
        config: ModelConfig,
        role: ModelRole,
        prompt_version: str,
        request_hash: str,
        attempt: int,
        response: LLMResponse | None,
        local_cache_hit: bool,
        outcome: str,
        detail: str | None = None,
    ) -> LedgerEntry:
        usage = response or LLMResponse(text="")
        cost = (
            0.0
            if local_cache_hit
            else self.prices.estimate(
                config.provider,
                config.model,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_creation_tokens=usage.cache_creation_input_tokens,
                cache_read_tokens=usage.cache_read_input_tokens,
            )
        )
        entry = LedgerEntry(
            timestamp=datetime.now(timezone.utc).isoformat(),
            provider=config.provider,
            model=config.model,
            role=role.value,
            prompt_version=prompt_version,
            content_hash=request_hash,
            attempt=attempt,
            local_cache_hit=local_cache_hit,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_creation_input_tokens=usage.cache_creation_input_tokens,
            cache_read_input_tokens=usage.cache_read_input_tokens,
            estimated_cost_usd=cost,
            price_table_verified_on=self.prices.verified_on,
            stop_reason=usage.stop_reason,
            outcome=outcome,
            detail=detail,
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as ledger:
            ledger.write(json.dumps(asdict(entry), sort_keys=True) + "\n")
        return entry
