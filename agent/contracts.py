"""Contrats de sortie des trois rôles LLM (critère C3).

Chaque modèle Pydantic est imposé au fournisseur en sortie structurée, et son schéma JSON est
exporté dans schemas/. Les noms des champs d'une fiche reprennent exactement le format du site.
"""
import datetime as dt
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


def required_text(description: str | None = None):
    return Field(min_length=1, description=description)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- Collecteur -------------------------------------------------------------------------------

class Candidate(Strict):
    url: str = Field(description="URL HTTPS de la source primaire, telle qu'ouverte pendant la recherche.")
    title: str = Field(min_length=1, description="Titre exact de la page, sans le nom du site.")
    publisher: str = Field(min_length=1, description="Éditeur, laboratoire ou auteurs de la source.")
    date: dt.date | None = Field(description="Date de publication lue sur la page, ou null si elle n'y figure pas.")
    family: str = Field(min_length=1, description="Famille de sources du profil à laquelle elle appartient.")
    reason: str = Field(min_length=1, description="Ce qu'elle apporte de nouveau par rapport au catalogue.")


class Collection(Strict):
    candidates: list[Candidate] = Field(max_length=10, description="Lectures proposées, la meilleure en premier.")
    coverage: str = Field(min_length=1, description="Familles explorées, limites de la recherche.")
    discarded: list[str] = Field(description="Pistes écartées, avec leur motif.")


# --- Rédacteur --------------------------------------------------------------------------------

class Evidence(Strict):
    claim: str = Field(min_length=1, description="Affirmation clé de la fiche, reformulée.")
    excerpt: str = Field(min_length=20, max_length=400,
                         description="Passage copié mot pour mot du document source, qui étaye l'affirmation.")


class Application(Strict):
    title: str = required_text()
    description: str = required_text()
    experiment: str = Field(min_length=1, description="Expérience proposée au lecteur, non réalisée par la source.")
    metric: str = Field(min_length=1, description="Mesure qui dira si l'expérience réussit.")


class Analogy(Strict):
    title: str = required_text()
    text: str = required_text()


class Term(Strict):
    term: str = required_text()
    definition: str = required_text()


class ProjectApplication(Strict):
    project: str = Field(min_length=1, description="Identifiant d'un parcours fourni.")
    relevance: str = required_text()
    experiment: str = required_text()
    metric: str = required_text()


class Draft(Strict):
    """Fiche rédigée à partir d'un seul document. L'URL est ajoutée par le code, pas par le modèle."""

    id: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", description="Identifiant kebab-case unique.")
    title: str = Field(min_length=1, description="Titre pédagogique en français.")
    originalTitle: str = Field(min_length=1, description="Titre exact du document source.")
    source: str = Field(min_length=1, description="Auteurs ou éditeur, puis lieu de publication.")
    date: dt.date | None = Field(description="Date vérifiée fournie avec le document, sinon null.")
    kind: Literal["news", "evergreen"] = Field(description="news : actualité datée ; evergreen : lecture de fond.")
    category: Literal["Agents", "Évaluation", "Sécurité", "Infrastructure"]
    level: Literal["Fondamental", "Intermédiaire", "Avancé"]
    minutes: int = Field(ge=1, le=60, description="Temps de lecture de la source, en minutes.")
    summary: str = Field(min_length=1, description="Résumé sourcé, sans long extrait.")
    caveat: str = Field(min_length=1, description="Limites, périmètre, et absence de date le cas échéant.")
    takeaways: list[str] = Field(min_length=3, max_length=3, description="Trois enseignements précis.")
    application: Application
    analogy: Analogy
    glossary: list[Term] = Field(min_length=1, max_length=5)
    related: list[str] = Field(max_length=3, description="IDs de fiches du catalogue fourni, ou liste vide.")
    projectApplications: list[ProjectApplication] = Field(max_length=3)
    evidence: list[Evidence] = Field(min_length=2, max_length=8,
                                     description="Une preuve par affirmation clé : chiffre, résultat, limite.")

    def article(self, url: str) -> dict:
        """Fiche au format du site, sans les preuves, qui restent dans le journal du passage."""
        data = self.model_dump(mode="json", exclude={"evidence"})
        return {**data, "url": url}


# --- Critique ---------------------------------------------------------------------------------

class Verdict(Strict):
    ok: bool
    reason: str = Field(min_length=1, description="Explication concrète, avec un repère dans le document.")


class Review(Strict):
    attribution: Verdict = Field(description="Titre, éditeur et date correspondent au document.")
    faithfulness: Verdict = Field(description="Chiffres, périmètre, conclusions et limites sont fidèles.")
    pedagogy: Verdict = Field(description="Résumé clair ; expérience proposée distinguée des résultats.")
    novelty: Verdict = Field(description="Apport réel par rapport aux titres du catalogue.")
    privacy: Verdict = Field(description="Aucune donnée personnelle ou interne ; sources publiques attribuées.")
    unsupported_claims: list[str] = Field(description="Affirmations de la fiche absentes du document.")

    def reasons(self) -> list[str]:
        verdicts = (self.attribution, self.faithfulness, self.pedagogy, self.novelty, self.privacy)
        found = [v.reason for v in verdicts if not v.ok]
        return found + [f"Affirmation non étayée : {claim}" for claim in self.unsupported_claims]


SCHEMAS = {"collecteur": Collection, "redacteur": Draft, "critique": Review}
