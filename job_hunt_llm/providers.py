"""Provider-neutral completion protocol with optional SDK adapters.

Adapters import their SDK lazily so the core toolkit stays standard-library only. They never
log prompts or responses, and they translate SDK API/transport errors into ProviderError so
the toolkit can choose between fallback and fail-fast without importing any SDK.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

GROQ_JSON_MODES = ("json_object", "json_schema", "json_schema_strict")

_RETRYABLE_STATUS = frozenset({408, 409, 429})
_MESSAGE_SAFE_STATUS = frozenset({400, 404, 422})
_CONNECTION_ERROR_NAMES = frozenset({"APIConnectionError", "APITimeoutError"})


@dataclass(frozen=True)
class LLMRequest:
    model: str
    system_prompt: str
    user_prompt: str
    max_tokens: int
    temperature: float | None = None
    effort: str | None = None
    cacheable_context: str = ""
    json_schema: dict[str, Any] | None = None
    schema_name: str = "structured_response"
    # Trusted, stable text (rules, source facts) placed above the cache breakpoint.
    static_system: str = ""


@dataclass(frozen=True)
class LLMResponse:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    stop_reason: str | None = None


class ProviderError(RuntimeError):
    """A provider API or transport failure. `retryable` marks outages worth a fallback."""

    def __init__(self, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


class LLMProvider(Protocol):
    def complete(self, request: LLMRequest) -> LLMResponse:
        """Return text and provider-reported usage without logging prompt content."""


def classify_provider_error(error: Exception) -> ProviderError | None:
    """Translate SDK API/transport errors; return None for anything else.

    Only client-request errors (400/404/422) include the API's message, because those explain
    configuration mistakes and never concern credentials. Other messages are omitted.
    """
    status = getattr(error, "status_code", None)
    is_connection = any(
        cls.__name__ in _CONNECTION_ERROR_NAMES for cls in type(error).__mro__
    )
    has_status = isinstance(status, int)
    if not has_status and not is_connection:
        return None

    retryable = is_connection or (
        has_status and (status in _RETRYABLE_STATUS or status >= 500)
    )
    detail = ""
    if status in _MESSAGE_SAFE_STATUS:
        message = getattr(error, "message", None)
        if isinstance(message, str) and message:
            detail = f": {message[:300]}"
    label = (
        f"{type(error).__name__} (status={status})"
        if has_status
        else type(error).__name__
    )
    return ProviderError(label + detail, retryable=bool(retryable))


def _count(source: Any, name: str) -> int:
    return int(getattr(source, name, 0) or 0)


class AnthropicProvider:
    """Anthropic Messages API adapter for the Claude 5.x lineup.

    Never sends sampling parameters (current models reject them); depth of reasoning is set
    through output_config.effort. Keep it constant per tier so results stay comparable and the
    toolkit's local cache hits; the provider's cache for the static system prefix did not depend
    on it in two live sweeps. A cacheable context becomes a separate leading user block with a
    cache breakpoint.
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        client: Any | None = None,
        structured_output: bool = False,
    ) -> None:
        # structured_output sends the request's JSON schema as output_config.format. Off by
        # default: changing the schema invalidates the prompt cache and a refusal or max_tokens
        # stop can still break it, so responses are always validated locally as well.
        self._structured_output = structured_output
        if client is None:
            try:
                import anthropic
            except ImportError as error:
                raise RuntimeError(
                    "Install the optional llm dependencies to use AnthropicProvider."
                ) from error
            client = anthropic.Anthropic(api_key=api_key)
        self._client = client

    @staticmethod
    def build_kwargs(
        request: LLMRequest, structured_output: bool = False
    ) -> dict[str, Any]:
        content: str | list[dict[str, Any]] = request.user_prompt
        if request.cacheable_context:
            content = [
                {
                    "type": "text",
                    "text": request.cacheable_context,
                    "cache_control": {"type": "ephemeral"},
                },
                {"type": "text", "text": request.user_prompt},
            ]
        system: str | list[dict[str, Any]] = request.system_prompt
        if request.static_system:
            # The breakpoint sits on the last static block, so everything above it
            # (system rules and static text) is cached together.
            system = [
                {"type": "text", "text": request.system_prompt},
                {
                    "type": "text",
                    "text": request.static_system,
                    "cache_control": {"type": "ephemeral"},
                },
            ]
        kwargs: dict[str, Any] = {
            "model": request.model,
            "max_tokens": request.max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": content}],
        }
        output_config: dict[str, Any] = {}
        if request.effort:
            output_config["effort"] = request.effort
        if structured_output and request.json_schema is not None:
            output_config["format"] = {
                "type": "json_schema",
                "schema": request.json_schema,
            }
        if output_config:
            kwargs["output_config"] = output_config
        return kwargs

    def complete(self, request: LLMRequest) -> LLMResponse:
        try:
            response = self._client.messages.create(
                **self.build_kwargs(request, self._structured_output)
            )
        except Exception as error:
            translated = classify_provider_error(error)
            if translated is None:
                raise
            raise translated from None

        text = "\n".join(
            block.text
            for block in response.content
            if getattr(block, "type", None) == "text"
        ).strip()
        usage = getattr(response, "usage", None)
        return LLMResponse(
            text=text,
            input_tokens=_count(usage, "input_tokens"),
            output_tokens=_count(usage, "output_tokens"),
            cache_creation_input_tokens=_count(usage, "cache_creation_input_tokens"),
            cache_read_input_tokens=_count(usage, "cache_read_input_tokens"),
            stop_reason=getattr(response, "stop_reason", None),
        )


class GroqProvider:
    """Groq Chat Completions adapter with local validation on top of JSON mode.

    json_mode: "json_object" (default, valid JSON only), "json_schema" (best-effort schema)
    or "json_schema_strict" (constrained decoding on supported gpt-oss models).
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        client: Any | None = None,
        json_mode: str = "json_object",
    ) -> None:
        if json_mode not in GROQ_JSON_MODES:
            raise ValueError(f"json_mode must be one of: {', '.join(GROQ_JSON_MODES)}")
        self._json_mode = json_mode
        if client is None:
            try:
                from groq import Groq
            except ImportError as error:
                raise RuntimeError(
                    "Install the optional llm dependencies to use GroqProvider."
                ) from error
            client = Groq(api_key=api_key)
        self._client = client

    def _response_format(self, request: LLMRequest) -> dict[str, Any] | None:
        if request.json_schema is None:
            return None
        if self._json_mode == "json_object":
            return {"type": "json_object"}
        json_schema: dict[str, Any] = {
            "name": request.schema_name,
            "schema": request.json_schema,
        }
        if self._json_mode == "json_schema_strict":
            json_schema["strict"] = True
        return {"type": "json_schema", "json_schema": json_schema}

    def build_kwargs(self, request: LLMRequest) -> dict[str, Any]:
        system_text = request.system_prompt
        if request.static_system:
            system_text = f"{system_text}\n\n{request.static_system}"
        messages = [{"role": "system", "content": system_text}]
        if request.cacheable_context:
            messages.append({"role": "user", "content": request.cacheable_context})
        messages.append({"role": "user", "content": request.user_prompt})
        kwargs: dict[str, Any] = {
            "model": request.model,
            "messages": messages,
            "max_completion_tokens": request.max_tokens,
        }
        if request.temperature is not None:
            kwargs["temperature"] = request.temperature
        if request.effort:
            kwargs["reasoning_effort"] = request.effort
        response_format = self._response_format(request)
        if response_format is not None:
            kwargs["response_format"] = response_format
        return kwargs

    def complete(self, request: LLMRequest) -> LLMResponse:
        try:
            response = self._client.chat.completions.create(**self.build_kwargs(request))
        except Exception as error:
            translated = classify_provider_error(error)
            if translated is None:
                raise
            raise translated from None

        choice = response.choices[0]
        usage = getattr(response, "usage", None)
        prompt_tokens = _count(usage, "prompt_tokens")
        cached_tokens = _count(getattr(usage, "prompt_tokens_details", None), "cached_tokens")
        return LLMResponse(
            text=choice.message.content or "",
            input_tokens=max(prompt_tokens - cached_tokens, 0),
            output_tokens=_count(usage, "completion_tokens"),
            cache_read_input_tokens=cached_tokens,
            stop_reason=getattr(choice, "finish_reason", None),
        )
