"""Orchestration d'un passage : collecte, vérification, rédaction, contrôles, critique, édition (C1).

Chaque étape est une fonction isolée. Une fiche qui échoue est écartée avec son motif sans
bloquer les autres (C10). Un budget dépassé arrête le passage avec le statut `budget` (C9).
"""
import asyncio
from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass, field
import datetime as dt
import json
from pathlib import Path
import time

import httpx2
from opentelemetry.trace import Tracer
from pydantic_ai import RunTimedOut, UsageLimitExceeded, UsageLimits
from pydantic_ai.capabilities.instrumentation import Instrumentation
from pydantic_ai.messages import NativeToolCallPart, NativeToolReturnPart
from pydantic_ai.models import Model
from pydantic_ai.usage import RunUsage

import carnets

from . import roles
from .config import Budget, Settings
from .contracts import Candidate, Collection, Draft, Review
from .fetch import FetchError, Page, Resolver, fetch_page, system_resolver
from .grounding import draft_problems, same_title
from .journal import Item, Passage, Step, Usage, safe_error
from .models import searches
from .profile import Profile


class BudgetExceeded(RuntimeError):
    """Plafond de durée atteint entre deux étapes."""


class Rejected(ValueError):
    """Fiche écartée par un contrôle déterministe, avec un motif lisible."""


class NoSearch(RuntimeError):
    """Collecte en mode Web terminée sans aucune recherche : une panne, pas une abstention."""


BUDGET_ERRORS = (UsageLimitExceeded, RunTimedOut, BudgetExceeded)
clock = time.monotonic


@dataclass
class Runtime:
    """Dépendances d'un passage, injectées pour pouvoir les simuler en test."""

    settings: Settings
    models: dict[str, Model]
    http: httpx2.AsyncClient
    tracer: Tracer
    instrument: Instrumentation | None = None
    resolve: Resolver = system_resolver
    sleep: object = asyncio.sleep


@dataclass
class Edition:
    """État d'un passage en cours : entrées validées, budget commun et fiches retenues."""

    profile: Profile
    today: dt.date
    catalog: list[dict]
    projects: dict
    budget: Budget
    passage: Passage
    usage: RunUsage = field(default_factory=RunUsage)
    deadline: float = 0.0
    seen: set[str] = field(default_factory=set)
    accepted: list[dict] = field(default_factory=list)

    @property
    def limits(self) -> UsageLimits:
        b = self.budget
        return UsageLimits(cost_limit=b.cost_usd, total_tokens_limit=b.tokens, request_limit=b.requests,
                           tool_calls_limit=b.tool_calls)

    @property
    def project_ids(self) -> set[str]:
        return {p["id"] for p in self.projects["projects"]}

    @property
    def used_ids(self) -> set[str]:
        return {a["id"] for a in self.catalog + self.accepted}


@contextmanager
def stage(rt: Runtime, steps: list[Step], name: str, **attributes):
    """Une étape : un span OpenTelemetry et une entrée du journal, avec son statut et son erreur."""
    step = Step(step=name)
    steps.append(step)
    with rt.tracer.start_as_current_span(f"veille.{name}", attributes=attributes) as span:
        try:
            yield step
        except BaseException as error:
            status = "budget" if isinstance(error, BUDGET_ERRORS) else "rejet" if isinstance(error, Rejected) else "echec"
            step.error = str(error) if status == "rejet" else safe_error(error)
            step.close(status)
            span.set_attribute("veille.statut", status)
            raise
        step.close()
        span.set_attribute("veille.statut", step.status)


# --- Étapes LLM -------------------------------------------------------------------------------

async def call_role(rt: Runtime, ed: Edition, role: str, agent, prompt: str, step: Step, deps=None):
    """Appelle un rôle dans le budget commun du passage et consigne modèle, tokens et coût."""
    remaining = ed.deadline - clock()
    if remaining <= 0:
        raise BudgetExceeded("Durée maximale du passage atteinte")
    before = copy(ed.usage)
    step.model = str(rt.settings.models[role])
    try:
        result = await agent.run(prompt, deps=deps, usage=ed.usage, usage_limits=ed.limits, timeout=remaining,
                                 capabilities=[rt.instrument] if rt.instrument else None)
    finally:
        step.usage = Usage.between(ed.usage, before)
    step.response_model = result.response.model_name
    carnets.privacy(result.output.model_dump_json())
    return result


async def collect(rt: Runtime, ed: Edition, results: list[dict] | None) -> Collection:
    with stage(rt, ed.passage.steps, "collecte") as step:
        spec, quota = rt.settings.models["collecteur"], rt.settings.budget.web_searches
        agent = roles.collector(rt.models["collecteur"], spec, quota, web=results is None)
        prompt = roles.collector_message(profile_data(ed), ed.today, max(ed.profile.max_articles * 2, 1),
                                         ed.catalog, results)
        result = await call_role(rt, ed, "collecteur", agent, prompt, step)
        seen = sorted(searched_urls(result.all_messages()))
        shown = [url for url in seen if not is_private(url)]
        done = searches(result.all_messages())
        step.details = {"candidats": len(result.output.candidates), "recherches": done, "urls_vues": shown[:50],
                        "urls_masquees": len(seen) - len(shown)}
        if results is None and not done:
            raise NoSearch("Le collecteur n'a lancé aucune recherche web : ses candidats ne viennent pas d'une veille.")
        if done > quota:  # certains moteurs ignorent la limite transmise : le dépassement déclaré arrête le passage
            raise BudgetExceeded(f"Plafond de recherches web dépassé : {done} déclarée(s) pour {quota} autorisée(s)")
        return result.output


def profile_data(ed: Edition) -> dict:
    return ed.profile.model_dump(exclude={"schema_ref"})


def searched_urls(messages) -> set[str]:
    """URL ouvertes ou renvoyées par la recherche native du fournisseur, consignées pour la relecture."""
    parts = [part for message in messages for part in getattr(message, "parts", [])]
    return set().union(*(urls_in(p.content) for p in parts if isinstance(p, NativeToolReturnPart)),
                       *(urls_in(p.args) for p in parts if isinstance(p, NativeToolCallPart)))


def urls_in(value) -> set[str]:
    if isinstance(value, dict):
        own = {value["url"]} if isinstance(value.get("url"), str) else set()
        return own.union(*(urls_in(v) for v in value.values()))
    if isinstance(value, list):
        return set().union(*(urls_in(v) for v in value))
    return set()


async def write(rt: Runtime, ed: Edition, page: Page, item: Item) -> Draft:
    with stage(rt, item.steps, "redaction", url=page.url) as step:
        context = roles.WriterContext(page=page, catalog_ids=ed.used_ids, project_ids=ed.project_ids)
        try:
            prompt = roles.writer_message(page, profile_data(ed), ed.today, ed.catalog, sorted(ed.project_ids))
        except carnets.ValidationError as error:
            raise Rejected(f"{error} : la page n'est pas transmise au modèle.") from None
        result = await call_role(rt, ed, "redacteur", roles.writer(rt.models["redacteur"]), prompt, step, context)
        return result.output


async def review(rt: Runtime, ed: Edition, article: dict, draft: Draft, page: Page, item: Item) -> Review:
    with stage(rt, item.steps, "critique", url=page.url) as step:
        prompt = roles.critic_message(article, [e.model_dump() for e in draft.evidence], page, ed.catalog)
        result = await call_role(rt, ed, "critique", roles.critic(rt.models["critique"]), prompt, step)
        return result.output


# --- Étapes déterministes ---------------------------------------------------------------------

async def verify(rt: Runtime, ed: Edition, candidate: Candidate, item: Item) -> Page:
    """GET HTTP de la source, puis contrôle du titre et des doublons. Aucun modèle n'intervient."""
    with stage(rt, item.steps, "verification", url=candidate.url) as step:
        page = await http_get(rt, ed, candidate.url)
        item.page = step.details = checked_summary(page)
        key = carnets.canonical(page.url)
        if key in ed.seen:
            raise Rejected("Source déjà publiée ou déjà proposée dans cette édition.")
        if not same_title(candidate.title, page):
            raise Rejected(f"Titre annoncé différent de la page : « {candidate.title} ».")
        ed.seen.add(key)
        return page


def checked_summary(page: Page) -> dict:
    """Métadonnées de la page, journalisées seulement si elles ne contiennent ni secret ni terme privé."""
    summary = page.summary()
    if is_private(json.dumps(summary, ensure_ascii=False)):
        raise Rejected("Secret potentiel ou terme privé dans les métadonnées de la page.")
    return summary


def public_reason(reason: str) -> str:
    """Motif de rejet journalisable : une URL ou un en-tête de la source peut contenir un secret."""
    if is_private(reason):
        return "Source illisible ; le motif, qui contient un secret potentiel ou un terme privé, est masqué."
    return reason


def is_private(text: str) -> bool:
    """Vrai si le texte contient un secret ou un terme de `.privacy-local.txt` : il n'est pas journalisé."""
    try:
        carnets.privacy(text)
    except carnets.ValidationError:
        return True
    return False


async def http_get(rt: Runtime, ed: Edition, url: str) -> Page:
    """L'outil de lecture web du code, tracé comme tel."""
    with rt.tracer.start_as_current_span("outil.http_get", attributes={"url.full": url}) as span:
        try:
            if carnets.canonical(url) in ed.seen:
                raise Rejected("Source déjà publiée ou déjà proposée dans cette édition.")
            remaining = ed.deadline - clock()
            if remaining <= 0:
                raise BudgetExceeded("Durée maximale du passage atteinte")
            async with asyncio.timeout(remaining):
                page = await fetch_page(rt.http, url, rt.resolve, rt.sleep, lambda: debit_read(ed))
        except TimeoutError:
            raise BudgetExceeded("Durée maximale du passage atteinte pendant la lecture d'une source") from None
        except (FetchError, carnets.ValidationError) as error:
            raise Rejected(public_reason(str(error))) from None
        span.set_attributes({"http.response.status_code": page.status, "veille.tentatives": page.attempts})
        return page


def debit_read(ed: Edition) -> None:
    """Débite une lecture avant chaque GET réellement envoyé, redirections et relances comprises."""
    if ed.passage.http_reads >= ed.budget.tool_calls:
        raise BudgetExceeded(f"Plafond d'appels d'outil atteint : {ed.budget.tool_calls} lecture(s) HTTP")
    ed.passage.http_reads += 1


def control(rt: Runtime, ed: Edition, draft: Draft, page: Page, item: Item) -> dict:
    """Fiche au format du site, après les contrôles d'ancrage, de format et de confidentialité."""
    with stage(rt, item.steps, "controles") as step:
        article = draft.article(page.url)
        problems = draft_problems(draft, page, ed.today, ed.profile.freshness_days)
        if draft.kind == "evergreen" and any(a["kind"] == "evergreen" for a in ed.accepted):
            problems.append("Une seule lecture de fond par édition.")
        if draft.id in ed.used_ids:
            problems.append(f"Identifiant déjà utilisé : {draft.id}.")
        try:
            carnets.check_article(article, ed.project_ids)
            carnets.privacy(json.dumps(article, ensure_ascii=False))
        except carnets.ValidationError as error:
            problems.append(f"{error}.")
        step.details = {"problemes": problems}
        if problems:
            raise Rejected(" ".join(problems))
        return article


def assemble(ed: Edition, coverage: str) -> dict:
    """Édition proposée à la relecture humaine, validée par les règles du site (carnets.py)."""
    items = ed.passage.items
    report = {"summary": f"{coverage.strip()} {len(ed.accepted)} fiche(s) retenue(s) sur {len(items)} candidat(s).",
              "checkedSources": [i.page["url"] for i in items if i.page],
              "rejected": [f"{i.title} — {' '.join(i.reasons)}" for i in items if i.status != "retenue"]
              + ed.passage.discarded}
    edition = {"articles": ed.accepted, "report": report}
    carnets.validate_draft(edition, ed.catalog, ed.projects, ed.profile.max_articles, ed.today)
    return edition


# --- Une fiche, puis le passage ---------------------------------------------------------------

async def process(rt: Runtime, ed: Edition, candidate: Candidate, item: Item) -> None:
    """Une fiche, de la source à la décision ; une erreur reste isolée à cette fiche."""
    with rt.tracer.start_as_current_span("veille.fiche", attributes={"url.full": candidate.url}):
        try:
            page = await verify(rt, ed, candidate, item)
            draft = await write(rt, ed, page, item)
            item.article_id, item.evidence = draft.id, [e.model_dump() for e in draft.evidence]
            article = control(rt, ed, draft, page, item)
            verdict = await review(rt, ed, article, draft, page, item)
            item.review, item.reasons = verdict.model_dump(), verdict.reasons()
        except BUDGET_ERRORS:
            item.status, item.reasons = "non_traitee", ["Budget du passage atteint."]
            raise
        except Rejected as error:
            item.status, item.reasons = "rejetee", [str(error)]
            return
        except Exception as error:  # noqa: BLE001 - isolation volontaire de l'échec à sa fiche
            item.status, item.reasons = "echec", [safe_error(error)]
            return
        item.status = "rejetee" if item.reasons else "retenue"
        if not item.reasons:
            ed.accepted.append(article)


async def run_passage(rt: Runtime, ed: Edition, folder: Path, results: list[dict] | None = None) -> Passage:
    """Exécute un passage complet dans `folder` (déjà créé) et laisse toujours un journal."""
    passage = ed.passage
    ed.deadline = clock() + ed.budget.seconds
    ed.seen |= {carnets.canonical(a["url"]) for a in ed.catalog}
    passage.save(folder)
    status = "echec"
    with rt.tracer.start_as_current_span("veille.passage", attributes={"veille.passage": passage.id}) as span:
        passage.trace_id = format(span.get_span_context().trace_id, "032x")
        try:
            status = await candidates_loop(rt, ed, folder, results)
        except BUDGET_ERRORS as error:
            passage.error = safe_error(error)
            status = salvage(ed, folder)
        except Exception as error:  # noqa: BLE001 - le journal garde le message, la CLI rend 1
            passage.error = safe_error(error)
        finally:
            passage.finish(status, ed.usage)
            span.set_attribute("veille.statut", status)
            passage.save(folder)
    return passage


async def candidates_loop(rt: Runtime, ed: Edition, folder: Path, results) -> str:
    collection = await collect(rt, ed, results)
    ed.passage.coverage, ed.passage.discarded = collection.coverage, collection.discarded
    limit = ed.profile.max_articles
    for candidate in collection.candidates[: limit * 2]:
        if len(ed.accepted) >= limit:
            break
        item = Item(url=candidate.url, title=candidate.title)
        ed.passage.items.append(item)
        await process(rt, ed, candidate, item)
        ed.passage.save(folder)
    return finish_edition(ed, folder, collection.coverage, outcome(ed.passage))


def outcome(passage: Passage) -> str:
    """Statut d'un passage terminé : une panne technique n'est jamais une abstention éditoriale."""
    failed = [i for i in passage.items if i.status == "echec"]
    if any(i.status == "retenue" for i in passage.items):
        return "partiel" if failed else "a_relire"
    if failed:
        passage.error = f"Aucune fiche retenue et {len(failed)} échec(s) technique(s). Premier : {failed[0].reasons[0]}"
        return "echec"
    return "sans_ajout"


def salvage(ed: Edition, folder: Path) -> str:
    """Après un dépassement de budget, garde les fiches déjà vérifiées de bout en bout."""
    try:
        return finish_edition(ed, folder, ed.passage.coverage or "Passage interrompu par le budget.", "budget")
    except Exception as error:  # noqa: BLE001
        ed.passage.error = f"{ed.passage.error} | {safe_error(error)}"
        return "echec"


def finish_edition(ed: Edition, folder: Path, coverage: str, status: str) -> str:
    """Écrit l'édition validée et son empreinte ; une édition invalide fait échouer le passage."""
    edition = assemble(ed, coverage)
    carnets.write(folder / "edition.json", edition)
    ed.passage.edition_sha256 = carnets.digest(edition)
    return status
