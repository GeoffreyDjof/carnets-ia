"""Validation, intégration et construction statique du journal. Bibliothèque standard uniquement.

Ce module est déterministe : il ne fait aucun appel réseau. La veille elle-même est dans agent/.
"""

import argparse
from contextlib import contextmanager
from datetime import UTC, date, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
CONTENT = ROOT / "content" / "data.json"
PROJECTS = ROOT / "content" / "projects.json"
PUBLIC = ("index.html", "app.js", "style.css")
FONTS = ("alegreya.woff2", "alegreya-italique.woff2", "alegreya-sans-400.woff2", "alegreya-sans-500.woff2")
FIELDS = {
    "id",
    "title",
    "originalTitle",
    "url",
    "date",
    "source",
    "category",
    "minutes",
    "level",
    "summary",
    "takeaways",
    "application",
    "analogy",
    "caveat",
    "glossary",
    "related",
    "kind",
    "projectApplications",
}
CATEGORIES = {"Agents", "Évaluation", "Sécurité", "Infrastructure"}
LEVELS = {"Fondamental", "Intermédiaire", "Avancé"}
ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
SECRET = re.compile(
    r"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----|\b(?:sk-(?:proj-)?[a-zA-Z0-9_\-]{24,}|gh[pousr]_[a-zA-Z0-9]{25,}|github_pat_[a-zA-Z0-9_]{25,})\b"
)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value, *, replace=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.close()
            if replace:
                temporary.replace(path)
            else:
                os.link(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


class ValidationError(ValueError):
    """Message de contrôle rédigé par l’application."""


def require(condition, message):
    if not condition:
        raise ValidationError(message)


def strings(values):
    return isinstance(values, list) and all(isinstance(v, str) and v.strip() for v in values)


def canonical(url):
    require(
        isinstance(url, str)
        and not any(c.isspace() or ord(c) < 32 or c == chr(127) for c in url)
        and chr(92) not in url,
        "URL HTTPS publique requise",
    )
    u = urlsplit(url)
    host = (u.hostname or "").removesuffix(".")
    labels = host.split(".")
    require(
        u.scheme == "https"
        and re.fullmatch(r"[a-zA-Z0-9.-]+(?::[0-9]+)?", u.netloc)
        and len(host) <= 253
        and len(labels) > 1
        and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)
        and re.fullmatch(r"[a-z]{2,63}|xn--[a-z0-9-]+", labels[-1])
        and labels[-1]
        not in {"local", "localhost", "internal", "corp", "test", "invalid", "example", "onion", "lan", "home", "arpa"}
        and u.port != 0,
        "URL HTTPS publique requise",
    )
    authority = f"{host}:{u.port}" if u.port not in (None, 443) else host
    query = [
        (k, v)
        for k, v in parse_qsl(u.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in {"fbclid", "gclid", "ref", "ref_src"}
    ]
    return urlunsplit(("https", authority, u.path.rstrip("/") or "/", urlencode(sorted(query)), ""))


def digest(value):
    """Empreinte d'une édition : toute modification après vérification la change."""
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def privacy(text):
    require(not SECRET.search(text), "Secret potentiel : relire avant publication")
    policy = ROOT / ".privacy-local.txt"
    if policy.exists():
        for term in policy.read_text(encoding="utf-8").splitlines():
            if term.strip() and not term.lstrip().startswith("#"):
                require(term.strip().casefold() not in text.casefold(), "Terme privé détecté")


def fields(obj, required, optional=()):
    return isinstance(obj, dict) and required <= obj.keys() <= required.union(optional)


def text_fields(obj, names):
    return fields(obj, names) and strings(list(obj.values()))


def valid_date(value):
    return isinstance(value, str) and date.fromisoformat(value).isoformat() == value


def check_apps(apps, projects):
    require(
        isinstance(apps, list)
        and all(
            text_fields(app, {"project", "relevance", "experiment", "metric"}) and app["project"] in projects
            for app in apps
        ),
        "Applications projet invalides",
    )
    require(len({app["project"] for app in apps}) == len(apps), "Projet répété")


def check_article(a, projects):
    legacy_optional = {"kind", "related", "projectApplications", "addedAt", "verifiedAt"}
    require(fields(a, FIELDS - legacy_optional, legacy_optional), "Champs de fiche invalides")
    require(isinstance(a["id"], str) and ID.fullmatch(a["id"]), "ID de fiche invalide")
    require(
        a["category"] in CATEGORIES and a["level"] in LEVELS and a.get("kind", "news") in {"news", "evergreen"},
        "Catégorie, niveau ou type invalide",
    )
    require(type(a["minutes"]) is int and 1 <= a["minutes"] <= 60, "Durée invalide")
    require(strings([a[k] for k in ("title", "originalTitle", "source", "summary", "caveat")]), "Texte manquant")
    require(a["date"] is None or valid_date(a["date"]), "Date invalide")
    require(a["date"] is not None or "date" in a["caveat"].lower(), "Date absente à expliciter")
    for key in ("addedAt", "verifiedAt"):
        if key in a:
            stamp = a[key]
            require(
                isinstance(stamp, str) and valid_date(stamp[:10]) and stamp[10:11] in {"", "T"}, "Horodatage invalide"
            )
            datetime.fromisoformat(stamp)
    require(strings(a["takeaways"]) and len(a["takeaways"]) == 3, "Trois enseignements requis")
    related = a.get("related", [])
    require(strings(related) and len(set(related)) == len(related) <= 3, "Au plus trois liens distincts")
    require(text_fields(a["application"], {"title", "description", "experiment", "metric"}), "Application incomplète")
    require(text_fields(a["analogy"], {"title", "text"}), "Analogie incomplète")
    glossary = a["glossary"]
    require(
        isinstance(glossary, list) and glossary and all(text_fields(g, {"term", "definition"}) for g in glossary),
        "Glossaire invalide",
    )
    check_apps(a.get("projectApplications", []), projects)


def check_catalog(articles, catalog):
    require(
        isinstance(articles, list) and fields(catalog, {"projects", "applications"}, {"version", "reviewedAt"}),
        "Catalogue invalide",
    )
    require(isinstance(catalog["projects"], list) and isinstance(catalog["applications"], dict), "Parcours invalides")
    if "version" in catalog:
        require(type(catalog["version"]) is int and catalog["version"] == 1, "Version du catalogue inconnue")
    if "reviewedAt" in catalog:
        require(valid_date(catalog["reviewedAt"]), "Date du catalogue invalide")
    projects = set()
    for project in catalog["projects"]:
        require(
            fields(project, {"id", "name", "question", "description", "starters"})
            and strings([project[k] for k in ("id", "name", "question", "description")])
            and ID.fullmatch(project["id"])
            and project["id"] not in projects,
            "Parcours invalide ou dupliqué",
        )
        projects.add(project["id"])
    for article in articles:
        check_article(article, projects)
    ids = {a["id"] for a in articles}
    require(len(ids) == len(articles), "ID dupliqué")
    require(len({canonical(a["url"]) for a in articles}) == len(ids), "URL dupliquée")
    for a in articles:
        require(set(a.get("related", [])) <= ids - {a["id"]}, "Lien de lecture invalide")
    for article_id, apps in catalog["applications"].items():
        require(article_id in ids, "Annotation orpheline")
        check_apps(apps, projects)
    by_id = {a["id"]: a for a in articles}
    for project in catalog["projects"]:
        starters = project["starters"]
        require(isinstance(starters, list), "Liste de départ invalide")
        for starter in starters:
            require(
                text_fields(starter, {"articleId", "reason"}) and starter["articleId"] in ids,
                "Lecture de départ absente ou invalide",
            )
            aid = starter["articleId"]
            apps = by_id[aid].get("projectApplications", catalog["applications"].get(aid, []))
            require(any(app["project"] == project["id"] for app in apps), "Lecture de départ hors parcours")
    privacy(json.dumps([articles, catalog], ensure_ascii=False))


def validate_draft(draft, existing, catalog, limit, today):
    require(fields(draft, {"articles", "report"}), "Brouillon invalide")
    items, report = draft["articles"], draft["report"]
    require(isinstance(items, list) and len(items) <= limit, "Trop de fiches")
    require(fields(report, {"summary", "checkedSources", "rejected"}), "Rapport invalide")
    require(
        strings([report["summary"]]) and strings(report["checkedSources"]) and strings(report["rejected"]),
        "Rapport incomplet",
    )
    checked = {canonical(u) for u in report["checkedSources"]}
    for a in items:
        require(fields(a, FIELDS), "Champs de fiche invalides")
        require(canonical(a["url"]) in checked, "Source de la fiche absente du rapport")
    check_catalog(items + existing, catalog)
    require(sum(a["kind"] == "evergreen" for a in items) <= 1, "Une seule lecture de fond maximum")
    require(all(a["date"] is None or a["date"] <= today.isoformat() for a in items), "Date future")
    privacy(json.dumps(report, ensure_ascii=False))


def profile_today():
    profile = read(ROOT / "editorial/profile.json")
    require(
        type(profile["max_articles"]) is int and 0 <= profile["max_articles"] <= 5,
        "max_articles doit être entre 0 et 5",
    )
    return profile, datetime.now(ZoneInfo(profile["timezone"])).date()


def checked_content():
    for name in PUBLIC:
        privacy((ROOT / "site" / name).read_text(encoding="utf-8"))
    articles, catalog = read(CONTENT), read(PROJECTS)
    check_catalog(articles, catalog)
    return articles, catalog


def build():
    articles, catalog = checked_content()
    dist = ROOT / "dist"
    if dist.exists():
        shutil.rmtree(dist)
    dist.mkdir()
    for name in PUBLIC:
        shutil.copyfile(ROOT / "site" / name, dist / name)
    (dist / "fonts").mkdir()
    for name in FONTS:
        shutil.copyfile(ROOT / "site" / "fonts" / name, dist / "fonts" / name)
    write(dist / "data.json", articles)
    write(dist / "projects.json", catalog)
    for name in ("data.json", "projects.json"):
        (dist / name).chmod(0o644)
    print(f"Site construit : {len(articles)} fiches dans dist/")


@contextmanager
def integration_lock():
    lock = CONTENT.parent / ".apply-lock"
    try:
        lock.mkdir()
    except FileExistsError:
        raise ValueError("Intégration déjà en cours (content/.apply-lock)") from None
    try:
        yield
    finally:
        lock.rmdir()


def integrate(edition, current, catalog, profile, today):
    validate_draft(edition, current, catalog, profile["max_articles"], today)
    now = datetime.now(UTC).isoformat()
    additions = [dict(a, addedAt=now, verifiedAt=now) for a in edition["articles"]]
    if additions:
        write(CONTENT, additions + current)
    return len(additions)


def apply_reviewed(path):
    with integration_lock():
        profile, today = profile_today()
        count = integrate(read(path), read(CONTENT), read(PROJECTS), profile, today)
        print(f"{count} fiche(s) intégrée(s). Le rapport reste dans {path}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("build")
    sub.add_parser("check")
    apply = sub.add_parser("apply")
    apply.add_argument("file", type=Path)
    apply.add_argument("--reviewed", action="store_true", required=True, help="Confirme la relecture humaine")
    args = parser.parse_args()
    if args.command == "build":
        build()
    elif args.command == "check":
        checked_content()
    else:
        apply_reviewed(args.file)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError) as error:
        raise SystemExit(f"Échec : {error}") from None
