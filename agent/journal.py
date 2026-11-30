"""Journal d'un passage (passage.json) : étapes, modèles, tokens, coût et erreurs (critère C12)."""
import datetime as dt
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_ai.usage import RunUsage

import carnets

Status = Literal["en_cours", "a_relire", "partiel", "sans_ajout", "budget", "echec"]
StepStatus = Literal["ok", "rejet", "echec", "budget"]
ItemStatus = Literal["retenue", "rejetee", "echec", "non_traitee"]


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def safe_error(error: BaseException) -> str:
    """Type et message de l'erreur, sans secret éventuel."""
    return carnets.SECRET.sub("[secret masqué]", f"{type(error).__name__}: {error}")[:2000]


class Usage(BaseModel):
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: int = 0
    web_searches: int = 0
    cost_usd: float | None = Field(default=None, description="Coût estimé en dollars ; null si le modèle n'est pas tarifé.")

    @classmethod
    def between(cls, after: RunUsage, before: RunUsage | None = None) -> "Usage":
        before = before or RunUsage()
        cost = None if after.cost is None else float(after.cost - (before.cost or Decimal(0)))
        return cls(requests=after.requests - before.requests,
                   input_tokens=after.input_tokens - before.input_tokens,
                   output_tokens=after.output_tokens - before.output_tokens,
                   tool_calls=after.tool_calls - before.tool_calls,
                   web_searches=getattr(after, "web_searches", 0) - getattr(before, "web_searches", 0),
                   cost_usd=cost)


class Step(BaseModel):
    step: str
    status: StepStatus = "ok"
    started: dt.datetime = Field(default_factory=now)
    seconds: float = 0.0
    model: str | None = None
    response_model: str | None = None
    usage: Usage | None = None
    error: str | None = None
    details: dict = Field(default_factory=dict)

    def close(self, status: StepStatus | None = None) -> "Step":
        self.status = status or self.status
        self.seconds = round((now() - self.started).total_seconds(), 3)
        return self


class Item(BaseModel):
    url: str
    title: str
    status: ItemStatus = "non_traitee"
    reasons: list[str] = Field(default_factory=list)
    page: dict | None = None
    article_id: str | None = None
    evidence: list[dict] = Field(default_factory=list)
    review: dict | None = None
    steps: list[Step] = Field(default_factory=list)


class Passage(BaseModel):
    version: Literal[2] = 2
    id: str
    date: dt.date
    status: Status = "en_cours"
    started: dt.datetime = Field(default_factory=now)
    ended: dt.datetime | None = None
    seconds: float | None = None
    models: dict[str, str]
    independent_critic: bool
    budget: dict
    usage: Usage = Field(default_factory=Usage)
    http_reads: int = Field(default=0, description="Lectures de sources par le code, plafonnées par VEILLE_BUDGET_OUTILS.")
    steps: list[Step] = Field(default_factory=list)
    items: list[Item] = Field(default_factory=list)
    coverage: str | None = None
    discarded: list[str] = Field(default_factory=list)
    error: str | None = None
    trace_id: str | None = None
    edition_sha256: str | None = None

    def finish(self, status: Status, usage: RunUsage) -> None:
        self.status, self.ended = status, now()
        self.seconds = round((self.ended - self.started).total_seconds(), 3)
        self.usage = Usage.between(usage)

    def save(self, folder: Path) -> None:
        carnets.write(folder / "passage.json", self.model_dump(mode="json"))
