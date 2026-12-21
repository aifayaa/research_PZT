"use strict";
const main = document.querySelector("#main");
const esc = (v) =>
  String(v).replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
let key = "",
  state = null,
  draft = null;
const error = (e) => {
  document.querySelector("#error").textContent = e.message;
};
async function api(path, options = {}) {
  const r = await (window.chartFetch || fetch)(path, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      Authorization: "Bearer " + key,
    },
  });
  const data = await r.json();
  if (!r.ok)
    throw Error(
      typeof data.detail === "string"
        ? data.detail
        : "Vérifiez le document et les champs saisis.",
    );
  return data;
}
const labels = {
  titles: "Titres",
  ingredients: "Ingrédients",
  full: "Recettes complètes",
};
function number(name, label, min, max, step = 1) {
  return `<div><label class="label" for="${name}">${label}</label><input class="field" id="${name}" type="number" min="${min}" max="${max}" step="${step}" required value="${esc(draft.settings[name])}"></div>`;
}
function render() {
  draft = structuredClone(state.draft);
  const s = draft.settings;
  main.innerHTML = `<div class="flex flex-wrap justify-between items-start gap-6"><div><p class="eyebrow mb-4">Brouillon / ${state.cloud ? "configuration privée" : state.mode === "debug" ? "test interne" : "collecte réelle"}</p><h1 class="text-4xl sm:text-5xl">Préparer l’expérience.</h1><p class="note mt-5 max-w-2xl">Modifiez les réglages ou importez votre fichier. Enregistrer ne modifie aucune étude en cours. Créer une version ouvre une nouvelle base de réponses.</p></div><button id="lock" class="btn btn-secondary">Verrouiller</button></div>
<section class="border-y border-line py-6 my-8 grid grid-cols-2 md:grid-cols-4 gap-6" aria-label="Résumé du brouillon" id="summary"></section>
<form id="configuration" class="space-y-8"><section><p class="eyebrow mb-3">01 / Définir le parcours</p><h2 class="text-3xl mb-6">Réglages de l’expérience</h2><div class="grid md:grid-cols-2 lg:grid-cols-3 gap-5"><div class="md:col-span-2"><label class="label" for="title">Nom de l’expérience</label><input class="field" id="title" maxlength="120" required value="${esc(s.title)}"></div>${number("total_pairs", "Nombre total de paires", 3, 600, 3)}${number("pairs_per_participant", "Paires par participant", 3, 150, 3)}${number("target_per_list", "Objectif de participants par liste", 1, 1000)}${number("minimum_per_list", "Minimum pour analyser une liste", 1, 1000)}<div><label class="label" for="seed">Graine de répartition</label><input class="field font-mono" id="seed" required maxlength="100" value="${esc(s.seed)}"></div><div><label class="label" for="recipe_language">Langue des recettes présentées</label><select id="recipe_language" class="field"><option value="en" ${s.recipe_language === "en" ? "selected" : ""}>Anglais — originaux du corpus</option><option value="fr" ${s.recipe_language === "fr" ? "selected" : ""}>Français — traductions requises</option></select></div></div><p class="note mt-4">Une paire = une recette A et une recette B. Les trois groupes restent équilibrés : utilisez des multiples de 3, et un total divisible par les paires par participant.</p><fieldset class="mt-6"><legend class="label">Phases et délais minimaux de lecture</legend><div class="grid sm:grid-cols-3 gap-5">${Object.entries(
    labels,
  )
    .map(
      ([p, l]) =>
        `<div class="border-t border-line pt-4"><label class="flex items-center gap-3 text-sm min-h-10"><input type="checkbox" id="phase-${p}" class="w-5 h-5" ${s.phases.includes(p) ? "checked" : ""}>${l}</label><label class="label mt-3" for="delay-${p}">Délai en secondes</label><input id="delay-${p}" class="field" type="number" min="0" max="300" required value="${esc(s.delays_seconds[p])}"></div>`,
    )
    .join(
      "",
    )}</div></fieldset><p class="note mt-4">En mode test interne, les délais sont raccourcis à 0,1 seconde. Les délais définis ici s’appliquent à la collecte réelle. L’échelle de réponse reste de 1 à 6.</p><label class="label mt-6" for="question">Consigne d’évaluation</label><textarea id="question" class="field" rows="3" minlength="10" maxlength="500" required>${esc(s.question)}</textarea></section>
<section class="border-t border-line pt-8"><p class="eyebrow mb-3">02 / Choisir les paires</p><h2 class="text-3xl mb-5">Un fichier, toutes les paires.</h2><p class="note mb-4">Le fichier <span class="font-mono">experience.json</span> contient les réglages, les identifiants A et B, les groupes et les traductions françaises séparées des originaux. Les premières paires de chaque groupe sont retenues, dans l’ordre du fichier : aucun reclassement caché.</p><p class="note break-all mb-4">Fichier local : ${esc(state.file)}</p><div class="flex flex-wrap gap-3 mb-5"><button type="button" class="btn btn-secondary" id="download">Télécharger le fichier JSON</button><label class="btn btn-secondary cursor-pointer" for="import">Importer un fichier JSON</label><input id="import" type="file" accept=".json,application/json" class="sr-only"><button type="button" id="reload" class="btn btn-secondary">Relire le fichier local</button></div><details><summary class="text-sm cursor-pointer min-h-10">Modifier les paires et traductions dans la page</summary><label for="pairs" class="label mt-4">Paires — source_id, target_id, bucket (strong / low / random)</label><textarea id="pairs" class="field font-mono text-xs" rows="12" spellcheck="false">${esc(JSON.stringify(draft.pairs, null, 2))}</textarea><label for="translations" class="label mt-4">Traductions par identifiant — title, ingredients, instructions, translated_by, source_sha256, reviewed_by</label><textarea id="translations" class="field font-mono text-xs" rows="5" spellcheck="false">${esc(JSON.stringify(draft.translations, null, 2))}</textarea></details><p class="note mt-4">Les originaux et les scores restent conservés. Le choix « Français » bloque la création s’il manque une traduction ou si son original a changé. Les traductions automatiques permettent les essais techniques ; renseignez reviewed_by uniquement après une relecture humaine avant la collecte réelle. Les titres indicatifs dans les lignes ne remplacent pas les identifiants.</p></section>
<section class="border-t border-line pt-8"><h2 class="text-3xl mb-5">Questions après les évaluations</h2><p class="note mb-4">Les habitudes puis les préparations précédentes sont recueillies après les recettes. Les réponses peuvent être refusées. Cette mesure descriptive n’est pas une échelle validée d’expertise. Modifier les libellés nécessite de geler une nouvelle version avant collecte.</p><label class="label" for="questionnaire">Questionnaire — libellés français, identifiants et codage conservés</label><textarea id="questionnaire" class="field font-mono text-xs" rows="10" spellcheck="false">${esc(JSON.stringify(draft.questionnaire,null,2))}</textarea><button type="button" id="preview-questionnaire" class="btn btn-secondary mt-4">Prévisualiser les questions</button><div id="questionnaire-preview" class="mt-5"></div></section>\n<div class="flex flex-wrap items-center gap-4"><button class="btn" id="save">Vérifier et enregistrer le brouillon</button><span id="saved" class="note" role="status">Brouillon chargé.</span></div></form>
<section class="border-t border-line pt-8 mt-10"><p class="eyebrow mb-3">03 / Ouvrir une nouvelle version</p><h2 class="text-3xl mb-5">Figer avant de recueillir.</h2><p class="note mb-5">Une nouvelle version reçoit son propre lien et une base vide. Les versions conservent leurs paramètres d’origine. En préproduction, l’ouverture et les invitations se gèrent séparément dans les accès. La sélection manuelle est identifiée comme exploratoire.</p><form id="publish-form" class="max-w-2xl space-y-4">${state.cloud ? `<label class="label" for="kind">Usage de la version</label><select id="kind" class="field"><option value="research">Recherche — fermée en attente de validations</option><option value="qa">Test technique — comptes de test uniquement</option></select>` : ""}<label class="label" for="reason">Motif de cette version</label><input id="reason" class="field" minlength="3" maxlength="1000" required placeholder="Ex. pilote court : 6 paires par personne"><button id="publish" class="btn">Créer une nouvelle version</button></form><div id="published" class="mt-5" role="status"></div></section>
<section class="mt-10 border-t border-line pt-8"><h2 class="text-3xl mb-5">Versions conservées</h2><div class="space-y-4">${
    state.catalog.versions.length
      ? state.catalog.versions
          .slice()
          .reverse()
          .map(
            (v) =>
              `<article class="border-b border-line pb-4"><p class="eyebrow">${v.id === state.catalog.active ? "Version active" : "Version conservée"} · ${esc(v.id)}</p><h3 class="text-xl mt-2">${esc(v.title)}</h3><p class="note">${v.total_pairs} paires · ${v.lists} liste(s) · ${v.trials_per_participant} évaluations par personne</p>${v.archived ? '<p class="note mt-3">Version archivée : données conservées, consultation avec l’image d’origine.</p>' : `<div class="flex flex-wrap gap-5 mt-3"><a class="underline text-sm" href="/etudes/${v.id}/">Lien participant ↗</a><a class="underline text-sm" href="/etudes/${v.id}/admin">Paires, recherche et exports ↗</a></div>`}</article>`,
          )
          .join("")
      : '<p class="note">Aucune version créée. Le brouillon n’est pas encore une étude ouverte.</p>'
  }</div></section>`;
  document.querySelector("#lock").onclick = () => {
    key = "";
    if (window.chartLogout) { window.chartLogout(); return; }
    location.reload();
  };
  document.querySelector("#configuration").oninput = () => {
    document.querySelector("#publish").disabled = true;
    document.querySelector("#saved").textContent =
      "Modifications non enregistrées.";
    updateSummary();
  };
  document.querySelector("#configuration").onsubmit = save;
  document.querySelector("#publish-form").onsubmit = publish;
  document.querySelector("#download").onclick = download;
  document.querySelector("#reload").onclick = async () => {
    if (
      !confirm(
        "Relire le fichier local ? Les modifications non enregistrées de cette page seront perdues.",
      )
    )
      return;
    try {
      state = await api("/api/settings");
      render();
    } catch (e) {
      error(e);
    }
  };
  document.querySelector("#import").onchange = async (e) => {
    try {
      const file = e.target.files[0];
      if (!file) return;
      if (file.size > 2_000_000) throw Error("Le fichier dépasse 2 Mo.");
      const value = JSON.parse(await file.text());
      if (
        value.schema_version !== "pzt-editable/2.0" ||
        !value.settings ||
        !Array.isArray(value.pairs)
      )
        throw Error("Format attendu : pzt-editable/2.0.");
      state.draft = value;
      render();
      document.querySelector("#publish").disabled = true;
      document.querySelector("#saved").textContent =
        "Fichier importé : vérifiez puis enregistrez.";
    } catch (e) {
      error(e);
    }
  };
  document.querySelector("#preview-questionnaire").onclick = () => {
    try {
      const q=JSON.parse(document.querySelector("#questionnaire").value);
      document.querySelector("#questionnaire-preview").innerHTML='<h3 class="text-2xl mb-4">'+esc(q.title)+'</h3><ol class="space-y-4">'+state.questionnaire_order.map(k=>q.labels[k]).map(l=>'<li class="note">'+esc(l)+'</li>').join('')+'</ol><p class="note mt-5">'+esc(q.familiarity_question)+'</p><p class="note mt-4">Les questions professionnelles sont conditionnelles. Chaque question affichée demande une réponse pour poursuivre.</p>';
    } catch(e) { error(e); }
  };
  updateSummary();
}
function collect() {
  const value = structuredClone(draft),
    s = value.settings;
  for (const n of [
    "total_pairs",
    "pairs_per_participant",
    "target_per_list",
    "minimum_per_list",
  ])
    s[n] = Number(document.querySelector("#" + n).value);
  for (const n of ["title", "seed", "question", "recipe_language"])
    s[n] = document.querySelector("#" + n).value;
  s.phases = Object.keys(labels).filter(
    (p) => document.querySelector("#phase-" + p).checked,
  );
  s.delays_seconds = Object.fromEntries(
    Object.keys(labels).map((p) => [
      p,
      Number(document.querySelector("#delay-" + p).value),
    ]),
  );
  value.questionnaire = JSON.parse(document.querySelector("#questionnaire").value);
  value.pairs = JSON.parse(document.querySelector("#pairs").value);
  value.translations = JSON.parse(
    document.querySelector("#translations").value,
  );
  return value;
}
function updateSummary() {
  try {
    const s = collect().settings;
    const count = s.total_pairs / s.pairs_per_participant;
    document.querySelector("#summary").innerHTML = [
      [s.total_pairs, "paires au total"],
      [Number.isInteger(count) ? count : "—", "listes distinctes"],
      [s.pairs_per_participant * s.phases.length, "évaluations par personne"],
      [
        Number.isInteger(count) ? count * s.target_per_list : "—",
        "participants visés",
      ],
    ]
      .map(
        ([v, l]) =>
          `<div><p class="font-mono text-3xl">${v}</p><p class="note">${l}</p></div>`,
      )
      .join("");
  } catch {
    document.querySelector("#saved").textContent =
      "Le JSON doit être corrigé avant l’enregistrement.";
  }
}
async function save(e) {
  e.preventDefault();
  document.querySelector("#error").textContent = "";
  const button = document.querySelector("#save");
  button.disabled = true;
  try {
    state = await api("/api/settings", {
      method: "PUT",
      body: JSON.stringify({ revision: state.revision, draft: collect() }),
    });
    render();
    document.querySelector("#saved").textContent =
      "Brouillon vérifié et enregistré. Les études existantes sont inchangées.";
  } catch (e) {
    error(e);
    button.disabled = false;
  }
}
async function publish(e) {
  e.preventDefault();
  if (
    !confirm(
      "Créer une nouvelle version avec une base de réponses vide et la préparer pour une ouverture distincte ?",
    )
  )
    return;
  const button = document.querySelector("#publish");
  button.disabled = true;
  button.textContent = "Validation des paires et création…";
  document.querySelector("#error").textContent = "";
  try {
    const result = await api("/api/settings/publish", {
      method: "POST",
      body: JSON.stringify({
        revision: state.revision,
        reason: document.querySelector("#reason").value,
        kind: document.querySelector("#kind")?.value || "research",
      }),
    });
    state = await api("/api/settings");
    render();
    document.querySelector("#published").innerHTML =
      `<p class="note">Version créée. Aucune réponse n’a été déplacée.</p><a class="btn mt-3" href="${state.cloud ? "/admin/operations" : result.participant_url}">Gérer la version ↗</a>`;
  } catch (e) {
    error(e);
    button.disabled = false;
    button.textContent = "Créer et activer une nouvelle version";
  }
}
function download() {
  try {
    const blob = new Blob([JSON.stringify(collect(), null, 2) + "\n"], {
      type: "application/json",
    });
    const url = URL.createObjectURL(blob),
      a = document.createElement("a");
    a.href = url;
    a.download = "experience.json";
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (e) {
    error(e);
  }
}
if (!window.chartReady) document.querySelector("#login").onsubmit = async (e) => {
  e.preventDefault();
  key = document.querySelector("#token").value.trim();
  try {
    state = await api("/api/settings");
    render();
  } catch (e) {
    key = "";
    error(e);
  }
};

if (window.chartReady) { main.innerHTML = '<p class="note">Chargement…</p>'; window.chartReady.then(async () => { state = await api("/api/settings"); render(); }).catch(error); }
