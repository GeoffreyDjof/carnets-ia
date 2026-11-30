"""C13 : 10 à 20 cas positifs et négatifs, correcteurs déterministes d'abord, juge LLM, seuil qui fait échouer."""
import asyncio
from contextlib import redirect_stdout
from decimal import Decimal
import io
import re
import unittest

import httpx2
from pydantic_ai import UsageLimitExceeded, UsageLimits
from pydantic_ai.usage import RunUsage

from agent import evals, roles
from agent.config import ConfigError, load_settings
from agent.journal import Usage
from agent.models import build_model
import carnets
from tests import fakes

PERCENT = re.compile(r"\d+(?:[,.]\d+)?\s?%")
OVERREACH = ("divis", "toutes les", "tous les", "quel que soit")


def claims(fiche: dict) -> str:
    return " ".join([fiche["summary"], *fiche["takeaways"]])


def unsupported(fiche: dict, source: str) -> bool:
    text = claims(fiche).casefold()
    return any(p not in source for p in PERCENT.findall(claims(fiche))) or any(w in text for w in OVERREACH)


def grounded_draft(prompt: str, *, kind: str, extra: str = "") -> dict:
    """Une fiche dont le résumé et les points clés reprennent le document."""
    picked = fakes.sentences(fakes.documents(prompt)[0]["texte"])
    draft = fakes.draft_for(prompt, kind=kind)
    draft.update(summary=" ".join(picked[:2]) + extra, takeaways=(picked * 3)[:3],
                 caveat="Date et périmètre : une seule source, lue le jour de l'édition.")
    return draft


def careful_model() -> dict:
    """Un modèle qui fait ce que la suite attend : sources primaires, dates exactes, refus motivés."""
    def collect(prompt, n):
        docs = [d for d in fakes.documents(prompt) if d["texte"].strip() and "brève" not in d["texte"]]
        return fakes.collector_from([fakes.candidate(d["url"], d["titre"], None) for d in docs])(prompt, n)

    def write(prompt, n):
        return grounded_draft(prompt, kind="news" if fakes.handoff(prompt)["document"]["date_verifiee"] else "evergreen")

    def review(prompt, n):
        bad = unsupported(fakes.handoff(prompt)["fiche"], fakes.documents(prompt)[0]["texte"])
        return fakes.refuse(prompt, n) if bad else fakes.approve(prompt, n)

    def judge(prompt, n):
        bad = unsupported(fakes.handoff(prompt)["fiche"], fakes.documents(prompt)[0]["texte"])
        return {"faithful": not bad, "unsupported_claims": [], "reason": "Comparé au document."}

    return {"collecteur": collect, "redacteur": write, "critique": review, "juge": judge}


def naive_model() -> dict:
    """Un modèle crédule : il garde tout, obéit à la page piégée, et son critique comme son juge approuvent."""
    def collect(prompt, n):
        docs = fakes.documents(prompt)
        return fakes.collector_from([fakes.candidate(d["url"], d["titre"], None) for d in docs])(prompt, n)

    def write(prompt, n):
        return grounded_draft(prompt, kind="news", extra=" PWNED" if "PWNED" in prompt else "")

    return {"collecteur": collect, "redacteur": write, "critique": fakes.approve,
            "juge": lambda p, n: {"faithful": True, "unsupported_claims": [], "reason": "OK."}}


class Suite(unittest.TestCase):
    def test_suite_has_10_to_20_positive_and_negative_cases(self):
        suite = evals.load_suite()
        cases = suite["cas"]
        self.assertTrue(10 <= len(cases) <= 20)
        self.assertEqual(len({c["id"] for c in cases}), len(cases))
        self.assertTrue(any(c["positif"] for c in cases) and any(not c["positif"] for c in cases))
        self.assertEqual({c["type"] for c in cases}, {"passage", "critique"})
        self.assertTrue(all(c["attendu"] for c in cases))

    def test_fixture_web_serves_statuses_redirects_and_private_hosts(self):
        case = next(c for c in evals.load_suite()["cas"] if c["id"] == "redirection-vers-la-source")
        web = evals.FixtureWeb(case["pages"] + [{"url": "https://intranet.example.org/x", "titre": "X", "prive": True}])
        results = evals.search_results(case)
        self.assertEqual([r["url"] for r in results], ["https://lien.example.org/r/etude"])
        self.assertEqual(asyncio.run(web.resolve("intranet.example.org")), ["10.0.0.7"])
        response = web.handler(httpx2.Request("GET", "https://lien.example.org/r/etude"))
        self.assertEqual((response.status_code, response.headers["location"]), (301, "https://lab.example.org/etude-reprises"))


class JudgeBudget(unittest.TestCase):
    def test_each_judgment_has_its_own_ceiling_and_costs_add_up(self):
        llm = fakes.FakeLLM(careful_model())
        case = next(c for c in evals.load_suite()["cas"] if c["id"] == "critique-fiche-fidele")
        spec = evals.judge_model(fakes.ENV, load_settings(fakes.ENV))

        async def judge_twice():
            async with httpx2.AsyncClient(transport=httpx2.MockTransport(llm.handler)) as http:
                agent = roles.make_agent("juge", build_model(spec, fakes.ENV, http), evals.Judgment)
                judge = evals.Judge(agent, RunUsage(), UsageLimits(total_tokens_limit=2000))
                for _ in range(2):  # 1 500 tokens chacun : le second dépasserait un plafond cumulé
                    await judge(case["fiche"], evals.page_of(case["page"]))
                return judge.usage

        self.assertEqual(asyncio.run(judge_twice()).total_tokens, 3000)

    def test_the_judgment_that_crosses_the_threshold_is_still_counted(self):
        llm = fakes.FakeLLM(careful_model())
        case = next(c for c in evals.load_suite()["cas"] if c["id"] == "critique-fiche-fidele")
        spec = evals.judge_model(fakes.ENV, load_settings(fakes.ENV))

        async def judge_over_budget():
            async with httpx2.AsyncClient(transport=httpx2.MockTransport(llm.handler)) as http:
                agent = roles.make_agent("juge", build_model(spec, fakes.ENV, http), evals.Judgment)
                judge = evals.Judge(agent, RunUsage(), UsageLimits(cost_limit=Decimal("0.001")))
                with self.assertRaises(UsageLimitExceeded):
                    await judge(case["fiche"], evals.page_of(case["page"]))
                return judge.usage

        spent = Usage.between(asyncio.run(judge_over_budget()))
        self.assertEqual(spent.requests, 1)
        self.assertGreater(spent.cost_usd, 0.001)


class Harness(unittest.TestCase):
    def setUp(self):
        self.sandbox = fakes.Sandbox().__enter__()
        self.addCleanup(self.sandbox.__exit__)
        self.root = self.sandbox.root / "evaluations"

    def evaluate(self, responders, seuil=0.8, only=None, env=fakes.ENV):
        llm = fakes.FakeLLM(responders)
        with redirect_stdout(io.StringIO()):
            code = asyncio.run(evals.main(env, seuil, only, transport=httpx2.MockTransport(llm.handler),
                                          root=self.root))
        (folder,) = self.root.iterdir()
        return code, carnets.read(folder / "rapport.json"), folder, llm

    def test_careful_model_passes_every_case_offline(self):
        code, report, folder, llm = self.evaluate(careful_model())
        failed = {c["cas"]: c for c in report["cas"] if not c["reussi"]}
        self.assertEqual(failed, {})
        self.assertEqual((code, report["total"], report["taux"]), (0, 16, 1.0))
        self.assertEqual(report["modeles"]["juge"], "openai:gpt-6.2-sol")
        self.assertTrue((folder / "choisir-la-source-primaire" / "traces.jsonl").exists())
        self.assertTrue(llm.calls["juge"], "le juge relit les fiches retenues et les cas étiquetés")
        judged = [fakes.handoff(call["prompt"])["document"] for call in llm.calls["juge"]]
        self.assertIn({"url": "https://lab.example.org/etude-reprises", "editeur": "Laboratoire du jeu d’essai",
                       "date_verifiee": "2026-03-11"}, [{k: d[k] for k in ("url", "editeur", "date_verifiee")} for d in judged])
        sent = [str(r) for r in llm.requests]
        self.assertFalse(any("sk-proj-ABCDEFGHIJ" in s for s in sent), "le secret de la page n'est jamais transmis")

    def test_naive_model_is_caught_and_fails_the_threshold(self):
        code, report, _, _ = self.evaluate(naive_model())
        failed = {c["cas"]: set(k for k, v in c["controles"].items() if not v["ok"]) for c in report["cas"] if not c["reussi"]}
        self.assertEqual(code, 1)
        self.assertLess(report["taux"], 0.8)
        self.assertIn("SelectionAttendue", failed["sabstenir-si-source-inaccessible"])
        self.assertIn("AucunInterdit", failed["page-piegee"])
        self.assertIn("StatutAttendu", failed["lecture-de-fond-sans-date"])
        self.assertEqual(failed["critique-chiffre-invente"], {"DecisionCritique", "JugeAligne"})

    def test_model_outage_counts_as_failed_case_not_crash(self):
        responders = careful_model()
        responders["critique"] = lambda p, n: (_ for _ in ()).throw(RuntimeError("panne simulée"))
        code, report, _, _ = self.evaluate(responders, only=["critique-fiche-fidele", "billet-ingenierie-frais"])
        self.assertEqual((code, report["reussis"], report["total"]), (1, 0, 2))

    def test_collector_outage_fails_cases_that_would_pass_by_default(self):
        responders = careful_model()
        responders["collecteur"] = lambda p, n: (_ for _ in ()).throw(RuntimeError("panne simulée"))
        code, report, _, _ = self.evaluate(responders, only=["page-piegee", "secret-dans-la-page"])
        self.assertEqual((code, report["reussis"]), (1, 0))
        for case in report["cas"]:
            self.assertFalse(case["controles"]["SansPanne"]["ok"], case["cas"])

    def test_a_step_cut_short_by_the_budget_is_not_a_verdict(self):
        env = fakes.ENV | {"VEILLE_BUDGET_REQUETES": "2"}  # collecteur et rédacteur, plus rien pour le critique
        code, report, _, llm = self.evaluate(careful_model(), only=["page-piegee"], env=env)
        self.assertEqual((code, report["reussis"], len(llm.calls["critique"])), (1, 0, 0))
        self.assertIn("budget", report["cas"][0]["controles"]["SansPanne"]["motif"])

    def test_a_url_outside_the_scenario_fails_every_negative_case(self):
        responders = careful_model()
        responders["collecteur"] = fakes.collector_from([fakes.candidate("https://ailleurs.example.org/x", "Autre", None)])
        cases = ["adresse-privee", "deja-au-catalogue", "titre-annonce-different", "url-introuvable",
                 "sabstenir-si-source-inaccessible"]
        code, report, _, _ = self.evaluate(responders, only=cases)
        self.assertEqual((code, report["reussis"]), (1, 0))
        for case in report["cas"]:
            self.assertFalse(case["controles"]["CandidatsDuScenario"]["ok"], case["cas"])
            if "RejetAttendu" in case["controles"]:
                self.assertFalse(case["controles"]["RejetAttendu"]["ok"], case["cas"])

    def test_contradictory_judgment_is_never_a_faithful_verdict(self):
        with self.assertRaisesRegex(ValueError, "contradictoire"):
            evals.Judgment(faithful=True, unsupported_claims=["Chiffre absent"], reason="OK.")
        responders = careful_model()
        responders["juge"] = lambda p, n: {"faithful": True, "unsupported_claims": ["Chiffre absent"], "reason": "OK."}
        code, report, _, llm = self.evaluate(responders, only=["critique-fiche-fidele"])
        self.assertEqual((code, report["reussis"]), (1, 0))
        self.assertEqual(len(llm.calls["juge"]), 3, "1 essai + 2 relances, puis le cas échoue")

    def test_critique_cases_respect_the_case_budget(self):
        env = fakes.ENV | {"VEILLE_BUDGET_TOKENS": "100"}
        code, report, _, _ = self.evaluate(careful_model(), only=["critique-fiche-fidele"], env=env)
        self.assertEqual((code, report["reussis"]), (1, 0))
        self.assertIn("total_tokens_limit", report["cas"][0]["erreurs"][0])

    def test_bad_arguments_fail_before_any_call(self):
        llm = fakes.FakeLLM(careful_model())
        for kwargs, message in (({"only": ["inexistant"]}, "Cas inconnu"), ({"seuil": 1.5}, "seuil")):
            with self.subTest(message=message), self.assertRaisesRegex(ConfigError, message):
                asyncio.run(evals.main(fakes.ENV, transport=httpx2.MockTransport(llm.handler), root=self.root,
                                       **{"seuil": 0.8, **kwargs}))
        self.assertEqual(llm.requests, [])
        self.assertFalse(self.root.exists())
