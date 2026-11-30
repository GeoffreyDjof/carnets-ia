"""C2 (profil validé avant tout appel), C14 (fournisseur au choix par variable d'environnement)."""
import json
import unittest

from agent import runner
from agent.config import ConfigError, ModelSpec, load_settings
from agent.profile import load_profile
import carnets
from tests import fakes


class Settings(unittest.TestCase):
    def test_each_role_picks_its_provider(self):
        env = fakes.ENV | {"VEILLE_MODEL_CRITIQUE": "openrouter:mistralai/mistral-large"}
        models = load_settings(env).models
        self.assertEqual({r: m.provider for r, m in models.items()},
                         {"collecteur": "openai", "redacteur": "anthropic", "critique": "openrouter"})
        self.assertEqual(str(models["critique"]), "openrouter:mistralai/mistral-large")

    def test_default_model_and_independence_flag(self):
        settings = load_settings({"VEILLE_MODEL": "anthropic:claude-sonnet-5-5", "ANTHROPIC_API_KEY": "k"})
        self.assertFalse(settings.independent_critic)
        self.assertTrue(load_settings(fakes.ENV).independent_critic)

    def test_missing_key_or_model_fails_before_any_call(self):
        with self.assertRaisesRegex(ConfigError, "VEILLE_MODEL"):
            load_settings({})
        with self.assertRaisesRegex(ConfigError, "OPENAI_API_KEY"):
            load_settings({"VEILLE_MODEL": "openai:gpt-6.2-sol"})
        for text in ("gpt-6.2-sol", "mistral:large", "openai:"):
            with self.subTest(text=text), self.assertRaises(ConfigError):
                ModelSpec.parse(text)

    def test_budget_from_environment(self):
        budget = load_settings(fakes.ENV | {"VEILLE_BUDGET_USD": "0.25", "VEILLE_BUDGET_SECONDES": "60"}).budget
        self.assertEqual((str(budget.cost_usd), budget.seconds), ("0.25", 60))
        with self.assertRaisesRegex(ConfigError, "Budget invalide"):
            load_settings(fakes.ENV | {"VEILLE_BUDGET_USD": "-1"})


class Profile(unittest.TestCase):
    def test_repository_profile_is_valid(self):
        profile = load_profile(carnets.ROOT / "editorial/profile.json")
        self.assertLessEqual(profile.max_articles, 5)

    def test_invalid_profile_fails_clearly_without_any_api_call(self):
        cases = {"max_articles": 9, "timezone": "Mars/Olympus", "source_families": [], "inconnu": "x"}
        for key, value in cases.items():
            with self.subTest(key=key), fakes.Sandbox() as sandbox:
                path = sandbox.root / "editorial/profile.json"
                path.write_text(json.dumps(carnets.read(path) | {key: value}), encoding="utf-8")
                llm = fakes.FakeLLM({})
                with self.assertRaisesRegex(ConfigError, f"Profil invalide .*{key}"):
                    import asyncio
                    asyncio.run(runner.run(fakes.ENV, "x", llm_http=llm.client(), root=sandbox.root / "runs"))
                self.assertEqual(llm.requests, [])
                self.assertFalse((sandbox.root / "runs").exists())

    def test_private_term_in_prompt_blocks_before_network(self):
        with fakes.Sandbox() as sandbox:
            (sandbox.root / ".privacy-local.txt").write_text("projet confidentiel\n", encoding="utf-8")
            prompt = sandbox.root / "editorial/prompt.md"
            prompt.write_text(prompt.read_text(encoding="utf-8") + "\nLe projet confidentiel.", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Terme privé"):
                runner.preflight(fakes.ENV)
