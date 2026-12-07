from types import SimpleNamespace
import unittest

import llm_test_support  # noqa: F401  (puts the repo root on sys.path)

from job_hunt_llm import (
    AnthropicProvider,
    GroqProvider,
    LLMRequest,
    ModelPrice,
    PriceTable,
    ProviderError,
)
from job_hunt_llm.providers import classify_provider_error


class FakeClient:
    """Stands in for anthropic.Anthropic() and groq.Groq() without any network access."""

    def __init__(self, response=None, error=None):
        self.calls = []
        self._response = response
        self._error = error
        self.messages = self
        self.chat = SimpleNamespace(completions=self)

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self._error is not None:
            raise self._error
        return self._response


def api_error(name, status, message="detail"):
    return type(name, (Exception,), {"status_code": status, "message": message})()


def make_request(**overrides):
    values = dict(
        model="claude-sonnet-5-5",
        system_prompt="system",
        user_prompt="user",
        max_tokens=100,
        effort="low",
        cacheable_context="stable context",
        json_schema={"type": "object"},
        schema_name="job_extract",
    )
    values.update(overrides)
    return LLMRequest(**values)


class AnthropicProviderTests(unittest.TestCase):
    def test_never_sends_sampling_parameters_and_sets_effort(self) -> None:
        kwargs = AnthropicProvider.build_kwargs(make_request(temperature=0.3))

        self.assertNotIn("temperature", kwargs)
        self.assertEqual(kwargs["output_config"], {"effort": "low"})
        self.assertEqual(kwargs["max_tokens"], 100)
        self.assertEqual(kwargs["system"], "system")

    def test_marks_only_the_stable_context_block_cacheable(self) -> None:
        content = AnthropicProvider.build_kwargs(make_request())["messages"][0]["content"]

        self.assertEqual(content[0]["text"], "stable context")
        self.assertEqual(content[0]["cache_control"], {"type": "ephemeral"})
        self.assertNotIn("cache_control", content[1])

    def test_omits_effort_and_context_block_when_unset(self) -> None:
        kwargs = AnthropicProvider.build_kwargs(
            make_request(effort=None, cacheable_context="")
        )

        self.assertNotIn("output_config", kwargs)
        self.assertEqual(kwargs["messages"][0]["content"], "user")

    def test_reads_text_blocks_usage_and_stop_reason(self) -> None:
        response = SimpleNamespace(
            content=[
                SimpleNamespace(type="thinking", thinking="private"),
                SimpleNamespace(type="text", text='{"ok": true}'),
            ],
            stop_reason="end_turn",
            usage=SimpleNamespace(
                input_tokens=11,
                output_tokens=7,
                cache_creation_input_tokens=None,
                cache_read_input_tokens=5,
            ),
        )

        result = AnthropicProvider(client=FakeClient(response)).complete(make_request())

        self.assertEqual(result.text, '{"ok": true}')
        self.assertEqual(
            (
                result.input_tokens,
                result.output_tokens,
                result.cache_creation_input_tokens,
                result.cache_read_input_tokens,
            ),
            (11, 7, 0, 5),
        )
        self.assertEqual(result.stop_reason, "end_turn")

    def test_translates_api_errors_without_leaking_server_messages(self) -> None:
        error = api_error("RateLimitError", 429, message="server-side detail")

        with self.assertRaises(ProviderError) as caught:
            AnthropicProvider(client=FakeClient(error=error)).complete(make_request())

        self.assertTrue(caught.exception.retryable)
        self.assertNotIn("server-side detail", str(caught.exception))

    def test_programming_errors_pass_through_unchanged(self) -> None:
        with self.assertRaises(TypeError):
            AnthropicProvider(client=FakeClient(error=TypeError("bad kwarg"))).complete(
                make_request()
            )


class GroqProviderTests(unittest.TestCase):
    def response(self, **usage):
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content='{"ok": true}'),
                    finish_reason="stop",
                )
            ],
            usage=SimpleNamespace(**usage),
        )

    def test_sends_reasoning_effort_token_limit_temperature_and_json_mode(self) -> None:
        kwargs = GroqProvider(client=FakeClient()).build_kwargs(
            make_request(model="openai/gpt-oss-20b", temperature=0.1)
        )

        self.assertEqual(kwargs["reasoning_effort"], "low")
        self.assertEqual(kwargs["max_completion_tokens"], 100)
        self.assertEqual(kwargs["temperature"], 0.1)
        self.assertEqual(kwargs["response_format"], {"type": "json_object"})
        self.assertEqual(
            [message["role"] for message in kwargs["messages"]],
            ["system", "user", "user"],
        )

    def test_omits_unset_options(self) -> None:
        kwargs = GroqProvider(client=FakeClient()).build_kwargs(
            make_request(effort=None, json_schema=None, cacheable_context="")
        )

        for name in ("temperature", "reasoning_effort", "response_format"):
            self.assertNotIn(name, kwargs)

    def test_schema_modes(self) -> None:
        strict = GroqProvider(client=FakeClient(), json_mode="json_schema_strict")
        relaxed = GroqProvider(client=FakeClient(), json_mode="json_schema")

        strict_format = strict.build_kwargs(make_request())["response_format"]
        relaxed_format = relaxed.build_kwargs(make_request())["response_format"]

        self.assertEqual(strict_format["type"], "json_schema")
        self.assertEqual(strict_format["json_schema"]["name"], "job_extract")
        self.assertTrue(strict_format["json_schema"]["strict"])
        self.assertNotIn("strict", relaxed_format["json_schema"])
        with self.assertRaises(ValueError):
            GroqProvider(client=FakeClient(), json_mode="nonsense")

    def test_separates_cached_prompt_tokens_from_uncached_input(self) -> None:
        response = self.response(
            prompt_tokens=100,
            completion_tokens=20,
            prompt_tokens_details=SimpleNamespace(cached_tokens=40),
        )

        result = GroqProvider(client=FakeClient(response)).complete(make_request())

        self.assertEqual(
            (
                result.input_tokens,
                result.cache_read_input_tokens,
                result.output_tokens,
                result.stop_reason,
            ),
            (60, 40, 20, "stop"),
        )

    def test_tolerates_missing_cached_token_details(self) -> None:
        response = self.response(prompt_tokens=100, completion_tokens=20)

        result = GroqProvider(client=FakeClient(response)).complete(make_request())

        self.assertEqual((result.input_tokens, result.cache_read_input_tokens), (100, 0))


class StaticSystemAndStructuredOutputTests(unittest.TestCase):
    def test_anthropic_puts_static_text_in_a_final_cacheable_system_block(self) -> None:
        kwargs = AnthropicProvider.build_kwargs(
            make_request(static_system="rules and facts", cacheable_context="")
        )

        self.assertEqual(
            kwargs["system"],
            [
                {"type": "text", "text": "system"},
                {
                    "type": "text",
                    "text": "rules and facts",
                    "cache_control": {"type": "ephemeral"},
                },
            ],
        )

    def test_anthropic_keeps_a_plain_system_string_without_static_text(self) -> None:
        self.assertEqual(AnthropicProvider.build_kwargs(make_request())["system"], "system")

    def test_groq_appends_static_text_to_the_system_message(self) -> None:
        kwargs = GroqProvider(client=FakeClient()).build_kwargs(
            make_request(static_system="rules and facts")
        )

        self.assertEqual(
            kwargs["messages"][0],
            {"role": "system", "content": "system\n\nrules and facts"},
        )

    def test_structured_output_is_opt_in(self) -> None:
        request = make_request()

        default = AnthropicProvider.build_kwargs(request)
        enabled = AnthropicProvider.build_kwargs(request, structured_output=True)

        self.assertEqual(default["output_config"], {"effort": "low"})
        self.assertEqual(
            enabled["output_config"],
            {
                "effort": "low",
                "format": {"type": "json_schema", "schema": {"type": "object"}},
            },
        )

    def test_structured_output_needs_a_schema_and_keeps_effort_optional(self) -> None:
        no_schema = AnthropicProvider.build_kwargs(
            make_request(json_schema=None), structured_output=True
        )
        only_format = AnthropicProvider.build_kwargs(
            make_request(effort=None), structured_output=True
        )

        self.assertEqual(no_schema["output_config"], {"effort": "low"})
        self.assertEqual(list(only_format["output_config"]), ["format"])

    def test_a_provider_instance_uses_its_own_structured_output_setting(self) -> None:
        def reply():
            return SimpleNamespace(
                content=[SimpleNamespace(type="text", text="{}")],
                stop_reason="end_turn",
                usage=SimpleNamespace(input_tokens=1, output_tokens=1),
            )

        enabled, disabled = FakeClient(reply()), FakeClient(reply())
        AnthropicProvider(client=enabled, structured_output=True).complete(make_request())
        AnthropicProvider(client=disabled).complete(make_request())

        self.assertIn("format", enabled.calls[0]["output_config"])
        self.assertNotIn("format", disabled.calls[0]["output_config"])


class ErrorClassificationTests(unittest.TestCase):
    def test_status_codes_decide_whether_an_error_is_retryable(self) -> None:
        cases = {400: False, 401: False, 404: False, 408: True, 429: True, 500: True, 529: True}
        for status, retryable in cases.items():
            translated = classify_provider_error(api_error("APIStatusError", status))
            self.assertEqual(translated.retryable, retryable, status)

    def test_client_errors_explain_themselves_but_server_errors_do_not(self) -> None:
        bad_request = api_error("BadRequestError", 400, "temperature is not supported")
        server_error = api_error("InternalServerError", 500, "internal detail")

        self.assertIn("temperature", str(classify_provider_error(bad_request)))
        self.assertNotIn("internal detail", str(classify_provider_error(server_error)))

    def test_transport_errors_are_retryable_and_other_errors_are_ignored(self) -> None:
        class APIConnectionError(Exception):
            pass

        class APITimeoutError(APIConnectionError):
            pass

        self.assertTrue(classify_provider_error(APITimeoutError()).retryable)
        self.assertIsNone(classify_provider_error(ValueError("not an api error")))


class PriceTableTests(unittest.TestCase):
    def test_charges_cache_tokens_at_their_own_rates(self) -> None:
        table = PriceTable(
            {"anthropic/m": ModelPrice(input=2.0, output=10.0, cache_read=0.1, cache_write=2.5)}
        )

        cost = table.estimate(
            "anthropic",
            "m",
            input_tokens=1_000_000,
            output_tokens=100_000,
            cache_creation_tokens=200_000,
            cache_read_tokens=1_000_000,
        )

        self.assertEqual(cost, 3.6)

    def test_unknown_model_has_no_estimate(self) -> None:
        self.assertIsNone(
            PriceTable({}).estimate("a", "b", input_tokens=1, output_tokens=1)
        )

    def test_missing_cache_rate_makes_the_estimate_unknown(self) -> None:
        table = PriceTable({"p/m": ModelPrice(input=1.0, output=1.0)})

        self.assertIsNone(
            table.estimate("p", "m", input_tokens=1, output_tokens=1, cache_read_tokens=5)
        )
        self.assertIsNotNone(table.estimate("p", "m", input_tokens=1, output_tokens=1))

    def test_packaged_table_covers_every_documented_model(self) -> None:
        table = PriceTable.from_file()
        for provider, model in (
            ("groq", "openai/gpt-oss-20b"),
            ("groq", "openai/gpt-oss-120b"),
            ("anthropic", "claude-haiku-5-5"),
            ("anthropic", "claude-sonnet-5-5"),
            ("anthropic", "claude-opus-5-5"),
            ("anthropic", "claude-fable-5-2"),
        ):
            self.assertIsNotNone(table.lookup(provider, model), model)
        self.assertIsNotNone(table.verified_on)


if __name__ == "__main__":
    unittest.main()
