"""Doubles de test : les API OpenAI, Anthropic et OpenRouter, et un petit Web, simulés en HTTP.

Les vrais clients PydanticAI et les vrais SDK sont utilisés ; seul le transport est remplacé.
Aucun appel réseau, aucune clé réelle.
"""

from collections import defaultdict
import json
from pathlib import Path
import re
import shutil
import tempfile
from unittest.mock import patch

import httpx2

from agent import roles, runner, search
import carnets

ENV = {
    "OPENAI_API_KEY": "cle-de-test",
    "ANTHROPIC_API_KEY": "cle-de-test",
    "OPENROUTER_API_KEY": "cle-de-test",
    "VEILLE_MODEL_COLLECTEUR": "openai:gpt-6.2-sol",
    "VEILLE_MODEL_REDACTEUR": "anthropic:claude-sonnet-5-5",
    "VEILLE_MODEL_CRITIQUE": "openai:gpt-6.2-sol",
}
ROLE_MARKERS = {
    "collecteur": "Tu es le collecteur",
    "redacteur": "Tu es le rédacteur",
    "critique": "Tu es le critique",
    "juge": "Tu es le juge",
}
DOCUMENT = re.compile(r"<document_web([^>]*)>(.*?)</document_web>", re.DOTALL)


def page_html(title, text, *, date=None, publisher="Laboratoire public", site="Le Site"):
    meta = f'<meta property="article:published_time" content="{date}T08:00:00Z">' if date else ""
    paragraphs = "".join(f"<p>{p}</p>" for p in text.split("\n"))
    return (
        f"<html><head><title>{title} | {site}</title><meta property='og:title' content=\"{title}\">"
        f"<meta property='og:site_name' content='{publisher}'>{meta}</head>"
        f"<body><nav>Accueil Blog</nav><article><h1>{title}</h1>{paragraphs}</article></body></html>"
    )


LONG_TEXT = (
    "Nous publions le protocole et les résultats de notre banc d'essai sur les reprises d'agents. "
    "Sur 40 interruptions simulées d'un agent qui crée un ticket, nous observons 8 tickets en double "
    "sans clé d'idempotence et aucun avec une clé conservée entre les tentatives.\n"
    "Un seul outil et un seul type de panne ont été testés. Le temps de reprise n'a pas été mesuré, "
    "et les résultats ne disent rien des agents qui écrivent dans plusieurs systèmes à la fois.\n"
    "La clé d'idempotence est générée avant le premier appel et conservée dans l'état de l'agent."
)


class FakeWeb:
    """Pages servies par URL, avec des réponses scriptées (codes d'erreur, redirections)."""

    def __init__(self):
        self.pages: dict[str, list] = {}
        self.private_hosts: set[str] = set()
        self.calls: list[str] = []

    def add(self, url, html=None, *, status=200, headers=None, queue=()):
        self.pages[url] = [*queue, (status, headers or {"content-type": "text/html; charset=utf-8"}, html or "")]

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        self.calls.append(url)
        responses = self.pages.get(url) or self.pages.get(url.rstrip("/"))
        if not responses:
            return httpx2.Response(404, headers={"content-type": "text/html"}, text="introuvable")
        status, headers, body = responses.pop(0) if len(responses) > 1 else responses[0]
        return httpx2.Response(status, headers=headers, text=body)

    async def resolve(self, host):
        return ["10.0.0.7"] if host in self.private_hosts else ["93.184.216.34"]

    def client(self):
        return httpx2.AsyncClient(transport=httpx2.MockTransport(self.handler))


def documents(prompt: str) -> list[dict]:
    found = []
    for attrs, body in DOCUMENT.findall(prompt):
        url = re.search(r'url="([^"]+)"', attrs)
        title = re.search(r'titre="([^"]+)"', attrs)
        found.append({"url": url.group(1) if url else "", "titre": title.group(1) if title else "", "texte": body})
    return found


def handoff(prompt: str) -> dict:
    """Le bloc JSON placé en tête de chaque message par roles.message()."""
    return json.JSONDecoder().raw_decode(prompt)[0]


class FakeLLM:
    """Répond aux trois API comme le ferait un fournisseur, rôle par rôle, à partir de fonctions."""

    def __init__(self, responders: dict, *, tokens=(1200, 300), searches=1):
        self.responders = responders
        self.tokens = tokens
        self.searches = searches  # recherches web simulées par réponse, quand la requête offre l'outil
        self.calls = defaultdict(list)
        self.failures: dict[str, list[int]] = defaultdict(list)
        self.broken: list[tuple[str, str]] = []
        self.requests: list[dict] = []

    def fail(self, role: str, *statuses: int):
        """Les prochains appels de ce rôle reçoivent ces codes d'erreur, puis tout redevient normal."""
        self.failures[role].extend(statuses)

    def break_when(self, role: str, text: str):
        """Ce rôle répond 500 à chaque appel dont le message contient `text`."""
        self.broken.append((role, text))

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        system, prompt = texts(body)
        role = next(r for r, marker in ROLE_MARKERS.items() if marker in system)
        self.calls[role].append({"system": system, "prompt": prompt, "body": body})
        if self.failures[role] or any(r == role and t in prompt for r, t in self.broken):
            status = self.failures[role].pop(0) if self.failures[role] else 500
            return httpx2.Response(status, json={"error": {"message": "simulé", "type": "server_error"}})
        data = self.responders[role](prompt, len(self.calls[role]))
        searched = self.searches if has_web_search(body) else 0
        return httpx2.Response(200, json=reply(request, body, data, self.tokens, searched))

    def client(self):
        return httpx2.AsyncClient(transport=httpx2.MockTransport(self.handler))


def texts(body: dict) -> tuple[str, str]:
    """Consignes et message de la tâche (le premier message utilisateur), quel que soit le format de l'API."""
    if "input" in body:  # OpenAI Responses
        items = [i for i in body["input"] if i.get("role") == "user"]
        return body.get("instructions") or "", content_text(items[0]["content"])
    system = body.get("system")
    if system is not None:  # Anthropic Messages
        system = system if isinstance(system, str) else " ".join(b["text"] for b in system)
        users = [m for m in body["messages"] if m["role"] == "user"]
        return system, content_text(users[0]["content"])
    messages = body["messages"]  # OpenAI Chat (OpenRouter)
    system = " ".join(content_text(m["content"]) for m in messages if m["role"] in {"system", "developer"})
    users = [m for m in messages if m["role"] == "user"]
    return system, content_text(users[0]["content"])


def content_text(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(c.get("text", "") for c in content if isinstance(c, dict))


def functions(body: dict) -> list[str]:
    return [t["function"]["name"] for t in body.get("tools", []) if t.get("type") == "function"]


def has_web_search(body: dict) -> bool:
    native = any("web_search" in str(t.get("type", "")) for t in body.get("tools", []))
    return native or search.TOOL in functions(body)


def reply(request, body, data, tokens, searched=0) -> dict:
    url, (tin, tout), text = str(request.url), tokens, json.dumps(data, ensure_ascii=False)
    if "api.openai.com" in url:
        calls = [
            {
                "type": "web_search_call",
                "id": f"ws_{i}",
                "status": "completed",
                "action": {"type": "search", "query": "veille agents"},
            }
            for i in range(searched)
        ]
        return {
            "id": "resp_test",
            "object": "response",
            "created_at": 1,
            "model": body["model"] + "-2026-11-01",
            "status": "completed",
            "usage": {
                "input_tokens": tin,
                "output_tokens": tout,
                "total_tokens": tin + tout,
                "input_tokens_details": {"cached_tokens": 0},
                "output_tokens_details": {"reasoning_tokens": 0},
            },
            "output": [
                *calls,
                {
                    "type": "message",
                    "id": "msg_test",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": text, "annotations": []}],
                },
            ],
        }
    if "anthropic.com" in url:
        calls = [
            block
            for i in range(searched)
            for block in (
                {"type": "server_tool_use", "id": f"srvtoolu_{i}", "name": "web_search", "input": {"query": "veille"}},
                {"type": "web_search_tool_result", "tool_use_id": f"srvtoolu_{i}", "content": []},
            )
        ]
        usage = {"input_tokens": tin, "output_tokens": tout}
        if searched:
            usage["server_tool_use"] = {"web_search_requests": searched}
        return {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": body["model"],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "content": [*calls, {"type": "text", "text": text}],
            "usage": usage,
        }
    local = search.TOOL in functions(body)
    if (
        local and searched and not any(m["role"] == "tool" for m in body["messages"])
    ):  # modèle local : il cherche d'abord
        query = json.dumps({"requete": "veille agents"})
        calls = [{"name": search.TOOL, "arguments": query} for _ in range(searched)]
    elif "response_format" in body:
        calls = []
    else:
        calls = [{"name": f, "arguments": text} for f in functions(body) if f != search.TOOL][:1]
    message = {
        "role": "assistant",
        "content": None if calls else text,
        "tool_calls": [{"id": f"call_{i}", "type": "function", "function": c} for i, c in enumerate(calls)] or None,
    }
    native = 0 if local else searched
    return {
        "id": "gen-test",
        "object": "chat.completion",
        "created": 1,
        "model": body["model"],
        "provider": "Simulé",
        "choices": [{"index": 0, "finish_reason": "tool_calls" if calls else "stop", "message": message}],
        "usage": {
            "prompt_tokens": tin,
            "completion_tokens": tout,
            "total_tokens": tin + tout,
            "cost": 0.0042,
            **({"server_tool_use_details": {"web_search_requests": native}} if native else {}),
        },
    }


def collector_from(candidates, coverage="Deux familles explorées."):
    return lambda prompt, n: {"candidates": candidates, "coverage": coverage, "discarded": []}


def candidate(url, title, date="2026-11-28"):
    return {
        "url": url,
        "title": title,
        "publisher": "Laboratoire public",
        "date": date,
        "family": "Recherche primaire",
        "reason": "Résultat mesuré et protocole publié.",
    }


def sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if len(s.strip()) >= 20]


def draft_for(prompt: str, *, kind="news", excerpt=None, slug=None) -> dict:
    """Une fiche plausible et ancrée : les extraits sont copiés du document reçu."""
    data, doc = handoff(prompt), documents(prompt)[0]
    meta = data["document"]
    picked = sentences(doc["texte"])[:2]
    example = carnets.read(carnets.ROOT / "editorial/example.json")
    for key in ("url", "addedAt", "verifiedAt"):
        example.pop(key, None)
    slug = slug or re.sub(r"[^a-z0-9]+", "-", meta["url"].split("//")[1].lower()).strip("-")[:60]
    example.update(
        id=slug,
        originalTitle=meta["titres"][0],
        date=meta["date_verifiee"],
        kind=kind,
        related=[],
        projectApplications=[],
        caveat="Date et périmètre : " + example["caveat"],
        evidence=[
            {"claim": "Résultat principal", "excerpt": excerpt or picked[0]},
            {"claim": "Limite", "excerpt": picked[1] if len(picked) > 1 else picked[0]},
        ],
    )
    return example


def writer(prompt, n):
    return draft_for(prompt)


def approve(prompt, n):
    verdict = {"ok": True, "reason": "Conforme au document, repère au premier paragraphe."}
    return {k: verdict for k in ("attribution", "faithfulness", "pedagogy", "novelty", "privacy")} | {
        "unsupported_claims": []
    }


def refuse(prompt, n):
    return approve(prompt, n) | {"faithfulness": {"ok": False, "reason": "Le chiffre de 12 % est absent."}}


class Sandbox:
    """Un dépôt temporaire : catalogue vide, prompts réels, sorties dans un dossier jetable."""

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        for name in ("editorial", "site", "schemas"):
            shutil.copytree(carnets.ROOT / name, root / name)
        self.patches = [
            patch.object(carnets, "ROOT", root),
            patch.object(carnets, "CONTENT", root / "content/data.json"),
            patch.object(carnets, "PROJECTS", root / "content/projects.json"),
            patch.object(roles, "PROMPTS", root / "editorial"),
            patch.object(roles, "RETRY_DELAY", 0.01),
            patch.object(runner, "PROFILE", root / "editorial/profile.json"),
        ]
        for p in self.patches:
            p.start()
        carnets.write(carnets.CONTENT, [])
        carnets.write(carnets.PROJECTS, {"projects": [], "applications": {}})
        self.root = root
        return self

    def __exit__(self, *exc):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()
