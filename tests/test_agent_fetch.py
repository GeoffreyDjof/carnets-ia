"""C4 (GET HTTP déterministe, HTTPS public, titre et date) et C10 (backoff sur 429, 5xx, timeout)."""
import datetime as dt
import unittest
from unittest.mock import patch

import httpx2

from agent import fetch
from agent.fetch import FetchError, PageParser, Unreachable, fetch_page
from agent.grounding import same_title
from tests import fakes

URL = "https://lab.example.org/etude"
TITLE = "Mesurer les doubles écritures après une reprise"


async def no_wait(seconds):
    return None


class Fetch(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.web = fakes.FakeWeb()

    async def fetch(self, url=URL):
        async with self.web.client() as client:
            return await fetch_page(client, url, self.web.resolve, no_wait)

    async def test_public_html_page_gives_title_date_and_text(self):
        self.web.add(URL, fakes.page_html(TITLE, fakes.LONG_TEXT, date="2026-03-11"))
        page = await self.fetch()
        self.assertEqual((page.status, page.date, page.publisher), (200, dt.date(2026, 3, 11), "Laboratoire public"))
        self.assertTrue(same_title(TITLE, page))
        self.assertIn("40 interruptions", page.text)
        self.assertNotIn("Accueil Blog", page.text)

    async def test_rejections(self):
        self.web.add("https://lab.example.org/pdf", "%PDF", headers={"content-type": "application/pdf"})
        self.web.add("https://lab.example.org/vide", "<html><title>Vide</title></html>")
        self.web.add("https://lab.example.org/boucle", status=301, headers={"location": "/boucle"})
        self.web.add("https://lab.example.org/vers-prive", status=302, headers={"location": "https://intranet.example.org/"})
        self.web.private_hosts.add("intranet.example.org")
        cases = {"https://lab.example.org/absente": "HTTP 404", "http://lab.example.org/etude": "HTTPS publique",
                 "https://127.0.0.1/": "HTTPS publique", "https://intranet.example.org/x": "non public",
                 "https://lab.example.org/vers-prive": "non public", "https://lab.example.org/pdf": "Format",
                 "https://lab.example.org/vide": "sans titre", "https://lab.example.org/boucle": "redirections"}
        for url, reason in cases.items():
            with self.subTest(url=url), self.assertRaisesRegex(FetchError, reason):
                await self.fetch(url)

    async def test_transient_errors_are_retried_with_backoff(self):
        html = fakes.page_html(TITLE, fakes.LONG_TEXT)
        self.web.add(URL, html, queue=[(429, {"retry-after": "1"}, ""), (503, {}, "")])
        page = await self.fetch()
        self.assertEqual((page.status, page.attempts), (200, 3))

    async def test_persistent_server_error_is_an_outage_not_a_rejection(self):
        self.web.add(URL, status=503, headers={})
        with self.assertRaisesRegex(Unreachable, "HTTP 503 après 3 tentatives"):
            await self.fetch()
        self.assertEqual(len(self.web.calls), 3)

    async def test_each_real_send_is_announced_before_it_leaves(self):
        self.web.add("https://lab.example.org/court", status=301, headers={"location": URL})
        self.web.add(URL, fakes.page_html(TITLE, fakes.LONG_TEXT), queue=[(503, {}, "")])
        sent = []
        async with self.web.client() as client:
            await fetch_page(client, "https://lab.example.org/court", self.web.resolve, no_wait,
                             lambda: sent.append(len(self.web.calls)))
        self.assertEqual(sent, [0, 1, 2], "redirection et relance comprises, chaque fois avant l'envoi")

    async def test_timeouts_are_retried_then_reported(self):
        def timeout(request):
            raise httpx2.ReadTimeout("lent", request=request)
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(timeout)) as client:
            with self.assertRaisesRegex(Unreachable, "injoignable"):
                await fetch_page(client, URL, self.web.resolve, no_wait)

    async def test_trailing_slash_redirect_keeps_the_requested_path(self):
        self.web.add("https://lab.example.org/dossier", status=301, headers={"location": "/dossier/"})
        self.web.add("https://lab.example.org/dossier/", fakes.page_html(TITLE, fakes.LONG_TEXT))
        page = await self.fetch("https://lab.example.org/dossier")
        self.assertEqual((page.url, page.redirects), ("https://lab.example.org/dossier/", ["https://lab.example.org/dossier"]))

    async def test_connection_to_a_private_address_is_refused_after_the_dns_check(self):
        class Stream:
            def get_extra_info(self, name):
                return ("10.0.0.7", 443) if name == "server_addr" else None

        def rebinding(request):
            return httpx2.Response(200, headers={"content-type": "text/html"}, extensions={"network_stream": Stream()},
                                   text=fakes.page_html(TITLE, fakes.LONG_TEXT))
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(rebinding)) as client:
            with patch.object(fetch, "getproxies", return_value={}), self.assertRaisesRegex(FetchError, "non public"):
                await fetch_page(client, URL, self.web.resolve, no_wait)

    async def test_redirect_is_followed_and_recorded(self):
        self.web.add("https://lab.example.org/court", status=301, headers={"location": URL})
        self.web.add(URL, fakes.page_html(TITLE, fakes.LONG_TEXT))
        page = await self.fetch("https://lab.example.org/court")
        self.assertEqual((page.url, page.redirects), (URL, ["https://lab.example.org/court"]))


def titled(title: str, publisher: str | None = None) -> fetch.Page:
    return fetch.Page(url=URL, status=200, titles=[title], date=None, publisher=publisher, text="")


class Extraction(unittest.TestCase):
    def test_json_ld_dates_and_titles(self):
        parser = PageParser()
        parser.feed('<script type="application/ld+json">{"@graph": [{"@type": "NewsArticle", "headline": "Titre LD", '
                    '"datePublished": "2026-02-03", "publisher": {"name": "Éditeur LD"}}]}</script>'
                    '<script>document.write("<h1>faux</h1>")</script><p>texte</p>')
        self.assertEqual((parser.titles(), parser.published(), parser.publisher()),
                         (["Titre LD"], dt.date(2026, 2, 3), "Éditeur LD"))
        self.assertEqual(parser.text(), "texte")

    def test_a_recent_comment_does_not_date_an_old_article(self):
        comment = '{"@type": "Comment", "datePublished": "2026-11-29", "text": "Toujours utile !"}'
        article = '{"@type": ["Article"], "datePublished": "2020-01-01"}'
        meta = '<meta property="article:published_time" content="2020-01-01T08:00:00Z">'
        for html, expected in ((f'<script type="application/ld+json">{{"@graph": [{comment}, {article}]}}</script>',
                                dt.date(2020, 1, 1)),
                               (f'{meta}<script type="application/ld+json">[{comment}]</script>', dt.date(2020, 1, 1)),
                               (f'<script type="application/ld+json">{comment}</script>', None)):
            with self.subTest(html=html):
                parser = PageParser()
                parser.feed(html)
                self.assertEqual(parser.published(), expected)

    def test_title_comparison_tolerates_site_suffix_not_another_title(self):
        self.assertTrue(same_title("Mesurer les doubles écritures", titled("Mesurer les doubles écritures | Le Labo")))
        self.assertTrue(same_title("L’agent “fiable”", titled("L'agent \"fiable\"")))
        self.assertFalse(same_title("Un superviseur trois fois plus rapide", titled(TITLE)))
        self.assertFalse(same_title("Le Labo", titled("Mesurer les doubles écritures | Le Labo")), "suffixe d'éditeur seul")
        self.assertFalse(same_title("L'agent réussit 10 % des tâches", titled("L'agent réussit 90 % des tâches")))
        self.assertTrue(same_title("L'agent réussit 90 % des tâches", titled("L’agent réussit 90 % des tâches | Le Labo")))

    def test_a_number_added_or_dropped_makes_another_title(self):
        source = titled("Le coût moyen des agents a baissé")
        self.assertFalse(same_title("Le coût moyen des agents a baissé de 95 %", source))
        self.assertFalse(same_title("Le coût moyen des agents", titled("Le coût moyen des agents a baissé de 95 %")))
        self.assertTrue(same_title("Le coût moyen des agents", source), "titre tronqué sans chiffre")

    def test_the_publisher_segment_is_never_the_title(self):
        bulletin = "Le Bulletin du laboratoire"
        for title, publisher in (("Étude | Le Bulletin du laboratoire", None), ("Étude | Le Bulletin du laboratoire", bulletin),
                                 ("Le Bulletin du laboratoire | Étude", bulletin)):
            with self.subTest(title=title, publisher=publisher):
                self.assertTrue(same_title("Étude", titled(title, publisher)))
                self.assertFalse(same_title(bulletin, titled(title, publisher)))

    def test_only_a_publication_time_tag_dates_the_page(self):
        agenda = '<p>Rencontre le <time datetime="2026-12-15">15 décembre</time></p>'
        for html, expected in ((agenda, None),
                               (agenda + '<time itemprop="datePublished" datetime="2026-11-20">20 nov.</time>',
                                dt.date(2026, 11, 20)),
                               ('<time pubdate datetime="2026-11-21">21 nov.</time>' + agenda, dt.date(2026, 11, 21))):
            with self.subTest(html=html):
                parser = PageParser()
                parser.feed(html)
                self.assertEqual(parser.published(), expected)
