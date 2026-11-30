"use strict";
// Le journal se construit à partir des fiches (data.json) et des parcours (projects.json).
// Le nom et la présentation du journal sont dans index.html.
const main = document.querySelector("#main");
const siteName = document.title;
const ALL_SOURCES = "Toutes les sources";
const CATEGORIES = ["Agents", "Évaluation", "Sécurité", "Infrastructure"];
const PAGE = 24;
const STORE = "carnets-ia:v1";

// attr échappe une valeur telle quelle ; esc pose en plus les espaces insécables du français.
const attr = (v) =>
  String(v ?? "").replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
  );
const esc = (v) =>
  attr(v)
    .replace(/ ([:»])/g, "\u00a0$1")
    .replace(/ ([;?!])/g, "\u202f$1")
    .replace(/« /g, "«\u00a0");
// Un titre copié depuis la page porte des espaces insécables : la recherche les traite comme des espaces.
const norm = (v) =>
  v
    .normalize("NFD")
    .replace(/[̀-ͯ]/g, "")
    .replace(/[\u00a0\u202f]/g, " ")
    .toLowerCase();
const slug = (v) =>
  norm(v)
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "");
const fmt = (iso, options) =>
  new Intl.DateTimeFormat("fr-FR", { timeZone: "UTC", ...options }).format(
    new Date(iso.slice(0, 10) + "T12:00:00Z"),
  );
const longDate = (iso) => fmt(iso, { day: "numeric", month: "long", year: "numeric" });
const plural = (n, word, many = word + "s") => `${n} ${n > 1 ? many : word}`;
const catClass = (c) => "cat-" + slug(c);

let articles = [];
let catalog = { projects: [], applications: {} };
let memory = { saved: [], read: [], notes: Object.create(null) };
const filters = { category: "Tous", project: "tous", query: "", source: ALL_SOURCES };
let shown = PAGE;
let uneIds = new Set();
let firstJournal = true;
let lastPage = "";
let storageAvailable = true;
let toastTimer;

const icon = {
  bookmark:
    '<svg class="i-off" viewBox="0 0 24 24" aria-hidden="true"><path d="M6.5 4.5h11v15l-5.5-3.7-5.5 3.7z"/></svg>' +
    '<svg class="i-on" viewBox="0 0 24 24" aria-hidden="true"><path d="M6.5 4.5h11v15l-5.5-3.7-5.5 3.7z"/></svg>',
  search: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6"/><path d="m19.5 19.5-4.6-4.6"/></svg>',
  out: '<svg class="i-inline" viewBox="0 0 24 24" aria-hidden="true"><path d="M8.5 6.5h9v9M17.5 6.5l-11 11"/></svg>',
  back: '<svg class="i-inline" viewBox="0 0 24 24" aria-hidden="true"><path d="M19 12H5.5M11 6l-6 6 6 6"/></svg>',
};

/* Mémoire locale : favoris, lectures et notes restent dans le navigateur. */
function loadMemory() {
  try {
    const v = JSON.parse(localStorage.getItem(STORE) || "null");
    if (validMemory(v))
      memory = { saved: v.saved, read: v.read, notes: Object.assign(Object.create(null), v.notes) };
  } catch {
    storageAvailable = false;
  }
}
function validMemory(v) {
  return (
    v &&
    Array.isArray(v.saved) &&
    Array.isArray(v.read) &&
    v.notes &&
    typeof v.notes === "object" &&
    !Array.isArray(v.notes)
  );
}
function persist() {
  try {
    localStorage.setItem(STORE, JSON.stringify(memory));
    storageAvailable = true;
  } catch {
    storageAvailable = false;
  }
  updateCount();
}
function updateCount() {
  document.querySelector("#saved-count").textContent = memory.saved.length;
}
function toast(message) {
  const t = document.querySelector("#toast");
  t.textContent = storageAvailable
    ? message
    : message + " Sauvegarde locale indisponible : exporte ton carnet avant de partir.";
  t.classList.add("visible");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("visible"), 3600);
}

/* Données dérivées des fiches. */
const dayOf = (a) => (a.addedAt || "").slice(0, 10);
const editionDays = () => [...new Set(articles.map(dayOf).filter(Boolean))];
const latestCheck = () =>
  articles
    .map((a) => a.verifiedAt?.slice(0, 10))
    .filter(Boolean)
    .sort()
    .at(-1);
const sourceNames = () =>
  [...new Set(articles.map((a) => a.source))].sort((a, b) => a.localeCompare(b, "fr"));
const projectInfo = (id) => catalog.projects.find((p) => p.id === id);
const projectApps = (a) =>
  a.projectApplications ??
  (Object.hasOwn(catalog.applications, a.id) ? catalog.applications[a.id] : []);
const inProject = (a, id) => projectApps(a).some((app) => app.project === id);
const byOrder = (a, b) =>
  (b.addedAt || "").localeCompare(a.addedAt || "") || (b.date || "").localeCompare(a.date || "");

/* Fragments réutilisés. */
// sourceLink seulement hors d'un lien : meta() sert aussi à l'intérieur des liens de « Continuer le fil ».
function meta(a, sourceLink = false) {
  const source = sourceLink
    ? `<a class="meta-source" href="${attr(a.url)}" target="_blank" rel="noopener noreferrer">${esc(a.source)}</a>`
    : esc(a.source);
  return `<p class="meta"><span class="cat ${catClass(a.category)}">${esc(a.category)}</span><span>${source}</span><span>${esc(a.minutes)} min</span></p>`;
}
function saveButton(a) {
  const on = memory.saved.includes(a.id);
  return `<button type="button" class="save" data-save="${esc(a.id)}" aria-pressed="${on}" aria-label="${on ? "Retirer de mon carnet" : "Garder dans mon carnet"} : ${esc(a.title)}">${icon.bookmark}</button>`;
}
function projectLinks(a) {
  const apps = projectApps(a);
  if (!apps.length) return "";
  return `<span class="parcours-liens">${apps
    .map((app) => `<a href="#parcours/${esc(app.project)}">${esc(projectInfo(app.project)?.name || app.project)}</a>`)
    .join("")}</span>`;
}
function entry(a, { note: withNote = false, level = 3 } = {}) {
  const read = memory.read.includes(a.id);
  const note = withNote && memory.notes[a.id] ? `<p class="note-apercu">${esc(memory.notes[a.id])}</p>` : "";
  const tags =
    (read ? '<span class="tag">Lue</span>' : "") +
    (a.kind === "evergreen" ? '<span class="tag">Lecture de fond</span>' : "");
  return `<article class="entree">${meta(a)}<h${level}><a href="#article/${esc(a.id)}">${esc(a.title)}</a></h${level}><p class="resume">${esc(a.summary)}</p>${note}<div class="pied">${projectLinks(a)}${tags}${saveButton(a)}</div></article>`;
}
function dayHeading(day) {
  if (!day) return '<h3 class="jour-date"><span class="jour-mois">Fonds de départ</span></h3>';
  return `<h3 class="jour-date"><span class="jour-num">${fmt(day, { day: "numeric" })}</span><span class="jour-mois">${fmt(day, { month: "short", year: "numeric" })}<small>${fmt(day, { weekday: "long" })}</small></span></h3>`;
}
function register(list) {
  const groups = new Map();
  for (const a of list) {
    if (!groups.has(dayOf(a))) groups.set(dayOf(a), []);
    groups.get(dayOf(a)).push(a);
  }
  return [...groups]
    .map(([day, items]) => `<section class="jour">${dayHeading(day)}<div class="entrees">${items.map((a) => entry(a, { level: 4 })).join("")}</div></section>`)
    .join("");
}
function categoryButtons() {
  return ["Tous", ...CATEGORIES]
    .map((c) => {
      const n = c === "Tous" ? articles.length : articles.filter((a) => a.category === c).length;
      const cls = c === "Tous" ? "" : " " + catClass(c);
      return `<button type="button" class="filtre${cls}" data-category="${esc(c)}" aria-pressed="${filters.category === c}">${c === "Tous" ? "Toutes" : esc(c)}<span class="n">${n}</span></button>`;
    })
    .join("");
}
function projectSelect() {
  if (!catalog.projects.length) return "";
  const options = catalog.projects
    .map((p) => `<option value="${attr(p.id)}"${filters.project === p.id ? " selected" : ""}>${esc(p.name)}</option>`)
    .join("");
  return `<select id="project-filter" aria-label="Filtrer par parcours"><option value="tous">Tous les parcours</option>${options}</select>`;
}
function sourceSelect() {
  return `<select id="source-filter" aria-label="Filtrer par source">${[ALL_SOURCES, ...sourceNames()]
    .map((s) => `<option value="${attr(s)}"${filters.source === s ? " selected" : ""}>${esc(s)}</option>`)
    .join("")}</select>`;
}
function toolbar(withProjects) {
  return `<div class="outils"><label class="recherche">${icon.search}<input id="search" type="search" aria-label="Chercher dans les fiches" placeholder="Chercher une idée, un outil, une source…" value="${attr(filters.query)}"></label><div class="filtres" role="group" aria-label="Filtrer par catégorie">${categoryButtons()}</div><div class="selects">${withProjects ? projectSelect() : ""}${sourceSelect()}</div></div>`;
}
function registerSection(title, withProjects) {
  return `<section class="registre" aria-labelledby="registre-titre"><div class="registre-tete"><h2 id="registre-titre">${esc(title)}</h2><p id="result-count" class="compte" role="status"></p></div>${toolbar(withProjects)}<div id="article-cards"></div><div id="plus" class="plus"></div></section>`;
}

/* Liste filtrée. */
const currentPage = () => (location.hash.slice(1) || "journal").split("/")[0];
function filtering() {
  return (
    filters.category !== "Tous" ||
    filters.source !== ALL_SOURCES ||
    filters.query.trim() !== "" ||
    (filters.project !== "tous" && currentPage() === "journal")
  );
}
function selection() {
  const q = norm(filters.query.trim());
  return articles.filter(
    (a) =>
      (filters.project === "tous" || inProject(a, filters.project)) &&
      (filters.category === "Tous" || a.category === filters.category) &&
      (filters.source === ALL_SOURCES || a.source === filters.source) &&
      (!q || norm(JSON.stringify([a, projectApps(a)])).includes(q)),
  );
}
function filterCards() {
  const box = document.querySelector("#article-cards");
  if (!box) return;
  const active = filtering();
  const list = active ? selection() : selection().filter((a) => !uneIds.has(a.id));
  const n = list.length;
  document.querySelector("#result-count").textContent = active
    ? `${plural(n, "fiche")} ${n > 1 ? "trouvées" : "trouvée"}`
    : plural(n, "fiche");
  box.innerHTML = n
    ? register(list.slice(0, shown))
    : '<div class="vide"><p>Aucune fiche ne correspond à ces filtres.</p><button type="button" class="bouton secondaire" data-reset>Tout afficher</button></div>';
  const rest = n - shown;
  document.querySelector("#plus").innerHTML =
    rest > 0
      ? `<button type="button" class="bouton secondaire" data-more>Afficher ${plural(Math.min(PAGE * 2, rest), "fiche")} de plus</button>`
      : "";
}

/* Pages. */
function journal() {
  if (!articles.length) {
    main.innerHTML =
      '<div class="vide grand"><h1>La première édition se prépare.</h1><p>Les fiches apparaîtront ici dès leur publication.</p></div>';
    return;
  }
  const days = editionDays();
  const une = days.length ? articles.filter((a) => dayOf(a) === days[0]) : articles.slice(0, 4);
  uneIds = new Set(une.map((a) => a.id));
  main.innerHTML =
    uneSection(une, days[0], days.length) +
    parcoursBand() +
    registerSection(days.length ? "Éditions précédentes" : "Toutes les fiches", true);
  firstJournal = false;
  filterCards();
}
function uneSection(une, day, count) {
  const [first, ...rest] = une;
  const title = day
    ? "Édition du " + fmt(day, { weekday: "long", day: "numeric", month: "long" })
    : "Les dernières fiches";
  const kicker = (day ? `N° ${count} · ` : "") + plural(une.length, "fiche");
  return `<section class="une${firstJournal ? " entree-animee" : ""}" aria-labelledby="une-titre"><header class="une-tete"><p class="kicker">${kicker}</p><h1 id="une-titre">${esc(title)}</h1></header><div class="une-grille${rest.length ? "" : " seule"}"><article class="une-principale">${meta(first)}<h2><a href="#article/${esc(first.id)}">${esc(first.title)}</a></h2><p class="chapo">${esc(first.summary)}</p><div class="pied">${projectLinks(first)}${saveButton(first)}</div></article>${rest.length ? `<div class="une-suite">${rest.map((a) => entry(a)).join("")}</div>` : ""}</div></section>`;
}
function parcoursBand() {
  if (!catalog.projects.length) return "";
  const items = catalog.projects
    .map((p, i) => {
      const n = articles.filter((a) => inProject(a, p.id)).length;
      return `<a class="bande-item" href="#parcours/${esc(p.id)}"><span class="num">${i + 1}</span><span class="nom">${esc(p.name)}</span><span class="question">${esc(p.question)}</span><span class="compte">${plural(n, "fiche")}</span></a>`;
    })
    .join("");
  return `<section class="bande" aria-labelledby="bande-titre"><h2 id="bande-titre">Lire par parcours</h2><div class="bande-liste">${items}</div></section>`;
}
function datesLine(a) {
  return [
    a.date ? "Publié le " + longDate(a.date) : "Date de publication inconnue",
    a.verifiedAt ? "consulté le " + longDate(a.verifiedAt) : "",
    `${esc(a.minutes)} min de lecture estimées`,
    esc(a.level),
    a.kind === "evergreen" ? "lecture de fond" : "",
  ]
    .filter(Boolean)
    .join(" · ");
}
function exercise(a) {
  const x = a.application;
  return `<section class="exercice" aria-labelledby="exercice-titre"><p class="etiquette">À toi de jouer</p><h2 id="exercice-titre">${esc(x.title.replace(/^Extrapolation [^·]+ · /, ""))}</h2><p>${esc(x.description)}</p><dl><div><dt>L’expérience à tenter</dt><dd>${esc(x.experiment)}</dd></div><div><dt>Ce que tu peux mesurer</dt><dd>${esc(x.metric)}</dd></div></dl><p class="avertissement">Une transposition proposée par le journal, pas un résultat de la source.</p></section>`;
}
function projectApplications(a) {
  const apps = projectApps(a);
  if (!apps.length) return "";
  const items = apps
    .map(
      (app) =>
        `<section class="application"><h3><a href="#parcours/${esc(app.project)}">${esc(projectInfo(app.project)?.name || app.project)}</a></h3><p>${esc(app.relevance)}</p><dl><div><dt>L’expérience à tenter</dt><dd>${esc(app.experiment)}</dd></div><div><dt>Ce que tu peux mesurer</dt><dd>${esc(app.metric)}</dd></div></dl></section>`,
    )
    .join("");
  return `<section class="applications" aria-labelledby="applications-titre"><h2 id="applications-titre">Dans mes parcours</h2>${items}</section>`;
}
function related(a) {
  const ids = [
    ...new Set([
      ...(a.related || []),
      ...articles.filter((x) => x.id !== a.id && x.category === a.category).map((x) => x.id),
    ]),
  ];
  const list = ids
    .map((id) => articles.find((x) => x.id === id))
    .filter(Boolean)
    .slice(0, 3);
  if (!list.length) return "";
  return `<section class="suite" aria-labelledby="suite-titre"><h2 id="suite-titre">Continuer le fil</h2>${list
    .map((x) => `<a href="#article/${esc(x.id)}">${meta(x)}<span class="titre">${esc(x.title)}</span></a>`)
    .join("")}</section>`;
}
function articleText(a) {
  return `<div class="texte"><section class="points" aria-labelledby="points-titre"><h2 id="points-titre">Ce qu’il faut retenir</h2><ol>${a.takeaways
    .map((t) => `<li>${esc(t)}</li>`)
    .join("")}</ol></section>${exercise(a)}${projectApplications(a)}<aside class="pont"><p class="etiquette">Un pont vers une autre idée</p><h3>${esc(a.analogy.title.replace(/^Analogie · /, ""))}</h3><p>${esc(a.analogy.text)}</p></aside><aside class="critique"><p class="etiquette">Garder l’esprit critique</p><p>${esc(a.caveat)}</p></aside><details class="ancrage"><summary>Comment saurais-tu que ton expérience a réussi ?</summary><p>Avant de commencer, fixe une valeur de référence et un critère de réussite. Pour cette piste : ${esc(a.application.metric)} Compare sur les mêmes cas et garde des exemples que tu n’as pas utilisés pour ajuster le système.</p></details>${related(a)}</div>`;
}
function articleMargin(a) {
  const saved = memory.saved.includes(a.id);
  const read = memory.read.includes(a.id);
  const terms = a.glossary
    .map((t) => `<li><a href="#glossaire/${slug(t.term)}">${esc(t.term)}</a></li>`)
    .join("");
  return `<aside class="marge" aria-label="Outils de lecture"><section class="bloc"><h2>Mon carnet</h2><div class="actions"><button type="button" class="bouton" data-save="${esc(a.id)}" aria-pressed="${saved}">${saved ? "Gardée dans mon carnet" : "Garder cette fiche"}</button><button type="button" class="bouton secondaire" data-read="${esc(a.id)}" aria-pressed="${read}">${read ? "Lue · annuler" : "Marquer comme lue"}</button></div></section><section class="bloc"><h2>La source</h2><a class="source" href="${attr(a.url)}" target="_blank" rel="noopener noreferrer">${esc(a.originalTitle)}${icon.out}</a><p class="petit">${esc(a.source)}. Résumé indépendant, en français.</p></section><section class="bloc"><h2>Les mots</h2><ul class="mots">${terms}</ul></section><section class="bloc notes"><h2><label for="note">Ce que j’en retiens</label></h2><textarea id="note" data-note="${esc(a.id)}" rows="7" placeholder="Une idée, une question, une expérience à tenter…">${attr(memory.notes[a.id] || "")}</textarea><p id="note-status" class="petit" role="status">Gardé dans ce navigateur.</p></section></aside>`;
}
function article(id) {
  const a = articles.find((x) => x.id === id);
  if (!a) return missing();
  main.innerHTML = `<div class="fiche"><a class="retour" href="#journal">${icon.back}Journal</a><header class="fiche-tete">${meta(a, true)}<h1>${esc(a.title)}</h1><p class="chapo">${esc(a.summary)}</p><p class="dates">${datesLine(a)}</p>${projectLinks(a)}</header><div class="fiche-corps">${articleText(a)}${articleMargin(a)}</div></div>`;
}
function categoryOverview() {
  return `<section class="categories" aria-labelledby="categories-titre"><h2 id="categories-titre">Par catégorie</h2><div class="categories-grille">${CATEGORIES.map((c) => {
    const list = articles.filter((a) => a.category === c);
    return `<section class="categorie"><h3><span class="cat ${catClass(c)}">${esc(c)}</span><span class="compte">${plural(list.length, "fiche")}</span></h3><ul>${list
      .slice(0, 3)
      .map((a) => `<li><a href="#article/${esc(a.id)}">${esc(a.title)}</a></li>`)
      .join("")}</ul></section>`;
  }).join("")}</div></section>`;
}
function parcoursList() {
  const items = catalog.projects
    .map((p, i) => {
      const n = articles.filter((a) => inProject(a, p.id)).length;
      return `<section class="projet"><span class="num">${i + 1}</span><div><h2><a href="#parcours/${esc(p.id)}">${esc(p.name)}</a></h2><p class="question">${esc(p.question)}</p><p>${esc(p.description)}</p><a class="lien" href="#parcours/${esc(p.id)}">Explorer les ${plural(n, "fiche")}</a></div></section>`;
    })
    .join("");
  main.innerHTML = `<header class="page-tete"><h1>Les parcours</h1><p>Un parcours relie les fiches à une question de travail. Une même fiche peut servir plusieurs parcours.</p></header>${items ? `<div class="projets">${items}</div>` : ""}${categoryOverview()}`;
}
function parcoursPage(p) {
  const list = articles.filter((a) => inProject(a, p.id));
  const read = list.filter((a) => memory.read.includes(a.id)).length;
  const starters = p.starters
    .map((s) => list.find((a) => a.id === s.articleId) && { s, a: list.find((a) => a.id === s.articleId) })
    .filter(Boolean)
    .map(({ s, a }) => `<li><a href="#article/${esc(a.id)}">${esc(a.title)}</a><p>${esc(s.reason)}</p></li>`)
    .join("");
  main.innerHTML = `<a class="retour" href="#parcours">${icon.back}Les parcours</a><header class="page-tete"><h1>${esc(p.name)}</h1><p class="question">${esc(p.question)}</p><p>${esc(p.description)}</p><p class="petit">${plural(list.length, "fiche reliée", "fiches reliées")} · ${plural(read, "lue")} dans ce navigateur</p></header>${starters ? `<section class="depart" aria-labelledby="depart-titre"><h2 id="depart-titre">Par où commencer</h2><ol>${starters}</ol></section>` : ""}${registerSection("Toutes les fiches du parcours", false)}`;
  filterCards();
}
function parcours(id) {
  if (!id) return parcoursList();
  const p = projectInfo(id);
  return p ? parcoursPage(p) : missing();
}
function glossaryTerms() {
  const terms = new Map();
  for (const a of articles)
    for (const t of a.glossary) {
      const k = slug(t.term);
      if (!terms.has(k)) terms.set(k, { ...t, id: k, links: [] });
      terms.get(k).links.push(a);
    }
  return [...terms.values()].sort((a, b) => a.term.localeCompare(b.term, "fr"));
}
function glossary(focus) {
  const terms = glossaryTerms();
  const letters = new Map();
  for (const t of terms) {
    const l = norm(t.term).charAt(0).toUpperCase();
    const key = /[A-Z]/.test(l) ? l : "#";
    if (!letters.has(key)) letters.set(key, []);
    letters.get(key).push(t);
  }
  const index = [...letters.keys()]
    .map((l) => `<a href="#glossaire/lettre-${l === "#" ? "autres" : l.toLowerCase()}">${l}</a>`)
    .join("");
  const groups = [...letters]
    .map(
      ([l, list]) =>
        `<section class="lettre" id="g-lettre-${l === "#" ? "autres" : l.toLowerCase()}"><h2>${l}</h2><div class="termes">${list
          .map(
            (t) =>
              `<section class="terme" id="g-${esc(t.id)}"><h3>${esc(t.term)}</h3><p>${esc(t.definition)}</p><p class="petit">Dans ${t.links
                .map((a) => `<a href="#article/${esc(a.id)}">${esc(a.title)}</a>`)
                .join(", ")}</p></section>`,
          )
          .join("")}</div></section>`,
    )
    .join("");
  main.innerHTML = `<header class="page-tete"><h1>Glossaire</h1><p>${plural(terms.length, "notion")} rencontrées dans les fiches, chacune reliée aux lectures où elle apparaît.</p><nav class="index" aria-label="Lettres du glossaire">${index}</nav></header>${groups}`;
  if (focus) requestAnimationFrame(() => document.getElementById("g-" + focus)?.scrollIntoView());
}
function notebook() {
  const list = articles.filter(
    (a) => memory.saved.includes(a.id) || memory.read.includes(a.id) || memory.notes[a.id],
  );
  const warning = storageAvailable ? "" : " La sauvegarde locale est indisponible : exporte avant de quitter.";
  const body = list.length
    ? `<div class="entrees carnet-liste">${list.map((a) => entry(a, { note: true, level: 2 })).join("")}</div>`
    : '<div class="vide"><p>Ton carnet est vide pour l’instant. Garde une fiche avec le signet, marque-la comme lue ou écris une première note.</p><a class="bouton" href="#journal">Ouvrir le journal</a></div>';
  main.innerHTML = `<header class="page-tete"><h1>Mon carnet</h1><p>${plural(memory.saved.length, "fiche gardée", "fiches gardées")} · ${plural(memory.read.length, "lue")} sur ${articles.length}.</p><p class="petit">Favoris, lectures et notes restent dans ce navigateur, sans synchronisation. Exporte une copie pour les garder ou les transférer ; l’import fusionne les lectures et remplace seulement les notes présentes dans le fichier.${warning}</p><div class="actions"><button type="button" class="bouton" id="export">Exporter mon carnet</button><label class="bouton secondaire" for="import">Importer un carnet</label><input class="hide" id="import" type="file" accept="application/json,.json"></div></header>${body}`;
}
function method() {
  const sources = sourceNames().length;
  const counts = new Map();
  for (const a of articles) counts.set(a.source, (counts.get(a.source) || 0) + 1);
  const top = [...counts]
    .sort((a, b) => b[1] - a[1])
    .slice(0, 5)
    .map(([s]) => esc(s))
    .join(", ");
  main.innerHTML = `<article class="methode"><header class="page-tete"><h1>Comment les fiches sont faites</h1><p class="chapo">Un journal de veille rédigé en français : lire la source, en tirer l’essentiel, garder du recul, puis proposer une expérience à tenter.</p></header><h2>Une source, trois niveaux</h2><p><strong>Le résumé</strong> restitue les idées principales de la source. <strong>Le recul critique</strong> rappelle ce que les résultats ne démontrent pas. <strong>La piste à tenter</strong> est une transposition proposée par le journal : une expérience et une mesure, sans prétendre que les auteurs l’ont menée.</p><h2>Un contexte visible</h2><p>Chaque fiche renvoie à sa source primaire et indique ses dates de publication et de consultation quand elles sont connues. Les temps de lecture sont des estimations. Une annonce reste attribuée à son auteur : sa présence ici ne vaut pas validation indépendante.</p><h2>Une sélection, pas un flux</h2><p>Les ${plural(articles.length, "fiche")} viennent de ${plural(sources, "source")}${top ? `, dont les plus citées sont ${top}` : ""}. Certaines sources sont en anglais. Une nouvelle source apparaît dans les filtres dès sa première fiche retenue.</p><h2>Un carnet personnel</h2><p>Les favoris et les notes restent dans ce navigateur. Tu peux les exporter ou les importer depuis <a href="#carnet">Mon carnet</a>.</p></article>`;
}
function missing() {
  main.innerHTML =
    '<div class="vide grand"><h1>Cette page reste à écrire.</h1><a class="bouton" href="#journal">Retour au journal</a></div>';
}

/* Navigation. */
const TITLES = { parcours: "Les parcours", glossaire: "Glossaire", carnet: "Mon carnet", methode: "Méthode" };
function pageTitle(page, arg) {
  if (page === "journal") return "";
  if (page === "article") return articles.find((a) => a.id === arg)?.title || "Fiche";
  if (page === "parcours" && arg) return projectInfo(arg)?.name || "Parcours";
  return TITLES[page] || "Page introuvable";
}
// Les parcours rejoignent la navigation ; la feuille de style les masque sur téléphone.
function projectNav() {
  const nav = document.querySelector(".bar nav");
  const before = nav.querySelector('[data-nav="glossaire"]');
  for (const p of catalog.projects) {
    const link = document.createElement("a");
    link.href = "#parcours/" + p.id;
    link.dataset.nav = "parcours/" + p.id;
    link.className = "nav-parcours";
    link.textContent = p.name;
    nav.insertBefore(link, before);
  }
}
// place : { shown, y, filters } gardé dans l'entrée d'historique quand on la quitte par un lien.
function route(place = {}) {
  const [page, arg] = (location.hash.slice(1) || "journal").split("/");
  const current = page === "parcours" && arg ? "parcours/" + arg : page;
  document.querySelectorAll("[data-nav]").forEach((n) => {
    if (n.dataset.nav === current) n.setAttribute("aria-current", "page");
    else n.removeAttribute("aria-current");
  });
  document.querySelector("#presentation").hidden = page !== "journal";
  const title = pageTitle(page, arg);
  document.title = title ? `${title} — ${siteName}` : siteName;
  if (page !== "journal") uneIds = new Set();
  if (place.filters) Object.assign(filters, place.filters);
  else if (page === "parcours" && arg)
    Object.assign(filters, { project: arg, category: "Tous", source: ALL_SOURCES, query: "" });
  else if (page !== "journal" || lastPage === "parcours") filters.project = "tous";
  lastPage = page;
  shown = Math.max(PAGE, Number(place.shown) || 0);
  const pages = { journal, article, parcours, glossaire: glossary, carnet: notebook, methode: method };
  (Object.hasOwn(pages, page) ? pages[page] : missing)(arg);
  window.scrollTo(0, Number(place.y) || 0);
  main.focus({ preventScroll: true });
}

/* Interactions. */
function toggleSaved(id) {
  memory.saved = memory.saved.includes(id) ? memory.saved.filter((x) => x !== id) : [...memory.saved, id];
  persist();
  const saved = memory.saved.includes(id);
  const title = articles.find((a) => a.id === id)?.title || "";
  document.querySelectorAll("[data-save]").forEach((b) => {
    if (b.dataset.save !== id) return;
    b.setAttribute("aria-pressed", saved);
    if (b.classList.contains("save"))
      b.setAttribute("aria-label", (saved ? "Retirer de mon carnet" : "Garder dans mon carnet") + " : " + title);
    else b.textContent = saved ? "Gardée dans mon carnet" : "Garder cette fiche";
  });
  toast(saved ? "Fiche gardée dans ton carnet." : "Fiche retirée de ton carnet.");
  if (location.hash === "#carnet") notebook();
}
function toggleRead(button) {
  const id = button.dataset.read;
  memory.read = memory.read.includes(id) ? memory.read.filter((x) => x !== id) : [...memory.read, id];
  persist();
  const read = memory.read.includes(id);
  button.textContent = read ? "Lue · annuler" : "Marquer comme lue";
  button.setAttribute("aria-pressed", read);
  toast(read ? "Une fiche de plus dans tes lectures." : "Fiche marquée comme non lue.");
}
function setCategory(category) {
  filters.category = category;
  shown = PAGE;
  document.querySelectorAll("[data-category]").forEach((b) => b.setAttribute("aria-pressed", b.dataset.category === category));
  filterCards();
}
function resetFilters() {
  Object.assign(filters, { category: "Tous", query: "", source: ALL_SOURCES });
  if (currentPage() === "journal") filters.project = "tous";
  route();
}
function exportNotebook() {
  const data = { format: "carnets-ia", version: 1, exportedAt: new Date().toISOString(), ...memory };
  const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = "mon-carnet-ia-" + new Date().toISOString().slice(0, 10) + ".json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function validImport(v) {
  return (
    v.format === "carnets-ia" &&
    v.version === 1 &&
    validMemory(v) &&
    [...v.saved, ...v.read].every((x) => typeof x === "string") &&
    Object.values(v.notes).every((x) => typeof x === "string")
  );
}
async function importNotebook(input) {
  const file = input.files?.[0];
  if (!file) return;
  try {
    const v = JSON.parse(await file.text());
    if (!validImport(v)) throw Error();
    const valid = new Set(articles.map((a) => a.id));
    const unknown = [...new Set([...v.saved, ...v.read, ...Object.keys(v.notes)])].filter((x) => !valid.has(x)).length;
    memory.saved = [...new Set([...memory.saved, ...v.saved.filter((x) => valid.has(x))])];
    memory.read = [...new Set([...memory.read, ...v.read.filter((x) => valid.has(x))])];
    for (const [k, n] of Object.entries(v.notes)) if (valid.has(k)) memory.notes[k] = n;
    persist();
    notebook();
    toast("Carnet importé." + (unknown ? ` ${unknown} référence(s) absente(s) de ce journal ignorée(s).` : ""));
  } catch {
    toast("Fichier non reconnu. Choisis un export JSON des carnets.");
  }
  input.value = "";
}
function rememberPlace() {
  history.replaceState({ shown, y: window.scrollY, filters: { ...filters } }, "");
}
document.addEventListener("click", (e) => {
  const t = e.target;
  if (t.closest("a[href]")) rememberPlace();
  if (t.closest(".skip")) {
    e.preventDefault();
    main.focus();
  } else if (t.closest("[data-retry]")) location.reload();
  else if (t.closest("[data-save]")) toggleSaved(t.closest("[data-save]").dataset.save);
  else if (t.closest("[data-read]")) toggleRead(t.closest("[data-read]"));
  else if (t.closest("[data-category]")) setCategory(t.closest("[data-category]").dataset.category);
  else if (t.closest("[data-reset]")) resetFilters();
  else if (t.closest("[data-more]")) {
    shown += PAGE * 2;
    filterCards();
  } else if (t.closest("#export")) exportNotebook();
});
document.addEventListener("input", (e) => {
  if (e.target.id === "search") {
    filters.query = e.target.value;
    shown = PAGE;
    filterCards();
  }
  if (e.target.dataset.note) {
    memory.notes[e.target.dataset.note] = e.target.value;
    persist();
    const status = document.querySelector("#note-status");
    if (status)
      status.textContent = storageAvailable
        ? "Note gardée dans ce navigateur."
        : "Sauvegarde indisponible : exporte ton carnet.";
  }
});
document.addEventListener("change", (e) => {
  if (e.target.id === "project-filter") filters.project = e.target.value;
  if (e.target.id === "source-filter") filters.source = e.target.value;
  if (e.target.id === "project-filter" || e.target.id === "source-filter") {
    shown = PAGE;
    filterCards();
  }
  if (e.target.id === "import") importNotebook(e.target);
});
history.scrollRestoration = "manual";
window.addEventListener("hashchange", () => route(history.state || {}));

loadMemory();
Promise.all(
  ["data.json", "projects.json"].map((url) =>
    fetch(url).then((r) => {
      if (!r.ok) throw Error();
      return r.json();
    }),
  ),
)
  .then(([data, projects]) => {
    catalog = projects;
    articles = data.sort(byOrder);
    projectNav();
    updateCount();
    route();
    const last = latestCheck();
    if (last)
      document.querySelector("#edition-footer").textContent =
        `Dernière consultation des sources le ${longDate(last)}. Chaque fiche renvoie à sa source et indique ses dates.`;
  })
  .catch(() => {
    main.innerHTML =
      '<div class="vide grand"><h1>Le carnet ne s’est pas ouvert.</h1><p>Les fiches ne se sont pas chargées. Recharge la page pour réessayer.</p><button type="button" class="bouton" data-retry>Réessayer</button></div>';
  });
