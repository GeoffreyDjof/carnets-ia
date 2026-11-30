"""Intégration d'une édition vérifiée et rédaction du corps de la PR (étape 6).

Bibliothèque standard uniquement : le job GitHub qui détient le droit d'écrire n'installe aucune
dépendance et ne voit aucune clé de modèle (critère C8). Seul le merge humain publie (critère C11).
"""
from datetime import datetime
import os
from pathlib import Path
from zoneinfo import ZoneInfo

import carnets

PUBLISHABLE = {"a_relire", "partiel", "budget"}
MARKS = {True: "✅", False: "❌"}


def load_run(folder: Path) -> tuple[dict, dict]:
    passage, edition = carnets.read(folder / "passage.json"), carnets.read(folder / "edition.json")
    carnets.require(passage.get("version") == 2, "Journal de passage inconnu")
    carnets.require(passage["status"] in PUBLISHABLE and edition["articles"], "Aucune fiche à proposer")
    carnets.require(passage["edition_sha256"] == carnets.digest(edition), "Édition modifiée après vérification")
    kept = {i["article_id"] for i in passage["items"] if i["status"] == "retenue"}
    carnets.require(kept == {a["id"] for a in edition["articles"]}, "Fiches différentes des décisions du passage")
    return passage, edition


def publish(folder: Path) -> int:
    """Écrit pr.md à côté du journal, puis ajoute les fiches à content/data.json sous verrou.

    Tout ce qui peut échouer passe avant l'écriture du catalogue : un échec le laisse intact,
    et relancer la commande suffit.
    """
    passage, edition = load_run(folder)
    body = pr_body(passage, edition)
    carnets.privacy(body)
    (folder / "pr.md").write_text(body, encoding="utf-8")
    with carnets.integration_lock():
        current, catalog = carnets.checked_content()
        profile = carnets.read(carnets.ROOT / "editorial/profile.json")
        today = datetime.now(ZoneInfo(profile["timezone"])).date()
        return carnets.integrate(edition, current, catalog, profile, today)


# --- Corps de la PR ---------------------------------------------------------------------------

def pr_body(passage: dict, edition: dict) -> str:
    articles = edition["articles"]
    parts = [f"## Édition du {passage['date']} · {len(articles)} fiche(s) à relire", partial(passage),
             "Proposée par l'agent de veille. **Fusionner cette PR publie les fiches** : Vercel redéploie le site.",
             articles_table(articles), CHECKLIST, *[details(a, item(passage, a["id"])) for a in articles],
             rejected(passage), run_table(passage)]
    return "\n\n".join(p for p in parts if p) + "\n"


CHECKLIST = """### Avant de fusionner
- [ ] J'ai ouvert chaque source : chiffres, périmètre et dates sont fidèles.
- [ ] Les expériences proposées sont distinguées des résultats de la source.
- [ ] Aucune information personnelle ou interne."""


def item(passage: dict, article_id: str) -> dict:
    """Le journal de la fiche retenue : un brouillon écarté plus tôt a pu porter le même identifiant."""
    return next(i for i in passage["items"] if i["article_id"] == article_id and i["status"] == "retenue")


def cell(text) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def articles_table(articles: list[dict]) -> str:
    rows = [f"| [{cell(a['title'])}]({a['url']}) | {cell(a['source'])} | {a['date'] or 'sans date'} | {a['kind']} |"
            for a in articles]
    return "\n".join(["| Fiche | Source | Date | Type |", "| --- | --- | --- | --- |", *rows])


def details(article: dict, row: dict) -> str:
    proofs = [f"- {cell(e['claim'])}\n  > {cell(e['excerpt'])}" for e in row["evidence"]]
    review = row.get("review") or {}
    verdicts = [f"- {MARKS[v['ok']]} **{name}** : {v['reason']}" for name, v in review.items()
                if isinstance(v, dict)]
    critic = next((s.get("response_model") or s.get("model") for s in row["steps"] if s["step"] == "critique"), "?")
    return "\n".join([f"<details><summary>{cell(article['title'])} : preuves et critique</summary>\n",
                      "**Extraits retrouvés tels quels dans la source**", *proofs,
                      f"\n**Critique** ({critic})", *verdicts, "\n</details>"])


def partial(passage: dict) -> str:
    failed = sum(i["status"] == "echec" for i in passage["items"])
    if passage["status"] == "budget":
        return "> ⚠️ **Passage arrêté par le budget** : les fiches ci-dessous sont complètes, d'autres n'ont pas été traitées."
    if failed:
        return f"> ⚠️ **Succès partiel** : {failed} fiche(s) en échec technique, détaillées dans « Écartées » et dans le journal."
    return ""


def rejected(passage: dict) -> str:
    rows = [f"- {cell(i['title'])} : {cell(' '.join(i['reasons']))}" for i in passage["items"]
            if i["status"] != "retenue"]
    return "\n".join([f"### Écartées ({len(rows)})", *rows]) if rows else ""


def run_table(passage: dict) -> str:
    usage = passage["usage"]
    cost = f"{usage['cost_usd']:.4f} $" if usage["cost_usd"] is not None else "inconnu"
    lines = ["### Passage", "| Rôle | Modèle | Tokens entrée / sortie | Coût |", "| --- | --- | --- | --- |"]
    for role, steps in steps_by_role(passage).items():
        tokens_in = sum(s["usage"]["input_tokens"] for s in steps if s["usage"])
        tokens_out = sum(s["usage"]["output_tokens"] for s in steps if s["usage"])
        costs = [s["usage"]["cost_usd"] for s in steps if s["usage"] and s["usage"]["cost_usd"] is not None]
        lines.append(f"| {role} | {passage['models'][role]} | {tokens_in} / {tokens_out} | {sum(costs):.4f} $ |")
    lines.append(f"\nStatut `{passage['status']}` · durée {passage['seconds']} s · coût total {cost} · "
                 f"critique indépendante : {'oui' if passage['independent_critic'] else 'non'} · "
                 f"trace `{passage['trace_id']}`")
    if url := run_url():
        lines.append(f"Journal complet et traces : artefact `passage-{passage['id']}` de [ce passage]({url}).")
    return "\n".join(lines)


ROLE_OF_STEP = {"collecte": "collecteur", "redaction": "redacteur", "critique": "critique"}


def steps_by_role(passage: dict) -> dict[str, list[dict]]:
    steps = passage["steps"] + [s for i in passage["items"] for s in i["steps"]]
    grouped = {role: [] for role in ROLE_OF_STEP.values()}
    for step in steps:
        if step["step"] in ROLE_OF_STEP:
            grouped[ROLE_OF_STEP[step["step"]]].append(step)
    return grouped


def run_url() -> str | None:
    keys = ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID")
    if all(os.environ.get(k) for k in keys):
        return "{}/{}/actions/runs/{}".format(*(os.environ[k] for k in keys))
    return None
