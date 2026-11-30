import copy
from datetime import date
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import carnets


class Catalog(unittest.TestCase):
    def setUp(self):
        self.catalog = {"projects": [], "applications": {}}
        self.article = carnets.read(carnets.ROOT / "editorial/example.json")
        self.article["related"] = []
        self.article["projectApplications"] = []
        self.draft = {
            "articles": [self.article],
            "report": {"summary": "Lecture examinée", "checkedSources": [self.article["url"]], "rejected": []},
        }

    def validate(self, existing=()):
        carnets.validate_draft(self.draft, list(existing), self.catalog, 4, date(2026, 11, 28))

    def test_first_edition_and_no_addition(self):
        self.validate()
        self.draft["articles"] = []
        self.validate()

    def test_tracking_does_not_create_a_new_source(self):
        existing = dict(self.article, id="previous", url=self.article["url"].rstrip("/") + "/?utm_source=test#anchor")
        with self.assertRaisesRegex(ValueError, "URL dupliquée"):
            self.validate([existing])

    def test_unverifiable_source_and_broken_related_are_rejected(self):
        draft = copy.deepcopy(self.draft)
        self.draft["report"]["checkedSources"] = []
        with self.assertRaisesRegex(ValueError, "Source de la fiche"):
            self.validate()
        self.draft = draft
        self.draft["articles"][0]["related"] = ["absent"]
        with self.assertRaisesRegex(ValueError, "Lien de lecture"):
            self.validate()

    def test_publication_rejects_unknown_fields_including_nested_data(self):
        article = self.article
        project = {
            "id": "cours",
            "name": "Cours",
            "question": "Pourquoi ?",
            "description": "Un parcours",
            "starters": [{"articleId": article["id"], "reason": "Introduction"}],
        }
        application = {"project": "cours", "relevance": "Exemple", "experiment": "Comparer", "metric": "Durée"}
        catalog = {"projects": [project], "applications": {article["id"]: [application]}}
        carnets.check_catalog([article | {"projectApplications": [application]}], catalog)
        for obj in (
            article,
            article["application"],
            article["analogy"],
            article["glossary"][0],
            catalog,
            project,
            project["starters"][0],
            application,
        ):
            with self.subTest(keys=sorted(obj)):
                obj["annotationPrivee"] = "brouillon"
                with self.assertRaises(ValueError):
                    carnets.check_catalog([article | {"projectApplications": [application]}], catalog)
                obj.pop("annotationPrivee")

    def test_historical_schema_and_rendered_types(self):
        legacy = self.article.copy()
        for field in ("related", "kind", "projectApplications"):
            del legacy[field]
        carnets.check_catalog([legacy], self.catalog)
        for field, value in (("minutes", "5"), ("verifiedAt", "hier"), ("glossary", [{}])):
            with self.subTest(field=field), self.assertRaises(ValueError):
                carnets.check_catalog([legacy | {field: value}], self.catalog)

    def test_source_authority_and_normalization(self):
        self.assertEqual(
            carnets.canonical("https://Example.org.:443/path/?utm_medium=demo#section"), "https://example.org/path"
        )
        for url in (
            "http://docs.example.org",
            "https://user@www.example.org",
            "https://docs.internal./",
            "https://docs.example.org../guide",
            "https://[::ffff:127.0.0.1]/",
            "https://127.0.0.1/",
            "https://docs.example.org:99999",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                carnets.canonical(url)

    def test_reviewed_apply_is_atomic_and_preserves_other_editions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            content, projects, edition = (root / name for name in ("data.json", "projects.json", "edition.json"))
            carnets.write(content, [])
            carnets.write(projects, self.catalog)
            carnets.write(edition, self.draft)
            with patch.object(carnets, "CONTENT", content), patch.object(carnets, "PROJECTS", projects):
                (root / ".apply-lock").mkdir()
                with self.assertRaisesRegex(ValueError, "déjà en cours"):
                    carnets.apply_reviewed(edition)
                self.assertEqual(carnets.read(content), [])
                (root / ".apply-lock").rmdir()
                carnets.apply_reviewed(edition)
                first = content.read_bytes()
                with self.assertRaisesRegex(ValueError, "dupliqué"):
                    carnets.apply_reviewed(edition)
                self.assertEqual(content.read_bytes(), first)
                self.assertFalse((root / ".apply-lock").exists())
            with self.assertRaises(FileExistsError):
                carnets.write(edition, {}, replace=False)
            self.assertEqual(carnets.read(edition), self.draft)
