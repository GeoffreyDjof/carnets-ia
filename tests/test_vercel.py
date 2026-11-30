"""Garde-fous du déploiement Vercel : envoyer peu de fichiers et ne servir que dist/."""

from html.parser import HTMLParser
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
FONTS = ("alegreya.woff2", "alegreya-italique.woff2", "alegreya-sans-400.woff2", "alegreya-sans-500.woff2")
# Attendus écrits à la main, sans lire carnets.py : un oubli du générateur fait échouer le test.
UPLOADED = {
    "carnets.py",
    "vercel.json",
    "content/data.json",
    "content/projects.json",
    "site/index.html",
    "site/app.js",
    "site/style.css",
    *(f"site/fonts/{name}" for name in FONTS),
}
SERVED = {"index.html", "app.js", "style.css", "data.json", "projects.json", *(f"fonts/{name}" for name in FONTS)}
# Fichiers locaux qui ne doivent jamais partir chez Vercel, même rangés à côté des sources du site.
LOCAL = (
    ".env",
    ".privacy-local.txt",
    "drafts/edition.json",
    "site/.env",
    "site/notes.md",
    "site/fonts/brouillon.woff2",
    "content/edition-en-travail.md",
)


def selection(tree):
    """Fichiers qu'un « vercel deploy » enverrait : .vercelignore suit la syntaxe gitignore, appliquée ici par git."""
    subprocess.run(["git", "init", "-q", str(tree)], check=True)
    listed = subprocess.run(
        ["git", "-C", str(tree), "ls-files", "--others", "--exclude-from=.vercelignore"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return set(listed.splitlines())


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        self.urls += [value for key, value in attrs if key in ("src", "href") and value]


def loaded(dist):
    """Ressources du site que la page charge : liens de index.html, url() de style.css, JSON lus par app.js."""
    links = Links()
    links.feed((dist / "index.html").read_text(encoding="utf-8"))
    css = re.findall(r"url\([\"']?([^\"')]+)", (dist / "style.css").read_text(encoding="utf-8"))
    data = re.findall(r"[\"']([\w-]+\.json)[\"']", (dist / "app.js").read_text(encoding="utf-8"))
    local = [url for url in links.urls + css if not re.match(r"[a-z]+:|#|//", url)]
    return set(local + data)


class VercelTest(unittest.TestCase):
    def setUp(self):
        self.config = json.loads((ROOT / "vercel.json").read_text(encoding="utf-8"))

    def test_configuration(self):
        # Sans outputDirectory, le preset « Other » servirait la racine du dépôt.
        self.assertEqual(self.config["outputDirectory"], "dist")
        self.assertIsNone(self.config["framework"])
        self.assertEqual(self.config["installCommand"], "")
        self.assertEqual(self.config["buildCommand"].split()[:2], ["python3", "carnets.py"])

    def test_upload_build_and_served_site(self):
        with tempfile.TemporaryDirectory() as tmp:
            poste, upload = Path(tmp) / "poste", Path(tmp) / "upload"
            shutil.copytree(ROOT, poste, ignore=shutil.ignore_patterns(".git", "dist", "__pycache__", ".venv"))
            for name in LOCAL:
                (poste / name).parent.mkdir(parents=True, exist_ok=True)
                (poste / name).write_text("privé\n", encoding="utf-8")
            sent = selection(poste)
            self.assertEqual(sent, UPLOADED)
            for name in sent:
                (upload / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(poste / name, upload / name)
            command = self.config["buildCommand"].split()
            subprocess.run([sys.executable, *command[1:]], cwd=upload, check=True, capture_output=True)
            dist = upload / self.config["outputDirectory"]
            served = {p.relative_to(dist).as_posix() for p in dist.rglob("*") if p.is_file()}
            self.assertEqual(served, SERVED)
            self.assertLessEqual(loaded(dist), served, "La page charge une ressource absente du site publié")


if __name__ == "__main__":
    unittest.main()
