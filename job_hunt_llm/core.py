"""The guarded, cached, validated structured-extraction service with model routing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .cache import ContentHashCache, content_hash
from .contracts import ContractViolation, JSONContract
from .guards import GuardConfig, RateLimiter, guard_external_text
from .ledger import LedgerEntry, UsageLedger
from .pricing import PriceTable
from .prompts import PROMPT_VERSION, grounded_system_prompt, structured_user_prompt
from .providers import LLMProvider, LLMRequest, LLMResponse, ProviderError
from .settings import ModelConfig, ModelRole, ModelTier, ToolkitSettings

TRUNCATION_STOP_REASONS = frozenset({"max_tokens", "length"})


@dataclass(frozen=True)
class ExtractionResult:
    data: dict[str, Any]
    cached: bool
    attempts: int
    content_hash: str
    model: str
    role: ModelRole
    input_tokens: int
    output_tokens: int
    estimated_cost_usd: float | None


@dataclass
class _Call:
    """Inputs and running totals for one extract() invocation."""

    contract: JSONContract
    source: str
    system_prompt: str
    cacheable_context: str
    request_hash: str
    attempts: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    cost_known: bool = True
    truncated: bool = False

    def add(self, entry: LedgerEntry) -> None:
        self.input_tokens += (
            entry.input_tokens
            + entry.cache_creation_input_tokens
            + entry.cache_read_input_tokens
        )
        self.output_tokens += entry.output_tokens
        if entry.estimated_cost_usd is None:
            self.cost_known = False
        else:
            self.cost_usd += entry.estimated_cost_usd


@dataclass(frozen=True)
class _Outcome:
    data: dict[str, Any]
    config: ModelConfig
    role: ModelRole


class LLMToolkit:
    def __init__(
        self,
        *,
        settings: ToolkitSettings,
        providers: Mapping[str, LLMProvider],
        guard_config: GuardConfig | None = None,
        rate_limiter: RateLimiter | None = None,
        prices: PriceTable | None = None,
    ) -> None:
        self.settings = settings
        self.providers = providers
        self.guard_config = guard_config or GuardConfig()
        self.rate_limiter = rate_limiter or RateLimiter()
        self.prices = prices if prices is not None else PriceTable.from_file()
        self.cache = ContentHashCache(settings.cache_path)
        self.ledger = UsageLedger(settings.ledger_path, self.prices)

    def extract(
        self,
        *,
        tier: ModelTier,
        task: str,
        contract: JSONContract,
        external_text: str,
        principal: str = "local",
        cacheable_context: str = "",
    ) -> ExtractionResult:
        source = guard_external_text(
            external_text,
            config=self.guard_config,
            rate_limiter=self.rate_limiter,
            principal=principal,
        )
        primary = self.settings.model_for(tier)
        request_hash = content_hash(
            {
                "prompt_version": PROMPT_VERSION,
                "provider": primary.provider,
                "model": primary.model,
                "effort": primary.effort,
                "temperature": primary.temperature,
                "task": task,
                "contract": contract.json_schema(),
                "cacheable_context": cacheable_context,
                "external_text": source,
            }
        )

        cached = self.cache.get(request_hash)
        if cached is not None:
            try:
                data = contract.validate_text(cached.response_text)
            except ContractViolation:
                data = None
            if data is not None:
                self.ledger.record(
                    config=primary,
                    role=ModelRole.PRIMARY,
                    prompt_version=PROMPT_VERSION,
                    request_hash=request_hash,
                    attempt=0,
                    response=None,
                    local_cache_hit=True,
                    outcome="cache_hit",
                )
                return ExtractionResult(
                    data=data,
                    cached=True,
                    attempts=0,
                    content_hash=request_hash,
                    model=primary.model,
                    role=ModelRole.PRIMARY,
                    input_tokens=0,
                    output_tokens=0,
                    estimated_cost_usd=0.0,
                )

        call = _Call(
            contract=contract,
            source=source,
            system_prompt=grounded_system_prompt(task),
            cacheable_context=cacheable_context,
            request_hash=request_hash,
        )
        outcome = self._route(primary, call)
        if outcome is None:
            if call.truncated:
                raise ContractViolation(
                    "model output was truncated at the token limit; "
                    f"raise LLM_{tier.name}_MAX_TOKENS"
                )
            raise ContractViolation(
                "model did not produce valid output within retry limit"
            )
        return ExtractionResult(
            data=outcome.data,
            cached=False,
            attempts=call.attempts,
            content_hash=request_hash,
            model=outcome.config.model,
            role=outcome.role,
            input_tokens=call.input_tokens,
            output_tokens=call.output_tokens,
            estimated_cost_usd=round(call.cost_usd, 8) if call.cost_known else None,
        )

    def _route(self, primary: ModelConfig, call: _Call) -> _Outcome | None:
        try:
            outcome = self._run_model(
                ModelRole.PRIMARY, primary, self.settings.max_validation_attempts, call
            )
        except ProviderError as error:
            fallback = primary.for_role(ModelRole.FALLBACK)
            if not error.retryable or fallback is None:
                raise
            return self._run_model(
                ModelRole.FALLBACK,
                fallback,
                self.settings.max_validation_attempts,
                call,
            )
        if outcome is not None:
            return outcome

        escalation = primary.for_role(ModelRole.ESCALATION)
        if escalation is None:
            return None
        return self._run_model(
            ModelRole.ESCALATION, escalation, self.settings.escalation_attempts, call
        )

    def _run_model(
        self,
        role: ModelRole,
        config: ModelConfig,
        attempts: int,
        call: _Call,
    ) -> _Outcome | None:
        provider = self.providers.get(config.provider)
        if provider is None:
            raise ValueError(f"no provider is registered for {config.provider!r}")

        for attempt in range(1, attempts + 1):
            call.attempts += 1
            request = LLMRequest(
                model=config.model,
                system_prompt=call.system_prompt,
                user_prompt=structured_user_prompt(
                    contract=call.contract,
                    external_text=call.source,
                    retry=attempt > 1,
                ),
                max_tokens=config.max_tokens,
                temperature=config.temperature,
                effort=config.effort,
                cacheable_context=call.cacheable_context,
                json_schema=call.contract.json_schema(),
                schema_name=call.contract.name,
            )
            response: LLMResponse | None = None
            try:
                response = provider.complete(request)
                data = call.contract.validate_text(response.text)
            except ContractViolation as violation:
                call.add(
                    self._record(
                        config, role, call, attempt, response, "validation_failed", str(violation)
                    )
                )
                if response is not None and response.stop_reason in TRUNCATION_STOP_REASONS:
                    # Retrying with the same token limit would truncate again.
                    call.truncated = True
                    break
                continue
            except Exception as error:
                # Provider errors are content-free by construction; for anything else keep
                # only the exception class name.
                detail = str(error) if isinstance(error, ProviderError) else type(error).__name__
                call.add(
                    self._record(config, role, call, attempt, None, "provider_error", detail)
                )
                raise

            self.cache.put(call.request_hash, response.text)
            call.add(self._record(config, role, call, attempt, response, "success"))
            return _Outcome(data=data, config=config, role=role)
        return None

    def _record(
        self,
        config: ModelConfig,
        role: ModelRole,
        call: _Call,
        attempt: int,
        response: LLMResponse | None,
        outcome: str,
        detail: str | None = None,
    ) -> LedgerEntry:
        return self.ledger.record(
            config=config,
            role=role,
            prompt_version=PROMPT_VERSION,
            request_hash=call.request_hash,
            attempt=attempt,
            response=response,
            local_cache_hit=False,
            outcome=outcome,
            detail=detail,
        )
