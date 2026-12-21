'use strict';
// Exercise credential selection at the fetch boundary. All responses are synthetic.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync('pzt_experiment/web/assets/cloud-client.js','utf8');
const response=(body,status=200)=>({ok:status>=200&&status<300,status,json:async()=>body});
const participant={authenticated:true,auth_kind:'invitation',csrf:'participant-csrf',participant_access:true};
const administrator={authenticated:true,auth_kind:'cognito',csrf:'administrator-csrf'};

async function fixture(initial=participant,account=administrator,accountStatus=200){
 const calls=[];
 const document={querySelectorAll:()=>[]};
 const window={};
 const location={pathname:'/participer',href:'https://chart.example.invalid/participer',origin:'https://chart.example.invalid'};
 const fetch=async(path,options={})=>{
  calls.push({path,options});
  if(path==='/api/account?participant=1')return response(initial);
  if(path==='/api/account')return response(account,accountStatus);
  return response({pending:true});
 };
 const context=vm.createContext({window,document,location,fetch,URL,Headers});
 vm.runInContext(source,context);
 await window.chartReady;
 return {window,calls};
}

(async()=>{
 for(const path of ['/auth/email','/auth/email/start','/auth/email/resend','/auth/email/verify']){
  const {window,calls}=await fixture();
  await window.chartFetch(path,{method:path==='/auth/email'?'GET':'POST'});
  assert.deepEqual(calls.map(c=>c.path),['/api/account?participant=1','/api/account',path],path+' refreshes the independent account context');
  assert.equal(calls[2].options.headers.get('X-Chart-CSRF'),'administrator-csrf',path+' must use administrator CSRF');
  assert.equal(calls[1].options.credentials,'same-origin');
  assert.equal(calls[2].options.credentials,'same-origin');
  assert.equal((await window.chartReady).auth_kind,'invitation','auth requests must preserve the participant page context');
  await window.chartFetch('/participer/code',{method:'POST'});
  assert.equal(calls.at(-1).options.headers.get('X-Chart-CSRF'),'participant-csrf','the participant form keeps its own CSRF');
 }
 {
  const {window,calls}=await fixture(participant,{authenticated:false});
  await window.chartFetch('/auth/email/start',{method:'POST'});
  assert.equal(calls.at(-1).options.headers.get('X-Chart-CSRF'),null,'an anonymous email request must never inherit participant CSRF');
 }
 {
  const {window,calls}=await fixture(participant,participant);
  await window.chartFetch('/auth/email/start',{method:'POST'});
  assert.equal(calls.at(-1).options.headers.get('X-Chart-CSRF'),null,'the account endpoint participant fallback must not leak participant CSRF into authentication');
 }
 {
  const {window,calls}=await fixture({authenticated:false},administrator);
  await window.chartFetch('/auth/email/start',{method:'POST'});
  assert.equal(calls.at(-1).options.headers.get('X-Chart-CSRF'),'administrator-csrf','an anonymous participant page can coexist with an administrator login');
 }
 {
  const {window,calls}=await fixture(participant,{},503);
  await assert.rejects(window.chartFetch('/auth/email/start',{method:'POST'}));
  assert.equal(calls.filter(c=>c.path==='/auth/email/start').length,0,'a failed account refresh must stop the auth request');
 }
 {
  const {window,calls}=await fixture();
  await assert.rejects(window.chartFetch('https://elsewhere.invalid/auth/email/start',{method:'POST'}));
  assert.deepEqual(calls.map(c=>c.path),['/api/account?participant=1'],'cross-origin calls must be rejected before any auth refresh');
 }
 console.log('PASS participant/email authentication context isolation (9 cases)');
})().catch(error=>{console.error(error);process.exitCode=1;});
