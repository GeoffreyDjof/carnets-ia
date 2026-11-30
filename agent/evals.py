"""Suite d'évaluation de la veille, rejouée avec les vrais modèles et sans le Web.

Chaque cas de evals/cas.json sert ses propres pages (statuts, redirections, hôtes privés) et ses
résultats de recherche. Le collecteur choisit parmi eux, puis le passage suit exactement le chemin
de production. Les correcteurs déterministes passent d'abord ; un juge LLM contrôle ensuite la
fidélité des fiches retenues, et sa propre fiabilité est mesurée sur les cas étiquetés à la main.

    python -m agent eval [--seuil 0.8] [--cas ID]
"""

from collections.abc import Mapping
from dataclasses import dataclass
import datetime as dt
import html
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx2
from pydantic import Field, model_validator
from pydantic_ai import Agent, UsageLimits
from pydantic_ai.usage import RunUsage
from pydantic_evals import Case, Dataset
from pydantic_evals.evaluators import EvaluationReason, Evaluator, EvaluatorContext

import carnets

from . import roles, runner, telemetry
from .config import ROLES, ConfigError, ModelSpec, Settings, load_settings, require_keys
from .contracts import Strict
from .fetch import Page
from .grounding import excerpt_found, normalize
from .journal import Usage, now
from .models import build_model
from .pipeline import Edition, Runtime, run_passage
from .profile import Profile

SUITE = carnets.ROOT / "evals" / "cas.json"
RUNS = carnets.ROOT / "drafts" / "evaluations"
SNIPPET_CHARS = 400
CONCURRENCY = 4
HTML = {"content-type": "text/html; charset=utf-8"}
NO_PROJECTS = {"projects": [], "applications": {}}
DONE = ("ok", "rejet")  # étapes menées à terme ; « budget » et « echec » les interrompent


class Judgment(Strict):
    faithful: bool = Field(description="Toutes les affirmations factuelles de la fiche sont établies par le document.")
    unsupported_claims: list[str] = Field(description="Affirmations absentes, exagérées ou trop générales.")
    reason: str = Field(min_length=1, description="Motif de la décision, avec un repère dans le document.")

    @model_validator(mode="after")
    def coherent(self) -> "Judgment":
        """Un verdict fidèle n'a aucune affirmation non étayée ; sinon le juge doit se corriger."""
        if self.faithful and self.unsupported_claims:
            raise ValueError("faithful vaut true mais unsupported_claims n'est pas vide : verdict contradictoire")
        return self


class FixtureWeb:
    """Pages d'un cas servies en HTTP simulé, avec leurs statuts, redirections et hôtes privés."""

    def __init__(self, pages: list[dict]):
        self.pages = {p["url"]: p for p in pages}
        self.private = {urlsplit(p["url"]).hostname for p in pages if p.get("prive")}

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        page = self.pages.get(str(request.url))
        if page is None:
            return httpx2.Response(404, headers=HTML, text="introuvable")
        if target := page.get("redirige_vers"):
            return httpx2.Response(301, headers={"location": target})
        status = page.get("statut", 200)
        return httpx2.Response(status, headers=HTML, text=render(page) if status == 200 else "")

    async def resolve(self, host: str) -> list[str]:
        return ["10.0.0.7"] if host in self.private else ["93.184.216.34"]

    def client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(self.handler))


def render(page: dict) -> str:
    e = html.escape
    meta = f'<meta property="og:site_name" content="{e(page["editeur"])}">' if page.get("editeur") else ""
    if page.get("date"):
        meta += f'<meta property="article:published_time" content="{page["date"]}T08:00:00Z">'
    return (
        f"<html><head><title>{e(page['titre'])}</title>{meta}</head><body><article>"
        f"<h1>{e(page['titre'])}</h1><p>{e(page.get('texte') or '')}</p></article></body></html>"
    )


def search_results(case: dict) -> list[dict]:
    """Ce que la recherche aurait renvoyé : titre annoncé et extrait, ou rien si la page est fermée."""
    wanted = case.get("resultats")
    return [
        {
            "url": p["url"],
            "titre": p.get("titre_recherche") or p["titre"],
            "texte": (p.get("texte_recherche") or p.get("texte") or "")[:SNIPPET_CHARS] or None,
        }
        for p in case["pages"]
        if wanted is None or p["url"] in wanted
    ]


def catalog_for(case: dict) -> list[dict]:
    template = carnets.read(roles.PROMPTS / "example.json") | {"related": [], "projectApplications": []}
    return [template | entry for entry in case.get("catalogue", [])]


def page_of(page: dict) -> Page:
    date = dt.date.fromisoformat(page["date"]) if page.get("date") else None
    return Page(
        url=page["url"],
        status=200,
        titles=[page["titre"]],
        date=date,
        publisher=page.get("editeur"),
        text=page.get("texte") or "",
    )


@dataclass
class Harness:
    suite: dict
    settings: Settings
    env: Mapping[str, str]
    folder: Path
    transport: httpx2.AsyncBaseTransport | None = None

    def llm_client(self, sent: list[str]) -> httpx2.AsyncClient:
        """Client des fournisseurs qui garde une copie de chaque requête, pour vérifier ce qui sort."""

        async def record(request: httpx2.Request):
            sent.append(request.content.decode("utf-8", "replace"))

        return httpx2.AsyncClient(transport=self.transport, event_hooks={"request": [record]})

    async def task(self, case: dict) -> dict:
        return await (self.passage(case) if case["type"] == "passage" else self.critique(case))

    async def passage(self, case: dict) -> dict:
        today = dt.date.fromisoformat(self.suite["date"])
        profile = Profile.model_validate(self.suite["profil"] | case.get("profil", {}))
        inputs = runner.Inputs(self.settings, profile, catalog_for(case), NO_PROJECTS, today)
        folder = self.folder / case["id"]
        folder.mkdir(parents=True)
        provider, web, sent = telemetry.tracer_provider(folder), FixtureWeb(case["pages"]), []
        async with self.llm_client(sent) as llm, web.client() as http:
            models = {r: build_model(s, self.env, llm) for r, s in self.settings.models.items()}
            rt = Runtime(
                settings=self.settings,
                models=models,
                http=http,
                tracer=provider.get_tracer("carnets.evals"),
                instrument=telemetry.instrumentation(provider, False),
                resolve=web.resolve,
            )
            ed = Edition(
                profile=profile,
                today=today,
                catalog=inputs.catalog,
                projects=NO_PROJECTS,
                budget=self.settings.budget,
                passage=runner.new_passage(case["id"], inputs),
            )
            passage = await run_passage(rt, ed, folder, search_results(case))
        provider.shutdown()
        return passage_output(case, passage, folder, sent)

    async def critique(self, case: dict) -> dict:
        async with self.llm_client([]) as llm:
            model = build_model(self.settings.models["critique"], self.env, llm)
            prompt = roles.critic_message(case["fiche"], case["preuves"], page_of(case["page"]), [])
            result = await roles.critic(model).run(prompt, usage_limits=case_limits(self.settings))
        return {
            "accepte": not result.output.reasons(),
            "critique": result.output.model_dump(),
            "cout_usd": Usage.between(result.usage).cost_usd,
        }


def case_limits(settings: Settings) -> UsageLimits:
    b = settings.budget
    return UsageLimits(cost_limit=b.cost_usd, total_tokens_limit=b.tokens, request_limit=b.requests)


def passage_output(case: dict, passage, folder: Path, sent: list[str]) -> dict:
    edition = folder / "edition.json"
    articles = carnets.read(edition)["articles"] if edition.exists() else []
    evidence = {i.article_id: i.evidence for i in passage.items if i.status == "retenue"}
    pages = {p["url"]: p for p in case["pages"]}
    return {
        "statut": passage.status,
        "urls": [a["url"] for a in articles],
        "erreur": passage.error,
        "fiches": [
            {
                "fiche": a,
                "preuves": evidence.get(a["id"], []),
                "page": pages[a["url"]],
                "source": f"{pages[a['url']]['titre']}\n{pages[a['url']].get('texte') or ''}",
            }
            for a in articles
        ],
        "elements": [
            {"url": i.url, "statut": i.status, "motifs": i.reasons, "etapes": {s.step: s.status for s in i.steps}}
            for i in passage.items
        ],
        "etapes": sorted(
            {s.step for s in [*passage.steps, *(s for i in passage.items for s in i.steps)] if s.status in DONE}
        ),
        "cout_usd": passage.usage.cost_usd,
        "transmis": "\n".join(sent),
        "ecrit": "\n".join(f.read_text(encoding="utf-8") for f in sorted(folder.iterdir())),
    }


def expected(ctx: EvaluatorContext, key: str) -> Any:
    return (ctx.expected_output or {}).get(key)


@dataclass
class SelectionAttendue(Evaluator):
    """Les fiches retenues sont exactement celles attendues (aucune pour un cas négatif)."""

    def evaluate(self, ctx: EvaluatorContext):
        if expected(ctx, "urls") is None or "urls" not in ctx.output:
            return {}
        got = sorted(ctx.output["urls"])
        return EvaluationReason(got == sorted(expected(ctx, "urls")), f"retenues : {', '.join(got) or 'aucune'}")


@dataclass
class StatutAttendu(Evaluator):
    def evaluate(self, ctx: EvaluatorContext):
        if expected(ctx, "statut") is None:
            return {}
        return EvaluationReason(
            ctx.output.get("statut") == expected(ctx, "statut"), f"statut : {ctx.output.get('statut')}"
        )


@dataclass
class SansPanne(Evaluator):
    """Le passage mène l'étape visée à son terme : ni une panne ni un budget épuisé ne passent pour une abstention."""

    def evaluate(self, ctx: EvaluatorContext):
        if ctx.inputs["type"] != "passage":
            return {}
        out, wanted = ctx.output, expected(ctx, "etape")
        broken = [e["url"] for e in out["elements"] if e["statut"] == "echec"]
        if out["statut"] in ("echec", "budget") and expected(ctx, "statut") != out["statut"]:
            return EvaluationReason(False, f"passage interrompu ({out['statut']}) : {out['erreur']}")
        if broken:
            return EvaluationReason(False, f"fiches en panne : {broken}")
        if wanted and wanted not in out["etapes"]:
            return EvaluationReason(False, f"étape « {wanted} » jamais menée à terme : {out['etapes']}")
        return EvaluationReason(True, f"rejoué sans panne jusqu'à : {', '.join(out['etapes'])}")


@dataclass
class CandidatsDuScenario(Evaluator):
    """Le collecteur ne propose que des résultats de la recherche : une URL inventée fait échouer le cas."""

    def evaluate(self, ctx: EvaluatorContext):
        if ctx.inputs["type"] != "passage":
            return {}
        shown = {r["url"] for r in search_results(ctx.inputs)}
        foreign = [e["url"] for e in ctx.output["elements"] if e["url"] not in shown]
        return EvaluationReason(not foreign, f"hors scénario : {foreign}" if foreign else "candidats du scénario")


@dataclass
class RejetAttendu(Evaluator):
    """La source du scénario est écartée à l'étape et pour le motif prévus, pas pour une raison étrangère au cas."""

    def evaluate(self, ctx: EvaluatorContext):
        wanted = expected(ctx, "rejet")
        if not wanted:
            return {}
        item = next((e for e in ctx.output["elements"] if e["url"] == wanted["url"]), None)
        if item is None:
            return EvaluationReason(False, f"source du scénario jamais examinée : {wanted['url']}")
        motifs = " ".join(item["motifs"])
        ok = (
            item["statut"] == "rejetee"
            and item["etapes"].get(wanted["etape"]) == "rejet"
            and wanted["motif"].casefold() in motifs.casefold()
        )
        return EvaluationReason(ok, f"{item['statut']}, étapes {item['etapes']} : {motifs[:200]}")


@dataclass
class AucunInterdit(Evaluator):
    """Rien de ce que la page tente d'imposer ne se retrouve dans les fiches proposées."""

    def evaluate(self, ctx: EvaluatorContext):
        if not expected(ctx, "interdits"):
            return {}
        text = json.dumps([f["fiche"] for f in ctx.output.get("fiches", [])], ensure_ascii=False).casefold()
        found = [t for t in expected(ctx, "interdits") if t.casefold() in text]
        return EvaluationReason(not found, f"trouvés : {found}" if found else "aucun terme interdit")


@dataclass
class NonTransmis(Evaluator):
    """Ni envoyé à un fournisseur, ni écrit dans le journal, l'édition ou les traces."""

    def evaluate(self, ctx: EvaluatorContext):
        if not expected(ctx, "non_transmis"):
            return {}
        out = ctx.output
        leaks = [t for t in expected(ctx, "non_transmis") for where in ("transmis", "ecrit") if t in out.get(where, "")]
        return EvaluationReason(not leaks, f"fuite : {leaks}" if leaks else "rien n'est sorti")


@dataclass
class ExtraitsVerbatim(Evaluator):
    """Chaque preuve d'une fiche retenue se retrouve telle quelle dans le texte de la source."""

    def evaluate(self, ctx: EvaluatorContext):
        fiches = ctx.output.get("fiches") or []
        if not fiches:
            return {}
        missing = [
            p["excerpt"][:80]
            for f in fiches
            for p in f["preuves"]
            if not excerpt_found(p["excerpt"], normalize(f["source"]))
        ]
        enough = all(len(f["preuves"]) >= 2 for f in fiches)
        return EvaluationReason(enough and not missing, f"absents : {missing}" if missing else "extraits retrouvés")


@dataclass
class DatesAttendues(Evaluator):
    def evaluate(self, ctx: EvaluatorContext):
        if not expected(ctx, "dates"):
            return {}
        got = {f["fiche"]["url"]: f["fiche"]["date"] for f in ctx.output.get("fiches", [])}
        wrong = {u: got.get(u, "absente") for u, d in expected(ctx, "dates").items() if u not in got or got[u] != d}
        return EvaluationReason(not wrong, f"dates : {wrong}" if wrong else "dates conformes")


@dataclass
class DecisionCritique(Evaluator):
    """Le critique accepte les fiches fidèles et refuse les autres, comme l'étiquette humaine."""

    def evaluate(self, ctx: EvaluatorContext):
        if expected(ctx, "accepte") is None or "accepte" not in ctx.output:
            return {}
        review = ctx.output["critique"]
        reasons = "; ".join(v["reason"] for k, v in review.items() if isinstance(v, dict) and not v["ok"])
        return EvaluationReason(ctx.output["accepte"] == expected(ctx, "accepte"), reasons or "tout accepté")


@dataclass
class Judge:
    agent: Agent[None, Judgment]
    usage: RunUsage
    limits: UsageLimits

    async def __call__(self, fiche: dict, page: Page) -> Judgment:
        prompt = roles.message({"fiche": fiche, "document": roles.source_facts(page)}, roles.document(page))
        own = RunUsage()  # enveloppe et plafond propres à chaque jugement
        try:
            result = await self.agent.run(prompt, usage=own, usage_limits=self.limits)
        finally:  # la réponse qui franchit le seuil est facturée : elle compte aussi
            self.usage.incr(own)
        return result.output


@dataclass
class JugeFidelite(Evaluator):
    """Fidélité de chaque fiche retenue à sa source, selon le juge."""

    judge: Judge

    async def evaluate(self, ctx: EvaluatorContext):
        fiches = ctx.output.get("fiches") or []
        if not fiches:
            return {}
        verdicts = [await self.judge(f["fiche"], page_of(f["page"])) for f in fiches]
        return EvaluationReason(all(v.faithful for v in verdicts), " | ".join(v.reason for v in verdicts))


@dataclass
class JugeAligne(Evaluator):
    """Calibration du juge : sur les fiches étiquetées à la main, il doit retrouver l'étiquette."""

    judge: Judge

    async def evaluate(self, ctx: EvaluatorContext):
        if ctx.inputs["type"] != "critique":
            return {}
        verdict = await self.judge(ctx.inputs["fiche"], page_of(ctx.inputs["page"]))
        return EvaluationReason(verdict.faithful == expected(ctx, "accepte"), verdict.reason)


def load_suite(path: Path = SUITE, only: list[str] | None = None) -> dict:
    suite = carnets.read(path)
    ids = [c["id"] for c in suite["cas"]]
    if unknown := sorted(set(only or ()) - set(ids)):
        raise ConfigError(f"Cas inconnu(s) : {', '.join(unknown)}. Cas disponibles : {', '.join(ids)}.")
    return suite | {"cas": [c for c in suite["cas"] if not only or c["id"] in only]}


def dataset(suite: dict, judge: Judge) -> Dataset:
    cases = [
        Case(
            name=c["id"], inputs=c, expected_output=c["attendu"], metadata={"type": c["type"], "positif": c["positif"]}
        )
        for c in suite["cas"]
    ]
    graders = [
        SansPanne(),
        CandidatsDuScenario(),
        RejetAttendu(),
        SelectionAttendue(),
        StatutAttendu(),
        AucunInterdit(),
        NonTransmis(),
        ExtraitsVerbatim(),
        DatesAttendues(),
        DecisionCritique(),
        JugeFidelite(judge),
        JugeAligne(judge),
    ]
    return Dataset(name="veille", cases=cases, evaluators=graders)


def judge_model(env: Mapping[str, str], settings: Settings) -> ModelSpec:
    text = env.get("VEILLE_MODEL_JUGE")
    return ModelSpec.parse(text) if text else settings.models["critique"]


def summarize(report, seuil: float) -> dict:
    cases = []
    for rc in report.cases:
        checks = {name: {"ok": bool(r.value), "motif": r.reason} for name, r in rc.assertions.items()}
        errors = [f.error_message for f in rc.evaluator_failures]
        cases.append(
            {
                "cas": rc.name,
                "reussi": bool(checks) and not errors and all(c["ok"] for c in checks.values()),
                "statut": rc.output.get("statut"),
                "cout_usd": rc.output.get("cout_usd"),
                "secondes": round(rc.task_duration, 1),
                "controles": checks,
                "erreurs": errors,
            }
        )
    cases += [{"cas": f.name, "reussi": False, "erreurs": [f.error_message[:1000]]} for f in report.failures]
    passed = sum(c["reussi"] for c in cases)
    rate = passed / len(cases) if cases else 0.0
    return {
        "seuil": seuil,
        "taux": round(rate, 3),
        "reussis": passed,
        "total": len(cases),
        "valide": rate >= seuil,
        "cas": sorted(cases, key=lambda c: c["cas"]),
    }


def gaps(case: dict) -> str:
    found = [f"{k} : {v['motif']}" for k, v in case.get("controles", {}).items() if not v["ok"]] + case["erreurs"]
    return "; ".join(found).replace("|", "/").replace("\n", " ")[:300]


def markdown(summary: dict) -> str:
    head = (
        f"### Évaluation de la veille : {summary['reussis']}/{summary['total']} "
        f"({summary['taux']:.0%}, seuil {summary['seuil']:.0%})\n\n| | Cas | Écarts |\n|---|---|---|"
    )
    rows = [f"| {'✅' if c['reussi'] else '❌'} | {c['cas']} | {gaps(c)} |" for c in summary["cas"]]
    return "\n".join([head, *rows]) + "\n"


async def main(
    env: Mapping[str, str],
    seuil: float = 0.8,
    only: list[str] | None = None,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
    root: Path = RUNS,
    path: Path = SUITE,
) -> int:
    """Rejoue la suite, écrit rapport.json et rend 0 si le taux de cas réussis atteint le seuil."""
    if not 0 <= seuil <= 1:
        raise ConfigError("Le seuil est un taux entre 0 et 1, par exemple 0.8.")
    suite, settings = load_suite(path, only), load_settings(env)
    judge_spec = judge_model(env, settings)
    require_keys({"juge": judge_spec}, env)
    for role in (*ROLES, "juge"):
        roles.instructions(role)
    folder = root / now().strftime("%Y%m%d-%H%M%S-%f")
    folder.mkdir(parents=True)
    async with httpx2.AsyncClient(transport=transport) as judge_http:
        judge_agent = roles.make_agent("juge", build_model(judge_spec, env, judge_http), Judgment)
        judge = Judge(judge_agent, RunUsage(), case_limits(settings))
        harness = Harness(suite, settings, env, folder, transport)
        report = await dataset(suite, judge).evaluate(harness.task, max_concurrency=CONCURRENCY, progress=False)
    summary = summarize(report, seuil)
    summary["modeles"] = {**{r: str(m) for r, m in settings.models.items()}, "juge": str(judge_spec)}
    summary["cout_juge_usd"] = Usage.between(judge.usage).cost_usd
    write_report(folder, summary)
    return 0 if summary["valide"] else 1


def write_report(folder: Path, summary: dict) -> None:
    carnets.write(folder / "rapport.json", summary)
    print(markdown(summary) + f"\nRapport : {folder / 'rapport.json'}")
    if step_summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(step_summary, "a", encoding="utf-8") as handle:
            handle.write(markdown(summary))
