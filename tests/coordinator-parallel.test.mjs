// Several threads at once: one coordinator reply with several hermes-delegate blocks opens one thread
// per chantier and submits every instruction without waiting for the first thread's turn to end.
// Fictional data only; the fixture mirrors tests/coordinator.test.mjs.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {createRequire} from 'node:module';
const require=createRequire(process.env.HERMES_DESKTOP_PACKAGE_JSON || import.meta.url);
const {JSDOM}=require('jsdom');
const dom=new JSDOM('<!doctype html><html><body></body></html>',{url:'https://fixture.invalid/'});
for(const k of ['window','document','HTMLElement','Node','MutationObserver','Element','Blob','FileReader'])Object.defineProperty(globalThis,k,{value:dom.window[k],configurable:true,writable:true});
Object.defineProperty(globalThis,'navigator',{value:dom.window.navigator,configurable:true});
const reactPath=require.resolve('react'), jsxPath=require.resolve('react/jsx-runtime');
const src=fs.readFileSync(new URL('../desktop/plugin.js',import.meta.url),'utf8')
  .replace("'@hermes/plugin-sdk'","'"+new URL('./sdk-mock-native.mjs',import.meta.url).href+"'")
  .replace("from 'react';","from 'file://"+reactPath+"';").replace("from 'react/jsx-runtime';","from 'file://"+jsxPath+"';")
  .replace("const DEFAULT_LOCALE_PREF = 'auto';","const DEFAULT_LOCALE_PREF = 'fr';");
const tmp=new URL('./_plugin_parallel.gen.mjs',import.meta.url);fs.writeFileSync(tmp,src);
const mod=await import(tmp.href);
mod.setLocale('fr');
const sdk=await import(new URL('./sdk-mock.mjs',import.meta.url).href);
const until=async(f,ms=3000)=>{const t0=Date.now();for(;;){const v=await f();if(v)return v;if(Date.now()-t0>ms)throw Error('timeout');await new Promise(z=>setTimeout(z,10));}};
const sleep=ms=>new Promise(z=>setTimeout(z,ms));
const block=o=>'```hermes-delegate\n'+JSON.stringify(o)+'\n```';

function fixture(failCreateFor){
  const files={'project.json':{name:'project.json',text:JSON.stringify({id:'test',fixture_id:'c58082f6-b4b6',name:'Test Lot 0'}),sha256:'a'},'CONTEXT.md':{name:'CONTEXT.md',text:'# Fixture\n',sha256:'b'},'.threads.json':{name:'.threads.json',text:'{}',sha256:'c'}};
  let n=0;const listeners=[];const calls=[];const sessions={};
  const routes=['default','alice','bob'].map(p=>({connectionId:'local',profile:p,targetProfile:p,mode:'local',primary:true}));
  const h={profileRoutes:async()=>routes,retainProfile:async()=>()=>{},openSession:async()=>{},
    requestProfile:async(r,m,p)=>{calls.push([r.targetProfile,m,p]);
      if(m==='session.create'){if(r.targetProfile===failCreateFor)throw Error('session.create refusé (fictif)');const s='stored-'+(++n);sessions[s]={rt:'rt-'+n,profile:r.targetProfile,messages:[],title:p.title};return snap(s);}
      if(m==='session.resume'){return snap(p.session_id,p.omit_messages);}
      if(m==='prompt.submit'){const s=Object.keys(sessions).find(k=>sessions[k].rt===p.session_id);sessions[s].messages.push({role:'user',content:p.text});sessions[s].running=true;return {status:'accepted'};}
      if(m==='session.interrupt'){const s=Object.keys(sessions).find(k=>sessions[k].rt===p.session_id);sessions[s].running=false;return {status:'ok'};}
      if(m==='session.steer')return {status:'queued'};
      throw Error('unexpected '+m);}};
  function snap(s,omit){const x=sessions[s];return {session_id:x.rt,stored_session_id:s,running:!!x.running,execution_generation:1,messages:omit?undefined:x.messages,messages_omitted:!!omit,info:{profile_name:x.profile,cwd:'/srv/hermes-projects/test',title:x.title}};}
  const ctx={rest:async(path,o)=>{calls.push(['rest',o?.method||'GET',path]);
      if(path==='/status')return {plugin:'hermes-projects',lot:0,project:'test',machine:'host',root:'/srv/hermes-projects/test'};
      if(path==='/projects/test')return {project:'test',files:JSON.parse(JSON.stringify(files))};
      const m=path.match(/^\/projects\/test\/files\/(.+)$/);
      if(!m){const e=Error('Only test');e.status=403;throw e;}
      if(o?.method==='PUT'){if((files[m[1]]?.sha256??null)!==o.body.expected_sha256){const e=Error('conflict');e.status=409;throw e;}files[m[1]]={name:m[1],text:o.body.text,sha256:'s'+(++n)};return files[m[1]];}
      return files[m[1]];},
    onEvent:(t,f)=>{listeners.push(f);return()=>{}},storage:{get:(k,d)=>d,set(){}},
    files:{folders:async()=>[],list:async()=>({ok:true,entries:[]}),readText:async()=>({ok:true,text:''})}};
  const emit=e=>{const x=Object.values(sessions).find(s=>s.rt===e.session_id);if(x&&e.type==='message.complete')x.running=false;listeners.forEach(f=>f(e));};
  return {h,ctx,files,calls,sessions,emit};
}
async function open(f){
  Object.assign(sdk.host,f.h);
  let n=0;const p=mod.createProjects(sdk.host,f.ctx,()=>'parkey-'+(++n));
  await p.load();await p.openMain();
  return p;
}
const creates=f=>f.calls.filter(c=>c[1]==='session.create'&&!/coordinat/i.test(c[2]?.title||'')&&c[0]!=='default');
const threadSubmits=f=>f.calls.filter(c=>c[1]==='prompt.submit'&&f.sessions[Object.keys(f.sessions).find(k=>f.sessions[k].rt===c[2].session_id)]?.profile!=='default');

test('two chantiers in one reply: two distinct threads, both instructions submitted while the first turn is still running',async()=>{
  const f=fixture();const p=await open(f);
  await p.send('main','Deux chantiers en parallèle');
  const mainRt=p.state.views.main.runtime;
  f.emit({type:'message.complete',session_id:mainRt,profile:'default',seq:10,payload:{text:'Je lance les deux.\n'
    +block({bot:'alice',chantier:'export-fictif',title:'Export fictif',task:'Tâche A fictive.'})+'\n'
    +block({bot:'bob',chantier:'base-fictive',title:'Base fictive',task:'Tâche B fictive.'})}});
  await until(()=>{const t=Object.keys(p.state.project.threads);return t.length===2&&t.every(k=>p.record(k).session_id);});
  await until(()=>threadSubmits(f).length===2);
  const ka=p.state.project.chantiers['export-fictif'], kb=p.state.project.chantiers['base-fictive'];
  assert.ok(ka&&kb&&ka!==kb,'one thread per chantier');
  const sa=f.sessions[p.record(ka).session_id], sb=f.sessions[p.record(kb).session_id];
  assert.notEqual(sa,sb);assert.equal(sa.profile,'alice');assert.equal(sb.profile,'bob');
  assert.match(sa.messages[0].content,/Tâche A fictive\./);assert.match(sb.messages[0].content,/Tâche B fictive\./);
  // The proof of simultaneity is the until() on two submits above: no thread turn was ever completed.
  assert.equal(creates(f).length,2);
  p.dispose();
});

test('same chantier repeated in one reply: a single thread (identical block ignored, new task queued)',async()=>{
  const f=fixture();const p=await open(f);
  await p.send('main','Un chantier');
  const mainRt=p.state.views.main.runtime;
  const a={bot:'alice',chantier:'export-fictif',title:'Export fictif',task:'Tâche A fictive.'};
  f.emit({type:'message.complete',session_id:mainRt,profile:'default',seq:10,payload:{text:
    block(a)+'\n'+block(a)+'\n'+block({...a,task:'Tâche A bis fictive.'})}});
  const ka=await until(()=>p.state.project.chantiers?.['export-fictif']);
  await until(()=>p.record(ka).pending_followups?.length===1);
  await sleep(100);
  assert.equal(Object.keys(p.state.project.threads).length,1,'one thread');
  assert.equal(creates(f).length,1,'one session.create');
  assert.equal(threadSubmits(f).length,1,'only the first task went out; the follow-up waits for the turn to end');
  assert.equal(p.record(ka).pending_followups[0].task,'Tâche A bis fictive.');
  p.dispose();
});

test('a failing block does not stop the other one',async()=>{
  const f=fixture('alice');const p=await open(f);
  await p.send('main','Deux chantiers');
  const mainRt=p.state.views.main.runtime;
  const a={bot:'alice',chantier:'export-fictif',title:'Export fictif',task:'Tâche A fictive.'};
  f.emit({type:'message.complete',session_id:mainRt,profile:'default',seq:10,payload:{text:
    block(a)+'\n'+block({bot:'bob',chantier:'base-fictive',title:'Base fictive',task:'Tâche B fictive.'})}});
  const kb=await until(()=>p.state.project.chantiers?.['base-fictive']);
  await until(()=>threadSubmits(f).length===1);
  assert.equal(f.sessions[p.record(kb).session_id].profile,'bob');
  assert.equal(p.state.project.chantiers['export-fictif'],undefined,'failed chantier has no thread');
  assert.ok(p.state.delegations.some(d=>d.error&&/refusé \(fictif\)/.test(d.error)),'the failure is shown');
  // Not marked done and its reservation released: a later retry can still run it.
  await until(()=>!p.state.project.main.delegations_inflight?.[mod.delegationRef(a)]);
  assert.ok(!p.state.project.main.delegated_refs.includes(mod.delegationRef(a)));
  p.dispose();
});

// The thread is closed (resolve) between the first run and the re-read: no open chantier thread is left
// to absorb the directive as a follow-up, so the delegated_refs ledger alone stops a second session.create.
test('re-reading a reply whose thread was closed meanwhile (new seq, then reload + catch-up) opens no new thread',async()=>{
  const f=fixture();let p=await open(f);
  await p.send('main','Un chantier');
  const mainRt=p.state.views.main.runtime;
  const text='Je lance.\n'+block({bot:'alice',chantier:'export-fictif',title:'Export fictif',task:'Tâche A fictive.'});
  f.emit({type:'message.complete',session_id:mainRt,profile:'default',seq:10,payload:{text}});
  await until(()=>threadSubmits(f).length===1);
  const ka=p.state.project.chantiers['export-fictif'];
  await until(()=>!p.state.busy[ka]);
  f.emit({type:'message.complete',session_id:p.state.views[ka].runtime,profile:'alice',seq:1,payload:{text:'Fait.\n```hermes-status\n{"state":"done"}\n```'}});
  await until(()=>p.record(ka).status==='idle');
  const close='Clos.\n```hermes-thread\n{"chantier":"export-fictif","action":"resolve"}\n```';
  f.emit({type:'message.complete',session_id:mainRt,profile:'default',seq:11,payload:{text:close}});
  await until(()=>p.record(ka).review==='resolved');
  // live re-read: same reply under a new seq
  f.emit({type:'message.complete',session_id:mainRt,profile:'default',seq:12,payload:{text}});
  await sleep(200);
  assert.equal(creates(f).length,1,'no new thread on live re-read');
  // reload: the reply is in the coordinator transcript and catch-up reads it again
  f.sessions[p.record('main').session_id].messages.push({role:'assistant',content:text},{role:'assistant',content:close});
  p.dispose();
  p=await open(f);
  assert.ok(p.state.views.main.loaded&&p.state.views.main.messages.some(m=>m.role==='assistant'&&/hermes-delegate/.test(m.content)),'catch-up really sees the reply');
  assert.equal(p.record(ka).review,'resolved','the thread is still closed after reload');
  await p.catchUpDelegations();
  await sleep(200);
  assert.equal(Object.keys(p.state.project.threads).length,1);
  assert.equal(creates(f).length,1,'no new session.create after catch-up');
  assert.equal(threadSubmits(f).length,1,'no instruction re-sent');
  p.dispose();
});
