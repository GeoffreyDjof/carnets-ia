# Les Carnets IA

Les Carnets IA est un journal de veille sur l’intelligence artificielle que vous pouvez lire ou adapter à vos propres sujets. Chaque fiche part d’une source primaire, explique une idée en français, en précise les limites et propose une expérience à tenter. Un agent prépare les nouvelles éditions pour que vous puissiez les relire avant publication.

[**Conception de l’agent**](docs/conception.md) · [**Voir un passage réel**](docs/conception.md#un-passage-réel)

**Quel parcours choisir ?** Le code de ce dépôt sert d’exemple. Je l’ai éprouvé et il fonctionne, mais avec un modèle hébergé chaque passage est facturé à l’usage, ce qui revient assez cher pour une veille. Un [modèle local](#sans-facturation-avec-un-modèle-local) supprime cette facture, au prix de la vitesse et de la fiabilité. Pour la vôtre, je recommande le [parcours sans code](docs/tache-planifiee.md) : une tâche planifiée dans ChatGPT, sans dépôt ni clé d’API.

## Lire le journal en local

Depuis la racine du dépôt, avec Python 3.11 ou plus récent, lancez ces deux commandes. La lecture fonctionne sans clé API ni dépendance à installer.

```sh
python3 carnets.py build
python3 -m http.server 8000 --bind 127.0.0.1 --directory dist
```

Ouvrez [le journal dans votre navigateur](http://127.0.0.1:8000). Vous pouvez explorer les fiches par parcours, les garder en favoris et prendre des notes. Votre carnet de lecture reste dans ce navigateur.

## Comment une édition se prépare

1. Le **collecteur** recherche des sources sur le Web. Le code ouvre les pages et compare leurs titres et leurs dates aux informations proposées.
2. Le **rédacteur** prépare chaque fiche. Le code vérifie que les extraits cités figurent dans la source, puis le **critique** relit la fiche et peut la rejeter.
3. Si des fiches sont retenues, GitHub Actions ouvre une **pull request** avec les sources et les motifs du critique. Vous relisez les fiches avant de les intégrer au journal.

Les choix techniques, le coût mesuré d’un passage réel et les limites sont détaillés dans la page [Conception](docs/conception.md).

Le site est statique. Si vous reliez le dépôt à Vercel, chaque fusion sur `main` reconstruit le journal et publie le contenu de `dist/`. [Configuration Vercel](vercel.json)

## Lancer votre propre veille

1. Créez votre copie du dépôt sur GitHub avec `main` comme branche par défaut et activez GitHub Actions. Choisissez le thème, les sources souhaitées et le nombre de fiches dans le [profil éditorial](editorial/profile.json).
2. Dans **Settings → Secrets and variables → Actions**, ajoutez la clé de votre fournisseur aux **secrets** (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY` ou `OPENROUTER_API_KEY`). Dans les **variables**, renseignez `VEILLE_MODEL` au format `fournisseur:modèle`. Choisissez un modèle compatible avec la recherche web. [Exemple de configuration](.env.example)
3. Dans **Settings → Actions → General → Workflow permissions**, cochez **Allow GitHub Actions to create and approve pull requests**.
4. Dans **Actions → Veille quotidienne → Run workflow**, lancez un premier passage sur `main`. Les appels au fournisseur sont payants. Consultez le résultat du passage et, si une édition est proposée, relisez sa pull request.

Pour automatiser la suite, ajoutez la variable `VEILLE_ACTIVE=true`. Elle active la veille quotidienne et l’évaluation hebdomadaire.

### Sans facturation, avec un modèle local

L’agent fonctionne aussi avec un modèle servi sur votre machine par [Ollama](https://ollama.com). Aucune clé d’API n’est nécessaire, et le collecteur cherche alors sur DuckDuckGo.

```sh
OLLAMA_CONTEXT_LENGTH=32768 ollama serve   # dans un premier terminal
ollama pull qwen3:14b                      # puis dans un second
python3 -m venv .venv && . .venv/bin/activate
pip install --require-hashes -r requirements.txt
VEILLE_MODEL=ollama:qwen3:14b VEILLE_BUDGET_SECONDES=3600 python -m agent run
```

Choisissez un modèle qui sait appeler des outils. Sans GPU, Ollama limite le contexte à 4 096 tokens par défaut et tronquerait les pages, d’où `OLLAMA_CONTEXT_LENGTH`. Le passage écrit son journal et l’édition proposée dans `drafts/veille/<date>/`. Après relecture, `python -m agent publish drafts/veille/<date>` intègre les fiches au journal. Un petit modèle est plus lent et se trompe plus souvent : les contrôles du code et le critique écartent alors davantage de fiches.

## Licences

- **Code** — [MIT](LICENSE).
- **Fiches et parcours** — [CC BY 4.0](content/LICENSE.md). Pour les réutiliser, créditez GeoffreyDjof, indiquez la licence et signalez vos modifications. Les titres et extraits cités restent soumis aux droits de leurs éditeurs.
- **Polices Alegreya et Alegreya Sans** — [SIL Open Font License 1.1](site/fonts/OFL.txt).
