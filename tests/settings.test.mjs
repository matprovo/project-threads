// Page de réglages du plugin (Réglages ▸ Plugins ▸ Project Threads) : inscription native, sous-pages,
// écriture de settings.json par le backend (compare-and-swap), moteur par défaut sans effet rétroactif.
// Roster fictif (« ops », « scout ») : aucun nom d'agent d'une installation réelle.
import test, {afterEach} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {createRequire} from 'node:module';
const require=createRequire(process.env.HERMES_DESKTOP_PACKAGE_JSON || import.meta.url);
const {JSDOM}=require('jsdom');
const dom=new JSDOM('<!doctype html><html><body></body></html>',{url:'https://fixture.invalid/'});
for(const k of ['window','document','HTMLElement','Node','MutationObserver','Element','Blob'])Object.defineProperty(globalThis,k,{value:dom.window[k],configurable:true,writable:true});
Object.defineProperty(globalThis,'navigator',{value:dom.window.navigator,configurable:true});
globalThis.IS_REACT_ACT_ENVIRONMENT=true;
const React=require('react');
const {render,fireEvent,waitFor,cleanup,within}=require('@testing-library/react');
afterEach(()=>cleanup());
const reactPath=require.resolve('react'), jsxPath=require.resolve('react/jsx-runtime');
const SDK_MOCK=process.env.SDK_MOCK==='min'?'./sdk-mock.mjs':'./sdk-mock-native.mjs';
const src=fs.readFileSync(new URL('../desktop/plugin.js',import.meta.url),'utf8')
  .replace("'@hermes/plugin-sdk'","'"+new URL(SDK_MOCK,import.meta.url).href+"'")
  .replace("from 'react';","from 'file://"+reactPath+"';").replace("from 'react/jsx-runtime';","from 'file://"+jsxPath+"';")
  .replace("const DEFAULT_LOCALE_PREF = 'auto';","const DEFAULT_LOCALE_PREF = 'en';");
const tmp=new URL('./_plugin_settings.gen.mjs',import.meta.url);fs.writeFileSync(tmp,src);
const mod=await import(tmp.href);
const sdk=await import(new URL(SDK_MOCK,import.meta.url).href);
const NATIVE=process.env.SDK_MOCK!=='min';
// Le Select natif (Radix) n'accepte pas '' : le plugin passe par une sentinelle, ramenée ici à ''.
const optVals=sel=>[...sel.querySelectorAll('option')].map(o=>o.value);

const REGISTRY={contract:1,updated_at:'2026-12-13T20:00:00Z',implemented:['claude-code','hermes-native'],load_errors:{},engines:{
  'claude-code':{installed:true,version:'2.1.0',auth:{state:'ok',method:'claude.ai',mode:'subscription'},capabilities:{'run.headless':true,'session.resume':true,'turn.cancel':'signal','models.list':false,'network.restrict':'unknown'},unknowns:['usage.quota'],probed_at:'2026-12-13T20:00:00Z'},
  codex:{installed:false,auth:{state:'unknown',login:'codex login'},capabilities:{}}}};

function backend({settings={}, sha='s0', harnesses=REGISTRY, conflictOnce=false, updates=null, models={}}={}){
  const calls=[];let doc=JSON.parse(JSON.stringify(settings)), rev=sha, n=0, clash=conflictOnce, inbox=false, skill=new Set();
  const meta=()=>({settings:JSON.parse(JSON.stringify(doc)),sha256:rev,exists:true,valid:true,schema_version:doc.schema_version||1,latest_schema:2,backups:{v1:true,previous:false}});
  const store={};
  const ctx={storage:{get:(k,d)=>(k in store?store[k]:d),set:(k,v)=>{store[k]=v;}},register:(c)=>calls.push(['register',c]),
    rest:async(path,o={})=>{calls.push([o.method||'GET',path,o.body]);
      if(path==='/status')return {plugin:'hermes-projects',version:'9.9.9',multiproject:true,settings_page:2,inbox_enabled:inbox,settings:{labels:doc.labels||{}},supervisor:{active:true,heartbeat_at:new Date().toISOString().slice(0,19)+'Z'}};
      if(path==='/updates')return updates||{ok:true,backend:'9.9.9',latest:'9.9.9',update_available:false,runner:{running:false,version:null},runner_outdated:false};
      if(path==='/settings'&&!o.method)return meta();
      if(path==='/settings'&&o.method==='PUT'){
        if(clash){clash=false;doc={...doc,other_writer:true};rev='other';}
        if(o.body.expected_sha256!==rev){const e=Error('409: Revision conflict; reread before explicit retry');e.status=409;throw e;}
        doc={...o.body.settings,schema_version:2};rev='s'+(++n);return meta();}
      if(path==='/settings/restore')return (doc={labels:{}},rev='r'+(++n),meta());
      if(path==='/settings/export')return {plugin:'hermes-projects',settings:{nested:{password:'[redacted]'}}};
      if(path==='/harnesses'){if(!harnesses){const e=Error('404 Not Found');e.status=404;throw e;}return harnesses;}
      if(path==='/harnesses/probe')return harnesses;
      const hm=path.match(/^\/harnesses\/([a-z-]+)\/models/);
      if(hm)return models[hm[1]]||{source:'none',models:[],efforts:null,effort_flag:false};
      if(path.startsWith('/bots/skill?'))return {skill:'project-threads-mandate',available:true,profiles:['default','ops','scout'].map(x=>({profile:x,available:true,installed:skill.has(x)}))};
      if(path==='/bots/skill'){if(o.body.enabled)skill.add(o.body.profile);else skill.delete(o.body.profile);return {profile:o.body.profile,available:true,installed:skill.has(o.body.profile)};}
      if(path==='/inbox/enabled'){inbox=!!o.body.enabled;return {enabled:inbox,source:'file'};}
      throw Error('unexpected '+path);}};
  const routes=['default','ops','scout'].map(p=>({connectionId:'local',profile:p,targetProfile:p}));
  Object.assign(sdk.host,{profileRoutes:async()=>routes});
  return {ctx,calls,store,doc:()=>doc,puts:()=>calls.filter(c=>c[0]==='PUT')};
}

test('registered natively in Settings ▸ Plugins with five pages (General + 4), else through the area, else a dialog fallback',()=>{
  const pages=[];const viaPage={registerSettingsPage:p=>pages.push(p),storage:{get:(k,d)=>d,set(){}},register(){}};
  assert.equal(mod.registerPluginSettings(viaPage),'page');
  assert.equal(pages[0].title,'Project Threads');
  assert.deepEqual(pages[0].children.map(c=>c.id),['harnesses','projects','appearance','diagnostics']);
  assert.ok(pages[0].children.every(c=>typeof c.render==='function'&&c.title));
  const regs=[];const viaArea={register:c=>regs.push(c),storage:{get:(k,d)=>d,set(){}}};
  assert.equal(mod.registerPluginSettings(viaArea,{SETTINGS_PLUGINS_AREA:'settings.plugins'}),'area');
  assert.equal(regs[0].area,'settings.plugins');assert.equal(regs[0].data.children.length,4);
  assert.equal(mod.registerPluginSettings({register(){},storage:{get:(k,d)=>d,set(){}}},{}),'none');
  let opened=0;assert.equal(mod.openPluginSettings({},()=>opened++,{}),'dialog');assert.equal(opened,1);
});

test('General: default coordinator comes from the live roster and is written to settings.json (no project touched)',async()=>{
  const b=backend({settings:{labels:{ops:'Ops'},custom:'kept'}});
  const v=render(React.createElement(mod.SettingsPage,{ctx:b.ctx,page:'general'}));
  const sel=await waitFor(()=>v.getByLabelText('Default coordinator'));
  const opts=optVals(sel);
  assert.deepEqual(opts,['','ops','scout'],'roster discovered, main profile first');
  fireEvent.change(sel,{target:{value:'scout'}});
  await waitFor(()=>assert.equal(b.doc().default_coordinator_bot,'scout'));
  assert.equal(b.doc().custom,'kept','unknown keys preserved');
  assert.ok(!b.calls.some(c=>/\/projects/.test(c[1])),'no project read or written');
  const rounds=v.getByLabelText('Automatic follow-ups per thread');
  fireEvent.change(rounds,{target:{value:'3'}});
  await waitFor(()=>assert.equal(b.doc().delegation?.max_auto_rounds,3));
  mod.applySettings({max_auto_rounds:3});assert.equal(mod.maxAutoRounds(),3);
  mod.applySettings({});assert.equal(mod.maxAutoRounds(),mod.MAX_AUTO_ROUNDS);
});

test('Harnesses: real registry, native always on, default engine only among enabled ones, disabling the default falls back to native',async()=>{
  const b=backend({settings:{harnesses:{enabled:['hermes-native']}}});
  const v=render(React.createElement(mod.SettingsPage,{ctx:b.ctx,page:'harnesses'}));
  await waitFor(()=>v.getByTestId('ps-engine-claude-code'));
  assert.equal(v.queryByTestId('ps-no-contract'),null);
  assert.match(v.getByTestId('ps-engine-claude-code').textContent,/installed · 2\.1\.0/);
  assert.doesNotMatch(v.getByTestId('ps-engine-claude-code').textContent,/signed in · claude\.ai/);
  assert.ok(v.getByTestId('claude-connection'));
  assert.match(v.getByTestId('ps-engine-claude-code').textContent,/turn\.cancel: signal/);
  assert.doesNotMatch(v.getByTestId('ps-engine-claude-code').textContent,/network\.restrict/,'unknown capability not shown as supported');
  assert.match(v.getByTestId('ps-engine-codex').textContent,/not installed/);
  assert.match(v.getByTestId('ps-engine-codex').textContent,/No adapter for this engine/);
  assert.match(v.getByTestId('ps-engine-hermes-native').textContent,/always on/);
  let sel=v.getByLabelText('Engine for new projects');
  assert.deepEqual(optVals(sel),['hermes-native'],'only enabled engines are offered');
  assert.throws(()=>mod.setDefaultEngine({},'claude-code'),/not enabled/);
  // enable Claude Code, then make it the default
  const sw=v.getByLabelText('Enable Claude Code');
  NATIVE?fireEvent.click(sw):fireEvent.click(sw);
  await waitFor(()=>assert.deepEqual(b.doc().harnesses.enabled,['hermes-native','claude-code']));
  sel=v.getByLabelText('Engine for new projects');
  await waitFor(()=>assert.ok([...sel.querySelectorAll('option')].some(o=>o.value==='claude-code')));
  fireEvent.change(sel,{target:{value:'claude-code'}});
  await waitFor(()=>assert.equal(b.doc().harnesses.default,'claude-code'));
  assert.ok(!b.calls.some(c=>/\/projects/.test(c[1])),'changing the default touches no project, thread or session');
  // pure rules
  const d=mod.toggleEngine({harnesses:{enabled:['claude-code'],default:'claude-code'}},'claude-code',false);
  assert.equal(d.harnesses.default,'hermes-native');
  assert.deepEqual(mod.toggleEngine({x:1},'hermes-native',false),{x:1},'native cannot be disabled');
  // probe
  fireEvent.click(v.getByText('Re-detect'));
  await waitFor(()=>assert.ok(b.calls.some(c=>c[1]==='/harnesses/probe'&&c[0]==='POST')));
});

test('Harnesses: an engine can have its own permission ceiling (Full = no sandbox), back to the global one in one click',async()=>{
  const b=backend({settings:{harnesses:{enabled:['hermes-native','claude-code']}}});
  const v=render(React.createElement(mod.SettingsPage,{ctx:b.ctx,page:'harnesses'}));
  const row=await waitFor(()=>v.getByTestId('ps-engine-permission-claude-code'));
  assert.match(row.textContent,/Permission for this engine/);
  fireEvent.click(within(row).getByText('Full'));
  await waitFor(()=>assert.equal(b.doc().harnesses.engines['claude-code'].permission,'full'));
  assert.equal(b.doc().harnesses.permission,undefined,'the global ceiling is untouched');
  fireEvent.click(within(row).getByText('Global'));
  await waitFor(()=>assert.equal(b.doc().harnesses.engines['claude-code'].permission,undefined));
});

test('Harnesses: engines installed but not enabled are offered in one click, default engine unchanged',async()=>{
  const reg={contract:1,updated_at:'2026-12-14T02:00:00Z',implemented:['claude-code','codex','hermes-native'],load_errors:{},engines:{
    'claude-code':{installed:true,version:'2.1.337',auth:{state:'ok'},capabilities:{},probed_at:'2026-12-14T02:00:00Z'},
    codex:{installed:true,version:'0.154.0',auth:{state:'ok'},capabilities:{},probed_at:'2026-12-14T02:00:00Z'}}};
  const b=backend({settings:{harnesses:{enabled:['hermes-native'],default:'hermes-native'}},harnesses:reg});
  const v=render(React.createElement(mod.SettingsPage,{ctx:b.ctx,page:'harnesses'}));
  const banner=await waitFor(()=>v.getByTestId('detected-engines'));
  assert.match(banner.textContent,/Claude Code 2\.1\.337/);
  assert.match(banner.textContent,/Codex 0\.154\.0/);
  fireEvent.click(v.getByTestId('detected-engines-enable'));
  await waitFor(()=>assert.deepEqual(b.doc().harnesses.enabled,['hermes-native','claude-code','codex']));
  assert.equal(b.doc().harnesses.default,'hermes-native','default engine untouched');
  await waitFor(()=>assert.equal(v.queryByTestId('detected-engines'),null));
});

test('Claude diagnostics use only the current profile, never select a standby row or pass through credentials',async()=>{
  const scope={connectionId:'conn-A',profile:'review'};
  const calls=[];
  let accounts=[{state:'ready',id:'standby',label:'Other account'}];
  const bridge={api:async req=>{
    calls.push(req);
    if(req.path==='/api/plugins/hermes-projects/claude-connection')return {cli:true,runner:false};
    if(req.path==='/api/providers/oauth/claude-subscription-directsdk-experimental/accounts')return {provider:'claude-subscription-directsdk-experimental',accounts};
    throw Error('unexpected endpoint');
  }};
  const check=()=>mod.readClaudeConnection(bridge,scope);
  assert.deepEqual(await check(),{state:'noSelection',cli:true,runner:false,why:'runner',account:null});
  accounts.push({id:'row-a',label:'Account A',state:'active',privateField:'hidden'});
  assert.deepEqual(await check(),{state:'active',cli:true,runner:false,why:'runner',account:'Account A'});
  accounts.push({id:'row-b',state:'active'});
  assert.equal((await check()).state,'noSelection');
  accounts=[{id:'row-b',state:'signed_out'}];
  assert.equal((await check()).state,'signedOut');
  accounts=[{id:'row-b',state:'rate_limited'}];
  assert.equal((await check()).state,'limited');
  accounts=[];
  assert.equal((await check()).state,'empty');
  assert.equal(calls.length,12);
  for(const c of calls)assert.deepEqual([c.connectionId,c.profile,c.method,c.body],['conn-A','review','GET',undefined]);
});

test('one Claude Code sign-in on the host serves every bot profile; the runner identity decides',async()=>{
  const scope={profile:'default',connectionId:'local'};
  const identity={profile:'default',id:'primary',binding:'b'.repeat(64),primary:true};
  let status=400;
  const bridge={api:async ({path,method})=>{
    assert.equal(method,'GET');
    if(path.endsWith('/accounts'))throw Object.assign(new Error('accounts'),{status});
    return {cli:true,runner:true,identity};
  }};
  const check=()=>mod.readClaudeConnection(bridge,scope);
  assert.equal((await check()).binding,identity.binding);
  assert.equal((await check()).shared,true);
  assert.match((await check()).account,/Claude Code \(subscription\) · bbbbbbbb/);
  status=503;                                   // the bot profile's account list is not needed
  assert.equal((await check()).binding,identity.binding);
  for(const bot of ['julien','luc','sophie']){  // any bot: same host sign-in, same fingerprint
    scope.profile=bot;
    assert.equal((await check()).binding,identity.binding,bot);
  }
  delete scope.connectionId;                    // no connection = no host to trust
  assert.equal((await check()).binding,undefined);
  scope.connectionId='local';
  identity.profile='julien';                    // the runner must own the host's primary profile
  assert.equal((await check()).binding,undefined);
  identity.profile='default';
  identity.primary=false;
  assert.equal((await check()).binding,undefined);
});

test('a bot profile whose backend does not answer reads the same host through its primary profile, never another host',async()=>{
  const calls=[];
  const identity={profile:'default',id:'primary',binding:'c'.repeat(64),primary:true};
  const bridge={api:async req=>{
    calls.push([req.connectionId,req.profile,req.path.split('/').pop()]);
    if(req.path.endsWith('/accounts'))throw Object.assign(new Error('nope'),{status:404});
    if(req.profile!=='default')throw Object.assign(new Error('not mounted'),{status:404});
    return {cli:true,runner:true,identity};
  }};
  const r=await mod.readClaudeConnection(bridge,{connectionId:'gx10',profile:'julien'});
  assert.equal(r.binding,identity.binding);
  assert.deepEqual(r.scope,{connectionId:'gx10',profile:'default'});
  assert.ok(calls.every(c=>c[0]==='gx10'),'same connection only');
  // Both backends silent: a real reason with the HTTP status, not "Unknown".
  const dead={api:async()=>{throw Object.assign(new Error('x'),{status:404});}};
  const d=await mod.readClaudeConnection(dead,{connectionId:'gx10',profile:'julien'});
  assert.deepEqual([d.why,d.status,d.binding],['backend',404,undefined]);
});

test('Julien shown, runner on the host account: matched on the host profile of the same connection',async()=>{
  const identity={profile:'default',id:'acc-1',binding:'d'.repeat(64),primary:null,error:null};
  const calls=[];
  const bridge={api:async req=>{
    calls.push([req.connectionId,req.profile,req.path.split('/').pop()]);
    if(req.path.endsWith('/accounts'))return {provider:'claude-subscription-directsdk-experimental',
      accounts:req.profile==='default'?[{state:'active',id:'acc-1',label:'Claude Max GX10'}]:[]};
    return {cli:true,runner:true,identity};
  }};
  const r=await mod.readClaudeConnection(bridge,{connectionId:'gx10',profile:'julien'});
  assert.equal(r.binding,identity.binding);
  assert.equal(r.account,'Claude Max GX10');
  assert.deepEqual(r.scope,{connectionId:'gx10',profile:'default'});
  assert.ok(calls.every(c=>c[0]==='gx10'));
  // Host account differs from the runner's: no binding.
  const other={api:async req=>req.path.endsWith('/accounts')?{provider:'claude-subscription-directsdk-experimental',
    accounts:[{state:'active',id:'acc-2'}]}:{cli:true,runner:true,identity}};
  assert.equal((await mod.readClaudeConnection(other,{connectionId:'gx10',profile:'julien'})).binding,undefined);
});

test('turn progress: queued, started, current tool with its duration, stall and slot warnings',()=>{
  const t0=Date.parse('2026-12-23T04:00:00Z'), iso=ms=>new Date(ms).toISOString();
  const q=mod.liveProgress({state:'queued',created_at:iso(t0)},[{seq:1,at:iso(t0),kind:'user.message'}],t0+60000);
  assert.deepEqual(q.steps.map(x=>[x.id,x.status]),[['queued','active']]);
  assert.equal(q.stalled,false);
  assert.equal(mod.liveProgress({state:'queued',created_at:iso(t0)},[],t0+5*60000).stalled,true,'still queued after minutes');
  const slot=mod.liveProgress({state:'queued',created_at:iso(t0),waiting_slot:{engine:'claude-code',max:2,holders:[{project:'p',thread:'a',state:'waiting_approval'}]}},[],t0+5*60000);
  assert.equal(slot.slot.holders.length,1); assert.equal(slot.stalled,false,'the slot notice explains the wait');
  const ev=[{seq:1,at:iso(t0),kind:'user.message'},{seq:2,at:iso(t0+1000),kind:'tool',data:{id:'x',title:'Read app.js',status:'completed'}},
    {seq:3,at:iso(t0+2000),kind:'tool',data:{id:'y',title:'Run tests',status:'in_progress'}}];
  const r=mod.liveProgress({state:'running',created_at:iso(t0),started_at:iso(t0+500)},ev,t0+60000);
  assert.deepEqual(r.steps.map(x=>[x.id,x.status]),[['queued','done'],['started','done'],['tool','active']]);
  assert.equal(r.steps[2].title,'Run tests'); assert.equal(r.tools,1); assert.equal(r.stalled,false);
  assert.equal(mod.liveProgress({state:'running',started_at:iso(t0)},ev,t0+10*60000).stalled,true,'nothing new for minutes');
  assert.equal(mod.liveProgress({state:'completed'},ev,t0),null);
  assert.equal(mod.elapsedText(125*60000),'2 h 5 min');
});

test('one approval for every project: a project without its own binding uses the host binding',()=>{
  const host='e'.repeat(64), own='f'.repeat(64);
  try {
    mod.applySettings({harnesses:{claude_binding:host}});
    assert.equal(mod.projectClaudeBinding({defaults:{harness:'claude-code'}}),host);
    assert.equal(mod.projectClaudeBinding({defaults:{harness:'claude-code',claude_binding:own}}),own,'own binding wins');
    mod.applySettings({harnesses:{claude_binding:'nope'}});
    assert.equal(mod.projectClaudeBinding({defaults:{}}),'');
  } finally { mod.applySettings({}); }
});

test('runner refusing the host sign-in shows why instead of Unknown',async()=>{
  const h={state:{profile:{get:()=> 'julien'},connectionId:{get:()=> 'gx10'}}};
  const bridge=()=>({api:async ({path})=>{
    if(path.endsWith('/accounts'))throw Object.assign(new Error('x'),{status:404});
    return {cli:true,runner:true,identity:{error:'claude_account.unsupported'}};
  }});
  const v=render(React.createElement(mod.ClaudeConnection,{h,bridge}));
  await waitFor(()=>assert.match(v.container.textContent,/does not use this host’s Claude Code sign-in/));
  assert.match(v.container.textContent,/CLI detected · Yes/);
  assert.match(v.container.textContent,/ACP runner ready · Yes/);
  assert.match(v.container.textContent,/PT_CLAUDE_PRIMARY_PROFILE=default/);
  assert.doesNotMatch(v.container.textContent,/Unknown/);
});

test('an empty Hermes profile has no original Claude account to compare',async()=>{
  const h={state:{profile:{get:()=> 'default'},connectionId:{get:()=> 'local'}}};
  const bridge=()=>({api:async ({path,method})=>{
    assert.equal(method,'GET');
    return path.endsWith('/accounts')
      ? {provider:'claude-subscription-directsdk-experimental',accounts:[]}
      : {cli:true,runner:true,identity:{error:'claude_account.unavailable'}};
  }});
  const v=render(React.createElement(mod.ClaudeConnection,{h,bridge,project:{defaults:{harness:'claude-code'}}}));
  await waitFor(()=>assert.match(v.container.textContent,/No account/));
  assert.doesNotMatch(v.container.textContent,/original account/);
  assert.match(v.container.textContent,/Connect Claude Code in Settings → Providers/);
  assert.equal(v.queryByRole('button',{name:'Use this account for new threads'}),null);
});

test('Claude binding requires the same profile and active row, diagnostics do not save it',async()=>{
  const h={state:{profile:{get:()=> 'review'},connectionId:{get:()=> 'host-A'}}};
  const binding='a'.repeat(64);
  const row={id:'row-a',profile:'review',binding};
  const saved=[];
  const bridge=()=>({api:async req=>{
    assert.equal(req.method,'GET');
    assert.equal(req.connectionId,'host-A');
    return req.path.endsWith('/accounts') ?
      {provider:'claude-subscription-directsdk-experimental',accounts:[{id:'row-a',state:'active',label:'Demo'}]} :
      {cli:true,runner:true,identity:row};
  }});
  const v=render(React.createElement(mod.ClaudeConnection,{h,bridge,project:{defaults:{}},onBind:x=>saved.push(x)}));
  const button=()=>v.queryByRole('button',{name:'Use this account for new threads'});
  await waitFor(()=>assert.ok(button()));
  assert.deepEqual(saved,[]);
  fireEvent.click(button());
  await waitFor(()=>assert.deepEqual(saved,[binding]));
  assert.match(v.container.textContent,/Demo · Connected/);
  for(const change of [{profile:'other'},{profile:'review',id:'row-b'},{id:'row-a',binding:'short'},
                        {error:'claude_account.unavailable'}]){
    Object.assign(row,change);
    fireEvent.click(v.getByRole('button',{name:'Test connection'}));
    await waitFor(()=>assert.match(v.container.textContent,change.error?/refused this host’s Claude Code sign-in/:/cannot verify the original account/));
    assert.equal(button(),null);
    assert.doesNotMatch(v.container.textContent,/Demo · Connected/);
  }
  assert.match(v.container.textContent,/Demo · Login unavailable/);
  assert.deepEqual(saved,[binding]);
});

test('Claude account unavailable: no login or profile fallback, retry reads only and links to Providers',async()=>{
  const calls=[],routes=[];
  const h={state:{profile:{get:()=> 'review'},connectionId:{get:()=> 'remote'}},navigate:x=>routes.push(x)};
  const api=async req=>{
    calls.push(req);
    if(req.path.endsWith('/accounts'))throw Error('400 private error');
    return {cli:true,runner:true};
  };
  const v=render(React.createElement(mod.ClaudeConnection,{h,bridge:()=>({api})}));
  await waitFor(()=>assert.match(v.container.textContent,/Account list unavailable/));
  assert.match(v.container.textContent,/CLI detected · Yes/);
  assert.match(v.container.textContent,/ACP runner ready · Yes/);
  assert.match(v.container.textContent,/returned no Claude Code identity/);
  assert.doesNotMatch(v.container.textContent,/private error|claude auth login/);
  fireEvent.click(v.getByRole('button',{name:'Test connection'}));
  await waitFor(()=>assert.equal(calls.length,4));
  assert.ok(calls.every(c=>c.method==='GET'&&c.profile==='review'&&c.connectionId==='remote'));
  fireEvent.click(v.getByRole('button',{name:'Settings → Providers'}));
  assert.deepEqual(routes,['/settings?tab=providers']);
});

test('profile switch invalidates a late account list from the previous profile',async()=>{
  let notify,release,current='one';
  const h={state:{profile:{get:()=>current,listen:fn=>{notify=fn;return ()=>{};}}}};
  const bridge=()=>({api:async ({path,profile})=>{
    if(!path.endsWith('/accounts'))return {cli:true,runner:false};
    if(profile==='one')await new Promise(r=>{release=r;});
    return {provider:'claude-subscription-directsdk-experimental',accounts:[{state:'active',id:'row-'+profile}]};
  }});
  const v=render(React.createElement(mod.ClaudeConnection,{h,bridge}));
  await waitFor(()=>assert.ok(release));
  current='two';notify();
  await waitFor(()=>assert.match(v.container.textContent,/row-two/));
  release();
  await new Promise(resolve=>setImmediate(resolve));
  assert.doesNotMatch(v.container.textContent,/row-one/);
  assert.match(v.container.textContent,/row-two/);
});

test('unsupported provider and missing profile fail closed without a root-profile request',async()=>{
  let count=0;
  const bridge={api:async ({path})=>{
    count++;
    if(path.endsWith('/accounts'))throw Object.assign(new Error('no login'),{status:400});
    return {cli:true,runner:false};
  }};
  assert.equal((await mod.readClaudeConnection(bridge,{})).state,'unavailable');
  assert.equal(count,0);
  const verdict=await mod.readClaudeConnection(bridge,{profile:'default'});
  assert.deepEqual(verdict,{state:'unsupported',account:null,cli:true,runner:false,why:'runner'});
  assert.equal(count,2);
});

test('Claude uses the focused session owner and never falls through to the window on ambiguous owners',async()=>{
  let owner={connectionId:'remote-A',profile:'default'},notify;
  const calls=[];
  const h={state:{connectionId:{get:()=> 'local'},profile:{get:()=>'default'},
    focusedSessionOwner:{get:()=>owner,listen:fn=>{notify=fn;return ()=>{};}}}};
  const api=async req=>{
    calls.push(req);
    return req.path.endsWith('/accounts')?{provider:'claude-subscription-directsdk-experimental',
      accounts:[{state:'active',id:req.connectionId}]}:{cli:true,runner:false};
  };
  const v=render(React.createElement(mod.ClaudeConnection,{h,bridge:()=>({api})}));
  await waitFor(()=>assert.match(v.container.textContent,/remote-A/));
  owner={connectionId:'remote-B',profile:'default'};notify();
  await waitFor(()=>assert.match(v.container.textContent,/remote-B/));
  owner=null;notify();
  await waitFor(()=>assert.match(v.container.textContent,/No Hermes connection selected/));
  assert.doesNotMatch(v.container.textContent,/remote-A|remote-B/);
  assert.deepEqual(calls.map(c=>c.connectionId),['remote-A','remote-A','remote-B','remote-B']);
});

test('project settings with no focused session read the project host, never the ambient window',async()=>{
  const calls=[];
  const h={state:{connectionId:{get:()=> 'ambient'},profile:{get:()=>'julien'},
    focusedSessionOwner:{get:()=>null,listen:()=>()=>{}}}};
  assert.deepEqual(mod.claudeScope(h,'gx10'),{connectionId:'gx10',profile:'default'});
  assert.deepEqual(mod.claudeScope(h),{});
  const api=async req=>{
    calls.push(req);
    return req.path.endsWith('/accounts')?{provider:'claude-subscription-directsdk-experimental',accounts:[{state:'active',id:'a1'}]}:{cli:true,runner:false};
  };
  const v=render(React.createElement(mod.ClaudeConnection,{h,bridge:()=>({api}),connection:'gx10',project:{defaults:{harness:'claude-code'}}}));
  await waitFor(()=>assert.match(v.container.textContent,/ACP runner ready · No/));
  assert.match(v.container.textContent,/CLI detected · Yes/);
  assert.match(v.container.textContent,/install-runner\.sh/);
  assert.ok(calls.length>=2 && calls.every(c=>c.connectionId==='gx10' && c.profile==='default'));
});

test('no scope at all says so instead of Unknown',async()=>{
  const h={state:{focusedSessionOwner:{get:()=>null,listen:()=>()=>{}}}};
  const v=render(React.createElement(mod.ClaudeConnection,{h,bridge:()=>({api:async()=>{throw Error('never');}})}));
  await waitFor(()=>assert.match(v.container.textContent,/CLI detected · No Hermes connection selected/));
  assert.doesNotMatch(v.container.textContent,/Unknown/);
});

function galleryHost() {
  const owner={connectionId:'local',profile:'ops'};
  const root={connectionId:'local',profile:'default',targetProfile:'default'};
  const h={state:{connectionId:{get:()=>owner.connectionId},profile:{get:()=>owner.profile},
    focusedSessionOwner:{get:()=>owner}},profileRoutes:async()=>[root,{...root,connectionId:'elsewhere'}]};
  const ctx={rest:async()=>({plugin:'hermes-projects',multiproject:false}),storage:{get:(k,d)=>d,set(){}}};
  return {owner,root,h,ctx};
}

test('the registered Projects page always shows the root catalogue and creation, even over a successful legacy profile',async()=>{
  const {ctx,h,owner}=galleryHost();
  const old={state:sdk.host.state,profileRoutes:sdk.host.profileRoutes}, prev=window.hermesDesktop;
  const calls=[], registrations=[];
  let changed;
  h.state.connectionId.listen=fn=>{changed=fn;return ()=>{};};
  h.profileRoutes=async connectionId=>[{connectionId,profile:'default',targetProfile:'default'}];
  window.hermesDesktop={api:async req=>{
    calls.push(req);
    if(req.path.endsWith('/status'))return {plugin:'hermes-projects',multiproject:true};
    return {projects:[{id:'root-one',name:'Project on '+req.connectionId,coordinator:'ops'},{id:'root-two',name:'Second project',coordinator:'default'}]};
  }};
  try {
    Object.assign(sdk.host,h);
    mod.default.register({...ctx,register:r=>registrations.push(r)});
    const page=registrations.find(r=>r.id==='projects-page');
    const v=render(page.render());
    await waitFor(()=>v.getByText('Project on local'));
    assert.equal(v.getAllByTestId('project-card').length,2);
    assert.ok(v.getByText('New project'));
    assert.equal(v.queryByText('Original project'),null);
    owner.profile='default';
    owner.connectionId='remote';
    await React.act(async()=>changed());
    await waitFor(()=>v.getByText('Project on remote'));
    assert.equal(v.queryByText('Project on local'),null);
    assert.deepEqual(calls.map(r=>r.connectionId),['local','local','remote','remote']);
    assert.ok(calls.every(r=>r.profile==='default'&&r.method==='GET'));
  } finally {cleanup();Object.assign(sdk.host,old);window.hermesDesktop=prev;}
});

test('project data, settings and creation use one explicit route, independently of chat and coordinator',async()=>{
  const {ctx,h,owner,root}=galleryHost();
  root.profile='desktop-alias';
  const calls=[];
  const scoped=mod.projectContext(ctx,h,()=>({api:async req=>{calls.push(req);return req.path.endsWith("/settings") ? {valid:true,settings:{}} : {project:req.body?.id};}}));
  mod.applySettings({default_coordinator_bot:'coord-x'});
  try{
    await mod.createProject(scoped, 'Example', '', '', 'full');
    owner.profile='scout';
    await scoped.rest('/projects/example/files/project.json');
    await scoped.rest('/settings',{method:'PUT',body:{x:1}});
    assert.deepEqual(calls.map(r=>[r.profile,r.connectionId,r.method]),[
      ['desktop-alias','local','GET'],['desktop-alias','local','POST'],['desktop-alias','local','GET'],['desktop-alias','local','PUT']]);
    assert.deepEqual(calls[1].body,{id:'example',name:'Example',bot_mode:'full',engine:'hermes-native'});
    assert.equal(calls[2].path,'/api/plugins/hermes-projects/projects/example/files/project.json');
    assert.deepEqual(calls[3].body,{x:1});
    assert.equal(owner.profile,'scout');
    await assert.rejects(scoped.rest('/projects/example/files/project.json',{method:'PUT',owner}));
    await assert.rejects(scoped.rest('/%2e%2e/other'));
    assert.equal(calls.length,4);
  }finally{mod.applySettings({});}
});

test('no replay on an inaccessible root, ambiguous route, missing bridge or changed connection',async()=>{
  const {ctx,h,owner,root}=galleryHost();
  let attempts=0;
  ctx.rest=async()=>assert.fail('ambient profile must never receive project requests');
  const scoped=mod.projectContext(ctx,h,()=>({api:async()=>{attempts++;throw Error('403 denied');}}));
  const write=()=>scoped.rest('/projects',{method:'POST',body:{id:'one'}});
  await assert.rejects(write(),/403/);
  await assert.rejects(mod.projectContext(ctx,h,()=>null).rest('/status'));
  h.profileRoutes=async()=>[];
  await assert.rejects(write());
  h.profileRoutes=async()=>[root,root];
  await assert.rejects(write());
  h.profileRoutes=async()=>{owner.connectionId='other';return [root];};
  await assert.rejects(write());
  await assert.rejects(write());
  assert.equal(attempts,1);
});

test('Harnesses: a backend without the contract shows only Hermes Native, with the reason, never invented states',async()=>{
  const b=backend({harnesses:null});
  const v=render(React.createElement(mod.SettingsPage,{ctx:b.ctx,page:'harnesses'}));
  await waitFor(()=>v.getByTestId('ps-no-contract'));
  assert.ok(v.getByTestId('ps-engine-hermes-native'));
  assert.equal(v.queryByTestId('ps-engine-claude-code'),null);
  const r=mod.normalizeRegistry(null);assert.equal(r.missing,true);assert.deepEqual(r.engines.map(e=>e.id),['hermes-native']);
});

test('a concurrent writer is reread and our change reapplied (compare-and-swap)',async()=>{
  const b=backend({settings:{labels:{}},conflictOnce:true});
  const v=render(React.createElement(mod.SettingsPage,{ctx:b.ctx,page:'agents'}));
  const box=await waitFor(()=>v.getByLabelText('Hidden — scout'));
  fireEvent.click(box);
  await waitFor(()=>assert.deepEqual(b.doc().hidden_bots,['scout']));
  assert.equal(b.doc().other_writer,true,'the other write is kept');
  assert.equal(b.puts().length,2);
});

test('Project settings: who does what, agents offered without any per-agent engine, label saved on blur',async()=>{
  const b=backend({settings:{harnesses:{enabled:['hermes-native','claude-code']}}});
  const v=render(React.createElement(mod.SettingsPage,{ctx:b.ctx,page:'projects'}));
  await waitFor(()=>v.getByTestId('ps-agent-ops'));
  const roles=v.getByTestId('ps-roles').textContent;
  for(const r of ['Plugin host','Coordinator','Agents','Engine','Model'])assert.match(roles,new RegExp(r));
  assert.equal(v.queryByLabelText('Preferred engine — ops'),null,'no engine choice per agent: one engine per project');
  assert.ok(v.getByTestId('ps-project-gear'));
  fireEvent.click(v.getByLabelText('Hidden — scout'));
  await waitFor(()=>assert.deepEqual(b.doc().hidden_bots,['scout']));
  const name=v.getByLabelText('Name — scout');fireEvent.change(name,{target:{value:'Scout'}});fireEvent.blur(name);
  await waitFor(()=>assert.equal(b.doc().labels.scout,'Scout'));
  assert.ok(!b.calls.some(c=>/\/projects/.test(c[1])),'install settings never touch a project');
});

test('Harnesses: permission ceiling, no automatic fallback, security banner, secret refusal explained',async()=>{
  const b=backend();
  const v=render(React.createElement(mod.SettingsPage,{ctx:b.ctx,page:'harnesses'}));
  await waitFor(()=>v.getByTestId('ps-security-banner'));
  assert.match(v.getByTestId('ps-security-banner').textContent,/never replace them/);
  assert.ok(v.getByTestId('ps-no-fallback'));
  assert.equal(v.queryByText('Fail'),null,'no unavailable policy to pick: never a fallback');
  fireEvent.click(v.getByText('Read only'));
  await waitFor(()=>assert.equal(b.doc().harnesses?.permission,'read-only'));
  assert.match(mod.settingsError(Error('422: settings.secret')),/never hold a token/);
  // legacy page ids still render (old links)
  const w=render(React.createElement(mod.SettingsPage,{ctx:b.ctx,page:'security'}));
  await waitFor(()=>assert.ok(w.getAllByTestId('ps-security-banner').length>=1));
});

test('Appearance: per-Desktop preferences read by the project view',async()=>{
  const b=backend();
  assert.deepEqual(mod.appearance(b.ctx),{...mod.APPEARANCE_DEFAULTS});
  const v=render(React.createElement(mod.SettingsPage,{ctx:b.ctx,page:'appearance'}));
  await waitFor(()=>v.getByTestId('ps-density'));
  fireEvent.click(v.getByText('Compact'));
  fireEvent.click(v.getByLabelText('Show the agent'));
  const a=mod.appearance(b.ctx);
  assert.equal(a.density,'compact');assert.equal(a.rowAgent,false);
  assert.ok(!b.puts().length,'appearance stays on this Desktop, settings.json untouched');
});

test('Diagnostics: versions, contract, export without secrets, restore asks for confirmation',async()=>{
  const b=backend({settings:{schema_version:2}});
  const v=render(React.createElement(mod.SettingsPage,{ctx:b.ctx,page:'diagnostics'}));
  await waitFor(()=>v.getByTestId('ps-diag-backend'));
  assert.match(v.getByTestId('ps-diag-backend').textContent,/9\.9\.9/);
  assert.match(v.getByTestId('ps-diag-contract').textContent,/v1/);
  fireEvent.click(v.getByTestId('ps-export'));
  await waitFor(()=>v.getByTestId('ps-export-json'));
  assert.match(v.getByTestId('ps-export-json').textContent,/\[redacted\]/);
  fireEvent.click(v.getByText('Restore v1'));
  assert.ok(!b.calls.some(c=>c[1]==='/settings/restore'),'one click only arms the restore');
  fireEvent.click(v.getByText('Confirm: restore v1'));
  await waitFor(()=>assert.ok(b.calls.some(c=>c[1]==='/settings/restore'&&c[2].backup==='v1')));
});

test('Diagnostics: read-only update check reports newer release, outdated runner command, and up-to-date state',async()=>{
  const b1=backend({updates:{ok:true,backend:'0.10.17',latest:'99.0.0',tag:'v99.0.0',url:'https://github.com/matprovo/project-threads/releases/tag/v99.0.0',update_available:true,runner:{running:true,version:'0.10.0'},runner_outdated:true}});
  const v1=render(React.createElement(mod.SettingsPage,{ctx:b1.ctx,page:'diagnostics'}));
  await waitFor(()=>v1.getByTestId('ps-check-updates'));
  fireEvent.click(v1.getByTestId('ps-check-updates'));
  const res1=await waitFor(()=>v1.getByTestId('ps-updates-result'));
  assert.match(res1.textContent,/v99\.0\.0/);
  assert.match(res1.textContent,/Plugins/);
  assert.match(res1.textContent,/install-runner\.sh/);
  assert.equal(within(res1).getByText('View release on GitHub').getAttribute('href'),'https://github.com/matprovo/project-threads/releases/tag/v99.0.0');
  v1.unmount();

  const b2=backend({updates:{ok:true,backend:mod.VERSION,latest:mod.VERSION,tag:'v'+mod.VERSION,url:'https://github.com/matprovo/project-threads/releases/tag/v'+mod.VERSION,update_available:false,runner:{running:true,version:mod.VERSION},runner_outdated:false}});
  const v2=render(React.createElement(mod.SettingsPage,{ctx:b2.ctx,page:'diagnostics'}));
  await waitFor(()=>v2.getByTestId('ps-check-updates'));
  fireEvent.click(v2.getByTestId('ps-check-updates'));
  const res2=await waitFor(()=>v2.getByTestId('ps-updates-result'));
  assert.match(res2.textContent,/Up to date/);
  v2.unmount();
});

function projectFixture(project){
  const files={'project.json':{name:'project.json',text:JSON.stringify({id:'test',name:'Fixture',bots:['ops','scout'],default_bot:'ops',threads:{'thread-aaaaaaaa':{bot:'ops',harness:'hermes-native',session_id:'s1',status:'active'}},...project}),sha256:'a'},'CONTEXT.md':{name:'CONTEXT.md',text:'#\n',sha256:'b'}};
  let n=0;const calls=[];
  const routes=['default','ops','scout'].map(p=>({connectionId:'local',profile:p,targetProfile:p,mode:'local',primary:true}));
  const h={profileRoutes:async()=>routes,retainProfile:async()=>()=>{},openSession:async()=>{},requestProfile:async(r,m)=>{calls.push(m);throw Error('unexpected '+m);}};
  const ctx={storage:{get:(k,d)=>d,set(){}},onEvent:()=>()=>{},
    rest:async(path,o)=>{calls.push([o?.method||'GET',path]);
      if(path==='/status')return {plugin:'hermes-projects',root:'/srv/p/test',settings:{harnesses:{enabled:['hermes-native','claude-code','codex'],default:'codex'}}};
      if(path==='/projects/test')return {project:'test',files:JSON.parse(JSON.stringify(files))};
      const m=path.match(/^\/projects\/test\/files\/(.+)$/);
      if(m&&o?.method==='PUT'){files[m[1]]={name:m[1],text:o.body.text,sha256:'s'+(++n)};return files[m[1]];}
      if(m)return files[m[1]];throw Error('unexpected '+path);}};
  Object.assign(sdk.host,h);
  return {ctx,files,calls,project:()=>JSON.parse(files['project.json'].text)};
}

test('project engine: ONE engine for new threads, chosen in the project, never retroactive, legacy keys kept for rollback',async()=>{
  assert.throws(()=>mod.cleanHarnessPolicy({default:'Bad!'}),/engine/);
  assert.throws(()=>mod.cleanHarnessPolicy({security:{network:'some'}}),/security/);
  const f=projectFixture();
  const p=mod.createProjects(sdk.host,f.ctx);await p.load();
  mod.applySettings({harnesses:{enabled:['hermes-native','claude-code','codex'],default:'codex'}});
  // an existing project without an engine stays on Hermes Native: the install default only seeds new projects
  assert.deepEqual(mod.previewHarness(p.state.project),{harness:'hermes-native',level:'default',allowed:true});
  // legacy per-agent / allow-list keys written by an older version stay in the file but are not read
  await p.saveHarnessPolicy({allowed:['claude-code','codex'],default:'',agent_prefs:{scout:'claude-code'},security:{}});
  const before=JSON.stringify(f.project().threads);
  await p.saveHarnessPolicy({default:'codex',security:{permission:'read-only'}});
  const saved=f.project();
  assert.equal(saved.defaults.harness,'codex');
  assert.deepEqual(saved.access.harnesses,['hermes-native','claude-code','codex'],'old allow-list kept (rollback)');
  assert.equal(saved.agent_prefs.scout.harness,'claude-code','old agent preference kept (rollback)');
  assert.deepEqual(mod.preferredHarness({},saved,'scout'),['codex','project'],'…but the project engine wins for every agent');
  assert.equal(JSON.stringify(saved.threads),before,'existing threads keep their engine and session');
  // UI: one radio group, the install's enabled engines, a note on what a change does
  const v=render(React.createElement(mod.SettingsEngines,{ctx:f.ctx,p,setNotice(){}}));
  const radios=v.getAllByRole('radio');
  assert.deepEqual(radios.map(r=>r.value),['hermes-native','claude-code','codex']);
  assert.deepEqual(radios.filter(r=>r.checked).map(r=>r.value),['codex'],'exactly one engine');
  assert.equal(v.queryByLabelText(/Engine for Scout/),null,'no per-agent engine');
  fireEvent.click(radios[1]);
  assert.match(v.getByTestId('pe-change-note').textContent,/Claude Code.*launch stays blocked until the account is linked/);
  assert.equal(v.queryByTestId('pe-policy-claude'),null);
  fireEvent.change(v.getByLabelText('Approvals'),{target:{value:'policy'}});
  assert.match(v.getByTestId('pe-policy-claude').textContent,/acceptEdits.*still asks you.*merge refused/);
  const opts=[...v.getByLabelText('Approvals').options].map(o=>o.value);
  assert.ok(opts.includes('coordinator_local'),'offered for Claude Code');
  fireEvent.change(v.getByLabelText('Approvals'),{target:{value:'coordinator_local'}});
  assert.match(v.getByTestId('pe-local-dev').textContent,/Push, SSH, deploys.*always come to you; merge is refused/);
  fireEvent.change(v.getByLabelText('Approvals'),{target:{value:''}});
  const unsaved=JSON.stringify(f.project());
  const diagnostic=v.getByTestId('claude-connection');
  await waitFor(()=>assert.match(diagnostic.textContent,/No Hermes connection selected/));
  fireEvent.click(v.getByRole('button',{name:'Test connection'}));
  await waitFor(()=>assert.match(diagnostic.textContent,/No Hermes connection selected/));
  assert.equal(JSON.stringify(f.project()),unsaved,'checking a draft engine cannot save it or touch its threads');
  fireEvent.click(v.getByTestId('pe-save'));
  await waitFor(()=>assert.equal(f.project().defaults?.harness,'claude-code'));
  assert.equal(JSON.stringify(f.project().threads),before);
  // back to Hermes Native removes the key (additive, reversible)
  cleanup();
  const v2=render(React.createElement(mod.SettingsEngines,{ctx:f.ctx,p,setNotice(){}}));
  fireEvent.click(v2.getAllByRole('radio')[0]);
  fireEvent.click(v2.getByTestId('pe-save'));
  await waitFor(()=>assert.ok(!f.project().defaults?.harness));
  mod.applySettings({});
  p.dispose();
});

test('thread details: agent, engine, model, state, activity, session, repo, PR and error, each only when the data exists',()=>{
  const rec={bot:'ops',status:'idle',updated_at:new Date(Date.now()-3600e3).toISOString(),session_id:'sess-0123456789abcdef',
    deliverables:[{kind:'pr',ref:'https://github.com/owner/repo/pull/42'},{kind:'file',ref:'/tmp/x'}]};
  const ids=l=>l.map(c=>c.id);
  const full=mod.threadMeta(rec,{model:'model-x'},{repo_url:'https://github.com/owner/repo.git',repo_branch:'dev'});
  assert.deepEqual(ids(full),['agent','engine','model','state','activity','session','repo','pr']);
  assert.equal(full.find(c=>c.id==='engine').label,'Hermes Native');
  assert.equal(full.find(c=>c.id==='session').copy,'sess-0123456789abcdef');
  assert.equal(full.find(c=>c.id==='repo').label,'owner/repo · dev');
  assert.equal(full.find(c=>c.id==='pr').label,'PR #42');
  assert.equal(full.find(c=>c.id==='state').label,'Idle');
  // nothing invented: no model, no session, no repo, no activity → no chip
  assert.deepEqual(ids(mod.threadMeta({bot:'scout',status:'creating'},null,{})),['agent','engine','state']);
  // external engine label, error and usage limit
  const bad=mod.threadMeta({bot:'scout',harness:'claude-code',status:'error',error:'boom',limit:{at:'2026-12-13T20:00:00Z',tries:1}},null,{});
  assert.equal(bad.find(c=>c.id==='engine').label,mod.engineLabel('claude-code'));
  assert.equal(bad.find(c=>c.id==='error').label,'boom');
  assert.ok(bad.some(c=>c.id==='limit'));
  assert.deepEqual(mod.threadMeta(null),[]);
  // rendered row of chips with a copy button for the session
  const v=render(React.createElement(mod.ProjectCard,{entry:{id:'demo',name:'Demo',harness:'claude-code',threads:[{status:'active'},{review:'ready_review'}]},onOpen(){}}));
  assert.equal(v.getByTestId('card-engine').textContent,mod.engineLabel('claude-code'));
  assert.match(v.getByTestId('card-threads').textContent,/1 in progress/);
  assert.match(v.getByTestId('card-threads').textContent,/1 ready for review/);
  cleanup();
  const n=render(React.createElement(mod.ProjectCard,{entry:{id:'demo',name:'Demo',harness:'hermes-native',threads:[]},onOpen(){}}));
  assert.equal(n.queryByTestId('card-engine'),null);
});

test('thread states use the Claude Projects vocabulary, waiting on you first',()=>{
  assert.deepEqual(mod.GROUPS.slice(0,4),['waiting','blocked','error','review']);
  assert.deepEqual(mod.GROUPS.map(mod.bucketLabel),['Waiting on you','Blocked','Failed','Ready for review','In progress','Idle','Resolved']);
});

test('switching profile or connection reloads the settings and refuses a write on the old document',async()=>{
  const b=backend({settings:{labels:{}}});
  let prof='ops';
  sdk.host.state=sdk.host.state||{};
  const prev=sdk.host.state.profile;
  sdk.host.state.profile={get:()=>prof};
  try{
    const store=mod.settingsStore(b.ctx);
    store.loadStarted=true;await store.load();
    assert.equal(store.get().loading,false);assert.ok(store.get().meta);
    const gets=()=>b.calls.filter(c=>c[0]==='GET'&&c[1]==='/settings').length;
    const before=gets();
    prof='scout';                       // the active profile changed: ctx.rest now targets another backend
    assert.equal(store.stale(),true);
    await assert.rejects(()=>store.save(d=>({...d,language:'fr'})),/profile or connection changed/);
    assert.equal(b.puts().length,0,'nothing written with the old document');
    await waitFor(()=>assert.equal(store.get().loading,false));
    assert.ok(gets()>before,'reloaded from the new backend');
    assert.equal(store.stale(),false);
    await store.save(d=>({...d,language:'fr'}));
    assert.equal(b.doc().language,'fr');
  }finally{sdk.host.state.profile=prev;}
});

test('live answer: a hermes block being written is never shown raw, a pending delegation shows a quiet status',()=>{
  const fence='```';
  assert.deepEqual(mod.liveText('Je confie ça.\n'+fence+'hermes-delegate\n{"bot":"ops","ta'),{text:'Je confie ça.',pending:'delegate'});
  assert.deepEqual(mod.liveText('Je confie ça.\n'+fence+'herm'),{text:'Je confie ça.',pending:''});
  assert.deepEqual(mod.liveText('Je confie ça.\n``'),{text:'Je confie ça.',pending:''});
  assert.deepEqual(mod.liveText('Fini.\n'+fence+'hermes-delegate\n{"bot":"ops","task":"x"}\n'+fence+'\nSuite'),{text:'Fini.\n\nSuite',pending:''});
  assert.deepEqual(mod.liveText('Un bloc '+fence+'js\nlet a\n'+fence),{text:'Un bloc '+fence+'js\nlet a\n'+fence,pending:''});
  assert.equal(mod.liveText(fence+'hermes-memory\n{"remember":"x').pending,'memory');
});

test('delegation card stays in the conversation: who, which thread, its state, Open thread',()=>{
  const opened=[];
  const v=render(React.createElement(mod.DelegationCard,{threadKey:'thread-a1',title:'Export CSV',bot:'ops',statusKey:'active',onOpenThread:k=>opened.push(k)}));
  const card=v.getByTestId('delegation-card');
  assert.match(card.textContent,/Delegated to Ops/);assert.match(card.textContent,/Export CSV/);
  fireEvent.click(v.getByRole('button',{name:'Open thread'}));
  assert.deepEqual(opened,['thread-a1']);
  cleanup();
  const w=render(React.createElement(mod.DelegationCard,{threadKey:'',title:'Nouveau',bot:'scout',onOpenThread(){}}));
  assert.equal(w.queryByRole('button',{name:'Open thread'}),null);
  assert.match(w.getByTestId('delegation-card').textContent,/Starting…/);
});

test('long instruction in a thread: one clickable line, expanded to the full untruncated text',()=>{
  const long='Exécute le raccord sous le go conditionnel.\n'+'Vérifie le déploiement et la configuration, sans rien pousser. '.repeat(12)+'FIN-'+'x'.repeat(120);
  assert.equal(mod.isLongPrompt(long),true);assert.equal(mod.isLongPrompt('court'),false);
  const v=render(React.createElement(mod.CompactPrompt,{text:long,label:'Instruction'}));
  const box=v.getByTestId('compact-prompt');
  assert.equal(v.queryByTestId('compact-prompt-body'),null);
  assert.match(box.textContent,/Exécute le raccord sous le go conditionnel\./);
  fireEvent.click(v.getByRole('button',{name:'Show all'}));
  assert.equal(v.getByTestId('compact-prompt-body').textContent,long,'full text, nothing cut');
  fireEvent.click(v.getByRole('button',{name:'Collapse'}));
  assert.equal(v.queryByTestId('compact-prompt-body'),null);
});

test('conversation text is selectable and a long instruction can be copied whole',async()=>{
  assert.equal(mod.SELECTABLE.userSelect,'text');
  const copied=[];Object.defineProperty(globalThis.navigator,'clipboard',{value:{writeText:async x=>{copied.push(x);}},configurable:true});
  const text='Ligne une\n'+'mot '.repeat(120);
  const v=render(React.createElement(mod.CompactPrompt,{text,label:'Instruction'}));
  fireEvent.click(v.getByRole('button',{name:'Show all'}));
  fireEvent.click(v.getByRole('button',{name:'Copy'}));
  await waitFor(()=>assert.deepEqual(copied,[text]));
});

test('conversation typography follows the native chat text scale (same scope as the native thread)',()=>{
  for(const k of ['--conversation-text-font-size','--conversation-caption-font-size','--conversation-line-height'])
    assert.match(mod.CONVERSATION_SCOPE[k],/var\(--chat-text-scale, 1\)/,k);
});

test('Harnesses: a missing engine says where it looked, gives the official install and sign-in commands, and a typed path is checked before saving',async()=>{
  const reg={contract:1,implemented:['claude-code','codex','hermes-native'],load_errors:{},engines:{
    'claude-code':{installed:true,version:'2.1.300',binary:'/home/u/.local/bin/claude',auth:{state:'missing',login:'claude auth login'},login:'claude auth login',capabilities:{},probed_at:'2026-12-13T20:00:00Z'},
    codex:{installed:false,reason:'not_found',searched:['PATH (/usr/bin)','/home/u/.local/bin','/home/u/.nvm/versions/node/v22.11.0/bin'],
      install:['npm install -g @openai/codex','https://github.com/openai/codex'],login:'codex login',auth:{state:'unknown'},capabilities:{},probed_at:'2026-12-13T20:00:00Z'}}};
  const b=backend({settings:{harnesses:{enabled:['hermes-native']}},harnesses:reg});
  const checks=[];const rest=b.ctx.rest;
  b.ctx.rest=async(path,o={})=>{
    if(path==='/harnesses/check-binary'){checks.push(o.body);return o.body.path.endsWith('/codex')?{ok:true,version:'0.144.1',binary:o.body.path}:{ok:false,reason:'not_executable'};}
    return rest(path,o);};
  const copied=[];Object.defineProperty(globalThis.navigator,'clipboard',{value:{writeText:async x=>{copied.push(x);}},configurable:true});
  const v=render(React.createElement(mod.SettingsPage,{ctx:b.ctx,page:'harnesses'}));
  const claude=await waitFor(()=>v.getByTestId('ps-engine-claude-code'));
  assert.match(claude.textContent,/Found at \/home\/u\/\.local\/bin\/claude/);
  assert.equal(claude.querySelector('[data-testid="ps-engine-login"]'),null);
  assert.match(claude.textContent,/Settings → Providers/);
  const codex=v.getByTestId('ps-engine-codex');
  const miss=codex.querySelector('[data-testid="ps-engine-missing"]');
  assert.match(miss.textContent,/Codex was not found/);
  assert.match(miss.textContent,/npm install -g @openai\/codex/);
  assert.match(miss.textContent,/codex login/);
  fireEvent.click(within(miss).getByRole('button',{name:/Where I looked \(3\)/}));
  assert.match(codex.querySelector('[data-testid="ps-engine-searched"]').textContent,/\.nvm\/versions\/node\/v22\.11\.0\/bin/);
  fireEvent.click(within(miss).getByRole('button',{name:'Copy npm install -g @openai/codex'}));
  await waitFor(()=>assert.deepEqual(copied,['npm install -g @openai/codex']));
  // a wrong path is refused and NOT saved
  const field=within(codex).getByLabelText('Program path — Codex');
  fireEvent.change(field,{target:{value:'/opt/tools/notcodex'}});
  fireEvent.click(within(codex).getByRole('button',{name:'Check and save'}));
  await waitFor(()=>assert.match(within(codex).getByTestId('ps-engine-binary-msg').textContent,/not executable/));
  assert.equal(b.puts().length,0);
  // a good path is checked (only --version, server side), saved, then re-detected
  fireEvent.change(field,{target:{value:'/opt/tools/codex'}});
  fireEvent.click(within(codex).getByRole('button',{name:'Check and save'}));
  await waitFor(()=>assert.equal(b.doc().harnesses?.engines?.codex?.binary,'/opt/tools/codex'));
  await waitFor(()=>assert.ok(b.calls.some(c=>c[1]==='/harnesses/probe')));
  assert.deepEqual(checks.map(c=>c.harness),['codex','codex']);
});

test('thread work: PRs, branches, commits and Kanban ids are taken word for word from the thread, nothing guessed',()=>{
  const msg=t=>({role:'assistant',content:t});
  const view={messages:[
    {role:'user',content:'please open PR #999 and use branch user-said'},   // the person's words are not the thread's output
    msg('J’ai poussé la branche `fix/login-crash` (git push -u origin fix/login-crash) et ouvert la PR #481.'),
    msg('Commit a1b2c3d4 pushed. See https://github.com/acme/app/pull/12 and the card t_8171f55e plus t_55c01c3c.'),
    msg('Not ids: t_8171f55e9 or xt_55c01c3c or t_XYZ12345. Branch protection is on. gh pr create --head feat/kanban-meta'),
  ]};
  const w=mod.threadWork({summary:'done'},view,{repo_url:'https://github.com/acme/app.git'});
  assert.deepEqual(w.prs,[{num:'12',url:'https://github.com/acme/app/pull/12'},{num:'481',url:'https://github.com/acme/app/pull/481'}]);
  assert.deepEqual(w.branches,['fix/login-crash','feat/kanban-meta']);
  assert.deepEqual(w.commits,['a1b2c3d4']);
  assert.deepEqual(w.kanban,[]);   // cards merely mentioned in the conversation are NOT attached
  const task=mod.threadWork({},{messages:[{role:'user',content:'Corrige le login (carte t_8171f55e).'},{role:'user',content:'Voir aussi t_55c01c3c'},msg('t_aaaaaaaa')]},{},['t_bbbbbbbb']);
  assert.deepEqual(task.kanban,['t_8171f55e','t_bbbbbbbb']);   // the delegated task (first message) + the coordinator's delegation block
  // no GitHub repo on the project → "PR #481" stays a label without a link
  const plain=mod.threadWork({},{messages:[msg('ouvert la PR #481')]},{});
  assert.deepEqual(plain.prs,[{num:'481',url:''}]);
  const chips=mod.threadMeta({bot:'ops',status:'idle'},{messages:[msg('ouvert la PR #481 sur la branche fix/x')]},{});
  const pr=chips.find(c=>c.id==='pr');
  assert.equal(pr.label,'PR #481'); assert.equal(pr.href,undefined);
  assert.equal(chips.find(c=>c.id==='branch').label,'fix/x');
  // a live turn wins over the stored idle state
  assert.equal(mod.threadMeta({bot:'ops',status:'idle'},{running:true},{}).find(c=>c.id==='state').label,mod.bucketLabel('running'));
  assert.equal(mod.kanbanColumn('running'),'Running'); assert.equal(mod.kanbanColumn('custom-col'),'custom-col');
});

test('thread Kanban: linked native cards read-only by exact id; hidden when the Kanban is not readable',async()=>{
  const msg=t=>({role:'assistant',content:t});
  const view={messages:[{role:'user',content:'Task: cards t_8171f55e and t_55c01c3c; t_00000000 was a typo.'}]};
  const asked=[];let opened=0;
  const p={kanbanCards:async ids=>{asked.push(ids);return {available:true,tasks:[
    {id:'t_8171f55e',title:'Fix CRM login',status:'running',assignee:'ops',board:'default'},
    {id:'t_55c01c3c',title:'Review PR',status:'done',assignee:null,board:'default'}]};},openKanban:()=>{opened++;return true;}};
  const v=render(React.createElement(mod.ThreadKanban,{p,rec:{bot:'ops',status:'idle'},view,project:{}}));
  const box=await v.findByTestId('thread-kanban');
  assert.deepEqual(asked[0],['t_8171f55e','t_55c01c3c','t_00000000']);
  assert.ok(box.querySelector('[data-card="t_8171f55e"]')); assert.ok(box.querySelector('[data-card="t_55c01c3c"]'));
  assert.equal(box.querySelector('[data-card="t_00000000"]'),null);   // unknown id → nothing shown
  assert.match(box.textContent,/Fix CRM login/); assert.match(box.textContent,/Running/); assert.match(box.textContent,/Done/);
  assert.ok(v.getByTestId('thread-kanban-elsewhere'));
  fireEvent.click(within(box).getByText('Open Kanban')); assert.equal(opened,1);
  cleanup();
  // Kanban unavailable → nothing rendered
  const off=render(React.createElement(mod.ThreadKanban,{p:{kanbanCards:async()=>({available:false,tasks:[]})},rec:{},view,project:{}}));
  await new Promise(r=>setTimeout(r,20));
  assert.equal(off.queryByTestId('thread-kanban'),null);
  cleanup();
  // no id cited → no lookup at all
  const none=[];render(React.createElement(mod.ThreadKanban,{p:{kanbanCards:async ids=>{none.push(ids);return {available:true,tasks:[]};}},rec:{},view:{messages:[msg('nothing here')]},project:{}}));
  await new Promise(r=>setTimeout(r,20));
  assert.equal(none.length,0);
});

test('coordinator Kanban: keeps its height above the chat (no shrink, bounded, scrolls, opaque) and hides archived cards',async()=>{
  const tasks=[{id:'t_8171f55e',title:'Live',status:'todo'},{id:'t_05291fc5',title:'Old',status:'archived'}];
  const v=render(React.createElement(mod.ThreadKanban,{p:{kanbanCards:async()=>({available:true,tasks})},view:{},project:{},ids:['t_8171f55e','t_05291fc5'],links:{},testid:'coordinator-kanban'}));
  const box=await v.findByTestId('coordinator-kanban');
  assert.equal(box.style.flexShrink,'0'); assert.equal(box.style.maxHeight,'40vh'); assert.equal(box.style.overflowY,'auto');
  assert.ok(box.style.background,'opaque background');
  assert.ok(box.querySelector('[data-card="t_8171f55e"]')); assert.equal(box.querySelector('[data-card="t_05291fc5"]'),null);
  cleanup();
  // only archived cards → nothing rendered
  const only=render(React.createElement(mod.ThreadKanban,{p:{kanbanCards:async()=>({available:true,tasks:[tasks[1]]})},view:{},project:{},ids:['t_05291fc5'],testid:'coordinator-kanban'}));
  await new Promise(r=>setTimeout(r,20));
  assert.equal(only.queryByTestId('coordinator-kanban'),null);
});

test('thread work: a plain word after "branche" is not a branch unless quoted or branch-shaped',()=>{
  const w=mod.threadWork({},{messages:[{role:'assistant',content:'Sur la branche principale, puis branche `main` et branch: hotfix_2.'}]},{});
  assert.deepEqual(w.branches,['main','hotfix_2']);
});

test('thread Kanban: active cards are re-read while the thread stays idle, and polling stops once they are done',async()=>{
  mod.setKanbanRefreshMs(25);
  let n=0;
  const p={kanbanCards:async()=>{n++;return {available:true,tasks:[{id:'t_8171f55e',title:'Fix',status:n>=2?'done':'running',assignee:null,board:'default'}]};}};
  const v=render(React.createElement(mod.ThreadKanban,{p,rec:{status:'idle'},view:{messages:[{role:'user',content:'card t_8171f55e'}]},project:{}}));
  await waitFor(()=>assert.match(v.getByTestId('thread-kanban').textContent,/Done/));
  assert.equal(v.queryByTestId('thread-kanban-elsewhere'),null);
  const after=n; await new Promise(r=>setTimeout(r,120));
  assert.equal(n,after,'no polling once every card is done');
  mod.setKanbanRefreshMs(30000);
});

test('shared coordinator session: cards it cites are tied to the delegated thread by exact id, and the thread shows as working while its card runs',async()=>{
  const deleg=(o)=>'```hermes-delegate\n'+JSON.stringify(o)+'\n```';
  const main={messages:[
    {role:'assistant',content:'Je crée la carte t_8171f55e et je délègue.\n'+deleg({bot:'ops',chantier:'login',title:'Fix login',task:'Corrige le login (carte t_8171f55e).'})},
    {role:'assistant',content:'Carte t_55c01c3c ouverte, je la garde pour moi.'},
    {role:'assistant',content:deleg({bot:'scout',chantier:'ghost',title:'X',task:'t_00000001'})}   // chantier without a thread → not linked
  ]};
  const project={chantiers:{login:'th1'},threads:{th1:{bot:'ops',title:'Fix login',status:'idle',updated_at:new Date().toISOString()},th2:{bot:'scout',title:'Other',status:'idle',updated_at:new Date().toISOString()}}};
  const w=mod.coordinatorCardLinks(main,project);
  assert.deepEqual(w.cards,['t_8171f55e','t_55c01c3c','t_00000001']);
  assert.deepEqual(w.links,{t_8171f55e:'th1'});
  const p={state:{project,views:{main},kanban:{}}};
  assert.deepEqual(mod.threadCardIds(p,'th1'),['t_8171f55e']);
  assert.equal(mod.liveBucket(p,'th1',project.threads.th1),'done');
  p.state.kanban={t_8171f55e:{id:'t_8171f55e',status:'running'}};
  assert.equal(mod.liveBucket(p,'th1',project.threads.th1),'running');
  assert.match(mod.liveReason(p,'th1'),/t_8171f55e/);
  assert.equal(mod.liveBucket(p,'th2',project.threads.th2),'done');          // no card of its own → stays idle
  p.state.views.th2={running:true};
  assert.equal(mod.liveBucket(p,'th2',project.threads.th2),'running');       // a live turn in its session
  // thread details: state chip says running with the Kanban reason
  const chip=mod.threadMeta(project.threads.th1,null,project,mod.liveReason(p,'th1')).find(c=>c.id==='state');
  assert.equal(chip.label,mod.bucketLabel('running')); assert.match(chip.title,/t_8171f55e/);
  // coordinator view: each card shows the thread that carries it, or « no thread »
  const opened=[];
  const store={kanbanCards:async()=>({available:true,tasks:[{id:'t_8171f55e',title:'Fix login',status:'running'},{id:'t_55c01c3c',title:'Audit',status:'todo'}]})};
  const v=render(React.createElement(mod.ThreadKanban,{p:store,view:main,project,ids:w.cards,links:w.links,onOpenThread:k=>opened.push(k),title:'Cards',testid:'coordinator-kanban'}));
  const box=await v.findByTestId('coordinator-kanban');
  const linked=box.querySelector('[data-card="t_8171f55e"] [data-card-thread="th1"]'); assert.ok(linked);
  fireEvent.click(linked); assert.deepEqual(opened,['th1']);
  assert.equal(box.querySelector('[data-card="t_55c01c3c"] [data-card-thread]').textContent,'no thread');
});

test('delegation notices: one live line per thread instead of a banner per follow-up',()=>{
  const items=[
    {key:'th1',bot:'ops',title:'Fix login',reused:false},
    {key:'th1',bot:'ops',title:'Fix login',reused:true},
    {key:'th1',bot:'ops',title:'Fix login',reused:true},
    {key:'th1',bot:'ops',title:'Fix login',queued:true},
    {key:'th2',bot:'scout',title:'Audit'},
    {bot:'ghost',error:'not allowed'},{bot:'ghost',error:'not allowed'}];
  const g=mod.groupDelegations(items);
  assert.deepEqual(g.map(x=>x.id),['k:th1','k:th2','e:ghost:not allowed']);
  assert.equal(g[0].followups,3); assert.equal(g[0].queued,true); assert.deepEqual(g[0].idx,[0,1,2,3]);
  assert.deepEqual(g[2].idx,[5,6]);
});

test('project Kanban cache: more than 12 linked cards are all read, in batches, thread cards first',async()=>{
  const hex=n=>'t_'+n.toString(16).padStart(8,'0');
  const coordIds=Array.from({length:14},(_,i)=>hex(i+1));
  const threadCard=hex(999);
  const project={threads:{th1:{bot:'ops',title:'T',status:'idle',updated_at:new Date().toISOString()}},chantiers:{}};
  const main={messages:[{role:'assistant',content:coordIds.join(' ')}]};
  const calls=[];let cache=null;
  const p={state:{project,views:{main,th1:{messages:[{role:'user',content:'working on '+threadCard}]}},kanban:{}},
    kanbanCards:async ids=>{calls.push(ids);return {available:true,tasks:ids.map(id=>({id,status:id===threadCard?'running':'todo'}))};},
    setKanban:tasks=>{cache=tasks;const m={};for(const c of tasks)m[c.id]=c;p.state.kanban=m;}};
  function Probe(){mod.useProjectKanban(p);return null;}
  render(React.createElement(Probe));
  await waitFor(()=>assert.ok(cache));
  assert.equal(calls.length,2); assert.ok(calls.every(b=>b.length<=12));
  assert.equal(calls[0][0],threadCard);
  assert.equal(cache.length,15);
  assert.equal(mod.liveBucket(p,'th1',project.threads.th1),'running');
});

test('engine model and reasoning: catalog from the engine, typed id validated, saved per engine, new threads only',async()=>{
  const CAT={'codex':{source:'cli',command:'codex debug models',effort_flag:true,efforts:null,models:[{id:'synthetic-a',label:'Synthetic A',efforts:['low','high'],default_effort:'low'}]},
    'claude-code':{source:'none',command:null,effort_flag:true,efforts:['alpha','beta'],models:[]},
    'antigravity':{source:'cli',command:'agy models',effort_flag:false,efforts:null,models:[{id:'synthetic-orchestrator',label:'Orchestrator (Synthetic)',orchestrator:true}]}};
  const f=projectFixture();
  const rest=f.ctx.rest;
  f.ctx.rest=async(path,o)=>{const m=path.match(/^\/harnesses\/([a-z-]+)\/models/);if(m)return JSON.parse(JSON.stringify(CAT[m[1]]));return rest(path,o);};
  const p=mod.createProjects(sdk.host,f.ctx);await p.load();
  mod.applySettings({harnesses:{enabled:['hermes-native','claude-code','codex','antigravity']}});
  const before=JSON.stringify(f.project().threads);
  const v=render(React.createElement(mod.SettingsEngines,{ctx:f.ctx,p,setNotice(){}}));
  assert.ok(v.getByTestId('pe-native-model'),'native: the Hermes profile model, nothing to set here');
  fireEvent.click(v.getAllByRole('radio').find(r=>r.value==='codex'));
  await waitFor(()=>assert.match(v.getByTestId('pe-model-source').textContent,/codex debug models/));
  fireEvent.change(v.getByTestId('pe-model-select'),{target:{value:'synthetic-a'}});
  await waitFor(()=>assert.deepEqual(optVals(v.getByTestId('pe-effort-select')),['','low','high']));
  fireEvent.change(v.getByTestId('pe-effort-select'),{target:{value:'high'}});
  fireEvent.click(v.getByTestId('pe-save'));
  await waitFor(()=>assert.deepEqual(f.project().defaults,{harness:'codex',harness_options:{codex:{model:'synthetic-a',effort:'high'}}}));
  assert.equal(JSON.stringify(f.project().threads),before,'no existing thread changed');
  // Claude Code: no catalog, typed id checked, levels from its help
  fireEvent.click(v.getAllByRole('radio').find(r=>r.value==='claude-code'));
  await waitFor(()=>assert.match(v.getByTestId('pe-model-source').textContent,/Suggested Claude/));
  const claudeSelect = v.getByTestId('pe-model-select');
  assert.deepEqual(optVals(claudeSelect), ['', 'opus', 'sonnet', 'haiku', 'opusplan', 'fable', 'opus[1m]', 'sonnet[1m]', 'claude-opus-5-6', 'claude-sonnet-5-6', 'claude-opus-5-5', 'claude-sonnet-5-5', 'claude-haiku-5-5', 'claude-fable-5-2', '__custom__']);
  assert.equal(claudeSelect.value, '');
  fireEvent.change(claudeSelect,{target:{value:'claude-opus-5-5'}});
  fireEvent.change(v.getByTestId('pe-effort-select'),{target:{value:'beta'}});
  fireEvent.click(v.getByTestId('pe-save'));
  await waitFor(()=>assert.deepEqual(f.project().defaults.harness_options['claude-code'],{model:'claude-opus-5-5',effort:'beta'}));
  assert.equal(JSON.stringify(f.project().threads),before);
  fireEvent.change(v.getByTestId('pe-model-select'),{target:{value:'__custom__'}});
  fireEvent.change(v.getByTestId('pe-model-typed'),{target:{value:'bad id!'}});
  assert.ok(v.getByText(/Model id not valid/));
  fireEvent.click(v.getByTestId('pe-save'));
  await waitFor(()=>assert.ok(v.getAllByRole('alert').some(a=>/Model id not valid/.test(a.textContent))));
  fireEvent.change(v.getByTestId('pe-model-typed'),{target:{value:'synthetic-typed'}});
  fireEvent.change(v.getByTestId('pe-effort-select'),{target:{value:'beta'}});
  fireEvent.click(v.getByTestId('pe-save'));
  await waitFor(()=>assert.deepEqual(f.project().defaults.harness_options['claude-code'],{model:'synthetic-typed',effort:'beta'}));
  assert.deepEqual(f.project().defaults.harness_options.codex,{model:'synthetic-a',effort:'high'},'each engine keeps its own choice');
  // Antigravity Orchestrator: no level to set (the save reloaded the install settings: enable it again)
  mod.applySettings({harnesses:{enabled:['hermes-native','claude-code','codex','antigravity']}});
  v.rerender(React.createElement(mod.SettingsEngines,{ctx:f.ctx,p,setNotice(){}}));
  fireEvent.click(v.getAllByRole('radio').find(r=>r.value==='antigravity'));
  await waitFor(()=>assert.match(v.getByTestId('pe-model-source').textContent,/agy models/));
  fireEvent.change(v.getByTestId('pe-model-select'),{target:{value:'synthetic-orchestrator'}});
  await waitFor(()=>assert.ok(v.getByTestId('pe-orchestrator')));
  assert.equal(v.queryByTestId('pe-effort-select'),null);
  // the chosen model shows on a thread created with it
  const meta=mod.threadMeta({bot:'x',harness:'codex',status:'active',harness_model:'synthetic-a',harness_effort:'high'},null,{});
  assert.equal(meta.find(c=>c.id==='model').label,'synthetic-a · high');
  mod.applySettings({});
  p.dispose();
});

test('dropdowns follow the APP theme, not the system one (dark Hermes on a light system stays readable)',()=>{
  const {JSDOM}=require('jsdom');
  const mk=html=>new JSDOM(html).window.document;
  assert.equal(mod.appScheme(mk('<html style="color-scheme: dark"><body></body></html>')),'dark');
  assert.equal(mod.appScheme(mk('<html data-theme="light"><body></body></html>')),'light');
  assert.equal(mod.appScheme(mk('<html class="dark"><body></body></html>')),'dark');
  assert.equal(mod.appScheme(mk('<html><body style="background-color: rgb(20, 20, 22)"></body></html>')),'dark');
  assert.equal(mod.appScheme(mk('<html><body style="background-color: rgb(250, 250, 250)"></body></html>')),'light');
  assert.equal(mod.appScheme(mk('<html><body></body></html>')),'light dark','unknown: browser default');
  assert.equal(mod.appScheme(null),'light dark');
});

test('engine model: a backend older than the page (404 Not Found on the catalog route) is said plainly, the default stays usable',async()=>{
  const ctx={rest:async()=>{throw Error('404: {"detail":"Not Found"}');}};
  const v=render(React.createElement(mod.EngineModel,{ctx,harness:'claude-code',value:{model:'',effort:''},onChange(){}}));
  await waitFor(()=>v.getByTestId('pe-model-error'));
  assert.match(v.getByTestId('pe-model-error').textContent,/older than this page/);
  assert.ok(v.getByTestId('pe-model-select'));
  assert.equal(mod.isOldBackend404(Error('404: {"detail":"Not Found"}')),true);
  assert.equal(mod.isOldBackend404(Error('422: harness.unknown')),false);
  assert.equal(mod.isOldBackend404(Error('500: boom')),false);
});

test('coordinator composer, external engine: a « Threads: engine · model » pill sets the CLI model of NEW threads, the coordinator model pill is untouched',async()=>{
  let doc={defaults:{harness:'codex',harness_options:{codex:{model:'gpt-a'}}},threads:{}};const puts=[];
  const p={state:{project:doc,views:{main:{model:'hermes-coord',runtime:'rt'}},busy:{}},record:()=>({session_id:'s'}),
    saveHarnessPolicy:async pol=>{puts.push(pol);}};
  const ctx={rest:async path=>{assert.equal(path,'/harnesses/codex/models');return {source:'cli',command:'codex debug models',models:[{id:'gpt-a',efforts:['low','high']},{id:'gpt-b',efforts:['low','high']}]};}};
  const v=render(React.createElement(mod.ComposerModelBar,{p,k:'main',setNotice(){},ctx}));
  const pill=v.getByTestId('engine-pill');assert.match(pill.textContent,/Codex.*gpt-a/);
  assert.equal(v.getByTestId('model-pill').textContent,'hermes-coord','coordinator keeps its own Hermes model');
  fireEvent.click(pill);
  const sel=await waitFor(()=>v.getByTestId('pe-model-select'));
  await waitFor(()=>assert.ok([...sel.querySelectorAll('option')].some(o=>o.value==='gpt-b')));
  fireEvent.change(sel,{target:{value:'gpt-b'}});
  fireEvent.click(v.getByTestId('engine-save'));
  await waitFor(()=>assert.deepEqual(puts,[{options:{harness:'codex',model:'gpt-b',effort:''}}]));
  cleanup();
  // Hermes Native project: no engine pill
  const v2=render(React.createElement(mod.ComposerModelBar,{p:{...p,state:{...p.state,project:{threads:{}}}},k:'main',setNotice(){},ctx}));
  assert.equal(v2.queryByTestId('engine-pill'),null);
});

test('Project settings: the bot inbox is turned on and off with a switch, no command, no token shown',async()=>{
  const b=backend();
  const v=render(React.createElement(mod.SettingsPage,{ctx:b.ctx,page:'projects'}));
  const sw=await waitFor(()=>v.getByLabelText('Bot inbox'));
  assert.equal(sw.checked??(sw.getAttribute('aria-checked')==='true'),false);
  fireEvent.click(sw);
  await waitFor(()=>assert.ok(b.calls.some(c=>c[0]==='POST'&&c[1]==='/inbox/enabled'&&c[2].enabled===true)));
  await waitFor(()=>{const x=v.getByLabelText('Bot inbox');assert.equal(x.checked??(x.getAttribute('aria-checked')==='true'),true);});
  assert.doesNotMatch(v.container.textContent,/inbox\.token|token_urlsafe/);
});

test('Project settings: ticking « Can hand tasks to projects » adds the skill to that bot profile, unticking removes it',async()=>{
  const b=backend();
  const v=render(React.createElement(mod.SettingsPage,{ctx:b.ctx,page:'projects'}));
  const box=await waitFor(()=>v.getByLabelText('Can hand tasks to projects — ops'));
  assert.equal(box.checked,false);
  fireEvent.click(box);
  await waitFor(()=>assert.ok(b.calls.some(c=>c[0]==='POST'&&c[1]==='/bots/skill'&&c[2].profile==='ops'&&c[2].enabled===true)));
  await waitFor(()=>assert.equal(v.getByLabelText('Can hand tasks to projects — ops').checked,true));
  fireEvent.click(v.getByLabelText('Can hand tasks to projects — ops'));
  await waitFor(()=>assert.ok(b.calls.some(c=>c[1]==='/bots/skill'&&c[2].enabled===false)));
  assert.ok(v.getByTestId('ps-skill-note'));
});

test('création de projet : le moteur se choisit dans le formulaire (Native + moteurs activés), envoyé au serveur', async () => {
  mod.applySettings({harnesses: {enabled: ['hermes-native', 'claude-code'], default: 'hermes-native'}});
  let got = null;
  const v = render(React.createElement(() => { const [val, setVal] = React.useState(''); got = val; return React.createElement(mod.NewProjectEngine, {value: val, onChange: setVal, botMode: 'full'}); }));
  const sel = v.getByTestId('new-project-engine');
  assert.deepEqual([...sel.options].map(o => o.value), ['hermes-native', 'claude-code']);
  assert.equal(sel.value, 'hermes-native');
  fireEvent.change(sel, {target: {value: 'claude-code'}});
  await waitFor(() => assert.equal(got, 'claude-code'));
  assert.match(v.container.textContent,/cannot bind/);
  fireEvent.change(sel, {target: {value: 'hermes-native'}});
  assert.doesNotMatch(v.container.textContent,/cannot bind/);
  v.unmount();
  const bodies = [];
  const ctx = {rest: async (path, o) => { bodies.push(o.body); return {project: o.body.id}; }};
  await mod.createProject(ctx, 'CRM deux', '', 'claude-code', 'full');
  assert.equal(bodies[0].engine, 'claude-code');
  await mod.createProject(ctx, 'Autre', '', '', 'full');
  assert.equal(bodies[1].engine, 'hermes-native', 'explicit coordinator choice defaults to Native');
  mod.applySettings({});
});

test('délégation affichée une seule fois : carte compacte sur une ligne, moteur externe nommé, pas de lien en double', () => {
  const v=render(React.createElement(mod.DelegationCard,{threadKey:'',title:'Test de retour',bot:'',engine:'claude-code',onOpenThread(){}}));
  const card=v.getByTestId('delegation-card');
  assert.match(card.textContent,/Delegated to Claude Code/);
  assert.equal(card.querySelectorAll('[data-testid="thread-link"]').length,1);
  assert.equal(card.style.flexDirection||'row','row');
  cleanup();
});

test('gateway workspace is created and checked on the catalogue route before the project', async () => {
  const {ctx,h}=galleryHost(), base='/srv/Dev/projects', path=base+'/atelier-ete';
  for (const mode of ['new','explicit','exists','denied','redirect','changed','readonly','invalid']) {
    const calls=[];
    let created=false;
    const scoped=mod.projectContext(ctx,h,()=>({api:async req=>{
      assert.equal(req.profile,'default');
      assert.equal(req.connectionId,'local');
      calls.push(req.path);
      if(req.path.endsWith('/settings')) return {valid:true,settings:{project_workspace_root:mode==='invalid'?'/srv/../tmp':base}};
      if(req.path.endsWith('/workdir/check')){
        if(req.body.path===base) return {path:base,writable:mode!=='readonly'};
        assert.equal(req.body.path,path);
        if(mode==='denied') throw Error('403 denied');
        if(!created && mode!=='exists') throw Error('422: workdir.notFound');
        return {path:mode==='redirect'?'/elsewhere':path,writable:true};
      }
      if(req.path==='/api/files/mkdir'){
        assert.deepEqual(req.body,{path});
        assert.equal(req.method,'POST');
        created=true;
        return {ok:true,path};
      }
      assert.equal(req.path,'/api/plugins/hermes-projects/projects');
      assert.equal(req.body.workdir,mode==='explicit'?'/existing':path);
      return {project:req.body.id};
    }}));
    const create=()=>mod.createProject(scoped,'Atelier Été',mode==='explicit'?'/existing':'','','full',mode==='changed'?'/old':base);
    if(mode==='new'||mode==='explicit'){
      await create();
      assert.equal(created,mode==='new');
      assert.equal(calls.length,created?6:1);
    } else {
      await assert.rejects(create);
      assert.equal(created,mode==='redirect');
      assert.ok(!calls.some(p=>p.endsWith('/projects')));
    }
  }
});

test('project integration: defaults, malformed settings and all requested combinations',()=>{
  const defaults={kanban_integration:'off',bot_mode:'full'};
  for(const settings of [undefined,null,[],false,'bad',{}, {kanban_integration:[],bot_mode:{}}, {kanban_integration:'FULL',bot_mode:'bad'}]){
    assert.deepEqual(mod.projectSettings({settings}),defaults);
    assert.equal(mod.projectIntegrationPolicy({settings}),'');
  }
  for(const [kanban_integration,bot_mode] of [['off','off'],['tracking','off'],['full','thin'],['full','full']]){
    const settings={kanban_integration,bot_mode};
    assert.deepEqual(mod.projectSettings({settings}),settings);
    const policy=mod.projectIntegrationPolicy({settings});
    assert.ok(policy);
    if(kanban_integration==='tracking')assert.match(policy,/never dispatch work/);
    if(kanban_integration==='full')assert.match(policy,/Kanban owns acceptance/);
    if(bot_mode==='thin')assert.match(policy,/never writes code itself/);
    if(bot_mode==='off')assert.match(policy,/without a Hermes coordinator session/);
  }
});

test('project integration: selectors save through project CAS, preserve sessions and unknown keys, reopen',async()=>{
  const f=projectFixture({settings:{future:7}});
  const p=mod.createProjects(sdk.host,f.ctx);await p.load();
  const threads=JSON.stringify(f.project().threads);
  for(const [kanban,bot] of [['off','off'],['tracking','off'],['full','thin'],['full','full']]){
    const v=render(React.createElement(mod.SettingsEngines,{ctx:f.ctx,p,setNotice(){}}));
    fireEvent.change(v.getByLabelText('Kanban integration'),{target:{value:kanban}});
    fireEvent.change(v.getByLabelText('Coordinator role'),{target:{value:bot}});
    if(bot==='off')assert.match(v.getByTestId('integration-off-note').textContent,/external engine/);
    fireEvent.click(v.getByTestId('pe-save'));
    await waitFor(()=>assert.deepEqual(f.project().settings,{future:7,kanban_integration:kanban,bot_mode:bot}));
    assert.equal(JSON.stringify(f.project().threads),threads);
    v.unmount();
  }
  const v=render(React.createElement(mod.SettingsEngines,{ctx:f.ctx,p,setNotice(){}}));
  assert.equal(v.getByLabelText('Kanban integration').value,'full');
  assert.equal(v.getByLabelText('Coordinator role').value,'full');
  v.unmount();p.dispose();
});


test('integration settings stay absent when saving an unchanged legacy project',async()=>{
  const f=projectFixture();const p=mod.createProjects(sdk.host,f.ctx);await p.load();
  const v=render(React.createElement(mod.SettingsEngines,{ctx:f.ctx,p,setNotice(){}}));
  assert.equal(v.getByLabelText('Kanban integration').value,'off');
  assert.equal(v.getByLabelText('Coordinator role').value,'full');
  fireEvent.click(v.getByTestId('pe-save'));
  await waitFor(()=>assert.ok(f.calls.some(c=>c[0]==='PUT')));
  assert.equal('settings' in f.project(),false);
  v.unmount();p.dispose();
});

test('SettingsEnv WorktreesSection: shows dirty/ahead status, toggles security.worktrees, removes in two clicks', async () => {
  mod.setLocale('en');
  let listed = [
    {thread: 'thread-wt1', title: 'Fix CSV', harness: 'codex', status: 'idle', branch: 'threads/thread-wt1-fix-csv', path: '/wt/1', exists: true, dirty: true, dirty_files: 2, commits_ahead: 1},
  ];
  const calls = [];
  const f = projectFixture();
  const baseRest = f.ctx.rest;
  f.ctx.rest = async (path, o) => {
    if (path.endsWith('/worktrees')) return {project: 'demo', enabled: true, worktrees: listed, orphans: []};
    if (path.endsWith('/threads/thread-wt1/worktree/remove')) {
      calls.push('remove');
      const branch = listed[0].branch;
      listed = [];
      return {removed: true, thread: 'thread-wt1', branch};
    }
    return baseRest(path, o);
  };
  const p = mod.createProjects(sdk.host, f.ctx);
  await p.load();
  const notices = [];
  const v = render(React.createElement(mod.SettingsEnv, {ctx: f.ctx, p, setNotice: m => notices.push(m)}));
  await waitFor(() => assert.ok(v.getByTestId('worktree-row')));
  assert.match(v.getByTestId('worktree-row').textContent, /threads\/thread-wt1-fix-csv/);
  assert.match(v.getByTestId('worktree-row').textContent, /2 uncommitted/);
  assert.match(v.getByTestId('worktree-row').textContent, /1 ahead/);
  fireEvent.click(v.getByTestId('worktrees-toggle'));
  await waitFor(() => assert.equal(f.project().security?.worktrees, 'off'));
  fireEvent.change(v.getByTestId('pr-watch-select'), {target: {value: 'autofix'}});
  await waitFor(() => assert.equal(f.project().security?.pr_watch, 'autofix'));
  fireEvent.click(v.getByTestId('worktree-remove'));
  assert.deepEqual(calls, [], 'requires explicit second click');
  fireEvent.click(v.getByTestId('worktree-remove-confirm'));
  await waitFor(() => assert.deepEqual(calls, ['remove']));
  await waitFor(() => assert.match(v.getByTestId('worktrees-section').textContent, /No thread worktree/));
  assert.match(notices[0], /threads\/thread-wt1-fix-csv/);
  v.unmount(); p.dispose();
});

test('Harnesses: Antigravity and Codex expose an opt-in ACP transport toggle (default print)', async () => {
  const b = backend({settings: {harnesses: {enabled: ['hermes-native', 'antigravity', 'codex']}}});
  const v = render(React.createElement(mod.SettingsPage, {ctx: b.ctx, page: 'harnesses'}));
  for (const id of ['antigravity', 'codex']) {
    const row = await waitFor(() => v.getByTestId('ps-engine-transport-' + id));
    assert.match(row.textContent, /Transport/);
    fireEvent.click(within(row).getByText('ACP (live)'));
    await waitFor(() => assert.equal(b.doc().harnesses.engines[id].transport, 'acp'));
    fireEvent.click(within(row).getByText('Print (default)'));
    await waitFor(() => assert.equal(b.doc().harnesses.engines[id].transport, undefined));
  }
  v.unmount();
});

test('Harnesses: EngineCard model selector loads engine catalog/suggestions and saves on change', async () => {
  const reg = {contract: 1, updated_at: '2026-12-13T20:00:00Z', implemented: ['claude-code', 'codex', 'hermes-native'], load_errors: {}, engines: {
    'claude-code': {installed: true, version: '2.1.0', auth: {state: 'ok'}, capabilities: {}, probed_at: '2026-12-13T20:00:00Z'},
    codex: {installed: true, version: '0.169.0', auth: {state: 'ok'}, capabilities: {}, probed_at: '2026-12-13T20:00:00Z'},
  }};
  const b = backend({
    settings: {harnesses: {enabled: ['hermes-native', 'claude-code', 'codex']}},
    harnesses: reg,
    models: {
      codex: {source: 'cli', command: 'codex debug models + models_cache.json', models: [{id: 'gpt-6.1-sol', label: 'GPT-6.1 Sol', default: true}, {id: 'gpt-6-sol', label: 'GPT-6 Sol'}]},
      'claude-code': {source: 'none', models: []},
    },
  });
  const v = render(React.createElement(mod.SettingsPage, {ctx: b.ctx, page: 'harnesses'}));
  const codexSel = await waitFor(() => {
    const s = v.getByTestId('ps-engine-model-select-codex');
    assert.ok(s.querySelector('option[value="gpt-6.1-sol"]'));
    return s;
  });
  fireEvent.change(codexSel, {target: {value: 'gpt-6-sol'}});
  await waitFor(() => assert.equal(b.doc().harnesses.engines.codex.model, 'gpt-6-sol'));
  const claudeSel = await waitFor(() => {
    const s = v.getByTestId('ps-engine-model-select-claude-code');
    assert.ok(s.querySelector('option[value="opusplan"]'));
    return s;
  });
  fireEvent.change(claudeSel, {target: {value: 'opusplan'}});
  await waitFor(() => assert.equal(b.doc().harnesses.engines['claude-code'].model, 'opusplan'));
  v.unmount();
});

