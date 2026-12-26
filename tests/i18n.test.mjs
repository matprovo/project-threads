// i18n: English is the default UI language, French is optional. This suite loads the plugin
// UNMODIFIED (default preference 'auto' → English when the SDK exposes no locale) and checks:
// catalogue parity, no hard-coded French left in the code, host-locale detection, the English
// journey, switching to French from Settings → General, and the agent-facing text in both languages.
// (tests/ui.test.mjs runs the full behaviour suite in French.)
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
const {render,fireEvent,waitFor,within}=require('@testing-library/react');
const reactPath=require.resolve('react'), jsxPath=require.resolve('react/jsx-runtime');
const SDK_MOCK=process.env.SDK_MOCK==='min'?'./sdk-mock.mjs':'./sdk-mock-native.mjs';
const SRC=fs.readFileSync(new URL('../desktop/plugin.js',import.meta.url),'utf8');
const src=SRC.replace("'@hermes/plugin-sdk'","'"+new URL(SDK_MOCK,import.meta.url).href+"'")
  .replace("from 'react';","from 'file://"+reactPath+"';").replace("from 'react/jsx-runtime';","from 'file://"+jsxPath+"';");
const tmp=new URL('./_plugin_i18n.gen.mjs',import.meta.url);fs.writeFileSync(tmp,src);
const mod=await import(tmp.href);
const sdk=await import(new URL('./sdk-mock.mjs',import.meta.url).href);

function fixture(){
  const files={'project.json':{name:'project.json',text:JSON.stringify({id:'test',name:'Test'}),sha256:'a'},'CONTEXT.md':{name:'CONTEXT.md',text:'# Fixture\n',sha256:'b'}};
  let n=0;const listeners=[];const sessions={};const store={};
  const routes=['default','alice','bob'].map(p=>({connectionId:'local',profile:p,targetProfile:p,mode:'local',primary:true}));
  const snap=(s,omit)=>{const x=sessions[s];return {session_id:x.rt,stored_session_id:s,running:false,execution_generation:1,messages:omit?undefined:x.messages,messages_omitted:!!omit,info:{profile_name:x.profile,cwd:'/srv/hermes-projects/test',title:x.title}};};
  const h={profileRoutes:async()=>routes,retainProfile:async()=>()=>{},openSession:async()=>{},
    requestProfile:async(r,m,p)=>{
      if(m==='session.create'){const s='stored-'+(++n);sessions[s]={rt:'rt-'+n,profile:r.targetProfile,messages:[],title:p.title};return snap(s);}
      if(m==='session.resume')return snap(p.session_id,p.omit_messages);
      if(m==='prompt.submit'){const s=Object.keys(sessions).find(k=>sessions[k].rt===p.session_id);sessions[s].messages.push({role:'user',content:p.text});return {status:'accepted'};}
      throw Error('unexpected '+m);}};
  const ctx={rest:async(path,o)=>{
      if(path==='/status')return {plugin:'hermes-projects',root:'/srv/hermes-projects/test'};
      if(path==='/projects/test')return {project:'test',files:JSON.parse(JSON.stringify(files))};
      const m=path.match(/^\/projects\/test\/files\/(.+)$/);
      if(!m){const e=Error('Only test');e.status=403;throw e;}
      if(o?.method==='PUT'){files[m[1]]={name:m[1],text:o.body.text,sha256:'s'+(++n)};return files[m[1]];}
      return files[m[1]];},
    onEvent:(t,f)=>{listeners.push(f);return()=>{}},
    storage:{get:(k,d)=>(k in store?store[k]:d),set:(k,v)=>{store[k]=v;}},
    files:{folders:async()=>[],list:async()=>({ok:true,entries:[]}),readText:async()=>({ok:true,text:''})}};
  return {h,ctx,files,sessions,store,emit:e=>listeners.forEach(f=>f(e))};
}
const FRENCH=/[àâçéèêëîïôûùüÿœÀÉÈÊ]/;

test('catalogues: en and fr have exactly the same keys, placeholders and no empty string',()=>{
  const en=Object.keys(mod.MESSAGES.en).sort(), fr=Object.keys(mod.MESSAGES.fr).sort();
  assert.deepEqual(fr,en,'fr and en must carry the same keys');
  assert.deepEqual(Object.keys(mod.MESSAGES).sort(),[...mod.LOCALES].sort());
  const vars=s=>[...s.matchAll(/\{(\w+)\}/g)].map(m=>m[1]).sort().join(',');
  for(const k of en){
    for(const l of mod.LOCALES)assert.ok(String(mod.MESSAGES[l][k]).trim(),l+':'+k+' is empty');
    assert.equal(vars(mod.MESSAGES.fr[k]),vars(mod.MESSAGES.en[k]),'placeholders differ for '+k);
  }
});

test('every key used by the code exists in the catalogue (static + dynamic keys)',()=>{
  const used=new Set([...SRC.matchAll(/\bt\('([\w.]+)'/g)].map(m=>m[1]));
  for(const m of SRC.matchAll(/t\(([\w.]+) \? '([\w.]+)' : '([\w.]+)'/g)){used.add(m[2]);used.add(m[3]);}
  for(const g of mod.GROUPS)used.add('bucket.'+g);
  for(const g of [...mod.GROUPS,'archived'])used.add('next.'+g);   // threadSummary: t('next.' + bucket)
  for(const s of ['creating','active','ready_review','resolved','awaiting_input','idle','uncertain','uncertain_submission','error','interrupted'])used.add('status.'+s);
  assert.ok(used.size>150,'scan found the keys ('+used.size+')');
  for(const k of used)if(!k.endsWith('.'))assert.ok(k in mod.MESSAGES.en,'missing key '+k);   // 'status.' + id: dynamic prefixes, ids added above
});

test('no hard-coded French string left outside the catalogue',()=>{
  const lines=SRC.split('\n');
  const start=lines.findIndex(l=>l.startsWith('export const MESSAGES')), end=lines.findIndex(l=>l.startsWith('export const LOCALE_NAMES'));
  assert.ok(start>0&&end>start);
  const offenders=lines.map((l,i)=>[i+1,l]).filter(([i,l])=>(i-1<start||i-1>end)
    && !/^\s*\/\//.test(l) && !/LEGACY_BUCKETS = /.test(l)
    && [...l.replace(/\/\/.*$/,'').matchAll(/'([^'\\]|\\.)*'|`[^`]*`/g)].some(m=>FRENCH.test(m[0])));
  assert.deepEqual(offenders,[],'French literals outside MESSAGES');
});

test('language: English by default, Hermes Desktop locale followed when exposed, explicit choice wins',()=>{
  assert.equal(mod.resolveLocale('auto',{}),'en','no locale exposed → English');
  assert.equal(mod.resolveLocale(undefined,{}),'en');
  assert.equal(mod.hostLocale({}),'');
  assert.equal(mod.hostLocale({host:{state:{locale:{get:()=>'fr-CA'}}}}),'fr');
  assert.equal(mod.hostLocale({getLocale:()=>'en-US'}),'en');
  assert.equal(mod.hostLocale({getLocale:()=>{throw Error('x');}}),'','a throwing probe is ignored');
  assert.equal(mod.hostLocale({getLocale:()=>'de-DE'}),'','unsupported language → not used');
  assert.equal(mod.resolveLocale('auto',{getLocale:()=>'fr'}),'fr');
  assert.equal(mod.resolveLocale('en',{getLocale:()=>'fr'}),'en','explicit choice wins over the host');
  assert.equal(mod.setLocale('xx'),'en');
  mod.setLocale('fr');assert.equal(mod.t('settings.title'),'Réglages du projet');
  mod.setLocale('en');assert.equal(mod.t('settings.title'),'Project settings');
  assert.equal(mod.t('page.writeTo',{name:'Alice'}),'Write to Alice…');
});

test('English journey: gallery, coordinator, panel, settings — then switch to French and back',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  mod.setLocale('fr');                                  // the page must apply the stored preference (auto → en)
  const v=render(React.createElement(mod.ProjectsPage,{ctx:f.ctx}));
  await waitFor(()=>v.getByRole('button',{name:'Open Original project'}));
  assert.equal(mod.getLocale(),'en');
  assert.match(v.container.textContent,/A Claude-like project system for Hermes/);
  fireEvent.click(v.getByRole('button',{name:'Open Original project'}));
  await waitFor(()=>v.getByRole('textbox',{name:'Write to Main agent…'}));
  assert.ok(v.getByRole('region',{name:'Main agent'}));
  assert.ok(v.getByRole('tab',{name:'Threads'}));assert.ok(v.getByRole('tab',{name:'Context'}));
  assert.ok(v.getByRole('button',{name:'Add a view'}));
  await waitFor(()=>v.getByText('No threads yet.'));
  const visible=()=>[v.container.textContent,...[...v.container.querySelectorAll('[aria-label],[placeholder],[title]')]
    .filter(e=>e.tagName!=='OPTION').flatMap(e=>[e.getAttribute('aria-label'),e.getAttribute('placeholder'),e.getAttribute('title')])].filter(Boolean).join(' | ');
  assert.equal(FRENCH.test(visible()),false,'no French on the English project page: '+visible().match(new RegExp('.{0,40}'+FRENCH.source+'.{0,40}'))?.[0]);
  // Settings modal in English, with the language picker in General.
  fireEvent.click(v.getByRole('button',{name:'Project settings'}));
  const dlg=await waitFor(()=>v.getByRole('dialog',{name:'Project settings'}));
  for(const tab of ['General','Engine & agents','Context & memory','Environment'])assert.ok(within(dlg).getByRole('tab',{name:tab}));
  const lang=within(dlg).getByRole('combobox',{name:'Language'});
  assert.equal(lang.value,'auto');
  assert.deepEqual([...lang.options].map(o=>o.textContent),['Automatic (English)','English','Français']);
  assert.match(dlg.textContent,/Automatic means English/);
  fireEvent.click(within(dlg).getByRole('tab',{name:'Engine & agents'}));
  await waitFor(()=>within(dlg).getByRole('button',{name:'Save agents'}));
  fireEvent.click(within(dlg).getByRole('tab',{name:'General'}));
  // Switch to French: the whole UI re-renders in French and the choice is stored.
  fireEvent.change(within(dlg).getByRole('combobox',{name:'Language'}),{target:{value:'fr'}});
  await waitFor(()=>v.getByRole('dialog',{name:'Réglages du projet'}));
  assert.equal(f.store.locale,'fr');assert.equal(mod.getLocale(),'fr');
  assert.ok(v.getByRole('textbox',{name:'Écrire à Agent principal…'}));
  assert.ok(within(v.getByRole('dialog',{name:'Réglages du projet'})).getByRole('combobox',{name:'Langue'}));
  // And back to English.
  fireEvent.change(v.getByRole('combobox',{name:'Langue'}),{target:{value:'en'}});
  await waitFor(()=>v.getByRole('dialog',{name:'Project settings'}));
  assert.equal(f.store.locale,'en');
  v.unmount();
  // A stored choice is applied on the next open.
  f.store.locale='fr';
  const v2=render(React.createElement(mod.ProjectsPage,{ctx:f.ctx}));
  await waitFor(()=>v2.getByRole('button',{name:'Ouvrir Projet d’origine'}));
  v2.unmount();mod.setLocale('en');
});

test('agent-facing text follows the language; transcripts read context markers of both languages',async()=>{
  mod.setLocale('en');
  const f=fixture();Object.assign(sdk.host,f.h);
  const p=mod.createProjects(sdk.host,f.ctx,()=>'k-'+Math.random().toString(36).slice(2,10));
  await p.load();await p.openMain();
  await p.send('main','Hello');
  const sent=f.sessions[p.record('main').session_id].messages[0].content;
  assert.match(sent,/^\[Project context /);assert.match(sent,/You are the project coordinator/);
  assert.match(sent,/Allowed bots: Alice, Bob\./);assert.match(sent,/```hermes-delegate/);
  assert.equal(FRENCH.test(sent),false,'English prompt carries no French');
  // Split rule: one block per independent piece, no split for simple work, queue past the engine's slots, suggest mode kept.
  for(const [loc,re] of [['en',/one block per piece in the same reply.*do not split simple work.*same files.*wait their turn.*neither the autonomy policy nor permissions.*hermes-suggest/],
    ['fr',/un bloc par morceau dans la même réponse.*ne découpe pas un travail simple.*mêmes fichiers.*attendent leur tour.*ni la politique d’autonomie ni les permissions.*hermes-suggest/]]){
    mod.setLocale(loc);assert.match(mod.t('prompt.coordinator',{bot:'b',roster:'b'}),re,loc);
  }
  mod.setLocale('en');
  assert.deepEqual(mod.splitPrompt(sent),{body:'Hello',context:true,files:[],via:''});
  // Messages sent in French before a language switch still display cleanly.
  const fr='[Contexte du projet X — CONTEXT.md]\nctx\n[/Contexte]\n\n[Fichier partagé : a.md]\nA\n[/Fichier]\n\nBonjour';
  assert.deepEqual(mod.splitPrompt(fr),{body:'Bonjour',context:true,files:['a.md'],via:''});
  const en='[Project context X — CONTEXT.md]\nctx\n[/Context]\n\n[Shared file: b.md]\nB\n[/File]\n\nHi';
  assert.deepEqual(mod.splitPrompt(en),{body:'Hi',context:true,files:['b.md'],via:''});
  // Errors are English by default.
  await assert.rejects(()=>p.saveSettings([],'alice'),/At least one bot is required\./);
  mod.setLocale('fr');
  await assert.rejects(()=>p.saveSettings([],'alice'),/Au moins un bot est requis\./);
  mod.setLocale('en');
  p.dispose();
});

test('custom views saved with French state labels (≤ 0.6.2) migrate to stable ids',()=>{
  const out=mod.sanitizeViews([{name:'Old',buckets:['Attend ta réponse','À réviser','Clos','Terminés','En cours','Bloqués']}]);
  assert.deepEqual(out[0].buckets,['waiting','review','closed','done','running','blocked']);
  mod.setLocale('en');assert.deepEqual(mod.GROUPS.map(mod.bucketLabel),['Waiting on you','Blocked','Failed','Ready for review','In progress','Idle','Resolved']);
  mod.setLocale('fr');assert.deepEqual(mod.GROUPS.map(mod.bucketLabel),['Attend ta réponse','Bloqués','En erreur','Prêts pour revue','En cours','Inactifs','Résolus']);
  mod.setLocale('en');
});

test('scheduled tasks: readable schedules and the delivery limit in English (default) and French',()=>{
  mod.setLocale('en');
  assert.equal(mod.describeSchedule('0 9 * * 1-5'),'Every weekday at 09:00');
  assert.equal(mod.describeSchedule('0 9 * * 1,3'),'Every Monday, Wednesday at 09:00');
  assert.equal(mod.describeSchedule('every 2h'),'Every 2 h');
  assert.match(mod.t('cron.limit',{bot:'Alice'}),/Alice's Bot Chat, not to this project conversation/);
  mod.setLocale('fr');
  assert.equal(mod.describeSchedule('0 9 * * 1-5'),'Chaque jour ouvré à 09:00');
  assert.match(mod.t('cron.limit',{bot:'Alice'}),/Bot Chat de Alice, pas dans cette conversation de projet/);
  mod.setLocale('en');
});
