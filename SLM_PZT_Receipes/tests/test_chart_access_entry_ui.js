'use strict';
// Controller regression tests with a small DOM model; no browser, provider or email.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync('pzt_experiment/web/assets/cloud-portal.js','utf8');
const decode=value=>value.replace(/&quot;/g,'"').replace(/&#39;/g,"'").replace(/&lt;/g,'<').replace(/&gt;/g,'>').replace(/&amp;/g,'&');
class Element{
 constructor(tag,doc){this.tagName=tag.toUpperCase();this.doc=doc;this.children=[];this.attributes={};this.events={};this.value='';this.disabled=false;this.hidden=false;this.dataset={};}
 append(child){child.parentElement=this;this.children.push(child);}
 setAttribute(name,value){this.attributes[name]=String(value);if(name==='id')this.id=value;if(name==='value')this.value=value;if(name==='disabled')this.disabled=true;if(name==='hidden')this.hidden=true;}
 getAttribute(name){return this.attributes[name]??null;}
 removeAttribute(name){delete this.attributes[name];if(name==='hidden')this.hidden=false;}
 addEventListener(type,handler){this.events[type]=handler;}
 focus(){this.doc.activeElement=this;}
 scrollIntoView(){this.scrolled=true;}
 matches(selector){
  selector=selector.trim();
  if(selector.startsWith('#'))return this.id===selector.slice(1);
  if(selector.startsWith('.'))return (this.attributes.class||'').split(/\s+/).includes(selector.slice(1));
  const match=selector.match(/^([\w-]+)?(?:\[([\w-]+)(?:=["']?([^"'\]]+)["']?)?\])?$/);
  if(!match)return false;
  return (!match[1]||this.tagName===match[1].toUpperCase())&&(!match[2]||(match[3]===undefined?this.getAttribute(match[2])!==null:this.getAttribute(match[2])===match[3]));
 }
 querySelectorAll(selector){const selectors=selector.split(',');const found=[];const visit=node=>{for(const child of node.children){if(!child.tagName)continue;if(selectors.some(s=>child.matches(s)))found.push(child);visit(child);}};visit(this);return found;}
 querySelector(selector){return this.querySelectorAll(selector)[0]||null;}
 set textContent(value){this.children=[{textContent:String(value)}];}
 get textContent(){return this.children.map(child=>child.textContent).join('');}
 set innerHTML(html){
  this.children=[];this.html=html;const stack=[this];
  const tokens=html.match(/<!--[\s\S]*?-->|<[^>]+>|[^<]+/g)||[];
  for(const token of tokens){
   if(token.startsWith('<!--'))continue;
   if(token.startsWith('</')){if(stack.length>1)stack.pop();continue;}
   if(token.startsWith('<')){
    const name=token.match(/^<([\w-]+)/)?.[1];if(!name)continue;
    const child=new Element(name,this.doc);
    for(const attr of token.slice(name.length+1,-1).matchAll(/([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g))child.setAttribute(attr[1],decode(attr[2]??attr[3]??attr[4]??''));
    stack.at(-1).append(child);
    if(!/^(input|br|hr|img|meta|link)$/i.test(name)&&!token.endsWith('/>'))stack.push(child);
   }else stack.at(-1).children.push({textContent:decode(token)});
  }
 }
 get innerHTML(){return this.html||'';}
}
const deferred=()=>{let resolve,reject;const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});return {promise,resolve,reject};};
const user={authenticated:false,auth_mode:'email_otp_review',shared_access:true,participant_access:true,sessions:[]};
function fixture({config,pendingEmail,pathname='/participer',search='?acces=code',account=user}={}){
 const document={title:'',activeElement:null};
 const root=new Element('body',document);root.innerHTML='<main id="main"></main><div id="error" role="alert"></div>';
 document.querySelector=selector=>root.querySelector(selector);document.querySelectorAll=selector=>root.querySelectorAll(selector);
 document.createElement=tag=>new Element(tag,document);document.head=new Element('head',document);
 const calls=[],navigations=[],intervals=new Map(),storage=new Map();let intervalId=0,widgetOptions,resets=0;
 const handlers=new Map();
 const window={chartReady:{then:()=>({catch:()=>{}})},turnstile:{render:(selector,options)=>{widgetOptions=options;return 'widget';},reset:id=>{assert.equal(id,'widget');resets++;}}};
 window.chartFetch=async(path,options={})=>{
  const method=options.method||'GET',body=options.body?JSON.parse(options.body):undefined;calls.push({path,method,body});
  const handler=handlers.get(method+' '+path);let value;
  if(handler)value=await handler(body);
  else if((path==='/participer/code'||path==='/participer/acces')&&method==='GET')value=config?await config.promise:{site_key:'synthetic',action:'chart_join',cdata:'browser',campaign:'public-campaign'};
  else if(path==='/etudes/existing/api/config'&&method==='GET')value={participation_complete:false};
  else if(path==='/auth/email'&&method==='GET')value=pendingEmail||{pending:false};
  else throw Error('Unexpected endpoint: '+method+' '+path);
  return {ok:value.status===undefined||value.status<400,status:value.status||200,json:async()=>value.body??value};
 };
 const location={pathname,search,hash:'',assign:url=>navigations.push(url),replace:url=>navigations.push(url),reload:()=>navigations.push('reload')};
 const context=vm.createContext({document,window,location,history:{replaceState:()=>{}},sessionStorage:{getItem:key=>storage.get(key)||null,setItem:(key,value)=>storage.set(key,value),removeItem:key=>storage.delete(key)},URLSearchParams,Date,Intl,Set,Map,setInterval:callback=>{intervals.set(++intervalId,callback);return intervalId;},clearInterval:id=>intervals.delete(id),confirm:()=>false});
 vm.runInContext(source,context);
 const query=selector=>document.querySelector(selector);
 const submit=async selector=>{const form=query(selector);assert.ok(form,'Missing form '+selector);assert.equal(typeof form.onsubmit,'function',selector+' must already intercept submit');let prevented=false;await form.onsubmit({target:form,currentTarget:form,preventDefault:()=>{prevented=true;}});assert.equal(prevented,true,'submit must prevent native navigation');};
 const click=async selector=>{const element=query(selector);assert.ok(element,'Missing control '+selector);const handler=element.onclick||element.events.click;assert.equal(typeof handler,'function');await handler({target:element,currentTarget:element,preventDefault:()=>{}});};
 return {document,context,calls,navigations,handlers,query,submit,click,intervals,render:()=>vm.runInContext('render('+JSON.stringify(account)+')',context),proof:token=>{assert.ok(widgetOptions);widgetOptions.callback(token);},expire:()=>widgetOptions['expired-callback'](),get resets(){return resets;}};
}
const posts=f=>f.calls.filter(call=>call.method==='POST');
const emailError=f=>f.query('#main').querySelector('.email-error');
const participantOnly=f=>{
 assert.equal(f.query('#email-form'),null,'participant page must not contain an email login');
 assert.equal(f.query('#code-form'),null,'participant page must not contain an email OTP challenge');
 assert.equal(f.query('#entry-email-panel'),null,'participant page must not contain a team-login panel');
 assert.ok(f.calls.every(call=>!call.path.startsWith('/auth/')),'participant page must not call authentication endpoints');
 assert.ok(f.document.querySelectorAll('a').every(link=>!/^\/(admin|compte|auth)(?:[/?]|$)/.test(link.getAttribute('href')||'')),'administrator/account links must remain outside the participant page');
};
const accountOnly=f=>{
 assert.equal(f.query('#shared-form'),null,'account authentication must not render a shared admission form');
 assert.equal(f.query('#entry-email-panel'),null,'account forms render directly in main');
 assert.ok(f.calls.every(call=>call.path.startsWith('/auth/')),'account authentication must never call shared admission');
};

(async()=>{
 {
  const config=deferred(),f=fixture({config});const rendering=f.render();
  participantOnly(f);assert.ok(f.query('#shared-form'),'new participants immediately get the code form');
  f.query('#shared-code').value='ABCD-EFGH-JKLM';await f.submit('#shared-form');
  assert.equal(posts(f).length,0);assert.equal(f.navigations.length,0);
  config.resolve({site_key:'synthetic',action:'chart_join',cdata:'browser'});await rendering;
  participantOnly(f);
  assert.match(f.query('#bot-status').textContent,/Suivez les indications/);
  assert.equal(f.query('#shared-form').querySelector('button').disabled,true);
  f.proof('proof-one');f.query('#shared-code').value='person@example.invalid';await f.submit('#shared-form');
  assert.match(f.query('#shared-error').textContent,/adresse email/i);assert.equal(f.query('#shared-error').hidden,false);
  assert.equal(f.document.activeElement,f.query('#shared-error'));assert.equal(posts(f).length,0);
  assert.equal(f.query('#shared-code').getAttribute('aria-invalid'),'true');
  assert.doesNotMatch(f.query('#shared-error').textContent,/formulaire Email|connexion par email|recevoir un code personnel/i,'wrong-field guidance must not refer to a removed login form');
  f.query('#shared-code').value='invalid!';await f.submit('#shared-form');assert.equal(posts(f).length,0);assert.match(f.query('#shared-error').textContent,/code/i);
  f.query('#shared-code').value='abcd-efgh-jklm';f.query('#shared-code').oninput();
  assert.equal(f.query('#shared-code').getAttribute('aria-invalid'),null);
  const joining=deferred();f.handlers.set('POST /participer/code',()=>joining.promise);
  const first=f.submit('#shared-form');await f.submit('#shared-form');f.proof('callback-during-request');
  assert.equal(posts(f).length,1,'double submit must emit only one admission');assert.equal(f.query('#shared-form').querySelector('button').disabled,true);
  joining.resolve({status:403,body:{detail:'Code incorrect ou accès indisponible.'}});await first;
  assert.equal(f.resets,1);assert.match(f.query('#bot-status').textContent,/renouvel|vérification/i);
  assert.equal(f.query('#shared-form').querySelector('button').disabled,true);assert.match(f.query('#shared-error').textContent,/Code incorrect/);
  await f.submit('#shared-form');assert.equal(posts(f).length,1,'a consumed proof must never be reused');
  f.proof('expired-proof');f.expire();await f.submit('#shared-form');assert.equal(posts(f).length,1,'an expired proof must not reach admission');
  f.proof('proof-two');f.handlers.set('POST /participer/code',()=>({url:'/etudes/synthetic/'}));await f.submit('#shared-form');
  assert.equal(posts(f).length,2);assert.equal(posts(f)[1].body.proof,'proof-two');assert.deepEqual(f.navigations,['/etudes/synthetic/']);
  assert.ok(posts(f).every(call=>call.path==='/participer/code'));participantOnly(f);
 }
 {
  const account={...user,authenticated:true,auth_kind:'invitation',sessions:[{id:'old',state:'closed'},{id:'existing',state:'open'}]};
  const f=fixture({account});await f.render();participantOnly(f);
  assert.equal(f.query('#shared-form'),null,'a returning participant should not be asked for the shared code again');
  assert.equal(f.query('#bot-check'),null,'resumption must not reload the admission challenge');
  assert.deepEqual(f.calls.map(c=>c.path),['/etudes/existing/api/config'],'resumption reads completion without admission or authentication');
  assert.match(f.query('a[href="/etudes/existing/"]').textContent,/Reprendre ma session/);
  assert.ok(f.query('#shared-other-code'),'another-code entry remains available as a secondary action');
  await f.click('#shared-other-code');participantOnly(f);
  assert.ok(f.query('#shared-form'),'explicitly choosing another code reveals admission');
  assert.ok(f.query('a[href="/etudes/existing/"]'),'the existing session remains reachable while entering another code');
  assert.deepEqual(f.calls.map(call=>call.path),['/etudes/existing/api/config','/participer/code']);
 }
 {
  const f=fixture({account:{...user,authenticated:true,auth_kind:'invitation',sessions:[{id:'closed',state:'closed'}]}});await f.render();
  participantOnly(f);assert.ok(f.query('#shared-form'),'an account without an open session still gets the code form');
  assert.equal(f.query('a[href="/etudes/closed/"]'),null,'a closed session must not be offered as a resumption');
 }
 {
  const f=fixture({pathname:'/compte',search:'?login=1&next=%2Fadmin'});await f.render();accountOnly(f);
  assert.equal(f.query('#email').getAttribute('type'),'email');
  const sending=deferred();f.handlers.set('POST /auth/email/start',()=>sending.promise);
  f.query('#email').value=' person@example.invalid ';const first=f.submit('#email-form');await f.submit('#email-form');
  assert.equal(posts(f).length,1,'double email submission must send one request');assert.equal(posts(f)[0].path,'/auth/email/start');assert.equal(posts(f)[0].body.email,'person@example.invalid');
  assert.equal(posts(f)[0].body.next,'/admin','the account route must preserve its requested destination');
  sending.resolve({pending:true,email:'person@example.invalid',retry_after:0});await first;
  accountOnly(f);assert.ok(f.query('#main').querySelector('#code-form'));assert.equal(f.resets,0);
  f.handlers.set('POST /auth/email/verify',()=>({status:403,body:{detail:'Code email incorrect.'}}));f.query('#email-code').value='123456';await f.submit('#code-form');
  accountOnly(f);assert.match(emailError(f).textContent,/Code email incorrect/);assert.equal(f.query('#error').textContent,'');assert.equal(f.query('#code-form').querySelector('button').disabled,false);
  assert.equal(emailError(f).hidden,false);assert.equal(f.document.activeElement,emailError(f),'email errors must receive focus inside the account form');
  f.handlers.set('POST /auth/email/resend',()=>({pending:true,email:'person@example.invalid',retry_after:0}));await f.click('#resend');
  accountOnly(f);assert.ok(f.query('#main').querySelector('#code-form'));
  await f.click('#change-email');accountOnly(f);assert.equal(f.query('#email').value,'person@example.invalid');
  f.handlers.set('POST /auth/email/start',()=>({status:429,body:{detail:'Réessayez dans quelques instants.'}}));await f.submit('#email-form');
  accountOnly(f);assert.match(emailError(f).textContent,/Réessayez/);assert.equal(f.query('#error').textContent,'');assert.equal(f.query('#email-form').querySelector('button').disabled,false);
  assert.ok(posts(f).every(call=>call.path.startsWith('/auth/email/')),'email flow must never post to shared admission');
 }
 {
  const f=fixture({pathname:'/compte',pendingEmail:{pending:true,email:'person@example.invalid',retry_after:0}});await f.render();accountOnly(f);
  assert.ok(f.query('#main').querySelector('#code-form'),'a pending email challenge resumes on the account route');
  f.handlers.set('POST /auth/email/resend',()=>({status:503,body:{detail:'Envoi momentanément indisponible.'}}));await f.click('#resend');
  accountOnly(f);assert.match(emailError(f).textContent,/indisponible/);assert.equal(f.query('#error').textContent,'');
  const verification=deferred();f.handlers.set('POST /auth/email/verify',()=>verification.promise);f.query('#email-code').value='123456';const first=f.submit('#code-form');await f.submit('#code-form');
  const count=posts(f).length;await f.click('#resend');for(const tick of f.intervals.values())tick();
  assert.equal(posts(f).length,count,'pending verification must block duplicate verification and resend');assert.equal(f.query('#resend').disabled,true);
  verification.resolve({url:'/compte'});await first;
  accountOnly(f);assert.deepEqual(f.navigations,['/compte']);
 }
 {
  const config=deferred(),f=fixture({config});const rendering=f.render();config.reject(Error('Vérification indisponible.'));await rendering;
  participantOnly(f);assert.ok(f.query('#shared-form'),'failed antibot configuration keeps the participant form and its error');
  assert.match(f.query('#shared-error').textContent,/indisponible/);assert.equal(f.query('#shared-form').querySelector('button').disabled,true);
 }
 {
  const f=fixture({search:''});await f.render();participantOnly(f);
  assert.equal(f.query('#shared-code'),null,'public entry must not request a code');
  assert.match(f.query('#main').textContent,/Aucun code, email ni compte/);
  await f.submit('#shared-form');assert.equal(posts(f).length,0,'no admission without antibot proof');
  f.proof('public-proof');
  f.handlers.set('POST /participer/acces',()=>({url:'/etudes/public-study/'}));
  await f.submit('#shared-form');
  assert.deepEqual(posts(f).map(p=>p.body),[{campaign:'public-campaign',proof:'public-proof'}]);
  assert.deepEqual(f.navigations,['/etudes/public-study/']);
 }
 {
  const f=fixture({search:'',account:{...user,authenticated:true,auth_kind:'invitation',sessions:[{id:'existing',state:'open'}]}});
  await f.render();participantOnly(f);
  assert.equal(f.query('#shared-code'),null);assert.equal(f.query('#shared-other-code'),null);
  assert.deepEqual(f.calls.map(c=>c.path),['/etudes/existing/api/config']);assert.ok(f.query('a[href="/etudes/existing/"]'));
 }
 {
  const config=deferred(),f=fixture({search:'',config});const rendering=f.render();
  config.reject(Error('Les nouvelles participations sont fermées.'));await rendering;
  assert.equal(f.query('#shared-code'),null);assert.equal(f.query('#shared-form').querySelector('button').disabled,true);
  assert.match(f.query('#shared-error').textContent,/fermées/);assert.equal(posts(f).length,0);
 }
 {
  const f=fixture({search:'',account:{...user,authenticated:true,auth_kind:'invitation',public_study:'existing',sessions:[{id:'existing',state:'open'}]}});
  f.handlers.set('GET /etudes/existing/api/config',()=>({participation_complete:true}));
  await f.render();participantOnly(f);
  assert.match(f.query('h1').textContent,/Participation terminée/);
  assert.match(f.query('a[href="/etudes/existing/"]').textContent,/Voir la confirmation/);
  assert.equal(f.query('#shared-form'),null);
 }
 {
  const f=fixture({search:'',account:{...user,authenticated:true,auth_kind:'invitation',public_study:'research-new',sessions:[{id:'qa-old',state:'open'}]}});
  await f.render();participantOnly(f);
  assert.ok(f.query('#shared-form'),'old QA cookies must not divert the new research campaign');
  assert.ok(f.calls.every(c=>!c.path.includes('/etudes/qa-old/')));
 }
 console.log('PASS public entry, private codes, resumption, closed campaign and separate admin login (11 journeys)');
})().catch(error=>{console.error(error);process.exitCode=1;});
