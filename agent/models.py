"""Fabrique des modèles : OpenAI, Anthropic, OpenRouter ou un modèle local servi par Ollama, au choix par rôle.

Les relances des SDK sont désactivées : une seule politique de backoff, celle de PydanticAI
(`RetryOnModelErrors`), s'applique à tous les fournisseurs et reste visible dans les traces.
"""

from collections.abc import Callable, Mapping

from anthropic import AsyncAnthropic
import httpx2
from openai import AsyncOpenAI
from pydantic_ai import RunContext
from pydantic_ai.capabilities import WebSearch
from pydantic_ai.messages import ModelRequest, ModelResponse, ToolReturnPart
from pydantic_ai.models import Model
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.ollama import OllamaModel
from pydantic_ai.models.openai import OpenAIResponsesModel, OpenAIResponsesModelSettings
from pydantic_ai.models.openrouter import OpenRouterModel
from pydantic_ai.native_tools import WebSearchTool
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.providers.ollama import OllamaProvider
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.providers.openrouter import OpenRouterProvider
from pydantic_ai.settings import ModelSettings

from . import search
from .config import KEYS, ModelSpec

REQUEST_TIMEOUT = 180.0
LOCAL_TIMEOUT = 900.0  # un modèle local sur CPU peut mettre plusieurs minutes à lire une page
OPENROUTER_URL = "https://openrouter.ai/api/v1"
OLLAMA_URL = "http://localhost:11434/v1"


def build_model(spec: ModelSpec, env: Mapping[str, str], http_client: httpx2.AsyncClient | None = None) -> Model:
    if spec.provider == "ollama":
        client = AsyncOpenAI(
            base_url=env.get("OLLAMA_BASE_URL") or OLLAMA_URL,
            api_key=env.get("OLLAMA_API_KEY") or "ollama",
            http_client=http_client,
            max_retries=0,
            timeout=LOCAL_TIMEOUT,
        )
        return OllamaModel(spec.name, provider=OllamaProvider(openai_client=client))
    key = env[KEYS[spec.provider]]
    common = {"api_key": key, "http_client": http_client, "max_retries": 0, "timeout": REQUEST_TIMEOUT}
    if spec.provider == "openai":  # store=False : sinon OpenAI garde la réponse 30 jours pour la relire par l'API
        return OpenAIResponsesModel(
            spec.name,
            provider=OpenAIProvider(openai_client=AsyncOpenAI(**common)),
            settings=OpenAIResponsesModelSettings(openai_store=False),
        )
    if spec.provider == "anthropic":
        return AnthropicModel(spec.name, provider=AnthropicProvider(anthropic_client=AsyncAnthropic(**common)))
    client = AsyncOpenAI(base_url=OPENROUTER_URL, **common)
    return OpenRouterModel(spec.name, provider=OpenRouterProvider(openai_client=client))


def web_search(spec: ModelSpec, max_uses: int) -> tuple[WebSearch, Callable[[RunContext], ModelSettings] | None]:
    """Recherche web plafonnée sur toute l'exécution du collecteur : native, ou DuckDuckGo pour un modèle local.

    Les fournisseurs bornent une seule requête (`max_uses`, `max_tool_calls`). Une relance qui corrige le
    format ne reçoit donc que le solde des recherches déjà faites, et plus d'outil une fois le quota épuisé.
    Via OpenRouter, la recherche native ignore `max_uses` hors modèles Anthropic : `collect` recompte alors
    les recherches déclarées et arrête le passage au-delà du quota.
    """
    if spec.provider == "ollama":
        return WebSearch(native=False, local=search.local_search(max_uses)), None

    def left(ctx: RunContext) -> int:
        return max_uses - searches(ctx.messages)

    def tool(ctx: RunContext) -> WebSearchTool | None:
        if left(ctx) <= 0:
            return None
        return WebSearchTool() if spec.provider == "openai" else WebSearchTool(max_uses=left(ctx))

    def settings(ctx: RunContext) -> ModelSettings:
        if spec.provider != "openai" or left(ctx) <= 0:
            return {}
        # max_tool_calls borne la requête ; les sources servent à consigner les URL vues dans le journal
        return OpenAIResponsesModelSettings(
            extra_body={"max_tool_calls": left(ctx)}, openai_include_web_search_sources=True
        )

    return WebSearch(native=tool), settings


def searches(messages) -> int:
    """Recherches web abouties d'une exécution : facturées par le fournisseur, ou menées par l'outil local."""
    native = sum(searches_of(m) for m in messages if isinstance(m, ModelResponse))
    local = [p for m in messages if isinstance(m, ModelRequest) for p in m.parts if is_local_result(p)]
    return native + len(local)


def is_local_result(part) -> bool:
    return isinstance(part, ToolReturnPart) and part.tool_name == search.TOOL and isinstance(part.content, list)


def searches_of(response: ModelResponse) -> int:
    count = response.usage.details.get("web_search_requests")
    if count is None:  # OpenRouter les compte dans provider_details
        count = ((response.provider_details or {}).get("server_tool_use") or {}).get("web_search_requests")
    return count or 0
