"""Contrat d'entrée : le profil éditorial, validé avant tout appel à un modèle (critère C2)."""
import json
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .config import ConfigError, readable


class Profile(BaseModel):
    """Ce que la veille cherche, où, et combien de fiches elle peut proposer par jour."""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)
    schema_ref: str | None = Field(default=None, alias="$schema", description="Chemin du schéma, pour les éditeurs.")
    theme: str = Field(min_length=3, max_length=300, description="Sujet de la veille, en une phrase.")
    locale: str = Field(pattern=r"^[a-z]{2}(-[A-Z]{2})?$", description="Langue des fiches, par exemple fr.")
    max_articles: int = Field(ge=0, le=5, description="Nombre maximal de fiches par édition.")
    timezone: str = Field(description="Fuseau IANA qui fixe la date de l'édition, par exemple Europe/Paris.")
    source_families: list[str] = Field(min_length=1, max_length=10,
                                       description="Familles de sources à explorer, de la plus primaire à la plus critique.")
    freshness_days: int = Field(default=7, ge=1, le=31,
                                description="Âge maximal, en jours, d'une actualité retenue.")

    @field_validator("timezone")
    @classmethod
    def known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"fuseau inconnu : {value}") from None
        return value

    @field_validator("source_families")
    @classmethod
    def non_empty_families(cls, values: list[str]) -> list[str]:
        if any(not v.strip() for v in values):
            raise ValueError("chaque famille de sources doit être renseignée")
        return values


def load_profile(path: Path) -> Profile:
    try:
        return Profile.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        raise ConfigError(f"Profil introuvable : {path}") from None
    except json.JSONDecodeError as error:
        raise ConfigError(f"Profil illisible ({path}) : {error}") from None
    except ValidationError as error:
        raise ConfigError(f"Profil invalide ({path}) : {readable(error)}") from None
