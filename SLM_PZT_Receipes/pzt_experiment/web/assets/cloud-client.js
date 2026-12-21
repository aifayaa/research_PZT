"use strict";
const participantPage = location.pathname.startsWith('/participer') || (/^\/etudes\//.test(location.pathname) && !/\/admin(?:\/|$)/.test(location.pathname));
window.chartReady = fetch("/api/account"+(participantPage?'?participant=1':''), {credentials:"same-origin"}).then(async r => {
  if (!r.ok) throw Error("Connexion momentanément indisponible.");
  const value = await r.json();
  window.chartAccount = value;
  if (value.auth_kind === 'invitation') document.querySelectorAll('a[href="/compte"]').forEach(a=>a.href='/participer/espace');
  return value;
});
window.chartFetch = async (path, options = {}) => {
  let user = await window.chartReady;
  const url = new URL(path, location.href);
  if (url.origin !== location.origin) throw Error("Adresse non autorisée.");
  // Email authentication uses the account identity, never the participant identity.
  // Both cookies can coexist when a team member is also trying the study.
  if (participantPage && url.pathname.startsWith('/auth/')) {
    const accountResponse = await fetch('/api/account', {credentials:'same-origin'});
    if (!accountResponse.ok) throw Error('Connexion momentanément indisponible.');
    const account = await accountResponse.json();
    user = account.auth_kind === 'invitation' ? {} : account;
  }
  const headers = new Headers(options.headers || {});
  if (user.csrf) headers.set("X-Chart-CSRF", user.csrf);
  if (user.auth_kind === 'invitation' && url.pathname === '/api/account') url.searchParams.set('participant','1');
  const response = await fetch(url.pathname+url.search, {...options, headers, credentials:"same-origin"});
  if ([401,428].includes(response.status) && !url.pathname.startsWith("/auth/")) {
    let notice = document.querySelector("#reconnect");
    if (!notice) { notice = document.createElement("p"); notice.id="reconnect"; notice.className="note shell py-5"; notice.setAttribute("role","alert"); document.querySelector("main").before(notice); }
    const invited = user.auth_kind === 'invitation' || (user.participant_access && participantPage);
    notice.replaceChildren(document.createTextNode(invited ? "Votre accès a expiré ou a été retiré. Les réponses déjà enregistrées sont conservées, sauf demande de suppression. " : "Votre connexion doit être confirmée. Les réponses déjà enregistrées sont conservées. "));
    const link = document.createElement("a"); link.className="underline"; link.textContent=invited?"Reprendre avec mon invitation":"Confirmer ma connexion"; link.href=invited?'/participer':"/auth/login?next="+encodeURIComponent(location.pathname); notice.append(link);
  }
  return response;
};

window.chartLogout = async () => { const u=await window.chartReady; const r = await window.chartFetch(u.auth_kind==='invitation'?'/participer/quitter':"/auth/logout", {method:"POST"}); if (!r.ok) throw Error("Déconnexion impossible."); location.href = (await r.json()).logout_url; };
