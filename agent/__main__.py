"""Ligne de commande de l'agent de veille.

python -m agent config            vérifie configuration, profil et catalogue, sans appel réseau
python -m agent run [--id ID]     lance un passage et écrit drafts/veille/ID/
python -m agent publish DOSSIER   intègre l'édition vérifiée et écrit le corps de la PR
python -m agent schemas [--check] exporte (ou compare) les contrats JSON de schemas/
python -m agent eval [--seuil S]  rejoue la suite d'évaluation avec les vrais modèles
"""

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

EXIT_OK, EXIT_FAILED, EXIT_CONFIG = 0, 1, 2


def cmd_config(args) -> int:
    from .runner import preflight

    inputs = preflight(os.environ)
    print(
        json.dumps(
            {
                "modeles": {r: str(m) for r, m in inputs.settings.models.items()},
                "critique_independante": inputs.settings.independent_critic,
                "budget": inputs.settings.budget.model_dump(mode="json"),
                "theme": inputs.profile.theme,
                "fiches_max": inputs.profile.max_articles,
                "catalogue": len(inputs.catalog),
                "date": inputs.today.isoformat(),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return EXIT_OK


def cmd_run(args) -> int:
    from .runner import run

    passage, folder = asyncio.run(run(os.environ, args.id))
    kept = sum(i.status == "retenue" for i in passage.items)
    print(f"{passage.status} · {kept} fiche(s) · {folder / 'passage.json'}")
    if passage.error:
        print(f"Erreur : {passage.error}", file=sys.stderr)
    github_output({"statut": passage.status, "id": passage.id, "fiches": kept, "dossier": str(folder)})
    if passage.status in {"partiel", "budget"} and os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::warning title=Veille {passage.status}::Passage incomplet, voir passage.json")
    return EXIT_FAILED if passage.status == "echec" else EXIT_OK


def cmd_publish(args) -> int:
    from .publish import publish

    count = publish(args.dossier)
    print(f"{count} fiche(s) intégrée(s) dans content/data.json · corps de PR : {args.dossier / 'pr.md'}")
    return EXIT_OK


def cmd_schemas(args) -> int:
    from .schemas import export

    stale = export(check=args.check)
    for name in stale:
        print(f"Schéma à régénérer : schemas/{name} (python -m agent schemas)", file=sys.stderr)
    return EXIT_FAILED if stale else EXIT_OK


def cmd_eval(args) -> int:
    from .evals import main as evaluate

    return asyncio.run(evaluate(os.environ, args.seuil, args.cas))


def github_output(values: dict) -> None:
    if path := os.environ.get("GITHUB_OUTPUT"):
        with open(path, "a", encoding="utf-8") as handle:
            handle.writelines(f"{k}={v}\n" for k, v in values.items())


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="python -m agent", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = root.add_subparsers(dest="command", required=True)
    sub.add_parser("config").set_defaults(func=cmd_config)
    run = sub.add_parser("run")
    run.add_argument("--id", help="identifiant du passage (date du jour par défaut)")
    run.set_defaults(func=cmd_run)
    pub = sub.add_parser("publish")
    pub.add_argument("dossier", type=Path)
    pub.set_defaults(func=cmd_publish)
    schemas = sub.add_parser("schemas")
    schemas.add_argument("--check", action="store_true", help="échoue si un schéma n'est pas à jour")
    schemas.set_defaults(func=cmd_schemas)
    ev = sub.add_parser("eval")
    ev.add_argument("--seuil", type=float, default=0.8, help="taux de réussite minimal (0 à 1)")
    ev.add_argument("--cas", action="append", help="limiter à ce cas (répétable)")
    ev.set_defaults(func=cmd_eval)
    return root


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.func(args)
    except (ValueError, OSError) as error:  # configuration, contrat ou fichier : message clair, aucun coût
        print(f"Échec : {error}", file=sys.stderr)
        return EXIT_CONFIG


if __name__ == "__main__":
    sys.exit(main())
