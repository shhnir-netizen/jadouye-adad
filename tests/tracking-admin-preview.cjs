const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const { randomUUID } = require('node:crypto');
const profile = {id: randomUUID(), full_name:'Test User', school:'Test', class_name:'A', teacher:'Test'};
const initial = JSON.stringify(profile), storage = new Map([['jadouye_profile_v1', initial]]), tab = new Map([['jad_admin_form_preview_v1','1']]);
const elements = new Map(), listeners = {}, requests = [];
const element = id => { if (!elements.has(id)) elements.set(id, { hidden:true, textContent:'', style:{}, addEventListener(name, cb){listeners[id+':'+name]=cb}, querySelectorAll(){return []} }); return elements.get(id); };
const ctx = {
  window: {JADOOYE_SUPABASE_URL:'https://example.supabase.co',JADOOYE_SUPABASE_ANON_KEY:'public', addEventListener(name, cb){listeners[name]=cb}},
  localStorage:{getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},
  sessionStorage:{getItem:k=>tab.get(k),setItem:(k,v)=>tab.set(k,v),removeItem:k=>tab.delete(k)},
  crypto:{randomUUID},navigator:{userAgent:'',language:'en'},screen:{width:100,height:100},
  document:{getElementById:element, visibilityState:'visible'},
  FormData: class {constructor() {return new Map([['full_name','Synthetic Test'],['school','Test'],['class_name','Test'],['teacher','Test']]);}},
  location:{reload(){throw Error('preview must not reload')}},clearTimeout(){},setTimeout(){},setInterval(){throw Error('preview must not start heartbeat')},clearInterval(){},
  fetch:async(...args)=>{requests.push(args);return {ok:true,json:async()=>({})}},console,
};ctx.globalThis=ctx;
(async()=>{
 vm.runInNewContext(fs.readFileSync('source/app-tracking.js','utf8'),ctx);
 assert.equal(tab.has('jad_admin_form_preview_v1'),false);assert.equal(element('jad-login-modal').hidden,false);assert.equal(element('jad-test-notice').hidden,false);
 await listeners['jad-login-form:submit']({preventDefault(){},currentTarget:element('jad-login-form')});
 assert.equal(element('jad-login-modal').hidden,true);assert.equal(storage.get('jadouye_profile_v1'),initial);
 ctx.JadooTracker.startGame('Test','multiply');ctx.JadooTracker.endGame();listeners.online();listeners.pagehide();
 await new Promise(resolve=>setTimeout(resolve,10));
 assert.equal(requests.length,0);assert.equal(storage.size,1);assert.equal(listeners['jad-change-user:click'],undefined);
 console.log('Admin form preview preserves profile and sends no events');
})().catch(e=>{console.error(e);process.exitCode=1});
