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

test('public settings shape (agents under harnesses) gives the same preference', () => {
  const conf = {harnesses: {default: 'hermes-native', agents: {bravo: {harness: 'claude-code'}}}};
  assert.deepEqual(mod.preferredHarness(conf, {}, 'bravo', null), ['claude-code', 'agent']);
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
  const f=fixture(SETTINGS,{bots:['alice']});Object.assign(sdk.host,f.h);
  const p=mod.createProjects(sdk.host,f.ctx,(()=>{let i=0;return ()=>'extkey-'+(++i);})());
  await p.load();await p.openMain();
  await p.send('main','Salut');
  const first=f.sessions[p.record('main').session_id].messages[0].content;
  assert.match(first,/"harness":"<id>"/,'the coordinator learns the optional engine field');
  assert.match(first,/hermes-native, claude-code/);
  // The coordinator knows the engine a new thread will use and that the bot does not choose it.
  assert.match(first,/un nouveau fil tourne sur Claude Code/);
  assert.match(first,/ne choisis jamais un bot parce que son nom évoque un moteur/);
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
  assert.equal(ph.session_id,null);assert.equal(ph.bot,'alice');assert.equal(ph.title,'Export');assert.match(ph.ref,/./);
  assert.ok(mod.isExternal(ph));
  assert.ok(!(p.state.project.main.delegated_refs||[]).length,'not marked done: the supervisor runs and records it');
  // Same directive seen again (reload): no second placeholder.
  f.emit({type:'message.complete',session_id:p.state.views.main.runtime,profile:'default',seq:6,payload:{text:'```hermes-delegate\n{"bot":"alice","chantier":"export","title":"Export","task":"Corrige."}\n```'}});
  await new Promise(z=>setTimeout(z,50));
  assert.equal(Object.keys(p.state.project.threads||{}).length,1);
  p.dispose();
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
});

test('choisir le moteur : sélecteur de la saisie et changement de moteur d\'un fil ouvert', async () => {
  const f=fixture(SETTINGS,{bots:['alice'],threads:{'thread-abcdefgh01':{session_id:'s-x',bot:'alice',status:'idle',title:'Export'}}});Object.assign(sdk.host,f.h);
  const p=mod.createProjects(sdk.host,f.ctx,(()=>{let i=0;return ()=>'pick-'+(++i);})());
  await p.load();await p.openMain();
  assert.deepEqual(mod.engineChoices(p.state.project),['hermes-native','claude-code']);
  // Composer: the engine picked goes to the coordinator as an explicit request, shown as a chip.
  await p.send('main','Corrige l’export',[],[],{engine:'claude-code'});
  const sent=f.sessions[p.record('main').session_id].messages.at(-1).content;
  assert.match(sent,/\[Moteur demandé : claude-code\][^\n]*"harness":"claude-code"/);
  const sp=mod.splitPrompt(sent);
  assert.equal(sp.engine,'claude-code');assert.match(sp.body,/^Corrige l’export$/m);assert.doesNotMatch(sp.body,/Moteur demandé/);
  // An engine the project does not allow is never asked for.
  await p.send('main','Autre',[],[],{engine:'codex'});
  assert.doesNotMatch(f.sessions[p.record('main').session_id].messages.at(-1).content,/Moteur demandé/);
  // Open thread: switching its engine asks the coordinator for the same chantier with "harness".
  assert.equal(await p.switchEngine('thread-abcdefgh01','claude-code'),true);
  const ask=f.sessions[p.record('main').session_id].messages.at(-1).content;
  assert.match(ask,/Continue le fil « Export » sur Claude Code/);assert.match(ask,/chantier « export »/);assert.match(ask,/"harness":"claude-code"/);
  assert.equal(p.state.project.chantiers.export,'thread-abcdefgh01');
  assert.equal(await p.switchEngine('thread-abcdefgh01','hermes-native'),false,'same engine: nothing sent');
  await assert.rejects(p.switchEngine('thread-abcdefgh01','codex'));
  p.dispose();
});

test('sélecteur de moteur : « projet (défaut) » + moteurs autorisés, caché sans moteur externe', () => {
  const picked=[];
  const v=render(React.createElement(mod.EnginePicker,{project:{},value:'',onChange:x=>picked.push(x)}));
  const sel=v.getByRole('combobox',{name:'Moteur des fils de tes prochains messages'});
  assert.deepEqual([...sel.querySelectorAll('option')].map(o=>o.textContent),['Moteur : projet (Claude Code)','Moteur : Hermes','Moteur : Claude Code']);
  fireEvent.change(sel,{target:{value:'hermes-native'}});
  assert.deepEqual(picked,['hermes-native']);
  v.unmount();
  const w=render(React.createElement(mod.EnginePicker,{project:{access:{harnesses:['hermes-native']}},value:'',onChange(){}}));
  assert.equal(w.queryByRole('combobox'),null,'only Hermes allowed in this project: no picker');
  w.unmount();
});

test('profil actif sans le plugin (404 Plugin not found) : la même route est relue sur un autre profil de la connexion', async () => {
  const calls=[];
  const ctx={rest:async p=>{calls.push(['rest',p]);throw Error('404: {"detail":"Plugin not found"}');},storage:{get:()=>null},tag:'ctx'};
  const h={state:{profile:{get:()=>'luc'},connectionId:{get:()=>'local'}},
    profileRoutes:async()=>[{connectionId:'local',profile:'luc'},{connectionId:'local',profile:'bob'},{connectionId:'local',profile:'default',primary:true},{connectionId:'remote',profile:'default'}]};
  const bridge={api:async r=>{calls.push(['bridge',r.profile,r.path,r.method]);if(r.profile==='default')return {plugin:'hermes-projects',ok:true};throw Error('404: {"detail":"Plugin not found"}');}};
  const w=mod.withProfileFallback(ctx,h,()=>bridge);
  assert.equal(w.tag,'ctx');
  assert.deepEqual(await w.rest('/status'),{plugin:'hermes-projects',ok:true});
  assert.deepEqual(calls,[['rest','/status'],['bridge','default','/api/plugins/hermes-projects/status','GET']],'main profile first, same connection');
  calls.length=0;
  await w.rest('/settings',{method:'PUT',body:{a:1}});
  assert.deepEqual(calls,[['bridge','default','/api/plugins/hermes-projects/settings','PUT']],'the profile that answered is kept');
  // Another error is never masked.
  const w2=mod.withProfileFallback({rest:async()=>{throw Error('500: boom');}},h,()=>bridge);
  await assert.rejects(w2.rest('/status'),/500: boom/);
  // No profile answers: the original error.
  const w3=mod.withProfileFallback(ctx,h,()=>({api:async()=>{throw Error('404: {"detail":"Plugin not found"}');}}));
  await assert.rejects(w3.rest('/status'),/Plugin not found/);
});
