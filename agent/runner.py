"""Assemble un passage réel : configuration, profil, catalogue, modèles et traces.

Tout ce qui peut échouer sans coût (configuration, profil, catalogue, prompts) est contrôlé
avant le premier appel à un modèle.
"""

from dataclasses import dataclass
import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx2

import carnets

from . import roles, telemetry
from .config import ROLES, ConfigError, Settings, load_settings
from .fetch import Resolver, system_resolver
from .journal import Passage
from .models import build_model
from .pipeline import Edition, Runtime, run_passage
from .profile import Profile, load_profile

RUNS = carnets.ROOT / "drafts" / "veille"
PROFILE = carnets.ROOT / "editorial" / "profile.json"
FETCH_TIMEOUT = httpx2.Timeout(20.0, connect=10.0)


@dataclass
class Inputs:
    settings: Settings
    profile: Profile
    catalog: list[dict]
    projects: dict
    today: dt.date


def preflight(env) -> Inputs:
    """Valide configuration, profil, catalogue et prompts, sans aucun appel réseau."""
    settings = load_settings(env)
    profile = load_profile(PROFILE)
    catalog, projects = carnets.checked_content()
    for role in ROLES:
        roles.instructions(role)
    today = dt.datetime.now(ZoneInfo(profile.timezone)).date()
    return Inputs(settings, profile, catalog, projects, today)


def new_passage(passage_id: str, inputs: Inputs) -> Passage:
    s = inputs.settings
    return Passage(
        id=passage_id,
        date=inputs.today,
        models={r: str(m) for r, m in s.models.items()},
        independent_critic=s.independent_critic,
        budget=s.budget.model_dump(mode="json"),
    )


def run_folder(passage_id: str | None, today: dt.date, root: Path = RUNS) -> tuple[str, Path]:
    passage_id = passage_id or today.isoformat()
    if not carnets.ID.fullmatch(passage_id):
        raise ConfigError("Identifiant de passage invalide : lettres minuscules, chiffres et tirets.")
    folder = root / passage_id
    if folder.exists():
        raise ConfigError(f"Le passage {passage_id} existe déjà : choisir un autre --id.")
    folder.mkdir(parents=True)
    return passage_id, folder


async def run(
    env,
    passage_id: str | None = None,
    *,
    llm_http=None,
    fetch_http=None,
    resolve: Resolver = system_resolver,
    root: Path = RUNS,
    results=None,
) -> tuple[Passage, Path]:
    inputs = preflight(env)
    passage_id, folder = run_folder(passage_id, inputs.today, root)
    provider = telemetry.tracer_provider(folder)
    models = {role: build_model(spec, env, llm_http) for role, spec in inputs.settings.models.items()}
    async with httpx2.AsyncClient(timeout=FETCH_TIMEOUT) if fetch_http is None else fetch_http as http:
        rt = Runtime(
            settings=inputs.settings,
            models=models,
            http=http,
            tracer=provider.get_tracer("carnets.veille"),
            instrument=telemetry.instrumentation(provider, inputs.settings.trace_content),
            resolve=resolve,
        )
        ed = Edition(
            profile=inputs.profile,
            today=inputs.today,
            catalog=inputs.catalog,
            projects=inputs.projects,
            budget=inputs.settings.budget,
            passage=new_passage(passage_id, inputs),
        )
        passage = await run_passage(rt, ed, folder, results)
    provider.shutdown()
    return passage, folder
