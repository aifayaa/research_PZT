"use strict";
const main=document.querySelector("#main");
const esc=v=>String(v).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
const fail=e=>{document.querySelector("#error").textContent=e.message;};
const contactMarkup=user=>user.contact?`<a class="underline" href="mailto:${esc(user.contact)}">Contact the study controller</a>`:`<span>Contact information is provided by the study operator.</span>`;
async function call(path,method="GET",body){const r=await window.chartFetch(path,{method,headers:{"Content-Type":"application/json"},...(body?{body:JSON.stringify(body)}:{})});const v=await r.json();if(!r.ok)throw Error(typeof v.detail==="string"?v.detail:"Vérifiez les informations saisies.");return v;}
function privacy(user){document.title="Informations et données";main.innerHTML=`<article class="max-w-2xl mx-auto"><h1 class="text-4xl mb-7">Informations et données</h1><h2 class="text-2xl mt-8 mb-4">Votre compte</h2><p class="note">Votre adresse email est utilisée pour vérifier votre compte, vous connecter et retrouver votre progression. L’accès technique au service repose sur la gestion de votre compte. AWS Cognito assure la connexion par code email ; aucun mot de passe n’est demandé.</p><h2 class="text-2xl mt-8 mb-4">Votre participation</h2><p class="note">Les sessions portent sur l’évaluation de descriptions de recettes. La participation est volontaire et réservée aux personnes majeures pouvant lire les recettes en français. Les informations propres à chaque session et votre accord sont recueillis avant toute réponse. Aucun objectif de résultat ne vous est demandé.</p><p class="note mt-4">Les réponses, votre expérience en cuisine, votre confiance, les commentaires facultatifs et les temps de réponse sont enregistrés sous un identifiant pseudonyme. Ces données portent un identifiant de participation. Aucun email n’est demandé dans le parcours public. Il ne s’agit pas d’un anonymat complet : un rapprochement technique reste possible pour les personnes habilitées à gérer votre participation, notamment pour la reprise et la suppression de vos réponses. Selon la version, des questions portent aussi sur votre activité, votre pratique et votre formation culinaires, ainsi que les plats déjà préparés. Les questions obligatoires doivent être renseignées ; le métier et les commentaires sont facultatifs ; vous pouvez arrêter et demander la suppression de votre session à tout moment. N’indiquez pas votre employeur. Ne saisissez pas de données personnelles ou sensibles dans les commentaires. La création d’un compte ne vaut pas consentement à participer.</p><h2 class="text-2xl mt-8 mb-4">Responsable et destinataires</h2><p class="note">${esc(user.controller || "Study controller")} — ${contactMarkup(user)}. L’accès aux réponses est réservé au responsable et aux personnes habilitées. Le service utilise AWS dans la région Paris pour l’hébergement et l’authentification. Aucun outil publicitaire ni mesure d’audience tiers n’est installé.</p><h2 class="text-2xl mt-8 mb-4">Conservation</h2><p class="note">Les données des sessions réelles sont conservées trois ans après leur date de clôture, annoncée avant participation. Les essais techniques sont conservés trente jours après clôture et exclus des analyses. Un compte sans participation est supprimé après douze mois d’inactivité ; les autres comptes ne sont conservés que tant qu’ils restent nécessaires aux participations associées. Les journaux techniques sont conservés trente jours. Les sauvegardes chiffrées expirent sous trente jours ; une suppression est réappliquée avant toute restauration.</p><h2 class="text-2xl mt-8 mb-4">Vos choix et vos droits</h2><p class="note">Vous pouvez faire une pause, retirer une participation ou demander la suppression de votre compte. Pour accéder à vos données, les rectifier, demander leur effacement ou la limitation de leur traitement, contactez le responsable. Vous pouvez également adresser une réclamation à la CNIL. Les cookies sont uniquement nécessaires à la connexion et à la protection de votre session.</p><p class="note mt-6">Les éventuels motifs et modalités d’un transfert de données hors de l’Union européenne doivent être documentés avant l’ouverture de la collecte réelle. Le choix d’une région AWS européenne ne constitue pas à lui seul cette vérification.</p><a href="/compte" class="btn btn-secondary mt-8">Revenir à mon espace</a></article>`;}
let countdown;
function headingFocus(root=main){const h=root.querySelector('h1,h2');h.tabIndex=-1;h.focus();}
function reviewLogin(){
 const next=new URLSearchParams(location.search).get('next')||'/compte';
 main.innerHTML=`<section class="max-w-lg mx-auto"><h1 class="text-4xl mb-6">Votre espace</h1><p class="note mb-7">Connectez-vous avec votre adresse email et votre mot de passe habituels. Aucune application d’authentification supplémentaire n’est demandée.</p>${new URLSearchParams(location.search).has('expired')?'<p class="note mb-6" role="status">La connexion précédente a expiré ou a été annulée. Vous pouvez recommencer ci-dessous.</p>':''}<a class="btn w-full" href="/auth/login?next=${encodeURIComponent(next)}">Se connecter</a><p class="note mt-6">La connexion se poursuit sur une page sécurisée. Consultez les <a class="underline" href="/confidentialite">informations sur vos données</a>.</p></section>`;
 headingFocus();
}
function emailFailure(target,error){
 const notice=target.querySelector('.email-error');notice.textContent=error.message;notice.hidden=false;notice.focus();
}
function emailForm(email='',force=false,target=main){
 clearInterval(countdown);
 const embedded=target!==main,heading=embedded?'h2':'h1';
 target.innerHTML=`<section class="${embedded?'':'max-w-lg mx-auto'}"><${heading} class="${embedded?'text-2xl':'text-4xl'} mb-6">${force?'Confirmer votre connexion':embedded?'Connexion de l’équipe':'Votre espace'}</${heading}><p class="note mb-7">${embedded?'Pour les membres de l’équipe disposant d’un accès par email. Recevez un code personnel pour vous connecter.':'Saisissez votre adresse email. Nous vous enverrons un code pour continuer, sans mot de passe.'}</p><form id="email-form" class="space-y-5"><label class="label" for="email">Email</label><input id="email" class="field" type="email" autocomplete="email" maxlength="254" required value="${esc(email)}" ${force?'readonly':''} aria-describedby="email-error"><p id="email-error" class="email-error note" role="alert" tabindex="-1" hidden></p><button type="submit" class="btn w-full">Recevoir un code par email</button></form>${embedded?'':'<p class="note mt-6">Consultez les <a class="underline" href="/confidentialite">informations sur vos données</a>. La connexion ne vous engage pas à participer.</p>'}</section>`;
 const form=target.querySelector('#email-form'),input=target.querySelector('#email');
 let pending=false;
 form.onsubmit=async e=>{
  e.preventDefault();if(pending)return;pending=true;
  const b=form.querySelector('button');b.disabled=true;target.querySelector('.email-error').hidden=true;
  try{codeForm(await call('/auth/email/start','POST',{email:input.value.trim(),next:embedded?'/compte':new URLSearchParams(location.search).get('next')||'/compte'}),force,target);}
  catch(e){emailFailure(target,e);pending=false;b.disabled=false;}
 };
 if(!embedded)headingFocus(target);
}
function codeForm(state,force=false,target=main){
 clearInterval(countdown);
 const embedded=target!==main,heading=embedded?'h2':'h1';
 target.innerHTML=`<section class="${embedded?'':'max-w-lg mx-auto'}"><${heading} class="${embedded?'text-2xl':'text-4xl'} mb-6">Vérifiez votre email</${heading}><p class="note mb-5">Saisissez le code envoyé à <span class="break-all">${esc(state.email)}</span>. Vérifiez aussi vos courriers indésirables.</p>${state.expired?'<p class="note mb-5">Le code précédent a expiré. Vous pouvez en demander un nouveau.</p>':''}<form id="code-form" class="space-y-5"><label class="label" for="email-code">Code personnel reçu par email</label><input id="email-code" class="field font-mono" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6,8}" minlength="6" maxlength="8" required aria-describedby="email-error"><p id="email-error" class="email-error note" role="alert" tabindex="-1" hidden></p><button type="submit" class="btn w-full">Me connecter</button></form><p class="note mt-5" id="code-status" role="status"></p><div class="flex flex-wrap gap-4 mt-5"><button id="resend" class="btn btn-secondary">Renvoyer un code</button>${!force?'<button id="change-email" class="underline min-h-10">Modifier mon adresse</button>':''}</div></section>`;
 const resend=target.querySelector('#resend'),status=target.querySelector('#code-status');
 const until=Date.now()+(state.retry_after||0)*1000;
 let pending=false;
 const tick=()=>{const n=Math.max(0,Math.ceil((until-Date.now())/1000));resend.disabled=pending||n>0;status.textContent=n?'Vous pourrez renvoyer un code dans '+n+' s.':'Code manquant ou expiré ? Demandez-en un nouveau ci-dessous.';};
 tick();countdown=setInterval(tick,1000);
 target.querySelector('#change-email')?.addEventListener('click',()=>{if(!pending){emailForm(state.email,force,target);target.querySelector('#email').focus();}});
 resend.onclick=async()=>{
  if(pending||Date.now()<until)return;pending=true;resend.disabled=true;
  try{codeForm(await call('/auth/email/resend','POST',{}),force,target);}
  catch(e){emailFailure(target,e);pending=false;tick();}
 };
 const form=target.querySelector('#code-form');
 form.onsubmit=async e=>{
  e.preventDefault();if(pending)return;pending=true;
  const b=form.querySelector('button');b.disabled=true;resend.disabled=true;target.querySelector('.email-error').hidden=true;
  try{const v=await call('/auth/email/verify','POST',{code:target.querySelector('#email-code').value.trim()});location.assign(v.url);}
  catch(e){emailFailure(target,e);pending=false;b.disabled=false;tick();}
 };
 headingFocus(target);
}
async function render(user){
 if(location.pathname==='/participer') {if(user.shared_access&&!location.hash.includes('invitation=')&&!sessionStorage.getItem('chart-direct-invitation'))await sharedEntry(user);else directInvitation(user);return;}
 if(location.pathname==='/participer/espace'&&!user.authenticated){if(user.shared_access){location.replace('/participer');return;}directInvitation(user);return;}
 const invitation=new URLSearchParams(location.hash.slice(1)).get('invitation');
 if(invitation&&/^[A-Za-z0-9_-]{32,128}$/.test(invitation)){sessionStorage.setItem('chart-invitation',invitation);history.replaceState(null,'',location.pathname+location.search);}
 if(location.pathname==='/confidentialite'){privacy(user);if(user.persistent_experience){const title=[...main.querySelectorAll('h2')].find(h=>h.textContent==='Conservation');if(title)title.nextElementSibling.textContent='Les données de recherche sont conservées trois ans après la clôture de l’étude. Les données des anciens tests techniques sont conservées sans échéance automatique, jusqu’à suppression à votre demande ou par le responsable ; ces tests sont exclus des analyses. Les sauvegardes chiffrées sont renouvelées et expirent sous trente jours ; une suppression est réappliquée avant toute restauration. Les journaux techniques sont conservés trente jours.';}const p=main.querySelector('h2 + p');if(user.shared_access){p.previousElementSibling.textContent='Votre accès';p.textContent='L’accès participant ne demande pas votre email. Le lien public permet de commencer sans code ; certains tests privés peuvent utiliser un code communiqué par le responsable. Un identifiant individuel et des cookies sécurisés permettent de retrouver votre progression dans ce navigateur. Cloudflare Turnstile vérifie l’accès pour limiter les robots et reçoit des informations techniques de connexion ; vos réponses à l’étude ne lui sont pas transmises. Ni le lien public ni un code commun ne prouvent votre identité. Les invitations personnelles existantes restent individuelles. L’administration utilise une connexion distincte. Les réponses restent pseudonymisées.';}else if(user.participant_access){p.previousElementSibling.textContent='Votre accès';p.textContent='Le responsable associe votre adresse email à une invitation personnelle, envoyée après confirmation via Resend ou personnellement depuis sa messagerie. Pour acheminer l’email, Resend reçoit l’adresse et le message contenant le lien personnel ; les réponses de passation ne lui sont pas transmises. Aucun suivi de lecture ni suivi de clic n’est demandé. Le lien permet d’accéder à une seule session, sans compte Cognito, mot de passe ni code. Il ne vérifie pas l’identité de la personne qui clique : ne le transférez pas. Votre adresse reste séparée des réponses. L’administration utilise une connexion distincte assurée par AWS Cognito.';}else if(user.auth_mode==='hosted_review'){p.textContent='Votre adresse email est utilisée pour vérifier votre compte, vous connecter et retrouver votre progression. AWS Cognito assure la connexion avec votre mot de passe. Le service ne conserve pas votre mot de passe. La connexion par code email seul sera proposée ultérieurement.';}return;}
 if(!user.authenticated||new URLSearchParams(location.search).has('login')){
  if(user.auth_mode==='hosted_review'){reviewLogin();return;}
  const state=await call('/auth/email');
  const confirmedAccount=user.authenticated&&user.auth_kind!=='invitation';
  if(state.pending&&(!confirmedAccount||state.email===user.email))codeForm(state,confirmedAccount);
  else emailForm(confirmedAccount?user.email:'',confirmedAccount);
  return;
 }
 main.innerHTML=`<section class="max-w-2xl mx-auto"><div class="flex flex-wrap justify-between gap-5"><h1 class="text-4xl">Votre espace</h1><button id="logout" class="btn btn-secondary">Se déconnecter</button></div><p class="note mt-5 break-all">${esc(user.email)}</p>${user.admin?'<section class="border-y border-line py-6 my-8"><h2 class="text-2xl mb-4">Administration</h2><div class="flex flex-wrap gap-4"><a class="btn" href="/admin">Réglages et paires</a><a class="btn btn-secondary" href="/admin/operations">Accès et gouvernance</a></div><a href="/auth/login?next=/compte" class="underline text-sm inline-block mt-5 min-h-10">Confirmer à nouveau ma connexion</a></section>':''}<h2 class="text-2xl mt-8 mb-5">Mes sessions</h2><div class="space-y-4">${user.sessions.length?user.sessions.map((s,i)=>`<article class="border-b border-line pb-4"><h3 class="text-xl">Session ${i+1}</h3><p class="note">${s.state==='open'?'Disponible':'Non disponible'}</p>${s.state==='open'?`<a class="btn mt-3" href="/etudes/${esc(s.id)}/">Continuer</a>`:''}<button class="underline text-sm min-h-10 ml-3" data-withdraw="${esc(s.id)}">Retirer ma participation</button></article>`).join(''):'<p class="note">Aucune session n’est disponible pour votre compte. Si vous avez reçu une invitation, ouvrez son lien pour continuer.</p>'}</div>${!user.admin?'<details class="mt-10 border-t border-line pt-5"><summary class="text-sm cursor-pointer min-h-10">Supprimer mon compte</summary><p class="note mt-3">Cette action retire vos participations et supprime votre compte. Elle est irréversible.</p><button id="delete-account" class="btn btn-secondary mt-4">Supprimer le compte et mes réponses</button></details>':''}</section>`;
 const administrationLink=main.querySelector('a[href="/admin/operations"]');if(administrationLink)administrationLink.textContent='Participants et invitations';
 document.querySelector('#logout').onclick=()=>window.chartLogout().catch(fail);
 if(user.auth_kind==='invitation'){
  document.querySelector('#logout').textContent='Quitter cet accès';
  const summary=main.querySelector('summary');if(summary)summary.textContent='Supprimer mon accès et mes réponses';
  document.querySelector('#logout').onclick=()=>{if(confirm(user.shared_participant?'Quitter cet accès efface la reprise dans ce navigateur. Pour une pause, fermez simplement l’onglet. Confirmer la déconnexion ?':'Quitter cet accès ? Pour revenir ensuite, vous devrez demander un nouveau lien au responsable.'))window.chartLogout().catch(fail);};
 }
 document.querySelectorAll('[data-withdraw]').forEach(b=>b.onclick=async()=>{if(!confirm('Retirer cette participation et supprimer ses réponses ?'))return;try{await call('/etudes/'+b.dataset.withdraw+'/api/session','DELETE');location.reload();}catch(e){fail(e);}});
 document.querySelector('#delete-account')?.addEventListener('click',async()=>{if(!confirm('Supprimer définitivement votre compte et toutes vos réponses ?'))return;try{await call('/api/account','DELETE',{confirmation:'SUPPRIMER'});location.assign('/');}catch(e){fail(e);}});
 const token=sessionStorage.getItem('chart-invitation');
 if(token){try{const v=await call('/api/invitations/redeem','POST',{code:token});sessionStorage.removeItem('chart-invitation');location.assign(v.url);}catch(e){sessionStorage.removeItem('chart-invitation');fail(e);}}
}
function directInvitation(user){
 document.title='Votre invitation';
 const incoming=new URLSearchParams(location.hash.slice(1)).get('invitation');
 if(incoming){
  sessionStorage.removeItem('chart-direct-invitation');
  if(/^[A-Za-z0-9_-]{43}$/.test(incoming))sessionStorage.setItem('chart-direct-invitation',incoming);
  history.replaceState(null,'',location.pathname);
 }
 const token=sessionStorage.getItem('chart-direct-invitation');
 const session=user.auth_kind==='invitation'?user.sessions.find(s=>s.state==='open'):null;
 main.innerHTML=`<section class="max-w-lg mx-auto"><h1 class="text-4xl mb-6">${token?'Bienvenue':'Votre invitation'}</h1><p class="note mb-6">${token?'Votre invitation donne accès à une seule session, sans compte ni code. Si vous avez déjà commencé, elle retrouve votre progression enregistrée.':session?'Votre progression enregistrée est disponible dans ce navigateur. Vous pouvez reprendre votre session.':'Ouvrez votre lien personnel pour commencer ou retrouver votre unique session. Si le lien a expiré ou a été révoqué, demandez une nouvelle invitation au responsable.'}</p>${token?'<button id="activate-invitation" class="btn w-full">Commencer ou reprendre ma session</button>':session?`<a class="btn w-full" href="/etudes/${esc(session.id)}/">Reprendre ma session</a>`:''}<p class="note mt-6">${token?'Ce lien vous est réservé. Ne le transférez pas. Son activation ne vaut pas consentement à participer. ':session?'Pour faire une pause, fermez cet onglet. Les réponses non enregistrées ne sont pas conservées. ':''}${contactMarkup(user)}</p><a class="underline inline-block mt-5 min-h-10" href="/confidentialite">Informations et données</a></section>`;
 const button=document.querySelector('#activate-invitation');
 if(button)button.onclick=async()=>{
  button.disabled=true;document.querySelector('#error').textContent='';
  try{const result=await call('/participer/activer','POST',{token});sessionStorage.removeItem('chart-direct-invitation');location.assign(result.url);}
  catch(e){fail(e);button.disabled=false;}
 };
 headingFocus();
}
window.chartReady.then(render).catch(fail);

async function sharedEntry(user,showCode=false){
 const privateEntry=new URLSearchParams(location.search).get('acces')==='code';
 const endpoint=privateEntry?'/participer/code':'/participer/acces';
 document.title='Participer à l’étude';
 const session=user.auth_kind==='invitation'?user.sessions.find(s=>s.state==='open'&&(privateEntry||!user.public_study||s.id===(user.resume_study||user.public_study))):null;
 if(session&&!showCode){
  const state=await call(`/etudes/${encodeURIComponent(session.id)}/api/config`);
  if(typeof state.participation_complete!=='boolean')throw Error('État de participation indisponible. Rechargez la page.');
  const complete=state.participation_complete;
  main.innerHTML=`<section class="max-w-lg mx-auto"><h1 class="text-4xl mb-6">${complete?'Participation terminée':'Reprendre l’étude'}</h1><p class="note mb-7">${complete?'Toutes vos réponses ont été enregistrées. Merci pour votre participation.':'Votre progression est enregistrée dans ce navigateur. Vous pouvez continuer là où vous vous êtes arrêté.'}</p><a class="btn w-full" href="/etudes/${esc(session.id)}/">${complete?'Voir la confirmation':'Reprendre ma session'}</a>${privateEntry?'<button id="shared-other-code" type="button" class="underline inline-block mt-6 min-h-10">Utiliser un autre code d’accès</button>':''}<p class="note mt-6">Pour revenir plus tard, conservez le même navigateur et ses cookies.</p></section>`;
  document.querySelector('#shared-other-code')?.addEventListener('click',()=>sharedEntry(user,true).catch(fail));
  headingFocus();return;
 }
 main.innerHTML=`<section class="max-w-lg mx-auto"><h1 class="text-4xl mb-6">Participer à l’étude</h1><p class="note mb-7">${privateEntry?'Saisissez le code communiqué par votre enseignant ou le responsable de l’étude. Aucun email ni compte à créer.':'Participez à une étude sur les descriptions de recettes. Aucun code, email ni compte à créer. Vous pourrez lire les consignes et décider de participer avant toute réponse.'}</p><form id="shared-form" class="space-y-5">${privateEntry?'<label class="label" for="shared-code">Code d’accès</label><input id="shared-code" class="field font-mono" autocomplete="off" autocapitalize="characters" spellcheck="false" minlength="8" maxlength="32" required placeholder="XXXX-XXXX-XXXX" aria-describedby="shared-help shared-error"><p id="shared-help" class="note">Vous n’avez pas ce code ? ${contactMarkup(user)}</p>':''}<p id="shared-error" class="note" role="alert" tabindex="-1" hidden></p><div id="bot-check"></div><p id="bot-status" class="note" role="status">Chargement de la vérification antibot…</p><button type="submit" class="btn w-full" disabled>Continuer</button><button type="button" id="bot-retry" class="btn btn-secondary">Recharger la vérification</button></form>${session?`<a class="underline inline-block mt-6 min-h-10" href="/etudes/${esc(session.id)}/">Revenir à ma session</a>`:''}<p class="note mt-6">Votre progression est personnelle. Pour reprendre, conservez le même navigateur et ses cookies. Votre accord sera demandé avant de commencer.</p></section>`;
 headingFocus();
 const form=document.querySelector('#shared-form'),button=form.querySelector('button'),status=document.querySelector('#bot-status');
 const input=document.querySelector('#shared-code'),error=document.querySelector('#shared-error');
 let proof='',widget,submitting=false,campaign;
 const clearError=()=>{error.textContent='';error.hidden=true;input?.removeAttribute('aria-invalid');};
 const showError=(message,invalidCode=false)=>{
  error.textContent=message;error.hidden=false;
  if(invalidCode&&input)input.setAttribute('aria-invalid','true');
  error.focus();
 };
 const reset=()=>{
  proof='';button.disabled=true;status.textContent='Vérification à renouveler avant de réessayer.';
  if(window.turnstile&&widget!==undefined)window.turnstile.reset(widget);
 };
 if(input)input.oninput=clearError;
 document.querySelector('#bot-retry').onclick=()=>location.reload();
 // Install before loading the provider so Enter can never submit the page itself.
 form.onsubmit=async e=>{
  e.preventDefault();
  if(submitting)return;
  clearError();document.querySelector('#error').textContent='';
  const code=input?.value.trim();
  if(privateEntry&&code.includes('@')){
   showError('Ce champ attend le code de l’étude transmis par votre enseignant ou le responsable. Votre adresse email n’est pas nécessaire.',true);
   return;
  }
  if(privateEntry&&!/^[A-Z0-9-]{8,32}$/i.test(code)){
   showError('Saisissez le code commun reçu pour cette étude : 8 à 32 lettres, chiffres ou tirets.',true);
   return;
  }
  if(!proof){showError('Attendez la vérification antibot ou utilisez « Recharger la vérification », puis réessayez.');return;}
  submitting=true;button.disabled=true;
  try{
   const result=await call(endpoint,'POST',privateEntry?{code,proof}:{campaign,proof});
   location.assign(result.url);
  }catch(e){
   // Proofs are single-use, including when the campaign code was rejected.
   submitting=false;reset();showError(e.message);
  }
 };
 try{
  const config=await call(endpoint);
  campaign=config.campaign;
  if(!window.turnstile)await new Promise((resolve,reject)=>{const script=document.createElement('script');script.src='https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';script.async=true;script.onload=resolve;script.onerror=()=>reject(Error('Vérification indisponible. Rechargez la page.'));document.head.append(script);});
  status.textContent='Suivez les indications de la vérification antibot ci-dessus.';
  widget=window.turnstile.render('#bot-check',{sitekey:config.site_key,action:config.action,cData:config.cdata,language:'fr',callback:token=>{proof=token;button.disabled=submitting;status.textContent='Vérification effectuée.';},'expired-callback':()=>{proof='';button.disabled=true;status.textContent='Vérification expirée. Rechargez la vérification.';},'error-callback':()=>{proof='';button.disabled=true;status.textContent='Vérification indisponible. Rechargez la vérification.';}});
 }catch(e){status.textContent=e.message;showError(e.message);}
}
