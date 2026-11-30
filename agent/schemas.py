"""Export des contrats JSON (critère C3) : profil, sorties des trois rôles et journal de passage."""
import json

import carnets

from .contracts import SCHEMAS
from .journal import Passage
from .profile import Profile

FOLDER = carnets.ROOT / "schemas"


def documents() -> dict[str, dict]:
    models = {"profile": Profile, "passage": Passage, **SCHEMAS}
    return {f"{name}.schema.json": model.model_json_schema(by_alias=True) for name, model in models.items()}


def export(check: bool = False) -> list[str]:
    """Écrit les schémas, ou liste ceux qui diffèrent du code quand `check` est vrai."""
    stale = []
    for name, schema in documents().items():
        path = FOLDER / name
        text = json.dumps(schema, ensure_ascii=False, indent=2) + "\n"
        if check:
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                stale.append(name)
        else:
            FOLDER.mkdir(exist_ok=True)
            path.write_text(text, encoding="utf-8")
    return stale
