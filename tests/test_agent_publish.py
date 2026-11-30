"""C11 : l'édition n'entre dans le catalogue que par du code déterministe, et la PR décrit tout."""
import datetime as dt
from pathlib import Path
import unittest
from zoneinfo import ZoneInfo

from agent import publish, runner
import carnets
from tests import fakes

YESTERDAY = (dt.datetime.now(ZoneInfo("Europe/Paris")).date() - dt.timedelta(days=1)).isoformat()
URL, TITLE = "https://lab.example.org/etude", "Mesurer les doubles écritures après une reprise"


class Publication(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sandbox = fakes.Sandbox().__enter__()
        self.addCleanup(self.sandbox.__exit__)
        web = fakes.FakeWeb()
        web.add(URL, fakes.page_html(TITLE, fakes.LONG_TEXT, date=YESTERDAY))
        web.add("https://lab.example.org/absente", status=404, headers={"content-type": "text/html"})
        llm = fakes.FakeLLM({"collecteur": fakes.collector_from([fakes.candidate(URL, TITLE, YESTERDAY),
                                                                 fakes.candidate("https://lab.example.org/absente", "X")]),
                             "redacteur": fakes.writer, "critique": fakes.approve})
        self.passage, self.folder = await runner.run(fakes.ENV, "pub", llm_http=llm.client(), fetch_http=web.client(),
                                                     resolve=web.resolve, root=self.sandbox.root / "runs")

    def test_publish_integrates_and_writes_the_pr_body(self):
        self.assertEqual(carnets.read(carnets.CONTENT), [])
        self.assertEqual(publish.publish(self.folder), 1)
        catalog = carnets.read(carnets.CONTENT)
        self.assertEqual([a["url"] for a in catalog], [URL])
        self.assertIn("addedAt", catalog[0])
        self.assertNotIn("evidence", catalog[0], "les preuves restent dans le journal")
        body = (self.folder / "pr.md").read_text(encoding="utf-8")
        for text in ("1 fiche(s) à relire", "Avant de fusionner", "Extraits retrouvés", "Écartées (1)", "HTTP 404",
                     "anthropic:claude-sonnet-5-5", "critique indépendante : oui"):
            self.assertIn(text, body)

    def test_failed_pr_body_leaves_the_catalog_untouched_and_retry_works(self):
        (self.folder / "pr.md").mkdir()  # l'écriture du corps de PR échoue
        with self.assertRaises(OSError):
            publish.publish(self.folder)
        self.assertEqual(carnets.read(carnets.CONTENT), [], "rien n'est intégré avant le corps de PR")
        (self.folder / "pr.md").rmdir()
        self.assertEqual(publish.publish(self.folder), 1, "la reprise ne bute pas sur un ID dupliqué")

    def test_partial_success_is_flagged_in_the_pr(self):
        self.assertIn("Succès partiel", publish.partial({"status": "partiel", "items": [{"status": "echec"}]}))
        self.assertEqual(publish.partial({"status": "a_relire", "items": [{"status": "retenue"}]}), "")

    def test_pr_evidence_comes_from_the_retained_draft(self):
        passage = {"items": [{"article_id": "x", "status": "rejetee", "evidence": ["autre source"]},
                             {"article_id": "x", "status": "retenue", "evidence": ["source retenue"]}]}
        self.assertEqual(publish.item(passage, "x")["evidence"], ["source retenue"])

    def test_edition_edited_after_verification_is_refused(self):
        path = self.folder / "edition.json"
        edition = carnets.read(path)
        edition["articles"][0]["summary"] += " Ajout non vérifié."
        carnets.write(path, edition)
        with self.assertRaisesRegex(ValueError, "modifiée après vérification"):
            publish.publish(self.folder)
        self.assertEqual(carnets.read(carnets.CONTENT), [])

    def test_failed_or_empty_passage_cannot_be_published(self):
        journal = carnets.read(self.folder / "passage.json")
        for status in ("echec", "sans_ajout", "en_cours"):
            with self.subTest(status=status):
                carnets.write(self.folder / "passage.json", journal | {"status": status})
                with self.assertRaisesRegex(ValueError, "Aucune fiche"):
                    publish.publish(self.folder)

    def test_publish_needs_no_third_party_dependency(self):
        source = Path(publish.__file__).read_text(encoding="utf-8")
        imports = {line.split()[1].split(".")[0] for line in source.splitlines() if line.startswith(("import ", "from "))}
        self.assertLessEqual(imports, {"datetime", "os", "pathlib", "zoneinfo", "carnets"})
