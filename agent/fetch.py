"""Lecture déterministe d'une source : GET HTTP, HTTPS public, titre, date et texte.

Aucun modèle n'intervient ici. Une page n'est retenue que si elle répond 200 en HTML, sur un
hôte public, après au plus quelques redirections elles-mêmes contrôlées.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import datetime as dt
from html.parser import HTMLParser
import ipaddress
import json
import random
import re
import socket
from urllib.parse import urljoin, urlsplit
from urllib.request import getproxies

import httpx2

import carnets

USER_AGENT = "carnets-ia-veille/2.0 (+lecture seule)"
MAX_BYTES = 3_000_000
MAX_REDIRECTS = 4
RETRY_DELAYS = (1.0, 3.0)
TRANSIENT = {408, 425, 429, 500, 502, 503, 504}
Resolver = Callable[[str], Awaitable[list[str]]]


class FetchError(ValueError):
    """Source rejetée, avec un motif lisible par un humain."""


class Unreachable(RuntimeError):
    """Source muette ou en erreur serveur après toutes les tentatives : une panne, pas un rejet éditorial."""


@dataclass
class Page:
    url: str
    status: int
    titles: list[str]
    date: dt.date | None
    publisher: str | None
    text: str
    attempts: int = 1
    redirects: list[str] = field(default_factory=list)

    def summary(self) -> dict:
        return {
            "url": self.url,
            "statut_http": self.status,
            "titres": self.titles[:4],
            "date": self.date.isoformat() if self.date else None,
            "editeur": self.publisher,
            "caracteres": len(self.text),
            "tentatives": self.attempts,
            "redirections": self.redirects,
        }


async def system_resolver(host: str) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos})


async def ensure_public(url: str, resolve: Resolver) -> None:
    host = urlsplit(url).hostname or ""
    try:
        addresses = await resolve(host)
    except OSError:
        raise FetchError(f"Hôte introuvable : {host}") from None
    if not addresses or not all(is_public(a) for a in addresses):
        raise FetchError(f"Hôte non public : {host}")


def is_public(address: str) -> bool:
    try:
        return ipaddress.ip_address(address.split("%", 1)[0]).is_global
    except ValueError:
        return False


def connected_to_private(response: httpx2.Response) -> bool:
    """Adresse réellement jointe, revérifiée contre un changement de DNS entre contrôle et connexion.

    Derrière un proxy, l'adresse jointe est celle du proxy : c'est lui qui résout et filtre alors.
    """
    stream = response.extensions.get("network_stream")
    peer = stream.get_extra_info("server_addr") if stream is not None else None
    return bool(peer) and not getproxies().get("https") and not is_public(peer[0])


async def get_once(client: httpx2.AsyncClient, url: str) -> tuple[httpx2.Response, bytes]:
    async with client.stream(
        "GET", url, headers={"User-Agent": USER_AGENT, "Accept": "text/html"}, follow_redirects=False
    ) as response:
        if connected_to_private(response):
            raise FetchError(f"Hôte non public : {urlsplit(url).hostname}")
        body = b""
        async for chunk in response.aiter_bytes():
            body += chunk
            if len(body) > MAX_BYTES:
                raise FetchError("Page trop volumineuse")
        return response, body


def retry_wait(response: httpx2.Response | None, attempt: int) -> float:
    header = response.headers.get("retry-after", "") if response is not None else ""
    if header.isdigit():
        return min(float(header), 10.0)
    return RETRY_DELAYS[attempt] * (1 + random.random() / 4)


async def get_with_retry(
    client, url, sleep=asyncio.sleep, before_send=lambda: None
) -> tuple[httpx2.Response, bytes, int]:
    """Backoff exponentiel sur 429, 5xx, timeout et coupure réseau.

    `before_send` est appelé avant chaque envoi réel, relances comprises : c'est là que le quota est débité.
    """
    last = len(RETRY_DELAYS)
    for attempt in range(last + 1):
        before_send()
        try:
            response, body = await get_once(client, url)
        except (httpx2.TimeoutException, httpx2.TransportError):
            if attempt == last:
                raise Unreachable(f"Source injoignable après {last + 1} tentatives") from None
            response = None
        else:
            if response.status_code not in TRANSIENT:
                return response, body, attempt + 1
            if attempt == last:
                raise Unreachable(f"HTTP {response.status_code} après {last + 1} tentatives")
        await sleep(retry_wait(response, attempt))
    raise AssertionError("inaccessible")


async def fetch_page(
    client: httpx2.AsyncClient,
    url: str,
    resolve: Resolver = system_resolver,
    sleep=asyncio.sleep,
    before_send=lambda: None,
) -> Page:
    redirects, attempts = [], 0
    current = public_url(url)
    for _ in range(MAX_REDIRECTS + 1):
        await ensure_public(current, resolve)
        response, body, tries = await get_with_retry(client, current, sleep, before_send)
        attempts += tries
        if response.is_redirect and response.headers.get("location"):
            redirects.append(current)
            current = public_url(urljoin(current, response.headers["location"]))
            continue
        return parse_response(current, response, body, attempts, redirects)
    raise FetchError("Trop de redirections")


def public_url(url: str) -> str:
    """URL contrôlée comme publique, mais demandée telle quelle : chemin, barre finale et requête conservés."""
    try:
        carnets.canonical(url)
    except ValueError:
        raise FetchError(f"URL HTTPS publique requise : {url}") from None
    return urlsplit(url)._replace(fragment="").geturl()


def parse_response(url, response, body, attempts, redirects) -> Page:
    if response.status_code != 200:
        raise FetchError(f"HTTP {response.status_code}")
    kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
    if kind not in {"text/html", "application/xhtml+xml"}:
        raise FetchError(f"Format non pris en charge : {kind or 'inconnu'}")
    parser = PageParser()
    parser.feed(body.decode(response.encoding or "utf-8", errors="replace"))
    page = Page(
        url=url,
        status=200,
        titles=parser.titles(),
        date=parser.published(),
        publisher=parser.publisher(),
        text=parser.text(),
        attempts=attempts,
        redirects=redirects,
    )
    if not page.titles or len(page.text) < 200:
        raise FetchError("Page sans titre ou sans texte exploitable")
    return page


TITLE_META = ("og:title", "twitter:title", "citation_title", "dc.title")
DATE_META = (
    "article:published_time",
    "citation_publication_date",
    "citation_date",
    "citation_online_date",
    "dc.date",
    "dc.date.issued",
    "dcterms.created",
    "date",
    "publish-date",
    "pubdate",
    "parsely-pub-date",
)
PUBLISHER_META = ("og:site_name", "citation_publisher", "citation_journal_title", "citation_conference_title")
SKIPPED = {"script", "style", "noscript", "svg", "template", "nav", "footer", "form", "iframe"}
VOID = {"meta", "link", "br", "img", "input", "hr", "source", "wbr", "area", "base", "col", "embed", "track"}
BLOCKS = {"p", "div", "li", "h1", "h2", "h3", "h4", "br", "section", "article", "tr", "blockquote", "pre", "td"}
ISO_DATE = re.compile(r"(\d{4})[-/](\d{2})[-/](\d{2})")
ARTICLE_TYPE = re.compile(r"(article|posting|report)$", re.IGNORECASE)


class PageParser(HTMLParser):
    """Extrait titres, date, éditeur et texte visible d'une page HTML."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.chunks: list[str] = []
        self.jsonld: list[str] = []
        self.times: list[str] = []
        self.stack: list[str] = []
        self.title_text = self.h1_text = ""
        self.skip = 0
        self.in_ld = self.in_title = self.in_h1 = False

    def handle_starttag(self, tag, attrs):
        attrs = {k: v or "" for k, v in attrs}
        if tag == "meta":
            key = (attrs.get("property") or attrs.get("name") or "").lower()
            self.meta.setdefault(key, attrs.get("content", "").strip())
        if tag == "time" and attrs.get("datetime") and published_mark(attrs):
            self.times.append(attrs["datetime"])
        if tag in BLOCKS:
            self.chunks.append("\n")
        if tag in VOID:
            return
        self.stack.append(tag)
        self.skip += tag in SKIPPED
        if tag == "script" and "ld+json" in attrs.get("type", ""):
            self.in_ld = True
            self.jsonld.append("")
        self.in_title |= tag == "title" and not self.skip
        self.in_h1 |= tag == "h1" and not self.h1_text

    def handle_endtag(self, tag):
        if tag not in self.stack:
            return
        while self.stack:
            opened = self.stack.pop()
            self.skip -= opened in SKIPPED
            self.in_ld &= opened != "script"
            self.in_title &= opened != "title"
            self.in_h1 &= opened != "h1"
            if opened == tag:
                break
        if tag in BLOCKS:
            self.chunks.append("\n")

    def handle_data(self, data):
        if self.in_ld:
            self.jsonld[-1] += data
        elif self.in_title:
            self.title_text += data
        elif not self.skip:
            self.chunks.append(data)
            if self.in_h1:
                self.h1_text += data

    def titles(self) -> list[str]:
        found = [self.meta.get(k, "") for k in TITLE_META] + [self.h1_text, self.title_text]
        found += [i["headline"] for i in self.ld_items() if isinstance(i.get("headline"), str)]
        return list(dict.fromkeys(" ".join(t.split()) for t in found if t.strip()))

    def published(self) -> dt.date | None:
        """Date de l'article lui-même : nœud JSON-LD de type article, puis métadonnées, jamais un commentaire."""
        ld = [i["datePublished"] for i in self.ld_items() if is_article(i) and isinstance(i.get("datePublished"), str)]
        for value in ld + [self.meta.get(k, "") for k in DATE_META] + self.times[:1]:
            if parsed := iso_date(value):
                return parsed
        return None

    def publisher(self) -> str | None:
        for item in self.ld_items():
            publisher = item.get("publisher")
            if isinstance(publisher, dict) and isinstance(publisher.get("name"), str) and publisher["name"].strip():
                return publisher["name"].strip()
        return next((self.meta[k] for k in PUBLISHER_META if self.meta.get(k)), None)

    def text(self) -> str:
        lines = (" ".join(line.split()) for line in "".join(self.chunks).splitlines())
        return "\n".join(line for line in lines if line)

    def ld_items(self) -> list[dict]:
        items = []
        for raw in self.jsonld:
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if isinstance(data, dict):
                data = data.get("@graph", [data])
            items += [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []
        return items


def is_article(item: dict) -> bool:
    """Article, NewsArticle, ScholarlyArticle, BlogPosting, Report… ; pas Comment, WebPage ni Event."""
    kinds = item.get("@type")
    return any(isinstance(k, str) and ARTICLE_TYPE.search(k) for k in (kinds if isinstance(kinds, list) else [kinds]))


def published_mark(attrs: dict) -> bool:
    """Une balise `time` ne date l'article que si elle se dit date de publication : sinon, agenda ou archive."""
    return attrs.get("itemprop", "").lower() == "datepublished" or "pubdate" in attrs


def iso_date(value: str | None) -> dt.date | None:
    match = ISO_DATE.search(value or "")
    if not match:
        return None
    try:
        return dt.date(*map(int, match.groups()))
    except ValueError:
        return None
