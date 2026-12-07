from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from llm_test_support import ROOT

from job_hunt_llm import (
    ConfigError,
    ModelRole,
    ModelTier,
    PriceTable,
    ProviderSpec,
    ToolkitSettings,
    anthropic_structured_output_enabled,
    build_providers,
    build_toolkit,
    default_env_paths,
    load_env,
    parse_env_text,
)

# The shape of a minimal real .env: models and routes only, no provider or tuning lines.
USER_ENV = {
    "LLM_CHEAP_MODEL": "cheap-main",
    "LLM_CHEAP_ESCALATION_MODEL": "cheap-big",
    "LLM_STANDARD_MODEL": "std-main",
    "LLM_STANDARD_FALLBACK_MODEL": "std-small",
    "LLM_STRONG_MODEL": "strong-main",
    "LLM_STRONG_ESCALATION_MODEL": "strong-top",
}


class EnvFileTests(unittest.TestCase):
    def test_parses_quotes_exports_and_comments(self) -> None:
        text = (
            "# comment\n"
            "A=1\n"
            'export B="two words" # trailing\n'
            "C='three'\n"
            "D=four # note\n"
            "bad line\n"
            "E=\n"
        )
        self.assertEqual(
            parse_env_text(text),
            {"A": "1", "B": "two words", "C": "three", "D": "four", "E": ""},
        )

    def test_precedence_is_process_then_root_then_legacy_file(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "resume-tailoring").mkdir()
            (root / ".env").write_text("A=root\nB=root\n")
            (root / "resume-tailoring" / ".env").write_text("A=legacy\nC=legacy\n")

            with self.assertLogs("job_hunt_llm.envfile", level="WARNING"):
                merged = load_env(
                    default_env_paths(root), {"B": "process", "EMPTY": ""}
                )

        self.assertEqual(merged, {"A": "root", "B": "process", "C": "legacy"})

    def test_warns_by_name_only_when_the_process_environment_shadows_a_file(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / ".env").write_text("API_KEY=sentinel-file-value\nSAME=1\n")

            with self.assertLogs("job_hunt_llm.envfile", level="WARNING") as logs:
                merged = load_env(
                    default_env_paths(root),
                    {"API_KEY": "sentinel-shell-value", "SAME": "1"},
                )

        output = "\n".join(logs.output)
        self.assertIn("API_KEY", output)
        self.assertNotIn("SAME", output)
        self.assertNotIn("sentinel", output)
        self.assertEqual(merged["API_KEY"], "sentinel-shell-value")


class SettingsTests(unittest.TestCase):
    def settings(self, extra=None):
        return ToolkitSettings.from_env({**USER_ENV, **(extra or {})}, Path("/tmp/job-hunt"))

    def test_minimal_environment_gets_documented_tier_defaults(self) -> None:
        settings = self.settings()
        cheap = settings.model_for(ModelTier.CHEAP)
        standard = settings.model_for(ModelTier.STANDARD)
        strong = settings.model_for(ModelTier.STRONG)

        self.assertEqual(
            [cheap.provider, standard.provider, strong.provider],
            ["groq", "anthropic", "anthropic"],
        )
        self.assertEqual(cheap.temperature, 0.1)
        self.assertIsNone(standard.temperature)
        self.assertEqual(
            [cheap.effort, standard.effort, strong.effort], ["low", "medium", "medium"]
        )
        self.assertGreaterEqual(cheap.max_tokens, 4096)

    def test_reads_escalation_and_fallback_models(self) -> None:
        settings = self.settings()
        cheap = settings.model_for(ModelTier.CHEAP)
        standard = settings.model_for(ModelTier.STANDARD)

        self.assertEqual(cheap.for_role(ModelRole.ESCALATION).model, "cheap-big")
        self.assertIsNone(cheap.for_role(ModelRole.FALLBACK))
        self.assertEqual(standard.for_role(ModelRole.FALLBACK).model, "std-small")
        self.assertIsNone(standard.for_role(ModelRole.ESCALATION))

    def test_anthropic_tier_rejects_temperature(self) -> None:
        settings = self.settings({"LLM_STANDARD_TEMPERATURE": "0.2"})
        with self.assertRaises(ConfigError) as caught:
            settings.model_for(ModelTier.STANDARD)
        self.assertIn("reject temperature", str(caught.exception))

    def test_cheap_tier_on_anthropic_gets_no_default_temperature(self) -> None:
        # The cheap tier defaults to temperature 0.1 for Groq. Claude rejects temperature, so
        # pointing the cheap tier at Anthropic must not inherit that default.
        cheap = self.settings({"LLM_CHEAP_PROVIDER": "anthropic"}).model_for(ModelTier.CHEAP)
        self.assertEqual(cheap.provider, "anthropic")
        self.assertIsNone(cheap.temperature)

    def test_explicit_temperature_on_an_anthropic_cheap_tier_is_still_rejected(self) -> None:
        settings = self.settings(
            {"LLM_CHEAP_PROVIDER": "anthropic", "LLM_CHEAP_TEMPERATURE": "0.1"}
        )
        with self.assertRaises(ConfigError) as caught:
            settings.model_for(ModelTier.CHEAP)
        self.assertIn("reject temperature", str(caught.exception))

    def test_default_temperature_follows_the_provider_not_just_the_tier(self) -> None:
        groq_cheap = self.settings({"LLM_CHEAP_PROVIDER": "groq"}).model_for(ModelTier.CHEAP)
        other_cheap = self.settings({"LLM_CHEAP_PROVIDER": "other"}).model_for(ModelTier.CHEAP)
        groq_standard = self.settings({"LLM_STANDARD_PROVIDER": "groq"}).model_for(
            ModelTier.STANDARD
        )
        self.assertEqual(groq_cheap.temperature, 0.1)
        self.assertEqual(other_cheap.temperature, 0.1)
        self.assertIsNone(groq_standard.temperature)

    def test_invalid_numbers_name_the_variable_but_not_the_value(self) -> None:
        with self.assertRaises(ConfigError) as caught:
            self.settings({"LLM_CHEAP_MAX_TOKENS": "hunter2"})
        self.assertIn("LLM_CHEAP_MAX_TOKENS", str(caught.exception))
        self.assertNotIn("hunter2", str(caught.exception))

    def test_unknown_effort_is_rejected(self) -> None:
        with self.assertRaises(ConfigError):
            self.settings({"LLM_CHEAP_EFFORT": "turbo"}).model_for(ModelTier.CHEAP)

    def test_missing_model_is_rejected(self) -> None:
        settings = ToolkitSettings.from_env({}, Path("/tmp/job-hunt"))
        with self.assertRaises(ConfigError):
            settings.model_for(ModelTier.CHEAP)


class FactoryTests(unittest.TestCase):
    ENV = {**USER_ENV, "GROQ_API_KEY": "g-key", "ANTHROPIC_API_KEY": "a-key"}

    def specs(self, built):
        def maker(name):
            def build(api_key, environ):
                built.append((name, api_key))
                return object()

            return build

        return {
            "groq": ProviderSpec("GROQ_API_KEY", maker("groq")),
            "anthropic": ProviderSpec("ANTHROPIC_API_KEY", maker("anthropic")),
        }

    def settings(self):
        return ToolkitSettings.from_env(self.ENV, Path("/tmp/job-hunt"))

    def test_builds_only_providers_used_by_selected_tiers(self) -> None:
        built = []
        providers = build_providers(
            self.settings(), self.ENV, tiers=[ModelTier.CHEAP], specs=self.specs(built)
        )
        self.assertEqual(list(providers), ["groq"])
        self.assertEqual(built, [("groq", "g-key")])

    def test_builds_each_provider_once_for_all_tiers(self) -> None:
        built = []
        build_providers(self.settings(), self.ENV, specs=self.specs(built))
        self.assertEqual(sorted(built), [("anthropic", "a-key"), ("groq", "g-key")])

    def test_missing_key_names_the_variable_only(self) -> None:
        with self.assertRaises(ConfigError) as caught:
            build_providers(
                self.settings(),
                {"ANTHROPIC_API_KEY": "a-key"},
                tiers=[ModelTier.CHEAP],
                specs=self.specs([]),
            )
        self.assertEqual(str(caught.exception), "GROQ_API_KEY is not set")

    def test_unknown_provider_is_rejected(self) -> None:
        settings = ToolkitSettings.from_env(
            {**USER_ENV, "LLM_CHEAP_PROVIDER": "mystery"}, Path("/tmp/job-hunt")
        )
        with self.assertRaises(ConfigError) as caught:
            build_providers(
                settings, self.ENV, tiers=[ModelTier.CHEAP], specs=self.specs([])
            )
        self.assertIn("mystery", str(caught.exception))

    def test_build_toolkit_wires_paths_under_the_project_root(self) -> None:
        root = Path("/tmp/job-hunt")
        toolkit = build_toolkit(
            project_root=root,
            environ=USER_ENV,
            providers={"groq": object(), "anthropic": object()},
        )
        self.assertEqual(toolkit.settings.cache_path, root / "logs" / "llm-cache.json")


class StructuredOutputFlagTests(unittest.TestCase):
    def test_the_flag_is_off_unless_explicitly_enabled(self) -> None:
        name = "LLM_ANTHROPIC_STRUCTURED_OUTPUT"
        for environ in ({}, {name: ""}, {name: "false"}, {name: "0"}, {name: "off"}):
            self.assertFalse(anthropic_structured_output_enabled(environ), environ)
        for value in ("1", "true", "TRUE", " yes ", "on"):
            self.assertTrue(anthropic_structured_output_enabled({name: value}), value)


class ExampleConfigTests(unittest.TestCase):
    def values(self):
        return parse_env_text((ROOT / ".env.example").read_text(encoding="utf-8"))

    def test_example_ships_without_credentials(self) -> None:
        values = self.values()
        self.assertEqual(values["GROQ_API_KEY"], "")
        self.assertEqual(values["ANTHROPIC_API_KEY"], "")

    def test_every_model_in_the_example_has_a_verified_price(self) -> None:
        settings = ToolkitSettings.from_env(self.values(), ROOT)
        prices = PriceTable.from_file()
        for tier in ModelTier:
            config = settings.model_for(tier)
            for role in ModelRole:
                routed = config.for_role(role)
                if routed is not None:
                    self.assertIsNotNone(
                        prices.lookup(routed.provider, routed.model),
                        f"{tier.value}/{role.value}: {routed.model}",
                    )
        self.assertIsNotNone(prices.verified_on)


if __name__ == "__main__":
    unittest.main()
