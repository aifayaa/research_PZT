"use strict";
const main = document.querySelector("#main");
const studyBase = location.pathname.match(/^\/etudes\/[^/]+/)?.[0] || "";
const phaseLabel = {
  titles: "Titres",
  ingredients: "Ingrédients",
  full: "Recettes complètes",
};
let config, timer, currentTrial;
let journeyStage='consent', journeyDetail='';
const escape = (value) =>
  String(value).replace(
    /[&<>"']/g,
    (char) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        char
      ],
  );
const showError = (error) => {
  let target=main.querySelector('[data-inline-error]');
  if(!target){target=document.createElement('div');target.dataset.inlineError='';target.setAttribute('role','alert');target.tabIndex=-1;(main.querySelector('form')||main).prepend(target);}
  target.innerHTML=`<p class="error">${escape(error.message || error)}</p>`;
  target.focus();
};
const clearError = () => {
  document.querySelector("#error").replaceChildren();
  main.querySelector('[data-inline-error]')?.remove();
};
async function api(path, options = {}) {
  let response;
  try { response = await (window.chartFetch || fetch)(studyBase + path, {
    ...options,
    headers: { "Content-Type": "application/json", ...options.headers },
  }); } catch(error) {
    if(error instanceof TypeError)throw new Error('Connexion interrompue. La confirmation d’enregistrement n’a pas été reçue. Réessayez ou rechargez pour retrouver les réponses confirmées.');
    throw error;
  }
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(
      typeof data.detail === "string"
        ? data.detail
        : "Vérifiez les champs obligatoires.",
    );
    error.status = response.status;
    throw error;
  }
  return data;
}
function focusHeading() {
  const decisionMode=journeyStage==='ratings';
  document.body.classList.toggle('decision-mode',decisionMode);
  if(config?.journey==='example-v4'&&!decisionMode&&journeyStage!=='done'){
    main.querySelector('[data-journey-progress]')?.remove();
    const steps=[['consent','Informations'],['profile','Habitudes'],['instructions','Consigne'],['ratings','Évaluations'],['familiarity','Préparations précédentes']];
    const nav=document.createElement('nav');nav.dataset.journeyProgress='';nav.setAttribute('aria-label','Parcours de participation');
    nav.innerHTML=`<ol class="journey-progress">${steps.map(([id,label],i)=>`<li ${journeyStage===id?'aria-current="step"':''}><span>${i+1}. ${label}</span></li>`).join('')}</ol>${journeyDetail?`<p class="note mb-5" role="status">${escape(journeyDetail)}</p>`:''}`;
    main.prepend(nav);
  }
  const heading = main.querySelector("h1");
  if (heading) {
    heading.tabIndex = -1;
    heading.focus({ preventScroll: true });
  }
  window.scrollTo(0, 0);
}
function participationInformation() {
  const localTest = !config.account_bound && config.mode === 'debug';
  const notice = localTest
    ? 'Il s’agit d’une session de test interne. Les délais sont raccourcis. Les réponses seront exclues des résultats statistiques.'
    : config.governance.consent_text;
  const contact = config.account_bound
    ? `<p class="note mt-4">Responsable : ${escape(config.governance.controller || "Study controller")} · ${escape(config.governance.contact || "Contact details are provided by the study operator")}. ${escape(config.retention_notice)} <a class="underline" href="/confidentialite" target="_blank" rel="noopener">Informations et données (nouvel onglet)</a></p>`
    : config.governance.contact
      ? `<p class="note mt-4">Responsable : ${escape(config.governance.controller)} · Contact : ${escape(config.governance.contact)} · Conservation : ${escape(config.governance.retention_days)} jours.</p>`
      : '<p class="note mt-4">Les données de test restent sur ce Mac jusqu’à leur suppression par le chercheur. Le recrutement externe n’est pas ouvert.</p>';
  return `<p class="note mb-5">Votre participation est volontaire. Vos réponses et temps de réponse sont enregistrés sous un identifiant pseudonyme pour cette étude. Vous pouvez arrêter à tout moment et demander la suppression de vos réponses.</p>
    <details class="mb-6 border-b border-line"><summary class="cursor-pointer text-sm min-h-10 underline">Informations sur l’étude et vos données</summary>
    <div class="pb-4"><p class="note">${escape(notice)}</p><p class="note mt-4">Les données comprennent vos évaluations, votre confiance, vos habitudes culinaires, les plats déjà préparés, vos commentaires facultatifs et vos temps de réponse. Les questions obligatoires doivent être renseignées ; le métier et les commentaires sont facultatifs. Vos réponses sont pseudonymisées : elles portent un identifiant de participation. Il ne s’agit pas d’un anonymat complet : un rapprochement technique reste possible pour les personnes habilitées, notamment pour la reprise et la suppression de vos réponses. Ne renseignez pas votre employeur ni d’autres informations permettant de vous identifier dans les commentaires.</p>${contact}</div></details>`;
}
function intro() {
  if (config.journey === 'example-v4') { exampleConsent(); return; }
  main.innerHTML = `<div class="grid lg:grid-cols-[1.15fr_1fr] gap-12 lg:gap-24 reveal">
    <section><p class="eyebrow mb-6">Instructions</p><h1 class="text-5xl sm:text-6xl leading-[1.08] tracking-tight">Avant de commencer.</h1><p class="text-lg leading-relaxed text-muted mt-7 max-w-lg">Lisez les deux recettes présentées, puis répondez à la question affichée.</p><p class="note mt-5 max-w-lg">Vous comparerez ${config.total_pairs} paires de recettes en ${config.phases.length} étape(s), avec davantage d’informations à chaque étape. </p>
    <ol class="mt-10 border-t border-line">${config.phases.map((p, i) => `<li class="flex gap-5 py-4 border-b border-line"><span class="eyebrow">0${i + 1}</span><div><span class="text-sm">${phaseLabel[p]}</span><p class="note">${{ titles: "Lisez les titres.", ingredients: "Découvrez les ingrédients.", full: "Lisez aussi les étapes de préparation." }[p]}</p></div></li>`).join("")}</ol><p class="note mt-5">${config.total_trials} évaluations · Vous pouvez faire une pause et reprendre votre session.</p></section>
    <section class="lg:pt-10"><h2 class="text-3xl mb-5">Avant de commencer</h2>${participationInformation()}
    <form id="enroll" class="space-y-5"><label class="flex gap-3 items-start text-sm leading-relaxed"><input class="mt-1 w-5 h-5 shrink-0" type="checkbox" name="adult" required>J’ai au moins 18 ans.</label><label class="flex gap-3 items-start text-sm leading-relaxed"><input class="mt-1 w-5 h-5 shrink-0" type="checkbox" name="language" required>Je peux lire aisément des recettes en ${config.recipe_language === "fr" ? "français" : "anglais"}.</label>${config.has_questionnaire ? "" : `<div><label class="label" for="experience">Quelle est votre expérience en cuisine ?</label><select class="field" id="experience" name="cooking_experience" required><option value="">Choisissez votre niveau</option><option value="1">1 — Très peu</option><option value="2">2 — Cuisine occasionnelle</option><option value="3">3 — Cuisine régulière à la maison</option><option value="4">4 — Cuisine à la maison, niveau confirmé</option><option value="5">5 — Expérience professionnelle</option></select></div>`}<label class="flex gap-3 items-start text-sm leading-relaxed"><input class="mt-1 w-5 h-5 shrink-0" type="checkbox" name="consent" required>J’ai pris connaissance des informations sur l’étude et j’accepte de participer.</label><button class="btn w-full" type="submit">Commencer <span aria-hidden="true">→</span></button></form>
    ${config.account_bound ? "" : `<details class="mt-7 border-t border-line pt-5"><summary class="cursor-pointer text-sm min-h-10">Vous avez déjà un code de reprise ?</summary><form id="recover" class="mt-3 space-y-3"><label class="label" for="recovery">Votre code privé de reprise</label><input id="recovery" class="field font-mono" name="recovery_code" autocomplete="off" required minlength="32"><button class="btn btn-secondary w-full">Reprendre ma session</button></form></details>`}</section></div>`;
  document
    .querySelector("#enroll")
    .addEventListener("submit", async (event) => {
      event.preventDefault();
      clearError();
      const button = event.target.querySelector("button");
      button.disabled = true;
      const form = new FormData(event.target);
      try {
        const session = await api("/api/sessions", {
          method: "POST",
          body: JSON.stringify({
            consent: form.has("consent"),
            adult: form.has("adult"),
            english: config.recipe_language !== "fr" && form.has("language"),
            french: config.recipe_language === "fr" && form.has("language"),
            ...(config.has_questionnaire ? {} : {cooking_experience: Number(form.get("cooking_experience"))}),
          }),
        });
        if (config.account_bound) { await loadTrial(); return; }
        main.innerHTML = `<section class="max-w-2xl mx-auto py-8"><p class="eyebrow mb-5">Votre session est prête</p><h1 class="text-4xl mb-6">Retrouvez votre progression.</h1><p class="note mb-5">Ce navigateur mémorise votre session. Conservez ce code privé pour reprendre dans un autre navigateur ou vous retirer plus tard. Toute personne disposant du code peut accéder à votre session.</p><label class="label" for="saved-code">Code de reprise</label><input id="saved-code" class="field font-mono text-sm" readonly value="${escape(session.recovery_code)}"><div class="flex flex-wrap gap-3 mt-6"><button id="download-code" class="btn btn-secondary">Enregistrer le code de reprise</button><button id="continue" class="btn">Voir la première paire →</button></div></section>`;
        document.querySelector("#download-code").onclick = () => {
          const url = URL.createObjectURL(
            new Blob([session.recovery_code], { type: "text/plain" }),
          );
          const a = document.createElement("a");
          a.href = url;
          a.download = "pzt-code-prive-reprise.txt";
          a.click();
          setTimeout(() => URL.revokeObjectURL(url), 1000);
        };
        document.querySelector("#continue").onclick = () =>
          loadTrial().catch(showError);
        focusHeading();
      } catch (error) {
        showError(error);
        button.disabled = false;
      }
    });
  document
    .querySelector("#recover")
    ?.addEventListener("submit", async (event) => {
      event.preventDefault();
      clearError();
      try {
        await api("/api/recover", {
          method: "POST",
          body: JSON.stringify({
            recovery_code: new FormData(event.target)
              .get("recovery_code")
              .trim(),
          }),
        });
        await loadTrial();
      } catch (error) {
        showError(error);
      }
    });
}
function workloadNotice() {
  const w=config.workload;
  if (!w || ![w.profile_min,w.profile_max,w.familiarity_min,w.familiarity_max].every(Number.isInteger)) throw new Error('Le volume du questionnaire est indisponible.');
  const range=(min,max)=>min===max?String(min):`${min} à ${max}`;
  return `Le parcours comprend ${range(w.profile_min,w.profile_max)} questions sur vos habitudes, selon votre pratique professionnelle (métier facultatif), et ${range(w.familiarity_min,w.familiarity_max)} questions finales sur les plats déjà préparés, une par recette distincte.`;
}
function ratingProgress(trial) {
  const phase=config.phases.indexOf(trial.phase);
  if (phase<0 || !Number.isInteger(trial.completed) || trial.completed<0 || trial.completed>=trial.total) throw new Error('Progression de la session invalide.');
  const pair=config.trial_order==='pair-major/1.0'?Math.floor(trial.completed/config.phases.length)+1:trial.completed%config.total_pairs+1;
  return `<p class="note mb-5" role="status">Comparaison ${pair} / ${config.total_pairs} · Étape ${phase+1} / ${config.phases.length} : ${escape(phaseLabel[trial.phase])} · ${trial.completed} / ${trial.total} évaluations enregistrées.${config.technical_test||config.mode==='debug'?' Test technique · exclu des analyses.':''}</p>`;
}
function exampleConsent() {
  journeyStage='consent';journeyDetail='L’accès à cette page ne vaut pas consentement. Vous choisissez ci-dessous de participer.';
  main.innerHTML = `<section class="max-w-2xl mx-auto"><p class="eyebrow mb-5">Votre participation</p><h1 class="text-4xl mb-6">Avant de continuer.</h1><p class="note mb-5">${workloadNotice()} Vous lirez ensuite une consigne et évaluerez ${config.total_pairs} paires de recettes en ${config.phases.length} étapes (${config.total_trials} évaluations, avec une note de pertinence et de confiance à chaque fois). Vous pouvez faire une pause et reprendre dans le même navigateur.</p>${participationInformation()}<form id="example-consent" class="space-y-5"><label class="flex gap-3 items-start text-sm"><input class="w-5 h-5 shrink-0" type="checkbox" name="adult" required>J’ai au moins 18 ans.</label><label class="flex gap-3 items-start text-sm"><input class="w-5 h-5 shrink-0" type="checkbox" name="language" required>Je peux lire aisément des recettes en ${config.recipe_language === 'fr' ? 'français' : 'anglais'}.</label><label class="flex gap-3 items-start text-sm"><input class="w-5 h-5 shrink-0" type="checkbox" name="consent" required>J’ai pris connaissance des informations sur l’étude et j’accepte de participer.</label><button class="btn w-full">Accepter et continuer</button></form></section>`;
  document.querySelector('#example-consent').onsubmit = async event => {
    event.preventDefault(); clearError(); const button=event.target.querySelector('button');button.disabled=true;
    const values=new FormData(event.target);
    try { await api('/api/sessions',{method:'POST',body:JSON.stringify({adult:values.has('adult'),consent:values.has('consent'),french:config.recipe_language==='fr'&&values.has('language'),english:config.recipe_language!=='fr'&&values.has('language')})}); await loadTrial(); }
    catch(error){showError(error);button.disabled=false;}
  };focusHeading();
}
function exampleInstructions() {
  journeyStage='instructions';journeyDetail='Vos choix concernant les habitudes sont enregistrés. Lisez la consigne avant les évaluations.';
  const task=config.task;
  const sequence=task.sequence || 'Vous verrez d’abord les titres, puis les ingrédients, puis les recettes complètes, selon les étapes annoncées.';
  main.innerHTML=`<section class="max-w-2xl mx-auto"><p class="eyebrow mb-5">Consigne</p><h1 class="text-4xl mb-6">Ce que vous allez faire.</h1><p class="text-lg leading-relaxed mb-7">${escape(task.instructions)}</p><div class="border-y border-line py-6 mb-7"><h2 class="text-2xl mb-4">Un exemple</h2><p class="note">${escape(task.example)}</p></div><p class="note mb-5">${escape(sequence)} Utilisez les informations affichées pour répondre.</p><h2 class="text-2xl mb-4">${escape(config.question)}</h2><p class="note mb-4">L’échelle va de 1 (« ${escape(task.rating_low)} ») à 6 (« ${escape(task.rating_high)} »). Vous indiquerez aussi votre confiance dans chaque évaluation.</p><p class="note mb-7">${config.total_trials} évaluations. Chaque réponse est enregistrée quand vous continuez. Vous pouvez faire une pause et reprendre.</p><button id="start-ratings" class="btn w-full">Commencer les évaluations</button></section>`;
  document.querySelector('#start-ratings').onclick=async event=>{event.target.disabled=true;clearError();try{await api('/api/instructions/acknowledge',{method:'POST',body:'{}'});await loadTrial();}catch(error){showError(error);event.target.disabled=false;}};
  focusHeading();
}
function recipe(value, role) {
  return `<article class="recipe"><p class="eyebrow">Recette ${role}</p><h2>${escape(value.title)}</h2>${value.ingredients ? `<h3>Ingrédients</h3><ul>${value.ingredients.map((line) => `<li>${escape(line)}</li>`).join("")}</ul>` : ""}${value.instructions ? `<h3>Préparation</h3><ol>${value.instructions.map((line) => `<li>${escape(line.replace(/^\s*-\s/, ""))}</li>`).join("")}</ol>` : ""}</article>`;
}
function presentedPair(trial) {
  const roles=config.task?.presentation_roles;
  if (!roles) return {A:trial.stimulus.source,B:trial.stimulus.target};
  if (!['source','target'].includes(roles.A) || !['source','target'].includes(roles.B) || roles.A===roles.B) {
    throw new Error('Contrat de présentation A/B invalide.');
  }
  return {A:trial.stimulus[roles.A],B:trial.stimulus[roles.B]};
}
function scale(name, title, low, high) {
  return `<fieldset><legend class="text-sm font-medium">${title}</legend><div class="rating-grid">${[1, 2, 3, 4, 5, 6].map((n) => `<label class="rating-option"><input type="radio" name="${name}" value="${n}" required aria-label="${n}${n === 1 ? " — " + low : n === 6 ? " — " + high : ""}"><span>${n}</span></label>`).join("")}</div><div class="flex justify-between gap-4 mt-2 text-xs text-muted"><span>1 · ${low}</span><span class="text-right">6 · ${high}</span></div></fieldset>`;
}
function nextActionLabel(trial) {
  if (config.trial_order !== 'pair-major/1.0') return 'Enregistrer et continuer';
  if (trial.phase === 'ingredients') return 'Enregistrer et voir les préparations';
  return trial.completed + 1 >= trial.total
    ? 'Enregistrer et terminer les évaluations'
    : 'Enregistrer et passer à la comparaison suivante';
}
async function loadTrial() {
  if (config.journey === 'example-v4') {
    const journey = await api('/api/journey');
    if (journey.stage === 'profile') { await showQuestionnaire(true); return; }
    if (journey.stage === 'instructions') { exampleInstructions(); return; }
  }
  clearTimeout(timer);
  clearError();
  currentTrial = await api("/api/trial");
  const trial = currentTrial;
  if (trial.done) {
    if (trial.has_questionnaire && await showQuestionnaire()) return;
    main.innerHTML = `<section class="max-w-2xl mx-auto py-12"><h1 class="text-5xl">Merci pour <br>votre participation.</h1><p class="note mt-6">Votre participation est terminée. Toutes vos réponses ont été enregistrées. Vous pouvez fermer cette page.</p></section>`;
    journeyStage='done';journeyDetail='';
    focusHeading();
    return;
  }
  journeyStage='ratings';journeyDetail='';
  const presented=presentedPair(trial);
  const actionLabel=nextActionLabel(trial);
  main.innerHTML = `<div class="reveal decision-surface"><h1 class="sr-only">Évaluer deux recettes</h1>${ratingProgress(trial)}<div class="grid md:grid-cols-2 gap-8 md:gap-12">${recipe(presented.A, "A")}${recipe(presented.B, "B")}</div>
  <section class="mt-8 pt-7 border-t border-line"><div class="grid lg:grid-cols-[1fr_1.1fr] gap-8 lg:gap-16"><div><h2 class="text-2xl sm:text-3xl leading-snug">${escape(config.question)}</h2></div><form id="rating-form" class="space-y-6">${scale("rating", config.task?.rating_label || "Facilité d’adaptation", config.task?.rating_low || "Très difficile", config.task?.rating_high || "Très facile")}${scale("confidence", "Confiance dans votre évaluation", "Très incertain·e", "Très confiant·e")}<details><summary class="text-sm cursor-pointer min-h-10">Ajouter un commentaire facultatif</summary><label class="label" for="comment">Qu’est-ce qui a influencé votre évaluation ? Sans information permettant de vous identifier.</label><textarea class="field" id="comment" name="comment" rows="2" maxlength="2000"></textarea></details><p id="delay" class="note" aria-live="polite" hidden></p><div class="flex justify-end"><button id="save" class="btn" disabled>${escape(actionLabel)}</button></div></form></div></section></div>`;
  const started = performance.now(),
    delay = trial.remaining_delay_ms + 50;
  const updateDelay = () => {
    const remaining = Math.max(
      0,
      Math.ceil((delay - (performance.now() - started)) / 1000),
    );
    const delayNotice=document.querySelector("#delay");
    delayNotice.hidden=remaining===0;
    delayNotice.textContent=remaining ? `Prenez le temps de lire · ${remaining}s` : "";
    document.querySelector("#save").disabled = remaining > 0;
    if (remaining) timer = setTimeout(updateDelay, 200);
  };
  updateDelay();
  focusHeading();
  document
    .querySelector("#rating-form")
    .addEventListener("submit", async (event) => {
      event.preventDefault();
      clearError();
      const save = document.querySelector("#save");
      save.disabled = true;
      save.textContent = "Enregistrement…";
      const values = new FormData(event.target);
      try {
        await api("/api/responses", {
          method: "POST",
          body: JSON.stringify({
            trial_id: trial.trial_id,
            rating: Number(values.get("rating")),
            confidence: Number(values.get("confidence")),
            comment: values.get("comment") || "",
          }),
        });
        await loadTrial();
      } catch (error) {
        showError(error);
        save.disabled = false;
        save.textContent = "Réessayer l’enregistrement";
      }
    });
}
async function showQuestionnaire(beforeRatings = false) {
  const state = await api('/api/questionnaire');
  if (state.done || (beforeRatings && state.profile_complete)) return false;
  const q = state.instrument;
  if (!state.profile_complete) {
    journeyStage='profile';journeyDetail=`${Object.keys(state.answers).length} / ${q.fields.length} réponses enregistrées.`;
    const field = q.fields.find(f => !Object.hasOwn(state.answers, f.id));
    if (!field) {
      await api('/api/questionnaire/profile', {method:'POST',body:JSON.stringify({complete:true})});
      if (beforeRatings) { await loadTrial(); return true; }
      return showQuestionnaire();
    }
    const control = field.kind === 'choice'
      ? `<select id="profile-value" class="field" required><option value="">Choisissez une réponse</option>${Object.entries(field.options).map(([v,l])=>`<option value="${escape(v)}">${escape(l)}</option>`).join('')}</select>`
      : `<input id="profile-value" class="field" ${field.kind === 'text' ? 'type="text" maxlength="100" autocomplete="off"' : `type="number" min="0" max="${{years:100,days:7,count:1000}[field.kind]}" step="${field.kind==='years'?'0.1':'1'}" inputmode="${field.kind==='years'?'decimal':'numeric'}"`} ${field.id === "job_title" ? "" : "required"}>`;
    main.innerHTML = `<section class="max-w-2xl mx-auto"><p class="eyebrow mb-5">${beforeRatings ? "Avant les évaluations" : "Quelques questions pour terminer"}</p><h1 class="text-4xl mb-6">${escape(q.title)}</h1><p class="note mb-7">Chaque réponse est enregistrée lorsque vous continuez.</p><form id="profile-form" class="space-y-5"><label class="label" for="profile-value">${escape(field.label)}</label>${control}<div class="flex justify-end"><button class="btn">Enregistrer et continuer</button></div></form><p class="note mt-6" role="status">${Object.keys(state.answers).length} réponse(s) enregistrée(s).</p><button id="withdraw" class="underline text-sm min-h-10 mt-5">Me retirer et supprimer cette session</button></section>`;
    const save = async () => {
      clearError(); const form=document.querySelector('#profile-form');
      form.querySelectorAll('button').forEach(b=>b.disabled=true);
      const input=document.querySelector('#profile-value');
      const value=['years','days','count'].includes(field.kind)?Number(input.value):input.value.trim();
      const answer = field.id === 'job_title' && value === '' ? {status:'declined',value:null} : {status:'answered',value};
      try { await api('/api/questionnaire/profile',{method:'POST',body:JSON.stringify({answers:{[field.id]:answer}})});await loadTrial(); }
      catch(e){showError(e);form.querySelectorAll('button').forEach(b=>b.disabled=false);}
    };
    document.querySelector('#profile-form').onsubmit=e=>{e.preventDefault();save();};
  } else {
    journeyStage='familiarity';journeyDetail=`${Object.keys(state.familiarity).length} / ${state.recipes.length} réponses enregistrées sur les préparations précédentes.`;
    const item=state.recipes.find(r=>!Object.hasOwn(state.familiarity,r.recipe_id));
    main.innerHTML=`<section class="max-w-2xl mx-auto"><p class="eyebrow mb-5">${Object.keys(state.familiarity).length+1} / ${state.recipes.length}</p><h1 class="text-4xl mb-6">Vos préparations précédentes</h1><h2 class="text-2xl mb-5">${escape(item.title)}</h2><details class="mb-6"><summary class="underline min-h-10 cursor-pointer">Revoir la recette</summary>${recipe(item,'')}</details><form id="familiarity-form" class="space-y-5"><label class="label" for="familiarity-value">${escape(q.familiarity_question)}</label><select id="familiarity-value" class="field" required><option value="">Choisissez une réponse</option>${Object.entries(q.familiarity_options).filter(([value])=>value!== 'declined').map(([v,l])=>`<option value="${escape(v)}">${escape(l)}</option>`).join('')}</select><div class="flex justify-end"><button class="btn">Enregistrer et continuer</button></div></form><button id="withdraw" class="underline text-sm min-h-10 mt-7">Me retirer et supprimer cette session</button></section>`;
    document.querySelector('#familiarity-form').onsubmit=async e=>{
      e.preventDefault();clearError();const b=e.target.querySelector('button');b.disabled=true;
      try{await api('/api/questionnaire/familiarity',{method:'POST',body:JSON.stringify({recipe_id:item.recipe_id,answer:document.querySelector('#familiarity-value').value})});await loadTrial();}catch(e){showError(e);b.disabled=false;}
    };
  }
  bindWithdraw();focusHeading();return true;
}
function bindWithdraw() {
  document.querySelector("#withdraw").onclick = async () => {
    if (
      !confirm(
        "Supprimer cette session et toutes ses réponses ? Cette action est irréversible.",
      )
    )
      return;
    try {
      await api("/api/session", { method: "DELETE" });
      clearTimeout(timer);
      if (config.account_bound) { location.href = window.chartAccount?.auth_kind === "invitation" ? "/participer" : "/compte"; return; }
      intro();
      focusHeading();
    } catch (error) {
      showError(error);
    }
  };
}
async function start() {
  config = await api("/api/config");
  document.title = "Session";
  document.querySelector("#mode").textContent =
    (config.technical_test || config.mode === "debug") ? "Test technique · exclu des analyses" : "Session";
  if (config.account_bound && !config.technical_test) document.querySelector("#mode").remove();
  if (config.has_session) await loadTrial();
  else intro();
}
start().catch((error) => {
  main.innerHTML =
    '<h1 class="text-3xl mb-4">La session est indisponible.</h1><p class="note">Aucune réponse n’a été envoyée. Rechargez la page ou contactez le responsable.</p>';
  showError(error);
});
