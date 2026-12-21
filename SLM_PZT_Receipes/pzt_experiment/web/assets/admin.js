"use strict";
const main = document.querySelector("#main");
const studyBase = location.pathname.match(/^\/etudes\/[^/]+/)?.[0] || "";
const bucketLabel = (b) =>
  ({
    strong: "Proches",
    low: "Éloignées (retrouvées)",
    random: "Témoins aléatoires",
  })[b] || b;
const escape = (value) =>
  String(value).replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
let token = "",
  pool = [],
  activeSource = null,
  requestSequence = 0;
const fail = (error) => {
  document.querySelector("#error").innerHTML =
    `<p class="error">${escape(error.message)}</p>`;
};
async function api(path) {
  const response = await (window.chartFetch || fetch)(studyBase + path, {
    headers: { Authorization: "Bearer " + token },
  });
  if (!response.ok) {
    const data = await response.json();
    throw new Error(
      typeof data.detail === "string" ? data.detail : "La requête a échoué.",
    );
  }
  return response.json();
}
function recipe(value, role) {
  const ingredients = value.ingredients || value.raw_ingredients,
    instructions = value.instructions || value.raw_instructions;
  return `<article class="recipe"><p class="eyebrow">${role === "A" ? "A / Source" : "B / Cible"}</p><h2>${escape(value.title)}</h2><p class="note break-all">Identifiant ${role} : <span class="font-mono">${escape(value.recipe_id)}</span></p><h3>Ingrédients</h3><ul>${ingredients.map((v) => `<li>${escape(v)}</li>`).join("")}</ul><h3>Préparation</h3><ol>${instructions.map((v) => `<li>${escape(v)}</li>`).join("")}</ol></article>`;
}
function evidenceView(evidence) {
  return `<section class="mt-8 border-t border-line pt-6"><p class="eyebrow mb-4">Résultats du modèle · Pas une validation humaine</p><div class="grid grid-cols-2 sm:grid-cols-4 gap-5 mb-7"><div><p class="font-mono text-2xl">${evidence.structural_switch_count}</p><p class="note">changements structurels</p></div><div><p class="font-mono text-2xl">${evidence.structural_switch_ratio.toFixed(3)}</p><p class="note">coût normalisé</p></div><div><p class="font-mono text-2xl">${evidence.parameter_change_count}</p><p class="note">changements de paramètres</p></div><div><p class="font-mono text-2xl">${evidence.replay_equivalent ? "Exacte" : "Échec"}</p><p class="note">reconstruction de la représentation</p></div></div><h3 class="text-2xl mb-4">Qu’est-ce qui change de A vers B ?</h3><div class="text-sm leading-relaxed whitespace-pre-wrap break-words">${escape(evidence.formulation)}</div><details class="mt-6"><summary class="text-sm cursor-pointer min-h-10">Consulter le script de transformation</summary><pre class="text-xs overflow-auto max-h-96 p-4 bg-pale mt-3" tabindex="0">${escape(JSON.stringify(evidence.script, null, 2))}</pre></details></section>`;
}
function choosePair(pair) {
  document.querySelector("#detail").innerHTML =
    `<p class="eyebrow mb-5">Paire figée ${escape(pair.pair_id.slice(0, 8))} · ${escape(bucketLabel(pair.evidence.bucket))}</p><div class="grid lg:grid-cols-2 gap-8">${recipe(pair.source, "A")}${recipe(pair.target, "B")}</div>${evidenceView(pair.evidence)}`;
  document
    .querySelectorAll("[data-pair]")
    .forEach((button) =>
      button.setAttribute(
        "aria-pressed",
        String(button.dataset.pair === pair.pair_id),
      ),
    );
}
function pairList() {
  const bucket = document.querySelector("#bucket").value;
  const visible = pool.filter(
    (p) => bucket === "all" || p.evidence.bucket === bucket,
  );
  document.querySelector("#results").innerHTML = visible
    .map(
      (p, i) =>
        `<button class="result-button" data-pair="${p.pair_id}" aria-pressed="false"><span class="eyebrow">${String(i + 1).padStart(2, "0")} · ${escape(bucketLabel(p.evidence.bucket))} · ${p.evidence.structural_switch_count} changements</span><span class="block text-sm mt-2 leading-relaxed">${escape(p.source.title)} <span class="text-moss">→</span> ${escape(p.target.title)}</span></button>`,
    )
    .join("");
  document
    .querySelectorAll("[data-pair]")
    .forEach(
      (button) =>
        (button.onclick = () =>
          choosePair(pool.find((p) => p.pair_id === button.dataset.pair))),
    );
  if (visible.length) choosePair(visible[0]);
}
function studyTab() {
  document.querySelector("#workspace").innerHTML =
    `<div class="grid md:grid-cols-[260px_minmax(0,1fr)] gap-8"><aside><label class="label" for="bucket">Groupe de paires</label><select class="field" id="bucket"><option value="strong">Proches</option><option value="low">Éloignées (retrouvées)</option><option value="random">Témoins aléatoires</option><option value="all">Toutes les paires</option></select><p class="note mt-3 mb-4">Ordre du lot figé. Pour une version personnalisée, les groupes sont déclarés par le chercheur, sans reclassement automatique.</p><div id="results" class="max-h-[32rem] overflow-y-auto pr-2" aria-label="Paires de recettes figées"></div></aside><section id="detail" class="min-w-0" aria-label="Paire sélectionnée"></section></div>`;
  document.querySelector("#bucket").onchange = pairList;
  pairList();
}
function sourceTab() {
  activeSource = null;
  document.querySelector("#workspace").innerHTML =
    `<section><div class="max-w-2xl"><h2 class="text-3xl mb-4">Partez d’une recette connue.</h2><p class="note mb-5">Recherchez la source A dans le corpus figé. Ses trois voisins V5 sont des candidats expérimentaux : certains sont incomplets ou incertains et ne figurent pas forcément dans l’étude.</p><form id="search" class="flex flex-col sm:flex-row gap-3"><label class="sr-only" for="query">Titre de la recette A</label><input id="query" class="field" placeholder="Ex. banana, chicken, bread… (titres du corpus)" maxlength="200"><button class="btn">Rechercher</button></form></div><div class="grid md:grid-cols-[260px_minmax(0,1fr)] gap-8 mt-8"><div id="search-results" aria-live="polite"><p class="note">Saisissez un titre de recette pour commencer.</p></div><div class="min-w-0"><div id="neighbors"></div><section id="detail" aria-label="Source et cible sélectionnées"></section></div></div></section>`;
  document.querySelector("#search").onsubmit = async (event) => {
    event.preventDefault();
    const sequence = ++requestSequence;
    document.querySelector("#search-results").innerHTML =
      '<p class="note">Recherche…</p>';
    try {
      const results = await api(
        "/api/admin/recipes?q=" +
          encodeURIComponent(document.querySelector("#query").value),
      );
      if (sequence !== requestSequence) return;
      document.querySelector("#search-results").innerHTML = results.length
        ? results
            .map(
              (p) =>
                `<button class="result-button" data-source="${escape(p.recipe_id)}"><span class="block text-sm">${escape(p.title)}</span><span class="eyebrow block mt-2">${p.completeness === "SOURCE_COMPLETE" ? "Contrôle de complétude réussi" : "Source signalée incomplète"}</span></button>`,
            )
            .join("")
        : '<p class="note">Aucune recette trouvée. Essayez un autre titre du corpus.</p>';
      document
        .querySelectorAll("[data-source]")
        .forEach(
          (button) =>
            (button.onclick = () =>
              loadNeighbors(button.dataset.source).catch(fail)),
        );
    } catch (error) {
      fail(error);
    }
  };
}
async function loadNeighbors(source) {
  activeSource = source;
  const neighbors = await api(
    "/api/admin/neighbors/" + encodeURIComponent(source),
  );
  if (activeSource !== source) return;
  document.querySelector("#detail").replaceChildren();
  document.querySelector("#neighbors").innerHTML =
    `<h3 class="text-2xl mb-4">Trois recettes cibles candidates</h3><div class="border-t border-line mb-8">${neighbors.map((p) => `<button class="result-button" data-target="${escape(p.target.recipe_id)}"><span class="text-sm">${escape(p.target.title)}</span><span class="block note mt-2">${p.structural_switch_count} changements · coût ${p.structural_switch_ratio.toFixed(3)} · ${p.low_confidence_projections} projections incertaines · ${escape(p.target.completeness === "SOURCE_COMPLETE" ? "Contrôle de complétude réussi" : "Source incomplète")}</span></button>`).join("")}</div>`;
  document
    .querySelectorAll("[data-target]")
    .forEach(
      (button) =>
        (button.onclick = () =>
          loadExploration(source, button.dataset.target).catch(fail)),
    );
}
async function loadExploration(source, target) {
  const pair = await api(
    "/api/admin/pair?source=" +
      encodeURIComponent(source) +
      "&target=" +
      encodeURIComponent(target),
  );
  if (activeSource !== source) return;
  const count = pair.script.structural_switches.length;
  const denominator = Math.max(
    1,
    pair.source.ingredients.length + pair.source.operations.length,
    pair.target.ingredients.length + pair.target.operations.length,
  );
  const e = {
    structural_switch_count: count,
    structural_switch_ratio: count / denominator,
    parameter_change_count: pair.script.parameter_changes.length,
    ...pair,
  };
  document.querySelector("#detail").innerHTML =
    `<div class="grid lg:grid-cols-2 gap-8">${recipe({ ...pair.source, ingredients: pair.source.raw_ingredients, instructions: pair.source.raw_instructions }, "A")}${recipe({ ...pair.target, ingredients: pair.target.raw_ingredients, instructions: pair.target.raw_instructions }, "B")}</div>${evidenceView(e)}`;
}
async function download(format) {
  const response = await (window.chartFetch || fetch)(
    studyBase + "/api/admin/export?format=" + format,
    {
      headers: { Authorization: "Bearer " + token },
    },
  );
  if (!response.ok) throw new Error("L’export a échoué.");
  const blob = await response.blob(),
    url = URL.createObjectURL(blob),
    a = document.createElement("a");
  a.href = url;
  a.download = "pzt-" + format + (format === "json" ? ".json" : ".csv");
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
async function dashboard() {
  const status = await api("/api/admin/status");
  pool = await api("/api/admin/pool");
  main.innerHTML = `<div class="flex flex-wrap justify-between items-start gap-5"><div><p class="eyebrow mb-4">Protocole figé / ${status.mode === "debug" ? "test interne" : "collecte réelle"}</p><h1 class="text-4xl sm:text-5xl">L’atelier d’adaptation.</h1><p class="note mt-4">Explorer les adaptations. Recueillir des évaluations à l’aveugle. Tester la relation.</p></div><button id="logout" class="btn btn-secondary">Verrouiller l’atelier</button></div><div class="grid grid-cols-2 md:grid-cols-4 gap-6 my-9 border-y border-line py-6"><div><p class="font-mono text-3xl">${status.total_pairs}</p><p class="note">paires orientées figées</p></div><div><p class="font-mono text-3xl">${status.list_count} × ${status.pairs_per_participant}</p><p class="note">listes équilibrées</p></div><div><p class="font-mono text-3xl">${status.complete_sessions} / ${status.sessions}</p><p class="note">participations complètes / commencées</p></div><div><p class="font-mono text-3xl">${status.responses}</p><p class="note">réponses enregistrées${status.mode === "debug" ? " · tests uniquement" : ""}</p></div></div><div class="flex flex-wrap justify-between gap-4 mb-8"><nav class="flex flex-wrap gap-3" aria-label="Vues de l’atelier"><button id="study" class="btn" aria-pressed="true">Paires de l’étude</button><button id="source" class="btn btn-secondary" aria-pressed="false">Rechercher une source A</button></nav><div class="flex flex-wrap gap-3"><button id="export-json" class="text-sm underline min-h-12">Exporter en JSON</button><button id="export-csv" class="text-sm underline min-h-12">Évaluations CSV</button><button id="export-participants" class="text-sm underline min-h-12">Participants CSV</button><button id="export-familiarity" class="text-sm underline min-h-12">Familiarité CSV</button></div></div><p class="mb-6"><a href="/admin" class="text-sm underline">Paramètres et nouvelles versions ↗</a></p><div id="workspace"></div><p class="note mt-10 border-t border-line pt-5">Protocole <span class="font-mono break-all">${escape(status.protocol_hash)}</span><br>Évaluations terminées : ${status.evaluations_complete_sessions} session(s).<br>Sessions commencées par liste : ${status.list_counts.join(" / ")}.<br>Participations complètes par liste : ${status.complete_list_counts.join(" / ")} · Minimum ${status.minimum_per_list} par liste ; objectif ${status.target_per_list}. ${status.mode === "debug" ? "Les sessions de test sont exclues des analyses." : "Les réponses sont pseudonymisées, pas anonymes."}</p>`;
  document.querySelector("#study").onclick = () => {
    setTab("study");
    studyTab();
  };
  document.querySelector("#source").onclick = () => {
    setTab("source");
    sourceTab();
  };
  document.querySelector("#logout").onclick = () => {
    token = "";
    if (window.chartLogout) { window.chartLogout(); return; }
    location.reload();
  };
  for (const format of ["json", "csv", "participants", "familiarity"])
    document.querySelector("#export-" + format).onclick = () =>
      download(format).catch(fail);
  studyTab();
}
function setTab(id) {
  for (const tab of ["study", "source"]) {
    const button = document.querySelector("#" + tab);
    button.className = tab === id ? "btn" : "btn btn-secondary";
    button.setAttribute("aria-pressed", String(tab === id));
  }
}
if (!window.chartReady) document.querySelector("#login").onsubmit = async (event) => {
  event.preventDefault();
  document.querySelector("#error").replaceChildren();
  token = document.querySelector("#token").value.trim();
  try {
    await dashboard();
  } catch (error) {
    token = "";
    fail(error);
  }
};

if (window.chartReady) { main.innerHTML = '<p class="note">Chargement…</p>'; window.chartReady.then(dashboard).catch(fail); }
