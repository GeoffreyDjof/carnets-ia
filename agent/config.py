"""Configuration lue dans l'environnement : un modèle par rôle et le budget d'un passage.

Tout est validé avant le moindre appel à un fournisseur, pour échouer tôt avec un message clair.
"""

from collections.abc import Mapping
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

ROLES = ("collecteur", "redacteur", "critique")
KEYS = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY", "openrouter": "OPENROUTER_API_KEY"}
PROVIDERS = (*KEYS, "ollama")
Provider = Literal["openai", "anthropic", "openrouter", "ollama"]


class ConfigError(ValueError):
    """Configuration absente ou invalide, détectée avant tout appel réseau."""


class ModelSpec(BaseModel):
    """Un modèle désigné par `fournisseur:identifiant`, par exemple `anthropic:claude-sonnet-5-5`."""

    model_config = ConfigDict(frozen=True)
    provider: Provider
    name: str = Field(min_length=1)

    @classmethod
    def parse(cls, text: str) -> "ModelSpec":
        provider, _, name = text.strip().partition(":")
        if provider not in PROVIDERS or not name:
            raise ConfigError(f"Modèle « {text} » invalide : écrire fournisseur:modèle avec {', '.join(PROVIDERS)}.")
        return cls.model_validate({"provider": provider, "name": name})

    def __str__(self) -> str:
        return f"{self.provider}:{self.name}"


class Budget(BaseModel):
    """Plafonds d'un passage complet, tous rôles confondus."""

    model_config = ConfigDict(frozen=True)
    cost_usd: Decimal = Field(default=Decimal("1.00"), gt=0)  # seuil vérifié après chaque réponse
    tokens: int = Field(default=400_000, gt=0)
    requests: int = Field(default=40, gt=0)
    tool_calls: int = Field(default=30, ge=0)  # lectures de sources par le code et outils des modèles
    seconds: int = Field(default=900, gt=0)
    web_searches: int = Field(default=8, ge=1, le=50)


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True)
    models: dict[str, ModelSpec]
    budget: Budget
    trace_content: bool = False

    @property
    def independent_critic(self) -> bool:
        return self.models["critique"] != self.models["redacteur"]


BUDGET_ENV = {
    "cost_usd": "VEILLE_BUDGET_USD",
    "tokens": "VEILLE_BUDGET_TOKENS",
    "requests": "VEILLE_BUDGET_REQUETES",
    "tool_calls": "VEILLE_BUDGET_OUTILS",
    "seconds": "VEILLE_BUDGET_SECONDES",
    "web_searches": "VEILLE_BUDGET_RECHERCHES",
}


def role_model(role: str, env: Mapping[str, str]) -> ModelSpec:
    text = env.get(f"VEILLE_MODEL_{role.upper()}") or env.get("VEILLE_MODEL")
    if not text:
        raise ConfigError(f"Renseigner VEILLE_MODEL (ou VEILLE_MODEL_{role.upper()}), par exemple openai:gpt-6.2-sol.")
    return ModelSpec.parse(text)


def load_budget(env: Mapping[str, str]) -> Budget:
    values = {field: env[name] for field, name in BUDGET_ENV.items() if env.get(name)}
    try:
        return Budget.model_validate(values)
    except ValidationError as error:
        raise ConfigError(f"Budget invalide : {readable(error)}") from None


def require_keys(models: Mapping[str, ModelSpec], env: Mapping[str, str]) -> None:
    needed = {KEYS[spec.provider] for spec in models.values() if spec.provider in KEYS}
    missing = sorted(key for key in needed if not env.get(key))
    if missing:
        raise ConfigError(f"Clé absente : {', '.join(missing)}. La fournir en secret, jamais dans Git.")


def load_settings(env: Mapping[str, str], roles: tuple[str, ...] = ROLES, *, check_keys: bool = True) -> Settings:
    models = {role: role_model(role, env) for role in roles}
    if check_keys:
        require_keys(models, env)
    return Settings(models=models, budget=load_budget(env), trace_content=env.get("VEILLE_TRACE_CONTENU") == "1")


def readable(error: ValidationError) -> str:
    return "; ".join(f"{'.'.join(map(str, e['loc'])) or 'racine'} : {e['msg']}" for e in error.errors())
