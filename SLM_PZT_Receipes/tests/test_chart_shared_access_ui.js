'use strict';
// Regression: an anonymous participant must not get a locked empty email field
// when choosing the independent administrator login.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const context=vm.createContext({document:{querySelector:()=>({})},location:{pathname:'/compte',search:'?login=1',hash:''},window:{chartReady:{then:()=>({catch:()=>{}})}},URLSearchParams,Date,Intl,Set,Map});
vm.runInContext(fs.readFileSync('pzt_experiment/web/assets/cloud-portal.js','utf8'),context);
vm.runInContext("call=async()=>({pending:false});emailForm=(email,force)=>{globalThis.formResult={email,force};};",context);
(async()=>{
 await vm.runInContext("render({authenticated:true,auth_kind:'invitation',email:'',auth_mode:'email_otp_review'})",context);
 assert.equal(context.formResult.email,'');assert.equal(context.formResult.force,false);
 await vm.runInContext("render({authenticated:true,auth_kind:'cognito',email:'admin@example.invalid',auth_mode:'email_otp_review'})",context);
 assert.equal(context.formResult.email,'admin@example.invalid');assert.equal(context.formResult.force,true);
 console.log('PASS invitation/admin login form isolation');
})().catch(e=>{console.error(e);process.exitCode=1;});
