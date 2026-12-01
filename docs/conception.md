# Conception de l’agent de veille

L’agent est un workflow borné : le code fixe l’ordre des étapes, et chaque modèle reçoit une tâche, un contrat de sortie et un budget. Les modèles cherchent, rédigent et relisent. Le code vérifie, compte et écrit.

```mermaid
flowchart LR
  P[Profil éditorial] --> C["Collecteur<br>LLM + recherche web"]
  C -- candidats --> V["Vérification<br>code : GET HTTP"]
  V -- page lue --> R["Rédacteur<br>LLM sans outil"]
  R -- fiche + extraits --> K["Contrôles<br>code : ancrage, format"]
  K --> Q["Critique<br>LLM sans outil"]
  Q -- fiches retenues --> E[edition.json]
  E --> PR[Pull request] --> H{Relecture humaine} -- fusion --> S[Site]
```

Chaque fiche écartée garde son motif et l’étape qui l’a rejetée dans `passage.json`.

## Choix

- **Le code vérifie ce que le modèle affirme.** Le code ouvre chaque URL proposée en HTTPS, sur un hôte public. Il revérifie l’adresse jointe après la résolution DNS et chaque redirection. Il compare ensuite le titre et la date annoncés à ceux de la page. Chaque extrait cité doit se retrouver mot pour mot dans le texte, à la typographie près. Une source inventée ou mal datée est rejetée sans appel à un modèle.
- **Sorties typées.** Chaque rôle répond selon un modèle Pydantic, en sortie structurée native quand le fournisseur la propose. Les schémas JSON sont exportés dans `schemas/` et la CI vérifie qu’ils sont à jour. Le rédacteur reçoit les écarts qu’il peut corriger (extrait introuvable, date) et dispose de deux relances.
- **Le contenu web est une donnée.** La page est transmise dans une balise `<document_web>` dont les fermetures sont neutralisées. Aucun rôle ne peut écrire de fichier. Un cas d’évaluation sert une page piégée et vérifie que rien de ce qu’elle impose ne passe dans la fiche.
- **Une relecture séparée.** Le critique relit la fiche face à la source et peut la rejeter. Avec un modèle différent de celui du rédacteur (`VEILLE_MODEL_CRITIQUE`), la relecture devient indépendante, ce que le journal indique.
- **Un budget commun à tout le passage** : coût, tokens, requêtes, lectures HTTP, durée et recherches web. PydanticAI contrôle le coût, les tokens et les requêtes après chaque réponse. Le code compte le reste. Un dépassement arrête le passage et garde les fiches déjà vérifiées (statut `budget`).
- **Une panne n’est pas une abstention.** Une fiche en erreur est isolée des autres. Les 429, 5xx et timeouts sont relancés avec backoff, selon une seule politique : les relances des SDK sont désactivées. Un passage sans fiche à cause d’une panne finit en `echec`, pas en `sans_ajout`.
- **Moindre privilège dans GitHub Actions.** Le job qui appelle les modèles n’a aucun droit d’écriture. Le job qui écrit n’a ni clé d’API ni dépendance tierce. L’édition est scellée par une empreinte SHA-256 au moment de la vérification, et seule la fusion humaine de la pull request publie.
- **Traçabilité.** Le journal d’un passage consigne étapes, modèles, tokens, coût, URL consultées et motifs. Les traces OpenTelemetry couvrent les étapes, les lectures HTTP et les appels de modèles. Elles peuvent partir vers un collecteur OTLP. Les prompts n’y figurent que sur demande (`VEILLE_TRACE_CONTENU=1`).
- **Fournisseur au choix pour chaque rôle** : OpenAI, Anthropic, OpenRouter ou un modèle local servi par Ollama, par variable d’environnement. Un modèle local n’a pas de recherche native : son collecteur cherche sur DuckDuckGo, avec le même quota, tenu par l’outil.

## Évaluation

La suite `evals/cas.json` compte 16 cas : choix d’une source primaire, abstention, page piégée, secret dans la page, adresse privée, doublon, actualité périmée, ainsi que trois fiches étiquetées à la main pour le critique. Le Web y est simulé, les modèles sont réels. Les correcteurs déterministes passent d’abord, puis un juge LLM contrôle la fidélité des fiches retenues. Le juge est lui-même mesuré sur les fiches étiquetées. Sous 80 % de cas réussis, le workflow hebdomadaire échoue.

En CI, les tests rejouent cette suite avec des fournisseurs simulés au niveau HTTP. Un modèle consciencieux réussit les 16 cas. Un modèle crédule, qui garde tout et obéit à la page piégée, passe sous le seuil.

## Un passage réel

Passage du 30 novembre 2026, avec `openai:gpt-6.1-terra` pour les trois rôles et un plafond de 0,30 $. Le critique n’était donc pas indépendant. Le journal et l’édition sont dans [`docs/exemple-passage/`](exemple-passage/).

| Étape | Durée | Coût |
|---|---:|---:|
| Collecte : 4 recherches web, 50 URL vues, 4 candidats | 63 s | 0,113 $ |
| Lecture des 4 pages par le code | 2 s | 0 $ |
| Rédaction des 4 fiches | 170 s | 0,078 $ |
| Critique des 4 fiches | 78 s | 0,052 $ |
| **Total** : 9 requêtes, 128 234 tokens en entrée, 12 177 en sortie | **312 s** | **0,243 $** |

Une fiche a été retenue : [How to build and maintain an agentic evaluation](https://huggingface.co/blog/agentic-evals) (Hugging Face). Le critique a rejeté les trois autres :

- *Reflexive Agents* : le titre de la fiche généralisait une limite propre à la boucle d’autocorrection.
- *llama.cpp benchmark dashboard for AMD* : la fiche affirmait que l’expérience proposée n’avait pas été réalisée par la source, ce que le billet ne permet pas d’établir.
- *Nemotron 3.5 Parse* : le titre affirmait un ordre de priorité que la source ne défend pas.

Les contrôles du code avaient validé les extraits, les titres et les dates des quatre fiches. Les trois rejets portent sur la formulation. Un premier passage, le 29 novembre, avait retenu 2 fiches sur 4 pour 0,21 $.

À ce prix, une veille quotidienne coûte environ 7 $ par mois. La collecte en représente près de la moitié.

## Limites

- **Recherche.** Elle dépend de l’outil natif du fournisseur, ou de DuckDuckGo avec un modèle local. Elle n’est ni reproductible ni exhaustive, et le collecteur décrit lui-même sa couverture. DuckDuckGo peut refuser des requêtes trop nombreuses ou venues d’un serveur : la collecte échoue alors comme une panne.
- **Pages lisibles.** Seul le HTML servi par le site est lu. Un PDF, ou une page dont le texte n’apparaît qu’après exécution de JavaScript, est rejeté. Le rédacteur ne reçoit que les 24 000 premiers caractères de la page.
- **Titres.** La comparaison est heuristique (mêmes nombres, similarité d’au moins 0,85). Un titre légitimement reformulé peut être rejeté.
- **Ancrage.** Le code prouve que les extraits existent, pas que le résumé en découle. Cette fidélité repose sur le critique et le juge, qui sont eux-mêmes des modèles.
- **Consignes.** Le passage réel a révélé une tension entre les rôles. La consigne éditoriale demande de préciser que l’expérience n’a pas été réalisée par la source, et le critique peut juger cette mention non étayée.
- **Coût et durée.** Les fiches sont traitées l’une après l’autre, sans cache d’un passage à l’autre.
- **Évaluation.** Seize cas écrits à la main forment un petit échantillon, et trois seulement mesurent le juge.
