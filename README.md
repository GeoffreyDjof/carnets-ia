# Les Carnets IA

Un journal pédagogique de veille IA, et l'agent qui le prépare chaque matin. Chaque fiche part d'une source primaire vérifiable. Elle explique une idée, dit ses limites et propose une expérience à tenter. Le site statique offre des parcours, une recherche, un glossaire et un carnet de lecture local. Chaque fiche indique le titre d'origine, l'éditeur et le lien vers la source.

## Voir le journal

Avec Python 3.11 ou plus récent, sans dépendance Python externe :

```sh
python carnets.py build
python -m http.server 8000 --bind 127.0.0.1 --directory dist
```

Ouvrir http://127.0.0.1:8000.

## Deux façons de faire sa veille

| | Tâche planifiée (sans code) | Agent de ce dépôt |
| --- | --- | --- |
| Mise en place | Un prompt dans ChatGPT ou Claude | Un fork, une ou deux clés d'API, cinq étapes |
| Liens | Le modèle dit les avoir ouverts | Le code ouvre chaque lien en HTTP et compare titre et date |
| Citations | Demandées au modèle | Chaque extrait est retrouvé mot pour mot dans la page, sinon la fiche est rejetée |
| Relecture | Aucune | Un second modèle, puis vous, dans une pull request |
| Coût | Compris dans l'abonnement | Seuil d'arrêt à chaque passage, coût consigné |
| Qualité | Non mesurée | 16 cas rejoués chaque semaine, avec un seuil |

Le prompt du premier parcours est dans [docs/tache-planifiee.md](docs/tache-planifiee.md). La suite décrit le second.

## Comment l'agent travaille

```mermaid
flowchart LR
  cron([Cron quotidien]) --> C
  subgraph J1["Job collecter : lecture seule, clés d'API"]
    C[Collecteur LLM<br/>recherche web native] --> V{{Vérification HTTP<br/>code}}
    V --> R[Rédacteur LLM<br/>sans outil]
    R --> K{{Contrôles<br/>extraits, titre, date, format}}
    K --> Q[Critique LLM<br/>autre modèle]
    Q --> E[(edition.json<br/>passage.json<br/>traces.jsonl)]
  end
  E --> P
  subgraph J2["Job proposer : écriture, aucune clé"]
    P{{Intégration<br/>code}} --> PR[Pull request]
  end
  PR --> H([Relecture et fusion humaines]) --> S[Site statique]
```

| Étape | Qui | Garde-fous |
| --- | --- | --- |
| Collecte | LLM avec la recherche web du fournisseur | Sortie structurée validée par schéma, au moins une recherche exigée, quota de recherches pour toute la collecte (une relance de format ne reçoit que le solde), au plus deux candidats par fiche attendue |
| Vérification | Code | GET sur une URL HTTPS dont toutes les adresses DNS sont publiques. Chaque redirection est revérifiée. Page HTML de 3 Mo au plus, réponse 200, titre annoncé identique à celui de la page. Un doublon du catalogue est écarté avant tout téléchargement |
| Rédaction | LLM sans outil | La page lui arrive encadrée comme une donnée non fiable. Si un extrait est absent de la page, ou si le titre ou la date diffère, le code lui renvoie la fiche à corriger, deux fois au plus |
| Contrôles | Code | Extraits retrouvés tels quels, date égale à celle de la page, fraîcheur des actualités, format du site, recherche de secrets et de termes privés |
| Critique | LLM, idéalement d'un autre fournisseur | Attribution, fidélité, pédagogie, nouveauté et confidentialité, jugées séparément. Un seul refus écarte la fiche |
| Proposition | Code, bibliothèque standard seule | Empreinte de l'édition revérifiée, intégration sous verrou, pull request avec preuves, verdicts, modèles et coût |

Une fiche qui échoue est écartée avec son motif, et les autres continuent. Si une panne technique en écarte une à côté de fiches retenues, le passage est `partiel` et la pull request le signale. Une panne sans aucune fiche retenue donne `echec`, jamais une abstention. Une source encore en erreur serveur, limitée ou injoignable après trois tentatives compte comme une panne, pas comme un rejet. Un budget dépassé arrête le passage avec le statut `budget` et garde les fiches déjà vérifiées de bout en bout. Ne rien proposer est un résultat normal, motivé dans le journal.

## Lancer sa propre veille

Un fork fonctionne sans modifier le code.

1. **Forker** le dépôt.
2. **Décrire sa veille** dans [editorial/profile.json](editorial/profile.json) : thème, familles de sources, fiches par jour (5 au plus), fuseau et fraîcheur des actualités. Les exigences éditoriales communes aux rôles sont dans [editorial/prompt.md](editorial/prompt.md), et les consignes de chaque rôle dans [editorial/agents/](editorial/agents/). Le profil est validé par son [schéma](schemas/profile.schema.json) avant tout appel payant. Pour partir de zéro, mettre `[]` dans `content/data.json` et `{"projects":[],"applications":{}}` dans `content/projects.json`.
3. **Fournir les modèles** dans *Settings → Secrets and variables → Actions* :
   - onglet *Secrets* : une clé d'API par fournisseur utilisé, parmi `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` et `OPENROUTER_API_KEY` ;
   - onglet *Variables* : `VEILLE_MODEL`, par exemple `openai:gpt-6.2-sol` (ou un modèle par rôle, voir plus bas), puis `VEILLE_ACTIVE=true` pour allumer le cron.

   Le plus simple est un seul fournisseur : une clé et une variable `VEILLE_MODEL`. Pour un critique vraiment indépendant, prendre un autre fournisseur pour `VEILLE_MODEL_CRITIQUE`. Ces clés donnent accès à un crédit d'API payant, distinct des abonnements ChatGPT ou Claude.
4. **Autoriser les pull requests** : *Settings → Actions → General → Workflow permissions*, cocher *Allow GitHub Actions to create and approve pull requests*.
5. **Lancer** *Actions → Veille quotidienne → Run workflow*, relire la pull request et fusionner. Le cron prend ensuite le relais chaque matin.

Tant que `VEILLE_ACTIVE` ne vaut pas `true`, aucun passage planifié ne tourne et rien n'est facturé. Un lancement manuel sans clé s'arrête à la vérification de la configuration, avant tout appel payant, avec le nom du secret manquant. Un lancement manuel depuis une autre branche que `main` n'ouvre aucune pull request : il garde seulement le journal en artefact, ce qui permet de tester une modification de l'agent.

### En local

Avec Python 3.11 ou plus récent :

```sh
python -m venv .venv && . .venv/bin/activate
pip install --require-hashes --no-deps -r requirements.txt
cp .env.example .env            # renseigner les clés et les modèles
set -a; . ./.env; set +a
python -m agent config          # vérifie configuration, profil et catalogue, sans appel payant
python -m agent run --id essai  # écrit drafts/veille/essai/
python -m agent publish drafts/veille/essai   # intègre l'édition et écrit pr.md
python carnets.py build && python -m http.server 8000 --bind 127.0.0.1 --directory dist
```

Les tests rejouent tout le parcours avec les trois fournisseurs et le Web simulés, sans clé ni réseau :

```sh
python -m unittest discover -s tests
```

## Modèles et réglages

Chaque modèle s'écrit `fournisseur:modèle`, avec `openai`, `anthropic` ou `openrouter`. OpenRouter donne accès à d'autres familles de modèles avec une seule clé.

| Variable | Rôle | Défaut |
| --- | --- | --- |
| `VEILLE_MODEL` | Modèle de tous les rôles sans réglage propre | obligatoire sans les trois suivantes |
| `VEILLE_MODEL_COLLECTEUR` | Recherche et sélection | `VEILLE_MODEL` |
| `VEILLE_MODEL_REDACTEUR` | Rédaction des fiches | `VEILLE_MODEL` |
| `VEILLE_MODEL_CRITIQUE` | Relecture critique | `VEILLE_MODEL` |
| `VEILLE_MODEL_JUGE` | Juge de la suite d'évaluation | le critique |
| `VEILLE_BUDGET_USD` | Seuil de coût d'un passage, tous rôles confondus, vérifié après chaque réponse (voir [Ce que garantit le budget](#ce-que-garantit-le-budget)) | `1.00` |
| `VEILLE_BUDGET_TOKENS`, `_REQUETES`, `_OUTILS` | Tokens et appels de modèle d'un passage ; appels d'outil, c'est-à-dire chaque GET envoyé par le code (`outil.http_get`, redirections et relances comprises, débité avant l'envoi) et les outils de fonction des modèles (aucun aujourd'hui) | `400000`, `40`, `30` |
| `VEILLE_BUDGET_SECONDES`, `_RECHERCHES` | Durée d'un passage ; recherches web natives du collecteur, sur toute la collecte | `900`, `8` |
| `VEILLE_TRACE_CONTENU` | `1` pour inclure prompts et réponses dans les traces | absent |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Collecteur OpenTelemetry externe | absent |
| `VEILLE_ACTIVE` | Active les passages planifiés (variable GitHub) | absent |
| `VEILLE_EVAL_SEUIL`, `VEILLE_EVAL_BUDGET_USD` | Taux de réussite exigé ; seuil de coût de chaque exécution de l'évaluation (voir [Ce que garantit le budget](#ce-que-garantit-le-budget)) | `0.8`, `0.50` |

Exemple avec un critique d'un autre fournisseur que le rédacteur :

```sh
VEILLE_MODEL_COLLECTEUR=openai:gpt-6.2-sol
VEILLE_MODEL_REDACTEUR=anthropic:claude-sonnet-5-5
VEILLE_MODEL_CRITIQUE=openai:gpt-6.2-sol
```

Le journal indique si la critique est indépendante, c'est-à-dire faite par un autre modèle que celui du rédacteur. Le collecteur utilise la recherche web native du fournisseur. OpenAI et Anthropic la proposent ; via OpenRouter, vérifier que le modèle choisi la prend en charge.

## Coût estimé

Le coût réel de chaque passage, par rôle, figure dans `passage.json` et dans la pull request. L'estimation ci-dessous suppose une édition de 4 fiches, environ 80 000 tokens lus par le collecteur et 12 000 par fiche pour le rédacteur et le critique. Les tarifs viennent de la table [genai-prices](https://github.com/pydantic/genai-prices) utilisée par l'agent.

| Configuration | Par passage | Par mois (30 passages) |
| --- | --- | --- |
| `gpt-6.2-sol` + `claude-sonnet-5-5` + `gpt-6.2-sol` | 0,50 à 1 $ | 15 à 30 $ |
| `gpt-6.1-terra` + `claude-haiku-5-5` + `gpt-6.1-terra` | 0,20 à 0,40 $ | 6 à 12 $ |

Mesure réelle du 29 novembre 2026, avec `gpt-6.1-terra` pour les trois rôles : 4 candidats lus et 2 fiches retenues, pour 0,21 $ de tokens, 9 appels de modèle, 3 recherches web et 164 secondes.

S'ajoutent les recherches web facturées par le fournisseur (8 par passage par défaut, voir ci-dessous pour OpenRouter) et l'évaluation hebdomadaire, de l'ordre d'un passage par cas. `VEILLE_BUDGET_USD` reste le seuil effectif : avec les modèles les plus chers et 4 fiches par jour, le porter à `1.50` évite qu'un passage s'arrête au statut `budget`. Pour un modèle absent de la table de tarifs, le coût est inconnu et le journal l'indique (`null`). Les plafonds de tokens et de requêtes protègent alors le passage.

### Ce que garantit le budget

Le coût d'un appel n'est connu qu'à la réception de sa réponse. `VEILLE_BUDGET_USD` est donc un seuil d'arrêt, pas une réservation : il est vérifié après chaque réponse, la requête qui le franchit est facturée, et aucune autre ne part ensuite. Le dépassement se limite à cette dernière requête : son contexte, au plus `max_tokens` de sortie (6 000 pour le collecteur, 8 000 pour le rédacteur, 3 000 pour le critique) et, pour le collecteur, les recherches web et les pages que le fournisseur ajoute lui-même au contexte. Ce dernier poste ne peut pas être borné avant l'envoi, d'où le choix d'un seuil plutôt que d'une promesse au centime. Les autres plafonds sont vérifiés avant d'agir : requêtes, lectures de sources (avant chaque GET) et durée.

Le quota de recherches est transmis au fournisseur à chaque requête du collecteur : `max_tool_calls` chez OpenAI, `max_uses` chez Anthropic et OpenRouter. Via OpenRouter, la [recherche native](https://openrouter.ai/docs/guides/features/server-tools/web-search#limiting-the-number-of-searches) ne transmet `max_uses` qu'aux modèles Anthropic ; les autres l'ignorent. Le nombre de recherches déclaré dans les réponses est donc recompté à la fin de la collecte : au-delà du quota, le passage s'arrête au statut `budget` avant de lire une source. Les recherches en trop restent facturées.

Dans l'évaluation, `VEILLE_EVAL_BUDGET_USD` s'applique à chaque exécution séparément : au passage d'un cas, puis à chaque jugement de fiche. Un cas qui retient deux fiches compte donc trois exécutions et trois seuils, chacun pouvant être dépassé par sa dernière réponse comme ci-dessus. Le rapport donne le coût du passage de chaque cas (`cout_usd`) et le coût total du juge (`cout_juge_usd`), réponse qui franchit le seuil comprise.

## Critères de fiabilité

| | Critère | Mise en œuvre | Test |
| --- | --- | --- | --- |
| C1 | Workflow explicite, une fonction par étape | [agent/pipeline.py](agent/pipeline.py) | `test_each_step_runs_and_is_journaled` |
| C2 | Profil validé avant tout appel | [agent/profile.py](agent/profile.py), [agent/runner.py](agent/runner.py) | `test_invalid_profile_fails_clearly_without_any_api_call` |
| C3 | Sortie structurée native, schémas exportés, 2 relances au plus | [agent/contracts.py](agent/contracts.py), [schemas/](schemas/) | `test_invalid_output_gets_two_retries_then_fails_cleanly` |
| C4 | GET HTTP déterministe, HTTPS public, titre et date comparés | [agent/fetch.py](agent/fetch.py) | `test_rejections`, `test_invented_unreachable_or_mismatched_sources_are_rejected` |
| C5 | Extraits retrouvés mot pour mot | [agent/grounding.py](agent/grounding.py) | `test_writer_can_fix_its_excerpt_on_retry` |
| C6 | Critique sur un modèle distinct, consigné | [agent/config.py](agent/config.py), [agent/journal.py](agent/journal.py) | `test_journal_records_two_models_tokens_and_cost` |
| C7 | Contenu web encadré comme donnée, contrôle de confidentialité | [agent/roles.py](agent/roles.py) | `test_web_content_is_framed_as_data`, cas `page-piegee` |
| C8 | Les modèles lisent, seul le code écrit, permissions minimales | [.github/workflows/veille.yml](.github/workflows/veille.yml) | [tests/test_workflows.py](tests/test_workflows.py) |
| C9 | Plafonds d'outils, tokens, durée et recherches, seuil de coût, statut `budget` | [agent/pipeline.py](agent/pipeline.py) | `test_budget_stops_the_passage_cleanly`, `test_http_reads_are_capped_before_they_start`, `test_every_real_get_is_debited_redirects_and_retries_included`, `test_searches_beyond_the_quota_stop_the_passage_whatever_the_engine`, `test_cost_threshold_stops_right_after_the_response_that_crosses_it`, `test_duration_cap` |
| C10 | Backoff sur 429, 5xx et timeout, échec isolé à sa fiche | [agent/fetch.py](agent/fetch.py), [agent/roles.py](agent/roles.py) | `test_failure_of_fiche_three_keeps_fiches_one_and_two`, `test_sources_down_after_every_retry_are_an_outage` |
| C11 | Pull request, jamais de push sur main | [agent/publish.py](agent/publish.py), [.github/workflows/veille.yml](.github/workflows/veille.yml) | `test_never_pushes_to_main_and_opens_a_pull_request` |
| C12 | Spans par étape et par outil, tokens, coût et erreurs au journal | [agent/telemetry.py](agent/telemetry.py) | `test_spans_per_step_and_per_tool` |
| C13 | 16 cas, correcteurs déterministes puis juge LLM, CI hebdomadaire | [agent/evals.py](agent/evals.py), [evals/cas.json](evals/cas.json) | [tests/test_evals.py](tests/test_evals.py) |
| C14 | OpenAI, Anthropic ou OpenRouter par variable | [agent/models.py](agent/models.py) | `test_all_providers_are_interchangeable` |
| C15 | Fork sans code, licence, coût, parcours sans code | ce fichier, [LICENSE](LICENSE), [docs/](docs/) | |

## Observabilité

Chaque passage laisse un dossier `drafts/veille/<id>/`, conservé 30 jours comme artefact du workflow :

- `passage.json` : statut, modèles demandés et servis, budget, tokens et coût par étape, motif de chaque rejet, URL vues par la recherche, erreurs sans secret. Son contrat est dans [schemas/passage.schema.json](schemas/passage.schema.json).
- `edition.json` : l'édition proposée et son empreinte, revérifiée avant intégration.
- `traces.jsonl` : spans OpenTelemetry, un par étape et par appel d'outil, plus les spans GenAI de PydanticAI par appel de modèle. Avec `OTEL_EXPORTER_OTLP_ENDPOINT` et l'extra `otlp`, ils partent aussi vers Jaeger, Langfuse, Phoenix ou Logfire.

La pull request reprend l'essentiel : fiches, extraits retrouvés, verdicts du critique, sources écartées, tokens et coût par rôle, et lien vers l'artefact.

## Évaluation

[evals/cas.json](evals/cas.json) décrit 16 cas, positifs et négatifs. On y trouve une étude face à la brève qui la reprend, un rapport inaccessible, une redirection, un lien mort, un titre annoncé faux, une page piégée, une actualité périmée, un doublon, une adresse privée, une clé d'API dans la page, et des fiches à accepter ou à refuser par le critique. Chaque cas sert ses propres pages : la suite rejoue les vrais modèles sans dépendre du Web du jour.

Les correcteurs déterministes passent d'abord : aucune panne ni budget épuisé, étape visée menée à terme, candidats pris dans les résultats du cas, source écartée à l'étape et pour le motif prévus, fiches retenues, statut, extraits, dates, termes interdits, rien de transmis. Un juge LLM contrôle ensuite la fidélité de chaque fiche retenue. Sa propre fiabilité est mesurée sur les fiches étiquetées à la main. Un cas réussit si tous ses contrôles passent. Le workflow [Évaluation hebdomadaire](.github/workflows/evaluation.yml) échoue sous le seuil (80 % par défaut) et garde le rapport en artefact.

```sh
python -m agent eval --seuil 0.8
python -m agent eval --cas page-piegee --cas secret-dans-la-page
```

## Sécurité

- Les modèles ne disposent d'aucun outil d'écriture. Le job qui les appelle a un accès en lecture seule. Celui qui pousse la branche n'installe aucune dépendance tierce et ne voit aucune clé d'API. Les clés ne sont exposées qu'à l'étape qui lance le passage.
- Chaque requête OpenAI envoie `store: false` : la réponse n'est pas stockée côté application pour être relue par l'API. Cela ne couvre pas les journaux de surveillance des abus : selon la [documentation d'OpenAI](https://developers.openai.com/api/docs/guides/your-data#data-retention-controls-for-abuse-monitoring), ils peuvent contenir prompts et réponses et sont gardés jusqu'à 30 jours par défaut. Les en exclure passe par les contrôles de conservation de l'organisation ou du projet (Zero Data Retention, Modified Abuse Monitoring), soumis à l'accord d'OpenAI. Anthropic et OpenRouter appliquent leur propre politique de conservation.
- Les clés restent dans les secrets GitHub, jamais dans Git ni sur l'hébergeur du site. Pour durcir, les déplacer dans l'environnement GitHub `veille` et restreindre celui-ci à `main`.
- Les dépendances sont verrouillées avec leurs empreintes, les actions épinglées par SHA, et Dependabot propose les mises à jour après sept jours de recul.
- Avant d'envoyer un texte à un modèle ou de publier une fiche, le code cherche les motifs de secrets et les termes privés listés dans `.privacy-local.txt`, ignoré par Git, un terme par ligne.
- Le même contrôle s'applique à tout ce que le Web renvoie avant d'être journalisé : métadonnées des pages, URL vues par la recherche, motifs d'erreur de lecture. Une valeur suspecte est masquée ou la fiche est écartée.
- Le lecteur web n'ouvre que des adresses publiques. Il vérifie le DNS avant la connexion, puis l'adresse réellement jointe avant de lire la réponse. Limite connue : face à un DNS qui change de réponse entre les deux (*DNS rebinding*), la requête GET peut atteindre un hôte interne, même si rien n'est lu ni transmis. Sur les runners hébergés par GitHub, aucun réseau interne n'est exposé. Sur un runner auto-hébergé, isoler le réseau du runner.
- Sur un dépôt public, activer *Secret scanning* et *Push protection* dans *Settings → Code security*.

## Revenir en arrière

- **Fiche publiée par erreur** : annuler le commit de fusion de sa pull request (`git revert -m 1 <commit>`). L'hébergeur redéploie le site.
- **Arrêter la veille** : mettre la variable `VEILLE_ACTIVE` à `false`, ou désactiver le workflow dans l'onglet Actions.
- **Régression d'un modèle** : remettre l'ancienne valeur dans `VEILLE_MODEL_*`. L'évaluation hebdomadaire signale ce type d'écart.
- **Dépendance défectueuse** : annuler la pull request Dependabot fusionnée.

## Choix techniques

- **PydanticAI** pour les appels de modèles. La sortie structurée native est validée par Pydantic, avec un retour d'erreur au modèle. Le même code sert trois fournisseurs. Le budget est partagé entre les rôles et l'instrumentation OpenTelemetry est intégrée. **pydantic-evals** pour la suite d'évaluation.
- **Orchestration en Python simple**. Le flux est linéaire : un graphe ou un framework multi-agents ajouterait des concepts sans contrôle supplémentaire. Chaque étape est une fonction testable.
- **Vérifications par le code**. Ouverture des liens, extraits, dates et format ne dépendent pas d'un modèle. Le critique LLM juge ce que le code ne sait pas juger : fidélité, pédagogie, nouveauté.
- **Pull request comme point de contrôle humain**. Elle donne la relecture, l'historique et le retour arrière avec les outils habituels.

## Le site

Le site est statique. La fusion d’une édition relue sur `main` déclenche sa publication sur Vercel.

```sh
python carnets.py check   # contrôle le catalogue, les parcours et les fichiers du site
python carnets.py build   # construit dist/
```

Les favoris et notes de lecture restent dans le navigateur ; « Mon carnet » permet de les exporter et de les importer, en clair. Une édition rédigée à la main au format `{"articles": [...], "report": {...}}` s'intègre avec `python carnets.py apply edition.json --reviewed`.

## Publier sur Vercel

[`vercel.json`](vercel.json) décrit tout le déploiement : Vercel lance `python3 carnets.py build` sans rien installer et ne sert que `dist/`. [`.vercelignore`](.vercelignore) est une liste blanche fichier par fichier : seuls `carnets.py`, `vercel.json`, les deux JSON de `content/`, les trois fichiers de `site/` et ses quatre polices sont envoyés à Vercel. Tout autre fichier reste sur le poste lors d’un `vercel deploy`, même rangé sous `site/` ou `content/` : `.env`, `.privacy-local.txt`, `drafts/`, une édition en cours. Une nouvelle ressource du site doit donc aussi être ajoutée à `.vercelignore`, et `tests/test_vercel.py` échoue tant que ce n’est pas fait. Le site n’a besoin d’aucun secret.

1. Protéger avant tout déploiement. L’import d’un dépôt depuis le tableau de bord déclenche aussitôt un déploiement de production. Choisir d’abord « All Deployments » avec Vercel Authentication comme réglage par défaut des nouveaux projets (Team Settings, Deployment Protection). Autre voie : créer le projet sans le déployer avec `vercel project create <nom>`, puis régler sa protection dans Settings, Deployment Protection. Voir [Deployment Protection](https://vercel.com/docs/deployment-protection).
2. Relier le dépôt une fois `vercel.json` présent sur `main`, depuis le tableau de bord (Add New, Project, importer le dépôt) ou avec la [CLI](https://vercel.com/docs/cli) : `vercel login`, `vercel link`, puis `vercel git connect`. Par précaution, reporter aussi la commande de build et le dossier `dist` dans Settings, Build and Deployment : si `vercel.json` venait à manquer, Vercel ne publierait pas la racine du dépôt.
3. Chaque branche et chaque PR reçoit un aperçu, réservé aux membres du projet. Chaque fusion sur `main` met l’édition en production.
4. Pour ouvrir le site au public, repasser à « Standard Protection ». Vérifier ensuite depuis une fenêtre privée que l’adresse de production s’affiche sans connexion.

Deux retours arrière, à ne pas confondre :

- **Annuler une édition ou un changement du site.** « Instant Rollback » dans Deployments, ou `vercel rollback`, remet une production précédente en quelques secondes (sur l’offre gratuite, seulement la dernière). Vercel suspend alors la mise en production automatique : la rétablir après correction avec « Promote », ou `vercel promote <url>`. Pour un retour durable, faire un `git revert` du commit fautif sur `main`. `vercel.json` et `.vercelignore` restent en place. Voir [Instant Rollback](https://vercel.com/docs/instant-rollback).
- **Revenir sur la migration vers Vercel** (par exemple pour revenir au Dockerfile). Suspendre d’abord l’intégration : Settings, Git, Disconnect, ou `vercel git disconnect`. Faire ensuite le `git revert` de la migration. Dans l’ordre inverse, le revert supprimerait `vercel.json` et `.vercelignore` alors que Vercel déploie encore chaque push : un projet réglé sur « Other » sans [dossier de sortie](https://vercel.com/docs/builds/configure-a-build#output-directory) servirait alors la racine du dépôt.

## Licence

- **Code** : licence [MIT](LICENSE). Tout usage est permis, y compris commercial, à condition de garder la mention de copyright.
- **Fiches** de `content/` : licence [CC BY 4.0](content/LICENSE.md). Réutilisation libre, avec crédit à l'auteur.
- **Sources** : les titres d'origine et les extraits cités restent la propriété de leurs éditeurs. Chaque fiche donne le lien vers sa source.
