"""Contrôles d'ancrage déterministes : extraits retrouvés tels quels, titres et dates conformes (C4, C5)."""
import datetime as dt
from difflib import SequenceMatcher
import re
import unicodedata

from .contracts import Draft
from .fetch import Page

TYPOGRAPHY = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "«": '"', "»": '"', "–": "-", "—": "-",
                            " ": " ", " ": " ", "…": "..."})
SEPARATORS = re.compile(r"\s+[|·•\-–—]\s+")  # entre titre et site ; « : » annonce un sous-titre
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
MIN_EXCERPT_CHARS = 15


def normalize(text: str) -> str:
    """Rend comparables deux textes qui ne diffèrent que par la typographie, les espaces ou la casse."""
    text = unicodedata.normalize("NFKC", text).translate(TYPOGRAPHY)
    return " ".join(text.split()).casefold()


def excerpt_found(excerpt: str, source: str) -> bool:
    """Extrait présent tel quel dans la source normalisée, avec au moins 15 lettres ou chiffres."""
    core = normalize(excerpt).strip(" .\"'")
    return sum(c.isalnum() for c in core) >= MIN_EXCERPT_CHARS and core in source


def missing_excerpts(draft: Draft, page: Page) -> list[str]:
    source = normalize(page.text)
    return [e.excerpt for e in draft.evidence if not excerpt_found(e.excerpt, source)]


def same_title(claimed: str, page: Page) -> bool:
    """Le titre annoncé est celui de la page : tel quel, ou débarrassé du nom du site, à la typographie près."""
    wanted = normalize(claimed)
    return any(wanted == normalize(t) or title_matches(wanted, normalize(without_site(t, page.publisher)))
               for t in page.titles)


def without_site(title: str, publisher: str | None) -> str:
    """Retire le segment de l'éditeur, en tête ou en fin ; sans éditeur reconnu, le dernier (« Titre | Site »)."""
    cuts = list(SEPARATORS.finditer(title))
    if not cuts:
        return title
    head, tail, site = title[:cuts[0].start()], title[cuts[-1].end():], normalize(publisher or "")
    if site and normalize(head) == site and normalize(tail) != site:
        return title[cuts[0].end():]
    return title[:cuts[-1].start()]


def title_matches(wanted: str, title: str) -> bool:
    """Mêmes nombres d'abord (un chiffre changé, ajouté ou retiré fait un autre titre), puis forme ou troncature."""
    if NUMBER.findall(wanted) != NUMBER.findall(title):
        return False
    return SequenceMatcher(None, wanted, title).ratio() >= 0.85 or (len(wanted) >= 20 and wanted in title)


def freshness_problem(kind: str, published: dt.date | None, today: dt.date, max_days: int) -> str | None:
    if published and published > today:
        return "Date de publication dans le futur."
    if kind == "evergreen":
        return None
    if published is None:
        return "Actualité sans date vérifiable sur la page : à classer en lecture de fond ou à écarter."
    if (today - published).days > max_days:
        return f"Actualité de plus de {max_days} jours."
    return None


def draft_problems(draft: Draft, page: Page, today: dt.date, max_days: int) -> list[str]:
    """Tous les écarts entre une fiche rédigée et la page récupérée par le code."""
    problems = [f"Extrait introuvable dans la source : « {e[:80]} »" for e in missing_excerpts(draft, page)]
    if not same_title(draft.originalTitle, page):
        problems.append(f"Titre original différent de la page : « {draft.originalTitle} ».")
    if draft.date != page.date:
        problems.append(f"Date de la fiche ({draft.date}) différente de la date lue sur la page ({page.date}).")
    if problem := freshness_problem(draft.kind, page.date, today, max_days):
        problems.append(problem)
    return problems
