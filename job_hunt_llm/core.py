"""The guarded, cached, validated structured-extraction service with model routing."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from .cache import ContentHashCache, content_hash
from .contracts import ContractViolation, JSONContract, Validator, Violation
from .guards import GuardConfig, RateLimiter, guard_external_text
from .ledger import LedgerEntry, UsageLedger
from .pricing import PriceTable
from .prompts import PROMPT_VERSION, grounded_system_prompt, structured_user_prompt
from .providers import LLMProvider, LLMRequest, LLMResponse, ProviderError
from .settings import ModelConfig, ModelRole, ModelTier, ToolkitSettings

TRUNCATION_STOP_REASONS = frozenset({"max_tokens", "length"})
REFUSAL_STOP_REASONS = frozenset({"refusal"})
MAX_FEEDBACK_ITEMS = 10
MAX_FEEDBACK_CHARACTERS = 300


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
    static_system: str
    validators: Sequence[Validator]
    request_hash: str
    feedback: list[str] = field(default_factory=list)
    attempts: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    cost_known: bool = True
    truncated: bool = False
    refused: bool = False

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


def _run_validators(
    validators: Sequence[Validator], data: dict[str, Any], source: str
) -> list[Violation]:
    violations: list[Violation] = []
    for validator in validators:
        violations.extend(validator(data, source))
    return violations


def _feedback_lines(violations: Sequence[Violation]) -> list[str]:
    """Bounded, single-line messages for the next attempt's prompt."""
    return [
        " ".join(violation.message.split())[:MAX_FEEDBACK_CHARACTERS]
        for violation in violations[:MAX_FEEDBACK_ITEMS]
    ]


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
        static_system: str = "",
        validators: Sequence[Validator] = (),
    ) -> ExtractionResult:
        """Run one guarded, validated, cached model call and return contract-valid data.

        `static_system` is trusted, stable text (rules, source facts) placed above the cache
        breakpoint in the system prompt. Keep it byte-identical across calls so the provider's
        prompt cache can hit; put anything that varies per job in `external_text`.
        `validators` run after the contract passes. Their messages are fed to the next attempt,
        and their codes (never messages) are recorded in the ledger.
        """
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
                "static_system": static_system,
                "external_text": source,
            }
        )

        cached = self.cache.get(request_hash)
        if cached is not None:
            data = self._revalidate(cached.response_text, contract, validators, source)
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
            static_system=static_system,
            validators=validators,
            request_hash=request_hash,
        )
        outcome = self._route(primary, call)
        if outcome is None:
            if call.refused:
                raise ContractViolation("model refused the request")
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

    @staticmethod
    def _revalidate(
        text: str,
        contract: JSONContract,
        validators: Sequence[Validator],
        source: str,
    ) -> dict[str, Any] | None:
        """Re-check a cached response; None means it must be recomputed."""
        try:
            data = contract.validate_text(text)
        except ContractViolation:
            return None
        return None if _run_validators(validators, data, source) else data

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

        # The failure flags describe the most recent model run, not an earlier one.
        call.truncated = False
        call.refused = False
        for attempt in range(1, attempts + 1):
            call.attempts += 1
            request = LLMRequest(
                model=config.model,
                system_prompt=call.system_prompt,
                user_prompt=structured_user_prompt(
                    contract=call.contract,
                    external_text=call.source,
                    retry=bool(call.feedback),
                    feedback=call.feedback,
                ),
                max_tokens=config.max_tokens,
                temperature=config.temperature,
                effort=config.effort,
                cacheable_context=call.cacheable_context,
                json_schema=call.contract.json_schema(),
                schema_name=call.contract.name,
                static_system=call.static_system,
            )
            response: LLMResponse | None = None
            try:
                response = provider.complete(request)
                data = call.contract.validate_text(response.text)
            except ContractViolation as violation:
                call.feedback = [str(violation)]
                call.add(
                    self._record(
                        config, role, call, attempt, response, "validation_failed", str(violation)
                    )
                )
                stop_reason = response.stop_reason if response is not None else None
                if stop_reason in TRUNCATION_STOP_REASONS:
                    # Retrying with the same token limit would truncate again.
                    call.truncated = True
                    break
                if stop_reason in REFUSAL_STOP_REASONS:
                    # The same model will refuse again; leave it to escalation.
                    call.refused = True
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

            try:
                violations = _run_validators(call.validators, data, call.source)
            except Exception as error:
                # A broken validator is a programming error, but the call was already paid for.
                call.add(
                    self._record(
                        config, role, call, attempt, response, "validator_error", type(error).__name__
                    )
                )
                raise
            if violations:
                call.feedback = _feedback_lines(violations)
                codes = ", ".join(sorted({violation.code for violation in violations}))
                call.add(
                    self._record(
                        config, role, call, attempt, response, "validation_failed", f"semantic: {codes}"
                    )
                )
                continue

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
