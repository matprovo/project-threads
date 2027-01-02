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
  const f=fixture({...SETTINGS,harnesses:{enabled:['hermes-native','fixture']}},{bots:['alice'],defaults:{harness:'fixture'}});Object.assign(sdk.host,f.h);
  const p=mod.createProjects(sdk.host,f.ctx,(()=>{let i=0;return ()=>'extkey-'+(++i);})());
  await p.load();await p.openMain();
  await p.send('main','Salut');
  const first=f.sessions[p.record('main').session_id].messages[0].content;
  assert.match(first,/ne mets jamais de champ "bot" ni "harness"/,'one engine per project: the coordinator picks neither an engine nor an agent');
  // The coordinator knows the engine a new thread will use and that the bot does not choose it.
  assert.match(first,/chaque fil tourne sur fixture, en ton nom/);
  assert.ok(!/Bots autorisés/.test(first),'no agent roster with an external engine');
  assert.ok(!/"bot":"/.test(first),'no bot in the block template');
  const before=f.calls.filter(c=>c[1]==='session.create').length;
  f.emit({type:'message.complete',session_id:p.state.views.main.runtime,profile:'default',seq:5,payload:{text:'```hermes-delegate\n{"bot":"alice","chantier":"export","title":"Export","task":"Corrige."}\n```'}});
  await until(()=>p.state.delegations?.some(d=>d.handoff==='fixture'));
  await new Promise(z=>setTimeout(z,50));
  assert.equal(f.calls.filter(c=>c[1]==='session.create').length,before,'no native thread');
  // Shown at once on the right: a placeholder (no Hermes session) the supervisor adopts by ref.
  const keys=Object.keys(p.state.project.threads||{});
  assert.equal(keys.length,1);
  const ph=p.record(keys[0]);
  assert.equal(ph.harness,'fixture');assert.equal(ph.status,'creating');assert.equal(ph.created_by,'desktop');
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
  const f=fixture({labels:{},default_bots:['alice']},{bots:['alice'],defaults:{harness:'fixture'},threads:{'thread-x':{bot:'default',harness:'fixture',status:'idle',title:'Export',auto_rounds:4,
    harness_session:{session_id:'11111111-2222-4333-8444-555555555555'}}}});
  Object.assign(sdk.host,f.h);
  const p=mod.createProjects(sdk.host,f.ctx);await p.load();
  const pp={...p,record:k=>p.record(k),state:p.state,queueExternal:(k,t)=>p.queueExternal(k,t),runInfo:async()=>({state:'completed',result:'ok',cancelable:false})};
  const v=render(React.createElement(mod.ExternalThreadView,{p:pp,k:'thread-x',onBack(){},setNotice(){}}));
  const box=await waitFor(()=>v.getByRole('textbox',{name:'Écrire dans ce fil (fixture)'}));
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

test('Antigravity thread: the model changes for the next turn on the SAME conversation; other engines are not offered', async () => {
  const sid='f58b9276-983a-475a-85a9-61977e7ef767';
  const f=fixture({labels:{},default_bots:['alice']},{bots:['alice'],defaults:{harness:'antigravity'},threads:{
    'thread-x':{bot:'default',harness:'antigravity',transport:'print',status:'idle',title:'Recette',harness_model:'gemini-pro-orchestrator-neon',harness_session:{harness:'antigravity',session_id:sid}},
    'thread-c':{bot:'default',harness:'codex',transport:'print',status:'idle',title:'C',harness_session:{session_id:sid}},
    'thread-n':{bot:'default',harness:'antigravity',transport:'print',status:'creating',title:'N'}}});
  Object.assign(sdk.host,f.h);
  const p=mod.createProjects(sdk.host,f.ctx);await p.load();
  const ctx={rest:async path=>{assert.equal(path,'/harnesses/antigravity/models');return {source:'cli',models:[{id:'gemini-pro-orchestrator-neon',label:'Orchestrator (Neon)'},{id:'gemini-4-neon-low',label:'Gemini Neon (Low)'}]};}};
  const pp={...p,record:k=>p.record(k),state:p.state,setExternalModel:(k,m)=>p.setExternalModel(k,m),runInfo:async()=>({state:'completed',result:'ok',cancelable:false})};
  const v=render(React.createElement(mod.ExternalThreadView,{ctx,p:pp,k:'thread-x',onBack(){},setNotice(){}}));
  const sel=await waitFor(()=>{const s=v.getByTestId('pe-model-select');assert.ok(s.querySelector('option[value="gemini-4-neon-low"]'));return s;});
  fireEvent.change(sel,{target:{value:'gemini-4-neon-low'}});
  fireEvent.click(v.getByTestId('ext-model-save'));
  await waitFor(()=>assert.equal(JSON.parse(f.files['project.json'].text).threads['thread-x'].harness_model,'gemini-4-neon-low'));
  const r=JSON.parse(f.files['project.json'].text).threads['thread-x'];
  assert.equal(r.harness_session.session_id,sid,'same conversation: the thread is not recreated');
  cleanup();
  for(const k of ['thread-c','thread-n']){
    const w=render(React.createElement(mod.ExternalThreadView,{ctx,p:pp,k,onBack(){},setNotice(){}}));
    await waitFor(()=>w.getByTestId('run-state'));
    assert.equal(w.queryByTestId('ext-model'),null,k+': no model change offered');
    cleanup();
    await assert.rejects(p.setExternalModel(k,'gemini-4-neon-low'));
  }
  await assert.rejects(p.setExternalModel('thread-x','bad model;rm'));
  p.dispose();
});

test('live thread (acp): streamed text, tool diff, approval buttons, queue, interrupt and send', async () => {
  const rec={bot:'alice',harness:'fixture',transport:'acp',status:'active',title:'Export',run:'r-000000000002',worktree:{branch:'threads/x-export'}};
  let state='waiting_approval';
  const ev1=[{seq:1,kind:'user.message',data:{text:'Corrige export',from:'coordinator'}},{seq:2,kind:'message.delta',data:{text:'Bonjour '}},{seq:3,kind:'message.delta',data:{text:'Mathieu'}},
    {seq:4,kind:'tool',data:{id:'t1',title:'Edit a.js',kind:'edit',status:'completed',diffs:[{path:'/w/a.js',new:'x=1',added:1,removed:0}]}},
    {seq:5,kind:'permission.request',data:{request_id:'q1',tool:'Bash',title:'git push',input:{command:'git push'},choices:['allow_once','allow_always','deny']}}];
  const calls=[];
  const p={record:()=>rec,
    liveEvents:async(k,since)=>{calls.push(['events',{...since}]);const evs=ev1.filter(e=>e.seq>(since['r-000000000002']||0));
      return {runs:[{run:{id:'r-000000000002',state,model:'claude-test',last_event_seq:5},events:evs}],queue:state==='running'?[{ref:'a',task:'Et un test',from:'person'}]:[],thread:{branch:'threads/x-export'}};},
    liveApprove:async(k,run,req,dec)=>{calls.push(['approve',run,req,dec]);state='running';return {ok:true};},
    liveSend:async(k,text,interrupt)=>{calls.push(['send',text,interrupt]);return {queued:true};},
    liveInterrupt:async()=>({canceled:true})};
  const v=render(React.createElement(mod.LiveThreadView,{p,k:'thread-x',onBack(){},setNotice(){}}));
  await waitFor(()=>assert.equal(v.getAllByTestId('live-text')[0].textContent,'Bonjour Mathieu'));
  assert.match(v.getByTestId('live-meta').textContent,/fixture · claude-test · threads\/x-export · attend ton approbation · 1 tour$/);
  assert.match(v.getByTestId('live-tool').textContent,/a\.js \+1 −0/);
  assert.ok(v.getByText('Toujours pour ce fil'));
  fireEvent.click(v.getByText('Autoriser une fois'));
  await waitFor(()=>assert.deepEqual(calls.find(c=>c[0]==='approve'),['approve','r-000000000002','q1','allow_once']));
  await waitFor(()=>assert.ok(v.getByTestId('live-queued')),{timeout:3000});
  const box=v.getByRole('textbox');
  fireEvent.change(box,{target:{value:'Stop, fais plutôt ça'}});
  fireEvent.click(v.getByText('Interrompre et envoyer'));
  await waitFor(()=>assert.deepEqual(calls.find(c=>c[0]==='send'),['send','Stop, fais plutôt ça',true]));
  // incremental polling: the second call asks only for what is new
  assert.ok(calls.filter(c=>c[0]==='events').some(c=>c[1]['r-000000000002']===5));
  cleanup();
});

test('liveRows: a past approval shows its outcome; gated actions offer no "always"', () => {
  const rows=mod.liveRows([{run:{id:'r1',state:'completed'},events:[
    {seq:1,kind:'permission.request',data:{request_id:'q',title:'git push',choices:['allow_once','deny'],policy:'gate'}},
    {seq:2,kind:'permission.resolved',data:{request_id:'q',decision:'deny',by:'timeout'}},
    {seq:3,kind:'thought.delta',data:{text:'a'}},{seq:4,kind:'thought.delta',data:{text:'b'}}]}]);
  assert.equal(rows[0].open,false);assert.equal(rows[0].resolved.by,'timeout');
  assert.equal(rows[1].text,'ab');
  assert.equal(mod.liveMeta([{run:{id:'r1'},events:[{kind:'usage',data:{cost:{amount:0.5,currency:'USD'}}}]}]).cost,'0.50 USD');
});

test('Claude blocked: no launch promise, placeholder or native session even on a repeated directive',async()=>{
  const f=fixture(SETTINGS,{bots:['alice'],defaults:{harness:'claude-code'}});
  Object.assign(sdk.host,f.h);
  const p=mod.createProjects(sdk.host,f.ctx);
  try{
    await p.load();await p.openMain();await p.send('main','Salut');
    const first=f.sessions[p.record('main').session_id].messages[0].content;
    assert.match(first,/compte Claude Code/);
    assert.doesNotMatch(first,/chaque fil tourne|hermes-delegate/);
    const count=()=>f.calls.filter(c=>c[1]==='session.create').length;
    const before=count();
    const send=seq=>f.emit({type:'message.complete',session_id:p.state.views.main.runtime,profile:'default',seq,
      payload:{text:'```hermes-delegate\n{"chantier":"export","title":"Export","task":"Corrige."}\n```'}});
    send(5);
    await until(()=>p.state.delegations?.some(d=>/compte Claude Code/.test(d.error)));
    send(6);
    await new Promise(z=>setTimeout(z,50));
    assert.equal(count(),before);
    assert.equal(Object.keys(p.state.project.threads||{}).length,0);
    assert.equal(p.state.delegations.length,1);
    assert.ok(!p.state.delegations[0].handoff);
  }finally{p.dispose();}
});

test('Claude ACP and legacy threads remain readable and refuse a follow-up without an account binding',async()=>{
  for(const transport of ['print','acp']){
    const rec={bot:'default',harness:'claude-code',transport,status:'idle',title:'Export',
      harness_session:{session_id:'session-origin',account_id:'account-origin'}};
    const f=fixture({labels:{},default_bots:['alice']},{bots:['alice'],threads:{'thread-x':rec}});
    Object.assign(sdk.host,f.h);
    const p=mod.createProjects(sdk.host,f.ctx);await p.load();
    try{
      const before=f.files['project.json'].text;
      const view=transport==='acp'?mod.LiveThreadView:mod.ExternalThreadView;
      const pp={record:()=>rec,state:p.state,liveEvents:async()=>({runs:[],queue:[]}),runInfo:async()=>({state:'completed',result:'OK'})};
      const v=render(React.createElement(view,{p:pp,k:'thread-x',onBack(){},setNotice(){}}));
      assert.match(v.container.textContent,/compte Claude Code/);
      assert.equal(v.queryByRole('textbox'),null);
      await assert.rejects(p.liveSend('thread-x','test',true),/compte Claude Code/);
      await assert.rejects(p.queueExternal('thread-x','test'),/compte Claude Code/);
      assert.equal(f.files['project.json'].text,before);
    }finally{p.dispose();cleanup();}
  }
});

test('bound Claude delegation without placeholder wakes the supervisor and discovers a fast completed run',async()=>{
  const binding='b'.repeat(64);
  const f=fixture(SETTINGS,{bots:['alice'],defaults:{harness:'claude-code',claude_binding:binding}});
  Object.assign(sdk.host,f.h);
  const p=mod.createProjects(sdk.host,f.ctx);
  try{
    await p.load();await p.openMain();await p.send('main','Salut');
    const d={chantier:'export',title:'Export',task:'Corrige.'};
    const count=()=>f.calls.filter(c=>c[1]==='prompt.submit'||c[1]==='session.create').length;
    const before=count();
    f.emit({type:'message.complete',session_id:p.state.views.main.runtime,profile:'default',seq:5,
      payload:{text:'```hermes-delegate\n'+JSON.stringify(d)+'\n```'}});
    await until(()=>f.calls.some(c=>c[1]==='POST'&&c[2]==='/projects/test/supervisor/kick'),4000);
    assert.equal(Object.keys(p.state.project.threads).length,0);
    const pj=JSON.parse(f.files['project.json'].text);
    const ref=mod.delegationRef(d);
    pj.main.delegated_refs=[ref];
    pj.threads['thread-fast']={ref,status:'idle',harness:'claude-code',transport:'acp',claude_binding:binding,
      run:'r-111111111111',summary:'Complete',bot:'default'};
    f.files['project.json']={name:'project.json',text:JSON.stringify(pj),sha256:'complete'};
    assert.equal(await p.pollExternal(),true);
    assert.equal(p.record('thread-fast').summary,'Complete');
    assert.equal(await p.pollExternal(),false);
    assert.equal(count(),before,'only reread the finished project and coordinator history');
  }finally{p.dispose();}
});

test('conversation names follow the saved engine and hide status envelopes only in answers', async () => {
  const status='\n\n```hermes-status\n{"state":"done","note":"internal"}\n```';
  const code='```json\n{"visible":true}\n```';
  try {
    for (const lang of ['fr','en']) for (const [harness,name] of [['claude-code','Claude'],['codex','Codex'],['antigravity','Gems']]) {
      mod.setLocale(lang);
      const rec={bot:'default',harness,transport:'acp',title:'Calcul',status:'idle'};
      const p={record:()=>rec,coordinatorLabel:'Jarvis',liveEvents:async()=>({runs:[{
        run:{id:'r1',state:'completed'},events:[
          {seq:1,kind:'user.message',data:{text:'Calculate',from:'coordinator'}},
          {seq:2,kind:'message.delta',data:{text:'4055'+status.slice(0,12)}},
          {seq:3,kind:'message.delta',data:{text:status.slice(12)}},
          {seq:4,kind:'user.message',data:{text:'Show JSON',from:'person'}},
          {seq:5,kind:'message.delta',data:{text:code+status}}
        ]}]})};
      const v=render(React.createElement(mod.LiveThreadView,{p,k:'thread-x',onBack(){},setNotice(){}}));
      await waitFor(()=>assert.equal(v.getAllByTestId('live-text').length,2));
      assert.equal(v.getAllByTestId('live-text')[0].textContent,'4055');
      assert.match(v.getAllByTestId('live-text')[1].textContent,/visible/);
      assert.equal(v.getAllByText(name).length,2);
      assert.ok(v.getByText('Jarvis'));
      assert.ok(v.getByText(mod.t('live.you')));
      assert.doesNotMatch(v.container.textContent,/internal|hermes-status|\{name\}/);
      assert.match(mod.t('live.coordinatorWorking',{name:'Jarvis'}),/Jarvis/);
      assert.doesNotMatch(mod.t('live.coordinator'),/\{name\}/);
      cleanup();
      const r=render(React.createElement(mod.ReportCard,{record:rec,report:{key:'thread-x',title:'Calcul',bot:'default',status:'done',answer:'4055'}}));
      assert.ok(r.getByText(name));
      assert.ok(r.getByText('4055'));
      assert.match(r.getByTestId('thread-report').getAttribute('aria-label'),new RegExp(name));
      cleanup();
    }
  } finally {cleanup();mod.setLocale('fr');}
});

test('a configured coordinator name overrides the selected profile label', () => {
  const p=mod.createProjects(sdk.host,fixture().ctx,undefined,{id:'demo'});
  try {
    mod.applySettings({labels:{default:'Jarvis'}});
    assert.equal(p.coordinatorLabel,'Jarvis');
    mod.applySettings({labels:{default:'Jarvis'},coordinator_label:'Chef'});
    assert.equal(p.coordinatorLabel,'Chef');
  } finally {p.dispose();mod.applySettings(null);}
});

test('a transient events 404 stays local and clears when the thread recovers', async () => {
  let attempts=0;
  const notices=[];
  const p={record:()=>({harness:'codex',transport:'acp',title:'Calcul'}),liveEvents:async()=>{
    if (!attempts++) throw Error('404 Not Found');
    return {runs:[{run:{id:'r1',state:'completed'},events:[{seq:1,kind:'message.delta',data:{text:'4055'}}]}]};
  }};
  const v=render(React.createElement(mod.LiveThreadView,{p,k:'thread-x',onBack(){},setNotice:x=>notices.push(x)}));
  try {
    await waitFor(()=>assert.match(v.getByRole('alert').textContent,/404 Not Found/));
    await waitFor(()=>assert.equal(v.getByTestId('live-text').textContent,'4055'),{timeout:6500});
    assert.equal(v.queryByRole('alert'),null);
    assert.deepEqual(notices,[]);
  } finally {cleanup();}
});

test('ACP conversation distinguishes sender, time, folded messages, tools and scroll position', async () => {
  const events=[
    {seq:1,kind:'user.message',at:'2026-12-15T17:27:46Z',data:{text:'Long '.repeat(650),from:'coordinator'}},
    {seq:2,kind:'tool',data:{id:'test',status:'completed',title:'Review',output:'OK'}},
    {seq:3,kind:'message.delta',data:{text:'Merci'}},
    {seq:4,kind:'user.message',data:{from:'person',text:'En privé'}},
  ];
  const p={record:()=>({harness:'codex',transport:'acp',title:'Test'}),coordinatorLabel:'Jarvis',
    liveEvents:async()=>({runs:[{run:{id:'r1',state:'completed'},events}]})};
  const v=render(React.createElement(mod.LiveThreadView,{p,k:'thread-x',onBack(){},setNotice(){}}));
  try {
    const rows=await v.findAllByTestId('live-user');
    assert.deepEqual(rows.map(r=>r.dataset.from),['coordinator','person']);
    assert.equal(v.container.querySelectorAll('time').length,1);
    assert.equal(v.container.querySelector('time').dateTime,events[0].at);
    assert.equal(v.getByTestId('live-tool').open,false);
    assert.equal(v.getByTestId('live-fold').dataset.open,'false');
    fireEvent.click(v.getByText('Voir plus'));
    assert.equal(v.getByTestId('live-fold').dataset.open,'true');
    fireEvent.click(v.getByText('Voir moins'));
    const scroll=v.getByTestId('live-scroll');
    Object.defineProperties(scroll,{scrollHeight:{value:1400},clientHeight:{value:300}});
    scroll.scrollTop=50;fireEvent.scroll(scroll);
    assert.equal(scroll.scrollTop,50);
    fireEvent.click(v.getByTestId('live-to-bottom'));
    assert.ok(scroll.scrollTop>=1100);
    assert.equal(v.queryByTestId('live-to-bottom'),null);
  } finally {cleanup();}
});

test('group adjacent forwards only and keep internal blocks hidden across usage events',async()=>{
  const events=[
    {seq:1,kind:'user.message',data:{text:'A',from:'coordinator'}},
    {seq:2,kind:'user.message',data:{text:'B',from:'coordinator'}},
    {seq:3,kind:'user.message',data:{text:'C',from:'person'}},
    {seq:4,kind:'user.message',data:{text:'D',from:'coordinator'}},
    {seq:5,kind:'message.delta',data:{text:'210\n\n```hermes-st'}},
    {seq:6,kind:'usage',data:{used:500}},
    {seq:7,kind:'message.delta',data:{text:'atus\n{"state":"done"}\n```'}}
  ];
  const p={record:()=>({harness:'antigravity',transport:'acp',title:'Test'}),coordinatorLabel:'Jarvis',
    liveEvents:async()=>({runs:[{run:{id:'r1',state:'completed'},events}]})};
  const v=render(React.createElement(mod.LiveThreadView,{p,k:'thread-x',onBack(){},setNotice(){}}));
  try {
    await v.findByText('2 messages transférés depuis le chat du projet');
    assert.equal(v.getByText('Transféré depuis le chat du projet').closest('div').textContent,'JarvisTransféré depuis le chat du projet');
    assert.equal(v.getAllByText('Jarvis').length,2);
    assert.equal(v.getAllByTestId('live-private').length,1);
    assert.equal(v.getAllByTestId('live-user').filter(e=>e.dataset.private==='true').map(e=>e.textContent).join(),'C');
    assert.ok(v.getByText('Toi'));
    assert.ok(v.getByText('Gems'));
    assert.equal(v.getByTestId('live-text').textContent,'210');
    assert.deepEqual(v.getAllByTestId('live-user').map(e=>e.textContent),['A','B','C','D']);
  } finally {cleanup();}
});

test('Desktop Threads look: one label per turn, native-width bubbles, long logs folded by lines, new-message button keeps the reading place',async()=>{
  const log='```\n'+Array.from({length:40},(_,i)=>'ligne '+i).join('\n')+'\n```';
  let events=[
    {seq:1,kind:'user.message',at:'2026-12-15T17:27:46Z',data:{text:'Fais le test',from:'coordinator'}},
    {seq:2,kind:'message.delta',at:'2026-12-15T17:28:00Z',data:{text:'Je lis le fichier.'}},
    {seq:3,kind:'tool',data:{id:'t1',status:'completed',title:'Read a.js'}},
    {seq:4,kind:'message.delta',at:'2026-12-15T17:28:10Z',data:{text:log}},
    {seq:5,kind:'user.message',data:{from:'person',text:'Merci'}},
    {seq:6,kind:'message.delta',at:'2026-12-15T17:29:00Z',data:{text:'De rien.'}},
  ];
  const p={record:()=>({harness:'claude-code',transport:'acp',title:'Un titre très long qui ne doit pas casser la ligne du retour',claude_binding:true}),coordinatorLabel:'Jarvis',
    liveEvents:async()=>({runs:[{run:{id:'r1',state:'completed'},events}]})};
  const v=render(React.createElement(mod.LiveThreadView,{p,k:'thread-x',onBack(){},setNotice(){}}));
  try {
    await waitFor(()=>assert.equal(v.getAllByTestId('live-text').length,3));
    // "Claude" is said once for the turn that a tool call interrupts, again after the person's message.
    assert.equal(v.getAllByText('Claude').length,2);
    assert.equal(v.container.querySelectorAll('[data-cont="true"]').length,1);
    assert.equal(v.getAllByTestId('live-user')[0].style.maxWidth,'min(100%, max(23.75rem, 60%))');
    assert.equal(v.getAllByTestId('live-fold').length,1);
    assert.match(v.getByTestId('live-fold').textContent,/ligne 39/);
    assert.equal(v.getByTestId('live-meta').style.whiteSpace,'nowrap');
    assert.equal(v.getByText(/Un titre très long/).style.textOverflow,'ellipsis');
    assert.ok(!v.container.textContent.includes('{"'));
    const scroll=v.getByTestId('live-scroll');
    Object.defineProperties(scroll,{scrollHeight:{value:1400,configurable:true},clientHeight:{value:300}});
    scroll.scrollTop=40;fireEvent.scroll(scroll);
    await waitFor(()=>assert.equal(v.getByTestId('live-to-bottom').dataset.fresh,undefined));
    events=events.concat([{seq:7,kind:'message.delta',data:{text:'Suite'}},{seq:8,kind:'tool',data:{id:'t2',status:'completed',title:'Run'}}]);
    await waitFor(()=>assert.equal(v.getByTestId('live-to-bottom').dataset.fresh,'true'),{timeout:8000});
    assert.equal(scroll.scrollTop,40);
    assert.match(v.getByTestId('live-to-bottom').textContent,/Nouveaux messages/);
    fireEvent.click(v.getByTestId('live-to-bottom'));
    assert.ok(scroll.scrollTop>=1100);
    assert.equal(v.queryByTestId('live-to-bottom'),null);
  } finally {cleanup();}
});

test('slow runner: one read at a time, every answer kept, next read armed after errors, stops on unmount, no cross-thread leak', async () => {
  const sleep=ms=>new Promise(r=>setTimeout(r,ms));
  let calls=0, inflight=0, maxInflight=0;
  const reads=[];
  const p={record:k=>({harness:'codex',transport:'acp',title:'Fil '+k}),coordinatorLabel:'Jarvis',
    liveEvents:async(k,cursor)=>{
      calls++; inflight++; maxInflight=Math.max(maxInflight,inflight); reads.push(k);
      try {
        if (k==='thread-b') return {runs:[{run:{id:'rb',state:'completed'},events:[{seq:1,kind:'message.delta',data:{text:'réponse B'}}]}]};
        if (calls===1) return {runs:[{run:{id:'r1',state:'running'},events:[{seq:1,kind:'user.message',data:{text:'Calcule',from:'person'}}]}]};
        await sleep(1450);
        if (calls===2) throw Error('timeout réseau');
        return {runs:[{run:{id:'r1',state:'completed'},events:[{seq:1,kind:'user.message',data:{text:'Calcule',from:'person'}},{seq:2,kind:'message.delta',data:{text:'4055'}}].filter(e=>e.seq>(cursor.r1||0))}]};
      } finally { inflight--; }
    }};
  const v=render(React.createElement(mod.LiveThreadView,{p,k:'thread-a',onBack(){},setNotice(){}}));
  try {
    await v.findByTestId('live-user');
    // Call 2 fails after 1.45 s, call 3 answers after 1.45 s more: the answer must land, never be dropped.
    await waitFor(()=>assert.equal(v.getByTestId('live-text').textContent,'4055'),{timeout:9000});
    assert.equal(maxInflight,1,'never two reads in flight');
    assert.match(v.getByTestId('live-meta').textContent,/terminé/);
    assert.equal(v.getAllByTestId('live-user').length,1,'cursor keeps events unique');
    // Hold a real pending read across the switch instead of sleeping after a completed one.
    let resolveLate;
    const pending = new Promise(resolve => { resolveLate = resolve; });
    const waiting = {...p,liveEvents:()=>pending};
    v.rerender(React.createElement(mod.LiveThreadView,{p:waiting,k:'thread-pending',onBack(){},setNotice(){}}));
    const before=calls;
    v.rerender(React.createElement(mod.LiveThreadView,{p,k:'thread-b',onBack(){},setNotice(){}}));
    await waitFor(()=>assert.equal(v.getByTestId('live-text').textContent,'réponse B'));
    await React.act(async () => {
      resolveLate({runs:[{run:{id:'late',state:'completed'},events:[{seq:1,kind:'message.delta',data:{text:'late answer'}}]}]});
      await pending;
    });
    assert.equal(v.getAllByTestId('live-text').length,1);
    assert.equal(v.getByTestId('live-text').textContent,'réponse B');
    assert.ok(calls>before);
    v.unmount();
    const atUnmount=calls;
    await sleep(4500);
    assert.equal(calls,atUnmount,'no read after unmount');
  } finally {cleanup();}
});

test('a send during an in-flight read queues a single immediate refresh', async () => {
  let release;
  const first = new Promise(resolve => { release = resolve; });
  let calls=0, inflight=0, maxInflight=0, sent=false;
  const p={record:()=>({harness:'codex',transport:'acp',title:'Fil'}),coordinatorLabel:'Jarvis',
    liveSend:async()=>{sent=true;},
    liveEvents:async()=>{calls++;inflight++;maxInflight=Math.max(maxInflight,inflight);
      try { const delivered=sent; if(calls===1) await first; return {runs:[{run:{id:'r1',state:'completed'},events:delivered?[{seq:1,kind:'message.delta',data:{text:'avant'}},{seq:2,kind:'user.message',data:{text:'Encore',from:'person'}},{seq:3,kind:'message.delta',data:{text:'après envoi'}}]:[{seq:1,kind:'message.delta',data:{text:'avant'}}]}]}; }
      finally {inflight--;}}};
  const v=render(React.createElement(mod.LiveThreadView,{p,k:'thread-x',onBack(){},setNotice(){}}));
  try {
    assert.equal(inflight,1);
    const input=v.getByRole('textbox');
    fireEvent.change(input,{target:{value:'Encore'}});
    fireEvent.keyDown(input,{key:'Enter'});
    await waitFor(()=>assert.ok(sent));
    assert.equal(calls,1);
    release();
    // Idle polling is every 4 s: the send must trigger a read well before.
    await waitFor(()=>assert.ok(v.getAllByTestId('live-text').some(e=>e.textContent==='après envoi')),{timeout:2500});
    assert.equal(maxInflight,1);
  } finally {cleanup();}
});

test('coordinator diagnostic opt-in and pending human card are distinct', () => {
  assert.equal(mod.cleanHarnessPolicy({security:{approvals:'coordinator'}}).security.approvals,'coordinator');
  assert.equal(mod.cleanHarnessPolicy({}).security.approvals,'');
  const info={state:'waiting_approval',events:[]};
  const emit=(name,id='p')=>info.events.push({kind:'permission.'+name,data:{request_id:id}});
  emit('request'); assert.equal(mod.needsHumanApproval(info),true);
  emit('consulting'); assert.equal(mod.needsHumanApproval(info),false);
  emit('request','other'); assert.equal(mod.needsHumanApproval(info),true);
  emit('resolved','other'); assert.equal(mod.needsHumanApproval(info),false);
  emit('human'); assert.equal(mod.needsHumanApproval(info),true);
});

test('ACP: restore draft and reading position only in the original scope and session', async () => {
  const values=new Map(), notices=[];
  const storage={get:k=>values.get(k),set:(k,v)=>values.set(k,v),remove:k=>values.delete(k)};
  const rec={harness:'claude-code',transport:'acp',title:'Test',claude_binding:'account',
    harness_session:{session_id:'session-1'},status:'idle',review:'awaiting_input'};
  const p={record:()=>rec,coordinatorLabel:'Jarvis',state:{project:{threads:{a:rec}},views:{}},
    liveEvents:async()=>({runs:[{run:{id:'r1',state:'completed'},events:[{seq:1,kind:'message.delta',data:{text:'Question'}}]}]}),
    liveSend:async()=>{throw Error('refused')}};
  async function open(scope='profile/project',k='a') {
    const tree=()=>React.createElement(mod.MediaContext.Provider,{value:{scope,storage,record:p.record}},
      React.createElement(mod.LiveThreadView,{p,k,onBack(){},setNotice:m=>notices.push(m)}));
    const v=render(tree());
    await v.findByTestId('live-text');
    const scroll=v.getByTestId('live-scroll');
    Object.defineProperties(scroll,{scrollHeight:{value:1400},clientHeight:{value:300}});
    return {v,scroll,refresh:()=>v.rerender(tree()),box:v.getByTestId('live-input').querySelector('textarea')};
  }
  try {
    rec.harness_session.session_id='';
    let a=await open();
    assert.match(a.v.getByTestId('live-meta').textContent,/Attend ta réponse/);
    fireEvent.change(a.box,{target:{value:'à garder'}});
    rec.harness_session.session_id='session-1';a.refresh();assert.equal(a.box.value,'à garder');
    a.scroll.scrollTop=123;fireEvent.scroll(a.scroll);
    a.v.unmount();
    for (const args of [['profile/project','b'],['other/project']]) {
      const other=await open(...args);
      assert.equal(other.box.value,'');assert.notEqual(other.scroll.scrollTop,123);other.v.unmount();
    }
    rec.harness_session.session_id='session-2';
    const other=await open();assert.equal(other.box.value,'');other.v.unmount();
    rec.harness_session.session_id='session-1';rec.report_pending=true;
    a=await open();
    assert.match(a.v.getByTestId('live-meta').textContent,/Attend Jarvis/);
    assert.equal(a.box.value,'à garder');assert.equal(a.scroll.scrollTop,123);
    fireEvent.keyDown(a.box,{key:'Enter'});
    await waitFor(()=>assert.deepEqual(notices,['refused']));
    assert.equal(a.box.value,'à garder');
    fireEvent.click(a.v.getByTestId('live-to-bottom'));
    let finish;
    p.liveSend=()=>new Promise(resolve=>{finish=resolve});
    fireEvent.keyDown(a.box,{key:'Enter'});
    a.v.unmount();
    a=await open();fireEvent.change(a.box,{target:{value:'plus récent'}});
    finish(true);await Promise.resolve();a.v.unmount();
    a=await open();assert.equal(a.box.value,'plus récent');assert.notEqual(a.scroll.scrollTop,123);
    p.liveSend=async()=>true;
    fireEvent.keyDown(a.box,{key:'Enter'});
    await waitFor(()=>assert.equal(a.box.value,''));
    a.v.unmount();assert.equal((await open()).box.value,'');
  } finally {cleanup()}
});

test('live thread: a queued turn says it waits for a slot and who holds it, not "working"', async () => {
  const rec={bot:'alice',harness:'claude-code',transport:'acp',status:'active',title:'Reveal',run:'r-000000000009',claude_binding:'e'.repeat(64)};
  const holders=[{project:'autre',thread:'t-a',state:'waiting_approval'},{project:'autre',thread:'t-b',state:'running'}];
  const p={record:()=>rec,state:{project:{id:'reveal'}},
    liveEvents:async()=>({runs:[{run:{id:'r-000000000009',state:'queued',created_at:new Date(Date.now()-90000).toISOString(),
      waiting_slot:{engine:'claude-code',max:2,holders}},events:[{seq:1,at:new Date().toISOString(),kind:'user.message',data:{text:'GO',from:'coordinator'}}]}],queue:[],thread:null}),
    liveApprove:async()=>({}),liveSend:async()=>({}),liveInterrupt:async()=>({})};
  const v=render(React.createElement(mod.LiveThreadView,{p,k:'thread-r',onBack(){},setNotice(){}}));
  const prog=await waitFor(()=>v.getByTestId('live-progress'));
  assert.match(prog.textContent,/En file pour le runner/);
  const slot=v.getByTestId('live-slot');
  assert.match(slot.textContent,/2 places Claude Code/);
  assert.match(slot.textContent,/t-a \(autre\), attend ton approbation/);
  assert.match(slot.textContent,/Réponds à leur approbation/);
  assert.equal(v.queryByText(/travaille…/),null);
  cleanup();
});

test('ExternalThreadView shows worktree branch and removes it in two clicks when idle', async () => {
  mod.setLocale('en');
  let removed = '';
  const notices = [];
  const rec = {bot: 'alice', harness: 'codex', transport: 'print', status: 'idle', title: 'Codex WT',
    worktree: {branch: 'threads/thread-c1-codex-wt', path: '/wt/c1'}, harness_session: {session_id: 'cs-1'}};
  const p = {record: () => rec, state: {project: {id: 'demo'}}, kickState: () => null,
    runInfo: async () => ({state: 'completed', result: 'Done'}),
    removeWorktree: async k => { removed = k; return {removed: true, branch: rec.worktree.branch}; }};
  const v = render(React.createElement(mod.ExternalThreadView, {p, k: 'thread-c1', onBack() {}, setNotice: m => notices.push(m)}));
  assert.match(v.getByTestId('ext-meta').textContent, /threads\/thread-c1-codex-wt/);
  fireEvent.click(v.getByTestId('worktree-cleanup'));
  assert.equal(removed, '', 'needs explicit confirmation click');
  fireEvent.click(v.getByTestId('worktree-cleanup-confirm'));
  await waitFor(() => assert.equal(removed, 'thread-c1'));
  assert.match(notices[0], /threads\/thread-c1-codex-wt/);
  cleanup();
});

test('ExternalThreadView streams multi-turn print events (user, tools, delta) via liveEvents and updates on replace', async () => {
  mod.setLocale('en');
  const rec = {bot: 'default', harness: 'codex', transport: 'print', status: 'active', title: 'Live Print', run: 'r-2', harness_session: {session_id: 'th-1'}};
  let poll = 0;
  const p = {
    record: () => rec,
    state: {project: {id: 'demo'}},
    kickState: () => null,
    runInfo: async () => ({state: 'running', session_id: 'th-1', cancelable: false}),
    liveEvents: async (k, since) => {
      poll++;
      if (poll === 1) {
        return {
          runs: [
            {run: {id: 'r-1', state: 'completed', last_event_seq: 3}, replace: true, durable_seq: 3, events: [
              {seq: 0, kind: 'user.message', data: {text: 'First turn ask', from: 'coordinator'}},
              {seq: 1, kind: 'message.delta', data: {text: 'First turn reply'}},
            ]},
            {run: {id: 'r-2', state: 'running', last_event_seq: 2}, replace: true, durable_seq: 0, events: [
              {seq: 0, kind: 'user.message', data: {text: 'Second turn ask', from: 'person'}},
              {seq: 1, kind: 'tool', data: {id: 't1', title: 'command', kind: 'command', status: 'in_progress'}},
              {seq: 2, kind: 'message.delta', data: {text: 'Working '}},
            ]},
          ],
          queue: [],
        };
      }
      assert.equal(since['r-1'], 3, 'completed print run uses durable_seq cursor');
      return {
        runs: [
          {run: {id: 'r-2', state: 'running', last_event_seq: 3}, replace: true, durable_seq: 0, events: [
            {seq: 0, kind: 'user.message', data: {text: 'Second turn ask', from: 'person'}},
            {seq: 1, kind: 'tool', data: {id: 't1', title: 'command', kind: 'command', status: 'completed'}},
            {seq: 2, kind: 'message.delta', data: {text: 'Working on it!'}},
          ]},
        ],
        queue: [],
      };
    },
  };
  const v = render(React.createElement(mod.ExternalThreadView, {p, k: 'thread-p1', onBack() {}, setNotice() {}}));
  await waitFor(() => assert.ok(v.getByTestId('ext-stream')));
  assert.equal(v.queryByTestId('run-result'), null, 'stream replaces duplicate run-result block');
  assert.equal(v.getAllByTestId('live-user').length, 2);
  assert.equal(v.getAllByTestId('live-tool').length, 1);
  assert.match(v.getAllByTestId('live-text')[0].textContent, /First turn reply/);
  assert.match(v.getAllByTestId('live-text')[1].textContent, /Working/);
  await waitFor(() => assert.match(v.getAllByTestId('live-text')[1].textContent, /Working on it!/), {timeout: 3000});
  assert.equal(v.getAllByTestId('live-text')[1].textContent, 'Working on it!', 'replace does not duplicate deltas');
  assert.equal(v.getAllByTestId('live-tool').length, 1);
  cleanup();
});

test('WorktreePrBar: diff drawer, push & open PR form, failing CI ask-to-fix, merged PR resolve & cleanup', async () => {
  mod.setLocale('en');
  const branch = 'threads/thread-pr1-feat';
  const notices = [];
  const created = [];
  const fixed = [];
  let removed = '';
  let resolved = '';
  const diffPayload = {
    exists: true, dirty: false, dirty_files: 0, commits_ahead: 1, branch, base_ref: 'origin/main', base_sha: 'abc1234',
    commits: [{sha: '1111111111111111', short: '1111111', subject: 'Add PR bar', at: '2027-01-01T00:00:00Z'}],
    files: [{path: 'src/app.js', status: 'modified', added: 5, removed: 1}],
    diff: 'diff --git a/src/app.js b/src/app.js\n+console.log(1);',
    truncated: false,
  };
  // 1) No PR yet -> open diff drawer + submit draft PR form
  const rec1 = {bot: 'alice', harness: 'codex', transport: 'print', status: 'idle', title: 'Feat PR', worktree: {branch, path: '/wt/1'}};
  const p1 = {
    record: () => rec1,
    state: {project: {id: 'demo'}},
    runInfo: async () => ({state: 'completed', result: 'ok'}),
    worktreeDiff: async () => diffPayload,
    threadPr: async () => ({available: true, branch, pr: null}),
    createThreadPr: async (k, body) => {
      created.push({k, ...body});
      return {pushed: true, created: true, pr: {number: 42, url: 'https://github.com/org/repo/pull/42', state: 'OPEN', draft: true, checks: {total: 0, passed: 0, failed: 0, pending: 0}}};
    },
  };
  const v1 = render(React.createElement(mod.ExternalThreadView, {p: p1, k: 'thread-pr1', onBack() {}, setNotice: m => notices.push(m)}));
  await waitFor(() => assert.ok(v1.getByTestId('wt-pr-open')));
  fireEvent.click(v1.getByTestId('wt-diff-toggle'));
  await waitFor(() => assert.match(v1.getByTestId('wt-diff-pre').textContent, /\+console\.log\(1\);/));
  assert.match(v1.getByTestId('wt-diff-panel').textContent, /1111111/);
  assert.match(v1.getByTestId('wt-diff-panel').textContent, /src\/app\.js \+5 -1/);
  fireEvent.click(v1.getByTestId('wt-pr-open'));
  const form = await waitFor(() => v1.getByTestId('wt-pr-form'));
  assert.ok(form.querySelector('input[type="checkbox"]').checked, 'draft checked by default');
  fireEvent.change(v1.getByRole('textbox', {name: 'Pull request title'}), {target: {value: 'Feat: PR bar'}});
  fireEvent.click(v1.getByTestId('wt-pr-submit'));
  await waitFor(() => assert.deepEqual(created, [{k: 'thread-pr1', title: 'Feat: PR bar', draft: true}]));
  assert.match(v1.getByTestId('wt-pr-badge').textContent, /PR #42/);
  assert.match(v1.getByTestId('wt-pr-badge').textContent, /Draft/);
  cleanup();

  // 2) Open PR with failing CI & CHANGES_REQUESTED -> Ask thread to fix (LiveThreadView / ACP uses liveSend)
  const rec2 = {bot: 'alice', harness: 'claude-code', transport: 'acp', status: 'idle', title: 'Live PR', worktree: {branch, path: '/wt/2'}};
  const p2 = {
    record: () => rec2,
    state: {project: {id: 'demo'}},
    liveEvents: async () => ({runs: [], queue: [], thread: {branch}}),
    worktreeDiff: async () => diffPayload,
    threadPr: async () => ({
      available: true, branch,
      pr: {number: 77, url: 'https://github.com/org/repo/pull/77', state: 'OPEN', draft: false, reviewDecision: 'CHANGES_REQUESTED',
           landing: false, checks: {total: 2, passed: 1, failed: 1, pending: 0, failed_names: ['tests'], pending_names: []}},
    }),
    liveSend: async (k, msg, interrupt) => { fixed.push({k, msg, interrupt}); return {queued: false}; },
  };
  const v2 = render(React.createElement(mod.LiveThreadView, {p: p2, k: 'thread-pr2', onBack() {}, setNotice: m => notices.push(m)}));
  await waitFor(() => assert.ok(v2.getByTestId('wt-pr-fix')));
  assert.match(v2.getByTestId('wt-pr-badge').textContent, /CI 1 failed/);
  assert.match(v2.getByTestId('wt-pr-badge').textContent, /Changes requested/);
  fireEvent.click(v2.getByTestId('wt-pr-fix'));
  await waitFor(() => assert.equal(fixed.length, 1));
  assert.match(fixed[0].msg, /PR #77/);
  assert.match(fixed[0].msg, /tests/);
  cleanup();

  // 3) Merged PR -> two-click resolve & remove worktree
  const p3 = {
    ...p1,
    threadPr: async () => ({
      available: true, branch,
      pr: {number: 88, url: 'https://github.com/org/repo/pull/88', state: 'MERGED', draft: false, reviewDecision: 'APPROVED',
           landing: false, checks: {total: 1, passed: 1, failed: 0, pending: 0}},
    }),
    removeWorktree: async k => { removed = k; return {removed: true, branch}; },
    setReview: async (k, state) => { resolved = k + ':' + state; },
  };
  const v3 = render(React.createElement(mod.ExternalThreadView, {p: p3, k: 'thread-pr3', onBack() {}, setNotice: m => notices.push(m)}));
  await waitFor(() => assert.ok(v3.getByTestId('wt-pr-cleanup')));
  assert.match(v3.getByTestId('wt-pr-badge').textContent, /Merged/);
  fireEvent.click(v3.getByTestId('wt-pr-cleanup'));
  assert.equal(removed, '', 'requires explicit second click');
  fireEvent.click(v3.getByTestId('wt-pr-cleanup-confirm'));
  await waitFor(() => assert.equal(removed, 'thread-pr3'));
  assert.equal(resolved, 'thread-pr3:resolved');
  cleanup();
});
