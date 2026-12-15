// Harness contract, Desktop side: preferredHarness() must agree with pt_harness.preferred() on the
// shared vectors (tests/harness_cases.json), and settings from /status keep Hermes Native enabled.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {createRequire} from 'node:module';
const require=createRequire(process.env.HERMES_DESKTOP_PACKAGE_JSON || import.meta.url);
const {JSDOM}=require('jsdom');
const dom=new JSDOM('<!doctype html><html><body></body></html>',{url:'https://fixture.invalid/'});
for(const k of ['window','document','HTMLElement','Node','MutationObserver','Element'])Object.defineProperty(globalThis,k,{value:dom.window[k],configurable:true,writable:true});
Object.defineProperty(globalThis,'navigator',{value:dom.window.navigator,configurable:true});
globalThis.IS_REACT_ACT_ENVIRONMENT=true;
const React=require('react');
const {render,fireEvent,waitFor,cleanup}=require('@testing-library/react');
const reactPath=require.resolve('react'), jsxPath=require.resolve('react/jsx-runtime');
const src=fs.readFileSync(new URL('../desktop/plugin.js',import.meta.url),'utf8')
  .replace("'@hermes/plugin-sdk'","'"+new URL('./sdk-mock-native.mjs',import.meta.url).href+"'")
  .replace("from 'react';","from 'file://"+reactPath+"';").replace("from 'react/jsx-runtime';","from 'file://"+jsxPath+"';")
  .replace("const DEFAULT_LOCALE_PREF = 'auto';","const DEFAULT_LOCALE_PREF = 'fr';");
const tmp=new URL('./_plugin_harness.gen.mjs',import.meta.url);fs.writeFileSync(tmp,src);
const mod=await import(tmp.href);
mod.setLocale('fr');
const sdk=await import(new URL('./sdk-mock.mjs',import.meta.url).href);
const CASES=JSON.parse(fs.readFileSync(new URL('./harness_cases.json',import.meta.url),'utf8'));

test('preferredHarness matches the shared vectors', () => {
  for (const c of CASES.preferred) assert.deepEqual(mod.preferredHarness(c.conf, c.project, c.bot, c.requested), c.expect, c.name);
});

test('one engine per project: agent preferences and the install default never pick a thread engine', () => {
  const conf = {harnesses: {default: 'codex', agents: {bravo: {harness: 'claude-code'}}}};
  assert.deepEqual(mod.preferredHarness(conf, {}, 'bravo', 'antigravity'), ['hermes-native', 'default']);
  assert.deepEqual(mod.preferredHarness(conf, {defaults: {harness: 'codex'}}, 'bravo', 'claude-code'), ['codex', 'project']);
  assert.deepEqual(mod.projectEngine({defaults: {harness: 'antigravity'}}), ['antigravity', 'project']);
});

test('settings keep Hermes Native enabled and default', () => {
  let s = mod.applySettings(null);
  assert.deepEqual(s.harnesses.enabled, ['hermes-native']);
  assert.equal(s.harnesses.default, 'hermes-native');
  s = mod.applySettings({harnesses: {enabled: ['claude-code', 'Bad!'], default: 'claude-code', on_unavailable: 'next'}});
  assert.deepEqual(s.harnesses.enabled, ['hermes-native', 'claude-code']);
  assert.equal(s.harnesses.on_unavailable, 'next');
  mod.applySettings(null);
});

function fixture(settings, project){
  const files={'project.json':{name:'project.json',text:JSON.stringify({id:'test',name:'Demo',...(project||{})}),sha256:'a'},'CONTEXT.md':{name:'CONTEXT.md',text:'# Fixture\n',sha256:'b'}};
  let n=0;const listeners=[];const calls=[];const sessions={};
  const routes=['default','alice','bob'].map(p=>({connectionId:'local',profile:p,targetProfile:p,mode:'local',primary:true}));
  const h={profileRoutes:async()=>routes,retainProfile:async()=>()=>{},openSession:async()=>{},
    requestProfile:async(r,m,p)=>{calls.push([r.targetProfile,m,p]);
      if(m==='session.create'){const s='stored-'+(++n);sessions[s]={rt:'rt-'+n,profile:r.targetProfile,messages:[],title:p.title};return snap(s);}
      if(m==='session.resume')return snap(p.session_id,p.omit_messages);
      if(m==='prompt.submit'){const s=Object.keys(sessions).find(k=>sessions[k].rt===p.session_id);sessions[s].messages.push({role:'user',content:p.text});return {status:'accepted'};}
      throw Error('unexpected '+m);}};
  function snap(s,omit){const x=sessions[s];return {session_id:x.rt,stored_session_id:s,running:false,execution_generation:1,messages:omit?undefined:x.messages,messages_omitted:!!omit,info:{profile_name:x.profile,cwd:'/srv/hermes-projects/test',title:x.title}};}
  const ctx={rest:async(path,o)=>{calls.push(['rest',o?.method||'GET',path]);
      if(path==='/status')return {plugin:'hermes-projects',root:'/srv/hermes-projects/test',settings};
      if(path==='/projects/test')return {project:'test',files:JSON.parse(JSON.stringify(files))};
      const m=path.match(/^\/projects\/test\/files\/(.+)$/);
      if(!m){const e=Error('Only test');e.status=403;throw e;}
      if(o?.method==='PUT'){files[m[1]]={name:m[1],text:o.body.text,sha256:'s'+(++n)};return files[m[1]];}
      return files[m[1]];},
    onEvent:(t,f)=>{listeners.push(f);return()=>{}},storage:{get:(k,d)=>d,set(){}},files:{folders:async()=>[]}};
  return {h,ctx,files,calls,sessions,emit:e=>listeners.forEach(f=>f(e))};
}
const until=async(fn,ms=3000)=>{const t=Date.now();for(;;){let r;try{r=await fn();}catch{r=false;}if(r)return r;if(Date.now()-t>ms)throw Error('timeout');await new Promise(z=>setTimeout(z,5));}};
const SETTINGS={labels:{},default_bots:['alice'],harnesses:{enabled:['hermes-native','claude-code'],default:'claude-code',on_unavailable:'ask',agents:{}}};

test('external engine: the Desktop hands the directive to the supervisor, creates no Hermes thread', async () => {
  const f=fixture(SETTINGS,{bots:['alice'],defaults:{harness:'claude-code'}});Object.assign(sdk.host,f.h);
  const p=mod.createProjects(sdk.host,f.ctx,(()=>{let i=0;return ()=>'extkey-'+(++i);})());
  await p.load();await p.openMain();
  await p.send('main','Salut');
  const first=f.sessions[p.record('main').session_id].messages[0].content;
  assert.match(first,/ne mets jamais de champ "bot" ni "harness"/,'one engine per project: the coordinator picks neither an engine nor an agent');
  // The coordinator knows the engine a new thread will use and that the bot does not choose it.
  assert.match(first,/chaque fil tourne sur Claude Code, en ton nom/);
  assert.ok(!/Bots autorisés/.test(first),'no agent roster with an external engine');
  assert.ok(!/"bot":"/.test(first),'no bot in the block template');
  const before=f.calls.filter(c=>c[1]==='session.create').length;
  f.emit({type:'message.complete',session_id:p.state.views.main.runtime,profile:'default',seq:5,payload:{text:'```hermes-delegate\n{"bot":"alice","chantier":"export","title":"Export","task":"Corrige."}\n```'}});
  await until(()=>p.state.delegations?.some(d=>d.handoff==='claude-code'));
  await new Promise(z=>setTimeout(z,50));
  assert.equal(f.calls.filter(c=>c[1]==='session.create').length,before,'no native thread');
  // Shown at once on the right: a placeholder (no Hermes session) the supervisor adopts by ref.
  const keys=Object.keys(p.state.project.threads||{});
  assert.equal(keys.length,1);
  const ph=p.record(keys[0]);
  assert.equal(ph.harness,'claude-code');assert.equal(ph.status,'creating');assert.equal(ph.created_by,'desktop');
  assert.equal(ph.session_id,null);assert.equal(ph.bot,'default','credited to the coordinator');assert.equal(ph.delegated_bot,'alice');assert.equal(ph.title,'Export');assert.match(ph.ref,/./);
  assert.ok(mod.isExternal(ph));
  assert.ok(!(p.state.project.main.delegated_refs||[]).length,'not marked done: the supervisor runs and records it');
  // Same directive seen again (reload): no second placeholder.
  f.emit({type:'message.complete',session_id:p.state.views.main.runtime,profile:'default',seq:6,payload:{text:'```hermes-delegate\n{"bot":"alice","chantier":"export","title":"Export","task":"Corrige."}\n```'}});
  await new Promise(z=>setTimeout(z,50));
  assert.equal(Object.keys(p.state.project.threads||{}).length,1);
  // Started NOW, not at the next cron pass: one request for a one-shot supervisor pass.
  const kicks=()=>f.calls.filter(c=>c[0]==='rest'&&c[1]==='POST'&&c[2]==='/projects/test/supervisor/kick').length;
  await until(()=>kicks()===1,4000);
  // The supervisor adopts the placeholder (run started) and later settles it: the Desktop rereads
  // project.json on its own while the thread starts or runs, instead of showing « démarrage » until its
  // next write.
  const key=keys[0];
  const adopt=status=>{const pj=JSON.parse(f.files['project.json'].text);Object.assign(pj.threads[key],{status,run:'r-0123456789ab'});f.files['project.json']={name:'project.json',text:JSON.stringify(pj),sha256:'sup-'+status};};
  adopt('active');
  assert.equal(await p.pollExternal(),true);
  assert.equal(p.record(key).status,'active');assert.equal(p.record(key).run,'r-0123456789ab');
  assert.equal(await p.pollExternal(),false,'unchanged file: nothing to do');
  adopt('idle');
  assert.equal(await p.pollExternal(),true);
  assert.equal(p.record(key).status,'idle');
  assert.equal(await p.pollExternal(),false,'nothing starts or runs any more: no reread');
  assert.equal(f.calls.filter(c=>c[0]==='rest'&&c[2]==='/projects/test/files/project.json'&&c[1]==='GET').length,3,'project.json only, never every file');
  p.dispose();
});

test('external thread view: elapsed time while starting, honest note when the backend cannot start it now', async () => {
  const created=new Date(Date.now()-42000).toISOString();
  const rec={bot:'alice',harness:'claude-code',status:'creating',title:'Export',created_at:created};
  const p={record:()=>rec,state:{project:{threads:{}}},runInfo:async()=>null,kickState:()=>({ok:false,reason:'no-route'})};
  const v=render(React.createElement(mod.ExternalThreadView,{p,k:'thread-x',onBack(){},setNotice(){}}));
  await waitFor(()=>assert.match(v.getByTestId('run-state').textContent,/Claude Code : démarrage · 4[2-4] s/));
  assert.match(v.getByTestId('run-cron-only').textContent,/prochain passage/);
  cleanup();
  const p2={...p,kickState:()=>({ok:true})};
  const v2=render(React.createElement(mod.ExternalThreadView,{p:p2,k:'thread-x',onBack(){},setNotice(){}}));
  await waitFor(()=>assert.match(v2.getByTestId('run-state').textContent,/démarrage/));
  assert.equal(v2.queryByTestId('run-cron-only'),null,'started by the kick: no cron note');
  cleanup();
  const rec3={...rec,status:'active',run:'r-0123456789ab'};
  const p3={...p,record:()=>rec3,runInfo:async()=>({state:'finishing',started_at:created,cancelable:false})};
  const v3=render(React.createElement(mod.ExternalThreadView,{p:p3,k:'thread-x',onBack(){},setNotice(){}}));
  await waitFor(()=>assert.match(v3.getByTestId('run-state').textContent,/terminé, envoi du résultat · \d+ s/));
  cleanup();
});

test('Hermes Native stays the default: same directive creates a real Hermes thread', async () => {
  const f=fixture({labels:{},default_bots:['alice']},{bots:['alice']});Object.assign(sdk.host,f.h);
  const p=mod.createProjects(sdk.host,f.ctx,(()=>{let i=0;return ()=>'natkey-'+(++i);})());
  await p.load();await p.openMain();
  await p.send('main','Salut');
  assert.doesNotMatch(f.sessions[p.record('main').session_id].messages[0].content,/"harness":"<id>"/);
  f.emit({type:'message.complete',session_id:p.state.views.main.runtime,profile:'default',seq:5,payload:{text:'```hermes-delegate\n{"bot":"alice","chantier":"export","title":"Export","task":"Corrige."}\n```'}});
  const key=await until(()=>{const t=Object.keys(p.state.project.threads||{});return t.length===1&&p.record(t[0]).session_id&&t[0];});
  assert.ok(!mod.isExternal(p.record(key)));
  p.dispose();
});

test('external thread view: engine, state, provider session, result, stop request', async () => {
  const rec={bot:'alice',harness:'claude-code',status:'active',title:'Export',run:'r-0123456789ab',harness_session:{session_id:'11111111-2222-4333-8444-555555555555'}};
  const cancels=[];
  const p={record:()=>rec,state:{project:{threads:{}}},
    runInfo:async()=>({state:'running',session_id:rec.harness_session.session_id,model:'claude-test',cancelable:true}),
    cancelRun:async k=>{cancels.push(k);return {cancel:'requested'};}};
  const v=render(React.createElement(mod.ExternalThreadView,{p,k:'thread-x',onBack(){},setNotice(){}}));
  await waitFor(()=>assert.match(v.getByTestId('run-state').textContent,/Claude Code : en cours/));
  assert.ok(v.getByText(/Session du fournisseur : 11111111/));
  fireEvent.click(v.getByText('Arrêter ce fil'));
  await waitFor(()=>assert.deepEqual(cancels,['thread-x']));
  cleanup();
  const done={...rec,status:'idle'};
  const p2={...p,record:()=>done,runInfo:async()=>({state:'completed',result:'Export corrigé.',cancelable:false})};
  const v2=render(React.createElement(mod.ExternalThreadView,{p:p2,k:'thread-x',onBack(){},setNotice(){}}));
  await waitFor(()=>assert.equal(v2.getByTestId('run-result').textContent,'Export corrigé.'));
  assert.equal(v2.queryByText('Arrêter ce fil'),null);
  cleanup();
  const p3={...p,record:()=>done,runInfo:async()=>({state:'completed',result:'OK – retour reçu\n\n```hermes-status\n{"state":"done","note":"Dossier listé en lecture seule."}\n```',cancelable:false})};
  const v3=render(React.createElement(mod.ExternalThreadView,{p:p3,k:'thread-x',onBack(){},setNotice(){}}));
  await waitFor(()=>assert.match(v3.getByTestId('run-result').textContent,/OK – retour reçu/));
  assert.ok(!/hermes-status|"state"/.test(v3.getByTestId('external-thread').textContent),'the status block is never shown raw');
  assert.equal(v3.getByTestId('run-declared').textContent,'Terminé — Dossier listé en lecture seule.');
  cleanup();
});

test('external thread: the person writes directly; queued for the SAME engine session, shown as waiting, never sent twice', async () => {
  const f=fixture({labels:{},default_bots:['alice']},{bots:['alice'],defaults:{harness:'claude-code'},threads:{'thread-x':{bot:'default',harness:'claude-code',status:'idle',title:'Export',auto_rounds:4,
    harness_session:{session_id:'11111111-2222-4333-8444-555555555555'}}}});
  Object.assign(sdk.host,f.h);
  const p=mod.createProjects(sdk.host,f.ctx);await p.load();
  const pp={...p,record:k=>p.record(k),state:p.state,queueExternal:(k,t)=>p.queueExternal(k,t),runInfo:async()=>({state:'completed',result:'ok',cancelable:false})};
  const v=render(React.createElement(mod.ExternalThreadView,{p:pp,k:'thread-x',onBack(){},setNotice(){}}));
  const box=await waitFor(()=>v.getByRole('textbox',{name:'Écrire dans ce fil (Claude Code)'}));
  fireEvent.change(box,{target:{value:'Ajoute aussi un test.'}});
  fireEvent.click(v.getByText('Envoyer'));
  await waitFor(()=>{const r=JSON.parse(f.files['project.json'].text).threads['thread-x'];assert.equal(r.pending_followups.length,1);});
  const r=JSON.parse(f.files['project.json'].text).threads['thread-x'];
  assert.equal(r.pending_followups[0].task,'Ajoute aussi un test.');assert.equal(r.pending_followups[0].from,'person');
  assert.equal(r.auto_rounds,0,'a person writing resets the automatic rounds');
  assert.equal(r.harness_session.session_id,'11111111-2222-4333-8444-555555555555','same engine session');
  // no session yet: refused with the reason, nothing queued
  await assert.rejects(p.queueExternal('thread-y','x'));
  p.dispose();cleanup();
});
