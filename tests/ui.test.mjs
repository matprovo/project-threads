import test, {afterEach} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {createRequire} from 'node:module';
const require=createRequire(process.env.HERMES_DESKTOP_PACKAGE_JSON || import.meta.url);
const {JSDOM}=require('jsdom');
const dom=new JSDOM('<!doctype html><html><body></body></html>',{url:'https://fixture.invalid/'});
for(const k of ['window','document','HTMLElement','Node','MutationObserver','Element','Blob','FileReader'])Object.defineProperty(globalThis,k,{value:dom.window[k],configurable:true,writable:true});
Object.defineProperty(globalThis,'navigator',{value:dom.window.navigator,configurable:true});
globalThis.IS_REACT_ACT_ENVIRONMENT=true;
const React=require('react');
const {render,fireEvent,waitFor,within,cleanup}=require('@testing-library/react');
// Isolation : un test qui échoue avant son unmount ne laisse pas son DOM aux suivants.
afterEach(()=>cleanup());
const reactPath=require.resolve('react'), jsxPath=require.resolve('react/jsx-runtime');
// Par défaut : kit natif complet (Desktop récent). SDK_MOCK=min : build sans kit → replis du plugin.
const SDK_MOCK=process.env.SDK_MOCK==='min'?'./sdk-mock.mjs':'./sdk-mock-native.mjs';
const src=fs.readFileSync(new URL('../desktop/plugin.js',import.meta.url),'utf8')
  .replace("'@hermes/plugin-sdk'","'"+new URL(SDK_MOCK,import.meta.url).href+"'")
  .replace("from 'react';","from 'file://"+reactPath+"';").replace("from 'react/jsx-runtime';","from 'file://"+jsxPath+"';")
  // This suite runs the UI in FRENCH (the optional language): every page it renders resolves the
  // default preference to 'fr'. The English default is covered by tests/i18n.test.mjs.
  .replace("const DEFAULT_LOCALE_PREF = 'auto';","const DEFAULT_LOCALE_PREF = 'fr';");
const tmp=new URL('./_plugin.gen.mjs',import.meta.url);fs.writeFileSync(tmp,src);
const mod=await import(tmp.href);
mod.setLocale('fr');
const sdk=await import(new URL('./sdk-mock.mjs',import.meta.url).href);

function fixture(settings){
  const files={'project.json':{name:'project.json',text:JSON.stringify({id:'test',fixture_id:'c58082f6-b4b6',name:'Test Lot 0'}),sha256:'a'},'CONTEXT.md':{name:'CONTEXT.md',text:'# Fixture\n',sha256:'b'},'.threads.json':{name:'.threads.json',text:'{}',sha256:'c'}};
  let n=0;const listeners=[];const calls=[];const sessions={};
  const routes=['default','alice','bob'].map(p=>({connectionId:'local',profile:p,targetProfile:p,mode:'local',primary:true}));
  const h={profileRoutes:async()=>routes,retainProfile:async()=>()=>{},openSession:async()=>{},
    requestProfile:async(r,m,p)=>{calls.push([r.targetProfile,m,p]);
      if(m==='session.create'){const s='stored-'+(++n);sessions[s]={rt:'rt-'+n,profile:r.targetProfile,messages:[],title:p.title};return snap(s);}
      if(m==='session.resume'){return snap(p.session_id,p.omit_messages);}
      if(m==='prompt.submit'){if('submission_id' in p)throw Error('invalid params for prompt.submit: submission_id: Extra inputs are not permitted');const s=Object.keys(sessions).find(k=>sessions[k].rt===p.session_id);sessions[s].messages.push({role:'user',content:p.text});return {status:'accepted'};}
      if(m==='session.steer')return {status:'queued'};
      throw Error('unexpected '+m);}};
  function snap(s,omit){const x=sessions[s];return {session_id:x.rt,stored_session_id:s,running:!!x.running,execution_generation:1,messages:omit?undefined:x.messages,messages_omitted:!!omit,info:{profile_name:x.profile,cwd:'/srv/hermes-projects/test',title:x.title}};}
  const ctx={rest:async(path,o)=>{calls.push(['rest',o?.method||'GET',path]);
      if(path==='/status')return {plugin:'hermes-projects',lot:0,project:'test',machine:'host',root:'/srv/hermes-projects/test',...(settings?{settings}:{})};
      if(path==='/projects/test')return {project:'test',files:JSON.parse(JSON.stringify(files))};
      const m=path.match(/^\/projects\/test\/files\/(.+)$/);
      if(!m){const e=Error('Only test');e.status=403;throw e;}
      if(o?.method==='PUT'){if((files[m[1]]?.sha256??null)!==o.body.expected_sha256){const e=Error('conflict');e.status=409;throw e;}files[m[1]]={name:m[1],text:o.body.text,sha256:'s'+(++n)};return files[m[1]];}
      return files[m[1]];},
    onEvent:(t,f)=>{listeners.push(f);return()=>{}},storage:{get:(k,d)=>d,set(){}},
    files:{folders:async()=>[{id:'f1',name:'partage',path:'/x'}],list:async()=>({ok:true,entries:[{name:'brief.md',path:'brief.md',isDirectory:false}]}),readText:async()=>({ok:true,text:'CONTENU-PARTAGE'})}};
  const emit=e=>listeners.forEach(f=>f(e));
  return {h,ctx,files,calls,sessions,emit};
}

const until=async(fn,ms=3000)=>{const t=Date.now();for(;;){let r;try{r=await fn();}catch{r=false;}if(r)return r;if(Date.now()-t>ms)throw Error('timeout');await new Promise(z=>setTimeout(z,5));}};

test('conflit de révision : relu et réappliqué, même sans statut HTTP (pont Desktop) et plusieurs fois de suite', async () => {
  const bridge='Error invoking remote method \'hermes:api\': Error: 409: {"detail":"Revision conflict; reread before explicit retry"}';
  assert.ok(mod.isConflict(Error(bridge)));
  assert.ok(mod.isConflict({status:409}));
  assert.ok(!mod.isConflict(Error('HTTP 409: {"detail":"project.running"}')),'another 409 is not a revision conflict');
  assert.ok(!mod.isConflict(Error('boom')));
  const f=fixture();Object.assign(sdk.host,f.h);
  const rest=f.ctx.rest;let clashes=3;
  f.ctx.rest=async(path,o)=>{
    if(o?.method==='PUT'&&path.endsWith('/project.json')&&clashes>0){
      clashes--;   // another writer (Desktop-closed job) changed the file just before
      const cur=JSON.parse(f.files['project.json'].text);cur.ext=(cur.ext||0)+1;
      f.files['project.json']={name:'project.json',text:JSON.stringify(cur),sha256:'x'+clashes};
    }
    try{return await rest(path,o);}catch(e){if(e.status===409)throw Error(bridge);throw e;}
  };
  const p=mod.createProjects(sdk.host,f.ctx);await p.load();
  await p.saveViews([{name:'Urgents',buckets:['waiting']}]);
  const saved=JSON.parse(f.files['project.json'].text);
  assert.equal(saved.ext,3,'the other writes are kept');
  assert.equal(saved.views[0].name,'Urgents','our change is applied');
  p.dispose();
});

test('parseDelegations / stripDelegations',()=>{
  const txt='Je confie ça à Alice.\n```hermes-delegate\n{"bot":"alice","chantier":"Export CSV","title":"Corriger l\\u2019export","task":"Analyse le bug."}\n```\nVoilà.';
  const d=mod.parseDelegations(txt);
  assert.equal(d.length,1);assert.deepEqual(d[0],{bot:'alice',task:'Analyse le bug.',title:'Corriger l’export',chantier:'Export CSV'});
  assert.equal(mod.stripDelegations(txt),'Je confie ça à Alice.\n\nVoilà.');
  assert.deepEqual(mod.parseDelegations('```hermes-delegate\n{bad json}\n```'),[]);
  assert.deepEqual(mod.parseDelegations('```hermes-delegate\n{"bot":"alice","task":"  "}\n```'),[]);
  assert.equal(mod.parseDelegations('rien à déléguer').length,0);
});

test('coordinator delegates a real thread, reuses it by chantier, refuses an unauthorized bot',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  let n=0;const p=mod.createProjects(sdk.host,f.ctx,()=>'delegkey-'+(++n));
  await p.load();await p.openMain();
  // coordinator context carries the delegation protocol and the roster
  await p.send('main','Salut');
  const mainRt=p.state.views.main.runtime;
  const firstMsg=f.sessions[p.record('main').session_id].messages[0].content;
  assert.match(firstMsg,/hermes-delegate/);assert.match(firstMsg,/Bots autorisés : Alice, Bob/);
  // Coordinateur emits a directive → a real Alice thread is created and the task is delivered
  f.emit({type:'message.complete',session_id:mainRt,profile:'default',seq:10,payload:{text:'Je m’en occupe.\n```hermes-delegate\n{"bot":"alice","chantier":"export","title":"Export CSV","task":"Corrige l’export."}\n```'}});
  const key=await until(()=>{const t=Object.keys(p.state.project.threads);return t.length===1&&p.record(t[0]).session_id&&t[0];});
  const rec=p.record(key);
  assert.equal(rec.bot,'alice');assert.equal(rec.title,'Export CSV');
  assert.equal(p.state.project.chantiers.export,key);
  assert.equal(p.state.lastDelegationOpen,key);
  assert.ok(p.state.delegations.some(d=>d.key===key&&!d.error&&!d.reused));
  const threadSess=f.sessions[rec.session_id];
  assert.ok(threadSess.messages.some(m=>/Corrige l’export\./.test(m.content)),'task delivered to the real thread');
  assert.equal(f.sessions[p.record('main').session_id].messages.filter(m=>/Corrige l/.test(m.content)).length,0,'task not sent to the coordinator session');
  // Follow-up on the same chantier reuses the same thread instead of creating a new one
  const before=threadSess.messages.length;
  f.emit({type:'message.complete',session_id:mainRt,profile:'default',seq:11,payload:{text:'Suite.\n```hermes-delegate\n{"bot":"alice","chantier":"export","task":"Ajoute un test."}\n```'}});
  await until(()=>threadSess.messages.length>before&&threadSess.messages.some(m=>/Ajoute un test\./.test(m.content)));
  assert.equal(Object.keys(p.state.project.threads).length,1,'no second thread for the same chantier');
  assert.ok(p.state.delegations.some(d=>d.key===key&&d.reused));
  // Unauthorized bot → recorded as a refused delegation, no thread
  f.emit({type:'message.complete',session_id:mainRt,profile:'default',seq:12,payload:{text:'```hermes-delegate\n{"bot":"ghost","chantier":"autre","task":"Fais X."}\n```'}});
  await until(()=>p.state.delegations.some(d=>d.error&&d.bot==='ghost'));
  assert.equal(Object.keys(p.state.project.threads).length,1,'refused delegation creates no thread');
  p.dispose();
});

test('Claude-like journey: cards → project, Agent principal centre, thread right, isolation, context, steer',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  let dk=0;const pc=mod.createProjects(sdk.host,f.ctx,()=>"journeykey-"+(++dk));
  const v=render(React.createElement(mod.ProjectsPage,{ctx:f.ctx,controller:pc}));
  await waitFor(()=>v.getByRole('button',{name:'Ouvrir Projet d’origine'}));
  assert.equal(f.calls.filter(c=>c[0]!=='rest').length,0,'no session call before opening');
  const p=JSON.parse(f.files['project.json'].text);assert.equal(p.fixture_id,'c58082f6-b4b6');
  assert.ok(!/Lot 0|Test|0\.1/.test(v.container.textContent),'no Lot 0/Test/version in normal navigation');
  fireEvent.click(v.getByRole('button',{name:'Ouvrir Projet d’origine'}));
  await waitFor(()=>assert.ok(JSON.parse(f.files['project.json'].text).main?.session_id));
  const mainId=JSON.parse(f.files['project.json'].text).main.session_id;
  const main=v.getByRole('region',{name:'Agent principal'});
  // Les fils ne se créent PAS à la main : le coordinateur délègue (bloc hermes-delegate) → vrai fil, ouvert à droite.
  assert.equal(v.queryByRole('button',{name:'Nouveau fil'}),null,'pas de création de fil manuelle');
  const mainRt=pc.state.views.main.runtime;
  f.emit({type:'message.complete',session_id:mainRt,profile:'default',seq:10,payload:{text:'Je confie.\n```hermes-delegate\n{"bot":"alice","chantier":"mots","title":"Liste trois mots.","task":"Liste trois mots."}\n```'}});
  const key=await until(()=>{const t=Object.keys(pc.state.project.threads);return t.length===1&&pc.record(t[0]).session_id&&t[0];});
  const rec=pc.record(key);
  assert.equal(rec.bot,'alice');assert.equal(rec.title,'Liste trois mots.');
  const tsess=f.sessions[rec.session_id];
  assert.match(tsess.messages[0].content,/Contexte du projet/);
  assert.match(tsess.messages[0].content,/Liste trois mots\./);
  assert.equal(f.sessions[mainId].messages.length,0,'thread prompt not in Agent principal');
  // Le fil s'ouvre à droite tout seul (délégation) ; on attend la reprise avant de streamer.
  await waitFor(()=>v.getByRole('button',{name:'Retour aux fils'}));
  await until(()=>pc.state.views[key]&&pc.state.views[key].running===false);
  // streaming
  f.emit({type:'message.start',session_id:tsess.rt,profile:'alice',seq:1});
  f.emit({type:'message.delta',session_id:tsess.rt,profile:'alice',seq:2,payload:{text:'un '}});
  f.emit({type:'message.delta',session_id:tsess.rt,profile:'alice',seq:3,payload:{text:'deux'}});
  await waitFor(()=>v.getByText('un deux'));
  assert.ok(!within(main).queryByText('un deux'),'stream not in Agent principal');
  tsess.running=true;
  // steer while running
  fireEvent.change(v.getByRole('textbox',{name:'Consigne pour le tour en cours…'}),{target:{value:'Ajoute trois.'}});
  fireEvent.click(v.getByRole('button',{name:'Orienter'}));
  await waitFor(()=>assert.ok(f.calls.some(c=>c[1]==='session.steer'&&c[2].text==='Ajoute trois.')));
  // the three choices on a running native thread: Steer (above), Queue for the next turn, Stop
  assert.ok(v.getByRole('button',{name:'Arrêter ce fil'}),'Stop stays');
  await waitFor(()=>assert.equal(v.getByRole('textbox',{name:'Consigne pour le tour en cours…'}).value,''));
  fireEvent.change(v.getByRole('textbox',{name:'Consigne pour le tour en cours…'}),{target:{value:'Puis relis.'}});
  fireEvent.click(v.getByTestId('composer-alt'));
  await waitFor(()=>assert.ok(f.calls.some(c=>c[1]==='prompt.submit'&&c[2].queued===true&&c[2].session_id===tsess.rt&&c[2].text==='Puis relis.')));
  assert.ok(!f.calls.some(c=>c[1]==='session.steer'&&c[2].text==='Puis relis.'),'queued, not steered');
  assert.ok(!f.calls.some(c=>c[1]==='session.interrupt'),'the running turn is not stopped');
  tsess.messages.pop();
  tsess.running=false;tsess.messages.push({role:'assistant',content:'un deux trois'});
  f.emit({type:'message.complete',session_id:tsess.rt,profile:'alice',seq:4,payload:{text:'un deux trois'}});
  await waitFor(()=>assert.equal(JSON.parse(f.files['project.json'].text).threads[key].summary,'un deux trois'));
  // the delegated thread ended → its report reaches the coordinator (real session), shown as « Retour du fil »
  await waitFor(()=>assert.equal(f.sessions[mainId].messages.length,1));
  assert.match(f.sessions[mainId].messages[0].content,/\[THREAD REPORT thread=[^ ]+ bot=alice status=done ref=[0-9a-f]{8} title=Liste trois mots\.\][\s\S]*un deux trois/);
  await waitFor(()=>within(main).getByTestId('thread-report'));
  // the coordinator answers that report (its summary) → its turn ends
  f.sessions[mainId].messages.push({role:'assistant',content:'Alice a listé trois mots : voir le fil.'});
  f.emit({type:'message.complete',session_id:mainRt,profile:'default',seq:20,payload:{text:'Alice a listé trois mots : voir le fil.'}});
  await until(()=>pc.state.views.main.running===false);
  // back to list
  { const sm=v.getByTestId('thread-summary'); assert.ok(v.getByTestId('thread-state')); assert.ok(v.getByTestId('thread-next').textContent.length>0);
    assert.equal(sm.querySelector('[data-testid="thread-details"]'),null);   // details folded by default
    fireEvent.click(v.getByTestId('toggle-details')); assert.match(v.getByTestId('thread-details').textContent,/Hermes Native/);
    assert.ok(document.querySelector('[data-selectable-text="true"][data-session]'),'native selectable scope'); }
  fireEvent.click(v.getByRole('button',{name:'Retour aux fils'}));
  await waitFor(()=>v.getByRole('region',{name:'Inactifs'}));assert.ok(within(v.getByRole('region',{name:'Inactifs'})).getByText('un deux trois'));
  // context
  fireEvent.click(v.getByRole('tab',{name:'Context'}));
  fireEvent.change(v.getByRole('textbox',{name:'CONTEXT.md'}),{target:{value:'# demo\nCTX-NEW'}});
  fireEvent.click(v.getByRole('button',{name:'Enregistrer'}));
  await waitFor(()=>assert.equal(f.files['CONTEXT.md'].text,'# demo\nCTX-NEW'));
  await waitFor(()=>v.getByText('brief.md'));
  // Agent principal send carries new context; stays out of thread
  fireEvent.change(v.getByRole('textbox',{name:'Écrire à Agent principal…'}),{target:{value:'Bonjour Agent principal'}});
  fireEvent.click(within(main).getByRole('button',{name:'Envoyer'}));
  await waitFor(()=>assert.equal(f.sessions[mainId].messages.length,3));
  assert.match(f.sessions[mainId].messages[2].content,/CTX-NEW[\s\S]*Bonjour Agent principal$/);
  assert.equal(tsess.messages.filter(m=>/Bonjour Agent principal/.test(m.content)).length,0);
  await waitFor(()=>within(main).getByText('Bonjour Agent principal'));
  assert.ok(within(main).getByText('Contexte du projet joint'));
  v.unmount();pc.dispose();
});

test('panel: the 5 Claude Projects states, a blocked thread sits under « Attend ta réponse », « Résolus » folded',async()=>{
  const now=new Date().toISOString();
  const th=(title,o)=>({title,bot:'alice',status:'idle',updated_at:now,summary:title+' résumé',...o});
  const f=fixture();Object.assign(sdk.host,f.h);
  const pj=JSON.parse(f.files['project.json'].text);
  pj.threads={a:th('Fil attente',{review:'awaiting_input'}),b:th('Fil bloqué',{review:'blocked'}),c:th('Fil revue',{review:'ready_review'}),
    d:th('Fil actif',{status:'active'}),e:th('Fil inactif',{}),g:th('Fil résolu',{review:'resolved'})};
  f.files['project.json'].text=JSON.stringify(pj);
  const pc=mod.createProjects(sdk.host,f.ctx);
  const v=render(React.createElement(mod.ProjectsPage,{ctx:f.ctx,controller:pc}));
  fireEvent.click(await waitFor(()=>v.getByRole('button',{name:'Ouvrir Projet d’origine'})));
  await waitFor(()=>v.getByText('Fil inactif'));
  const sections=[...v.container.querySelectorAll('section[data-bucket]')].map(x=>x.getAttribute('data-bucket'));
  assert.deepEqual(sections,['waiting','review','running','done','closed']);
  assert.deepEqual(mod.LIST_GROUPS,['waiting','error','review','running','done','closed']);
  assert.match(v.getByTestId('project-digest').textContent,/Besoin de toi 3.*En cours 1.*Terminé 1/);
  const waiting=v.getByRole('region',{name:'Attend ta réponse'});
  assert.ok(within(waiting).getByText('Fil bloqué'));assert.ok(within(waiting).getByText('Fil attente'));
  assert.equal(v.queryByText('Fil résolu'),null,'resolved folded by default');
  fireEvent.click(v.getByTestId('closed-toggle'));
  await waitFor(()=>v.getByText('Fil résolu'));
  v.unmount();pc.dispose();
});

test('stuck threads: Clos/En erreur leave « Attend ta réponse », archive one or a whole section, restore, ask the coordinator to relaunch',async()=>{
  const now=new Date().toISOString();
  const th=(title,o)=>({title,bot:'alice',status:'idle',updated_at:now,summary:title+' résumé',...o});
  const f=fixture();Object.assign(sdk.host,f.h);
  const pj=JSON.parse(f.files['project.json'].text);
  pj.chantiers={'freefall-r1':'e1'};
  pj.threads={
    q:th('Fil question',{review:'awaiting_input'}),
    b:th('Fil bloqué',{review:'blocked'}),
    c1:th('Fil clos en erreur',{status:'error',review:'resolved'}),
    e1:th('Fil moteur refusé',{session_id:null,status:'error',harness:'claude-code',summary:'Moteur « claude-code » refusé pour ce fil (claude_account.unavailable). Rien n’a été lancé.',chantier:'freefall-r1'}),
    e2:th('Fil en erreur',{session_id:'s-e2',status:'error'}),
    r:th('Fil actif',{status:'active'})};
  f.files['project.json'].text=JSON.stringify(pj);
  const pc=mod.createProjects(sdk.host,f.ctx);
  const v=render(React.createElement(mod.ProjectsPage,{ctx:f.ctx,controller:pc}));
  fireEvent.click(await waitFor(()=>v.getByRole('button',{name:'Ouvrir Projet d’origine'})));
  await waitFor(()=>v.getByText('Fil moteur refusé'));
  const waiting=v.getByRole('region',{name:'Attend ta réponse'});
  assert.ok(within(waiting).getByText('Fil question'));
  assert.equal(within(waiting).queryByText('Fil moteur refusé'),null,'a failed thread is not « waiting on you »');
  assert.equal(within(waiting).queryByText('Fil clos en erreur'),null,'a resolved thread never sits in « waiting on you »');
  const failed=v.getByRole('region',{name:'En erreur'});
  assert.ok(within(failed).getByText('Fil moteur refusé'));assert.ok(within(failed).getByText('Fil en erreur'));
  // « Tout archiver » only on closed / failed / done sections, never on « waiting on you » (waiting + blocked).
  assert.ok(within(waiting).getByText('Fil bloqué'));
  assert.equal(within(waiting).queryByTestId('archive-all'),null,'no bulk archive on « Attend ta réponse »');
  assert.ok(within(failed).getByTestId('archive-all'));
  // The running thread offers no archive; a failed one offers relaunch, resolve, archive.
  const running=v.getByRole('region',{name:'En cours'});
  assert.equal(within(running).queryByTestId('row-actions'),null);
  const line=within(failed).getByText('Fil moteur refusé').closest('[data-testid="thread-line"]');
  assert.deepEqual([...line.querySelectorAll('[data-action]')].map(b=>b.getAttribute('data-action')),['retry','resolve','archive']);
  // Relaunch = a message to the coordinator in the main chat (same chantier, the failure reason), nothing hidden.
  fireEvent.click(line.querySelector('[data-action="retry"]'));
  await until(()=>(f.calls.some(c=>c[0]==='default'&&c[1]==='prompt.submit'&&/Relance le fil « Fil moteur refusé » \(chantier : freefall-r1\)/.test(c[2].text)&&/claude_account\.unavailable/.test(c[2].text))));
  // Archive a whole section: kept in project.json (flag + resolved), sessions untouched, shown folded under « Archivés ».
  const deletes=f.calls.filter(c=>/delete/i.test(c[1])).length;
  const sec=b=>v.container.querySelector('section[data-bucket="'+b+'"]');
  fireEvent.click(within(failed).getByTestId('archive-all'));
  await until(()=>!sec('error'));
  const saved=JSON.parse(f.files['project.json'].text).threads;
  assert.ok(saved.e1.archived&&saved.e2.archived);assert.equal(saved.e1.review,'resolved');assert.equal(saved.e2.session_id,'s-e2');
  assert.equal(f.calls.filter(c=>/delete/i.test(c[1])).length,deletes,'no Hermes session is deleted');
  await until(()=>sec('archived'));
  assert.equal(sec('archived').getAttribute('aria-label'),'Archivés');
  assert.doesNotMatch(sec('archived').textContent,/Fil en erreur/,'archived folded by default');
  fireEvent.click(v.getByTestId('archived-toggle'));
  await until(()=>/Fil en erreur/.test(sec('archived')?.textContent||''));
  // Restore: back under « Résolus », where it can be reopened.
  const aline=[...sec('archived').querySelectorAll('[data-testid="thread-line"]')].find(x=>/Fil en erreur/.test(x.textContent));
  fireEvent.click(aline.querySelector('[data-action="restore"]'));
  await until(()=>!JSON.parse(f.files['project.json'].text).threads.e2.archived);
  assert.equal(mod.threadBucket(JSON.parse(f.files['project.json'].text).threads.e2),'closed');
  // A single running thread cannot be archived.
  await assert.rejects(()=>pc.archiveThreads(['r'],true),/arrête-le/);
  // Archived threads leave the coordinator's overview and the gallery counts.
  assert.doesNotMatch(mod.threadsOverview({a:{session_id:'x',title:'Caché',bot:'alice',status:'error',archived:'2026-01-01'}},''),/Caché/);
  assert.deepEqual(mod.projectThreadStats({threads:[{status:'error',archived:'x'},{status:'error'}]}).total,1);
  v.unmount();pc.dispose();
});

test('sanitizeViews keeps valid named views, drops unknown states, trims and caps',()=>{
  const out=mod.sanitizeViews([
    {name:'  À voir ',buckets:['review','inexistant','Bloqués']},   // 'Bloqués' = libellé ≤ 0.6.2, migré
    {name:''},{bad:1},{name:'x'.repeat(80),buckets:'nope'}
  ]);
  assert.equal(out.length,2);
  assert.equal(out[0].name,'À voir');assert.deepEqual(out[0].buckets,['review','blocked']);
  assert.ok(/^view-[a-z0-9]+$/.test(out[0].id));
  assert.equal(out[1].name.length,40);assert.deepEqual(out[1].buckets,[]);
  assert.deepEqual(mod.sanitizeViews('nope'),[]);
  assert.equal(mod.sanitizeViews(Array.from({length:20},(_,i)=>({name:'v'+i}))).length,12);
});

test('custom views persist in project.json and survive a reopen (no gateway call)',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const p=mod.createProjects(sdk.host,f.ctx,()=>'k');await p.load();
  const before=f.calls.filter(c=>c[0]!=='rest').length;
  const saved=await p.saveViews([{name:'Urgents',buckets:['waiting','blocked']},{name:'Tout'}]);
  assert.equal(saved.length,2);assert.equal(p.state.project.views[0].name,'Urgents');
  assert.equal(f.calls.filter(c=>c[0]!=='rest').length,before,'saveViews ne touche pas le gateway');
  p.dispose();
  const reopened=mod.createProjects(sdk.host,f.ctx);await reopened.load();
  assert.equal(reopened.state.project.views.length,2);
  assert.equal(reopened.state.project.views[0].name,'Urgents');
  assert.deepEqual(reopened.state.project.views[0].buckets,['waiting','blocked']);
  assert.deepEqual(reopened.state.project.views[1].buckets,[]);
  reopened.dispose();
});

test('the panel « + » adds a view (not a thread) and there is no manual thread creation',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const v=render(React.createElement(mod.ProjectsPage,{ctx:f.ctx}));
  await waitFor(()=>v.getByRole('button',{name:'Ouvrir Projet d’origine'}));
  fireEvent.click(v.getByRole('button',{name:'Ouvrir Projet d’origine'}));
  await waitFor(()=>v.getByRole('button',{name:'Ajouter une vue'}));
  assert.equal(v.queryByRole('button',{name:'Nouveau fil'}),null,'aucune création de fil manuelle');
  fireEvent.click(v.getByRole('button',{name:'Ajouter une vue'}));
  const dlg=await waitFor(()=>v.getByRole('dialog',{name:'Ajouter une vue'}));
  assert.match(dlg.textContent,/Tâches planifiées/);assert.doesNotMatch(dlg.textContent,/Bientôt/);
  fireEvent.change(within(dlg).getByRole('textbox',{name:'Nom de la vue'}),{target:{value:'Prêts pour revue'}});
  fireEvent.click(within(dlg).getByRole('checkbox',{name:'Prêts pour revue'}));
  fireEvent.click(within(dlg).getByRole('button',{name:'Créer la vue'}));
  await waitFor(()=>assert.equal(JSON.parse(f.files['project.json'].text).views.length,1));
  const saved=JSON.parse(f.files['project.json'].text).views[0];
  assert.equal(saved.name,'Prêts pour revue');assert.deepEqual(saved.buckets,['review']);
  await waitFor(()=>v.getByRole('tab',{name:'Prêts pour revue'}));   // la vue apparaît comme onglet
  v.unmount();
});

test('outside folder refused',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const p=mod.createProjects(sdk.host,f.ctx);await p.load();
  const r=await p.probeOutside();assert.equal(r.refused,true);assert.equal(r.status,403);p.dispose();
});
test('Réglages tab renders and saves the roster',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const v=render(React.createElement(mod.ProjectsPage,{ctx:f.ctx}));
  await waitFor(()=>v.getByRole('button',{name:'Ouvrir Projet d’origine'}));
  // honest, inactive new-project affordance on the gallery
  assert.equal(v.queryByRole('button',{name:'Nouveau projet',exact:false}),null);
  fireEvent.click(v.getByRole('button',{name:'Ouvrir Projet d’origine'}));
  await waitFor(()=>v.getByRole('button',{name:'Réglages du projet'}));
  fireEvent.click(v.getByRole('button',{name:'Réglages du projet'}));
  // Les réglages s'ouvrent dans une modale (pop-up à la Claude Code), pas dans le panneau latéral.
  const dialog=await waitFor(()=>v.getByRole('dialog',{name:'Réglages du projet'}));
  assert.equal(within(dialog).queryByRole('tab',{name:'Agents & modèles'}),null,'agents live in the engine section');
  fireEvent.click(within(dialog).getByRole('tab',{name:'Moteur et agents'}));
  const def=await waitFor(()=>within(dialog).getByRole('combobox',{name:'Bot par défaut'}));
  assert.equal(def.value,'alice');
  assert.ok(within(dialog).getByRole('checkbox',{name:'Alice'}).checked);
  fireEvent.click(within(dialog).getByRole('checkbox',{name:'Bob'}));// drop Bob
  fireEvent.click(within(dialog).getByRole('button',{name:'Enregistrer les agents'}));
  await waitFor(()=>assert.deepEqual(JSON.parse(f.files['project.json'].text).bots,['alice']));
  // Fermeture par le bouton : la modale disparaît.
  fireEvent.click(v.getByRole('button',{name:'Fermer les réglages'}));
  await waitFor(()=>assert.equal(v.queryByRole('dialog',{name:'Réglages du projet'}),null));
  v.unmount();
});

test('external engine: allowed agents and the Hermes thread model are hidden (no effect), the coordinator stays settable',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const pj=JSON.parse(f.files['project.json'].text);pj.defaults={harness:'claude-code'};pj.bots=['alice','bob'];
  f.files['project.json'].text=JSON.stringify(pj);
  const v=render(React.createElement(mod.ProjectsPage,{ctx:f.ctx}));
  fireEvent.click(await waitFor(()=>v.getByRole('button',{name:'Ouvrir Projet d’origine'})));
  fireEvent.click(await waitFor(()=>v.getByRole('button',{name:'Réglages du projet'})));
  const dialog=await waitFor(()=>v.getByRole('dialog',{name:'Réglages du projet'}));
  fireEvent.click(within(dialog).getByRole('tab',{name:'Moteur et agents'}));
  const note=await waitFor(()=>within(dialog).getByTestId('agents-external'));
  assert.match(note.textContent,/Claude Code/);
  assert.equal(within(dialog).queryByRole('checkbox',{name:'Alice'}),null);
  assert.equal(within(dialog).queryByRole('combobox',{name:'Bot par défaut'}),null);
  assert.ok(within(dialog).getByRole('combobox',{name:mod.t('coord.botAria')}),'coordinator still chosen');
  assert.deepEqual(JSON.parse(f.files['project.json'].text).bots,['alice','bob'],'kept for a switch back');
  v.unmount();
});

test('Context: drag-and-drop de fichiers ajoute leur texte aux instructions',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const v=render(React.createElement(mod.ProjectsPage,{ctx:f.ctx}));
  await waitFor(()=>v.getByRole('button',{name:'Ouvrir Projet d’origine'}));
  fireEvent.click(v.getByRole('button',{name:'Ouvrir Projet d’origine'}));
  fireEvent.click(await waitFor(()=>v.getByRole('tab',{name:'Context'})));
  const section=await waitFor(()=>v.getByRole('region',{name:'Instructions du projet'}));
  const file=new dom.window.File(['LIGNE-DEPOSEE'],'notes.md',{type:'text/plain'});
  fireEvent.drop(section,{dataTransfer:{files:[file],types:['Files']}});
  const box=v.getByRole('textbox',{name:'CONTEXT.md'});
  await waitFor(()=>assert.match(box.value,/\[Fichier déposé : notes\.md\][\s\S]*LIGNE-DEPOSEE/));
  // Rien n'est enregistré tant que la personne ne clique pas Enregistrer.
  assert.doesNotMatch(f.files['CONTEXT.md'].text,/LIGNE-DEPOSEE/);
  fireEvent.click(within(section).getByRole('button',{name:'Enregistrer'}));
  await waitFor(()=>assert.match(f.files['CONTEXT.md'].text,/LIGNE-DEPOSEE/));
  v.unmount();
});

test('Panneau redimensionnable par une poignée (plus de curseur « bouton bleu »)',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const v=render(React.createElement(mod.ProjectsPage,{ctx:f.ctx}));
  await waitFor(()=>v.getByRole('button',{name:'Ouvrir Projet d’origine'}));
  fireEvent.click(v.getByRole('button',{name:'Ouvrir Projet d’origine'}));
  const sep=await waitFor(()=>v.getByRole('separator',{name:'Redimensionner le panneau'}));
  assert.equal(v.queryByRole('slider',{name:'Largeur du panneau'}),null,'ancien curseur retiré');
  // Repli clavier accessible : la flèche gauche élargit le panneau.
  const aside=v.getByRole('complementary',{name:'Threads · Context'});
  const before=parseInt(aside.style.width,10);
  fireEvent.keyDown(sep,{key:'ArrowLeft'});
  await waitFor(()=>assert.ok(parseInt(v.getByRole('complementary',{name:'Threads · Context'}).style.width,10)>before));
  v.unmount();
});
test('settings: bot roster + default persist, coordinator/empty rejected',async()=>{
  const f=fixture({hidden_bots:['dana']});Object.assign(sdk.host,f.h);
  const p=mod.createProjects(sdk.host,f.ctx);await p.load();
  assert.deepEqual(p.state.routableBots,['alice','bob']);
  await p.saveSettings(['alice'],'alice');
  const proj=JSON.parse(f.files['project.json'].text);
  assert.deepEqual(proj.bots,['alice']);assert.equal(proj.default_bot,'alice');
  assert.deepEqual(p.state.availableBots,['alice']);
  // coordinator and hidden profiles (settings.json) are dropped; invalid default falls back to first allowed
  await p.saveSettings(['default','bob','dana'],'default');
  const p2=JSON.parse(f.files['project.json'].text);
  assert.deepEqual(p2.bots,['bob']);assert.equal(p2.default_bot,'bob');
  await assert.rejects(()=>p.saveSettings([],'alice'),/Au moins un bot/);
  p.dispose();
});

test('create a second project, isolate context, and reopen the same Coordinateur and Alice sessions', async () => {
  const f = fixture();
  const root = '/acceptance/projects', legacyRoot = '/srv/hermes-projects/test';
  const projects = {test: f.files};
  const snapshots = new Map();
  let next = 0, stamp = 0;
  const state = sdk.host.state;
  const h = {...f.h, state,
    profileRoutes: async () => (await f.h.profileRoutes()).concat({connectionId:'local',profile:'carol',targetProfile:'carol',mode:'local'}),
    requestProfile: async (route, method, params) => {
      if (method === 'session.create') {
        const id = 'durable-' + (++next);
        snapshots.set(id, {session_id:'runtime-' + next, stored_session_id:id, messages:[], info:{profile_name:route.targetProfile, cwd:params.cwd}});
        return snapshots.get(id);
      }
      if (method === 'session.resume') return snapshots.get(params.session_id);
      throw Error('Unexpected ' + method);
    }
  };
  const ctx = {...f.ctx, rest: async (path, o) => {
    if (path === '/status') return {plugin:'hermes-projects',multiproject:true,root,legacy_root:legacyRoot};
    if (path === '/projects' && o?.method === 'POST') {
      const {id,name} = o.body;
      if (projects[id]) throw Object.assign(Error('duplicate'),{status:409});
      projects[id] = {'project.json':{text:JSON.stringify({id,name,main:null,threads:{},bots:['alice'],default_bot:'alice'}),sha256:'seed'},
        'CONTEXT.md':{text:'# '+name,sha256:'seed'}};
      return {project:id};
    }
    if (path === '/projects') return {projects:Object.entries(projects).map(([id,files])=>({id,name:id==='test'?'Projet d’origine':JSON.parse(files['project.json'].text).name}))};
    const [,,id,,file] = path.split('/');
    if (!projects[id]) throw Error('missing project');
    if (!file) return {project:id,files:structuredClone(projects[id])};
    assert.equal(o.body.expected_sha256,projects[id][file].sha256);
    return projects[id][file] = {text:o.body.text,sha256:String(++stamp)};
  }};
  Object.assign(sdk.host,h);
  const view = render(React.createElement(mod.ProjectsPage,{ctx}));
  await waitFor(()=>view.getByRole('button',{name:'Nouveau projet'}));
  fireEvent.click(view.getByRole('button',{name:'Nouveau projet'}));
  fireEvent.change(view.getByTestId('new-project-bot-mode'),{target:{value:'full'}});
  fireEvent.change(view.getByRole('textbox',{name:'Nom du projet'}),{target:{value:'Application Lapin'}});
  fireEvent.click(view.getByRole('button',{name:'Créer'}));
  await waitFor(()=>assert.equal(JSON.parse(projects['application-lapin']['project.json'].text).main?.session_id,'durable-1'));
  assert.ok(view.getByRole('region',{name:'Coordinateur'}));
  view.unmount();
  const entry = {id:'application-lapin',name:'Application Lapin'};
  const p = mod.createProjects(h,ctx,()=> 'threadkey-123',entry);
  await p.load(); await p.openMain(); await p.saveContext('Contexte Lapin seulement');
  const key = await p.newThread('alice','Prototype','',[]);
  const threadId = p.record(key).session_id;
  p.dispose();
  const resumed = mod.createProjects(h,ctx,undefined,entry);
  await resumed.load(); await resumed.openMain(); await resumed.openThread(key);
  assert.equal(resumed.record('main').session_id,'durable-1');
  assert.equal(resumed.record(key).session_id,threadId);
  assert.equal(snapshots.get(threadId).info.profile_name,'alice');
  assert.equal(snapshots.get(threadId).info.cwd,root+'/application-lapin');
  assert.equal(resumed.state.files['CONTEXT.md'].text,'Contexte Lapin seulement');
  assert.equal(f.files['CONTEXT.md'].text,'# Fixture\n');
  assert.equal(next,2);
  await assert.rejects(()=>mod.createProject(ctx,'Application Lapin', '', '', 'full'),{status:409});
  resumed.dispose();
});

test('result badges do not claim a decision is required and status survives reopening', async () => {
  const f = fixture(); Object.assign(sdk.host, f.h);
  const p = mod.createProjects(sdk.host, f.ctx, ()=>'threadkey-456');
  await p.load();
  const key = await p.newThread('alice','Vérifier le modèle','',[]);
  await p.setReview(key,'awaiting_input');
  assert.equal(mod.threadBucket(p.record(key)), 'waiting');
  p.dispose();
  const fresh = mod.createProjects(sdk.host,f.ctx);
  await fresh.load(); await fresh.openThread(key);
  assert.equal(mod.threadBucket(fresh.record(key)), 'waiting');
  await fresh.setReview(key,'ready_review');
  assert.equal(mod.threadBucket(fresh.record(key)), 'review');
  await fresh.setReview(key,'resolved');
  assert.equal(mod.threadBucket(fresh.record(key)), 'closed');
  assert.equal(mod.threadBucket({status:'idle',unread:true}),'done');
  assert.equal(mod.threadBucket({status:'error',review:'resolved'}),'closed','a resolution wins over a stale error');
  assert.deepEqual(mod.splitPrompt('[OUT-OF-BAND USER MESSAGE — annotation]\nPour Dana\n[/OUT-OF-BAND USER MESSAGE]'),{body:'Pour Dana',context:false,files:[],via:''});
  fresh.dispose();
});

test('per-project settings persist, survive reopen, and new threads use the project model without touching existing threads', async () => {
  const root = '/acceptance/projects', legacyRoot = '/srv/hermes-projects/test';
  const projects = {test:{'project.json':{text:JSON.stringify({id:'test'}),sha256:'t0'},'CONTEXT.md':{text:'# m',sha256:'t1'}}};
  const snaps = new Map(); const created = []; let n = 0, stamp = 0;
  const routes = ['default','alice','bob','carol'].map(p=>({connectionId:'local',profile:p,targetProfile:p,mode:'local',primary:true}));
  const h = {state: sdk.host.state, profileRoutes: async()=>routes, retainProfile: async()=>()=>{}, openSession: async()=>{},
    requestProfile: async(route,method,params)=>{
      if(method==='session.create'){const id='dur-'+(++n); created.push({id,model:params.model,provider:params.provider,cwd:params.cwd,profile:route.targetProfile});
        snaps.set(id,{session_id:'rt-'+n,stored_session_id:id,messages:[],info:{profile_name:route.targetProfile,cwd:params.cwd,model:params.model}}); return snaps.get(id);}
      if(method==='session.resume') return snaps.get(params.session_id);
      throw Error('unexpected '+method);}};
  const ctx = {onEvent:()=>()=>{}, storage:{get:(k,d)=>d,set(){}},
    files:{folders:async()=>[],list:async()=>({ok:true,entries:[]}),readText:async()=>({ok:true,text:''})},
    rest: async(path,o)=>{
      if(path==='/status') return {plugin:'hermes-projects',multiproject:true,root,legacy_root:legacyRoot};
      if(path==='/projects'&&o?.method==='POST'){const {id,name}=o.body; if(projects[id]) throw Object.assign(Error('dup'),{status:409});
        projects[id]={'project.json':{text:JSON.stringify({id,name,main:null,threads:{},bots:['alice','bob'],default_bot:'alice',coordinator:'carol'}),sha256:'seed'},'CONTEXT.md':{text:'# '+name,sha256:'seed'}}; return {project:id};}
      if(path==='/projects') return {projects:Object.entries(projects).map(([id,fl])=>({id,name:id==='test'?'Projet d’origine':JSON.parse(fl['project.json'].text).name,coordinator:id==='test'?'default':'carol'}))};
      const [,,id,,file]=path.split('/');
      if(!projects[id]) throw Error('missing');
      if(!file) return {project:id,files:structuredClone(projects[id])};
      assert.equal(o.body.expected_sha256, projects[id][file].sha256);
      return projects[id][file]={text:o.body.text,sha256:String(++stamp)};}};
  const seq = pfx => { let i=0; return ()=> pfx+String(++i).padStart(8,'0'); };
  // Project A: general + models, then a thread that must carry thread_model
  await mod.createProject(ctx,'Application Lapin', '', '', 'full');
  const A = mod.createProjects(h,ctx,seq('ka-'),{id:'application-lapin',name:'Application Lapin'});
  await A.load();
  await A.saveGeneral({name:'Lapin Pro',icon:'🐰',goal:'Livrer le proto'});
  await A.saveModels({coordinator_model:'coord-opus',thread_model:'thread-sonnet'});
  await A.openMain();
  assert.equal(created.find(c=>c.profile==='default').model,'coord-opus','coordinateur (agent default) prend coordinator_model');
  const ka = await A.newThread('alice','Proto','',[]);
  assert.equal(created.find(c=>c.profile==='alice').model,'thread-sonnet','nouveau fil prend thread_model du projet');
  const aThreadId = A.record(ka).session_id, createsBefore = created.length;
  await A.saveModels({coordinator_model:'coord-opus',thread_model:'thread-haiku'}); // change the default afterwards
  assert.equal(A.record(ka).session_id, aThreadId, 'le fil existant garde sa session');
  assert.equal(created.length, createsBefore, 'changer le défaut ne recrée aucun fil');
  A.dispose();
  // Project B: its own, different model
  await mod.createProject(ctx,'Atelier Nord', '', '', 'full');
  const B = mod.createProjects(h,ctx,seq('kb-'),{id:'atelier-nord',name:'Atelier Nord'});
  await B.load();
  await B.saveModels({coordinator_model:'',thread_model:'thread-llama',thread_provider:'local-llm'});
  await B.openMain();
  await B.newThread('alice','Tache','',[]);
  const bThread = created.filter(c=>c.profile==='alice').pop();
  assert.equal(bThread.model,'thread-llama','projet B prend son propre modèle');
  assert.equal(bThread.provider,'local-llm','le fournisseur du projet accompagne le modèle (modèle local résolu)');
  B.dispose();
  // Reopen both: settings persisted and distinct between projects
  const A2 = mod.createProjects(h,ctx,undefined,{id:'application-lapin',name:'Lapin Pro'}); await A2.load();
  assert.equal(A2.state.project.icon,'🐰'); assert.equal(A2.state.project.goal,'Livrer le proto');
  assert.equal(A2.state.project.name,'Lapin Pro'); assert.equal(A2.state.project.thread_model,'thread-haiku');
  const B2 = mod.createProjects(h,ctx,undefined,{id:'atelier-nord',name:'Atelier Nord'}); await B2.load();
  assert.equal(B2.state.project.thread_model,'thread-llama'); assert.equal(B2.state.project.thread_provider,'local-llm'); assert.equal(B2.state.project.icon,'');
  assert.notEqual(A2.state.project.thread_model,B2.state.project.thread_model,'deux projets gardent des réglages distincts');
  A2.dispose(); B2.dispose();
});

test('a GitHub repo attaches to the project: persists, validates, detaches, and reaches the coordinator context', async () => {
  const f=fixture();Object.assign(sdk.host,f.h);
  let n=0;const p=mod.createProjects(sdk.host,f.ctx,()=>'repokey-'+(++n));
  await p.load();
  assert.equal(p.state.project.repo_url,'');assert.equal(p.state.project.repo_branch,'');
  // invalid URL rejected, nothing persisted
  await assert.rejects(()=>p.saveRepo({repo_url:'pas une url',repo_branch:'main'}),/URL de dépôt invalide/);
  assert.equal(JSON.parse(f.files['project.json'].text).repo_url ?? '','');
  // valid attach persists url + branch
  await p.saveRepo({repo_url:'https://github.com/matprovo/project-threads',repo_branch:'main'});
  let pj=JSON.parse(f.files['project.json'].text);
  assert.equal(pj.repo_url,'https://github.com/matprovo/project-threads');assert.equal(pj.repo_branch,'main');
  // invalid branch rejected while a repo URL is set
  await assert.rejects(()=>p.saveRepo({repo_url:'https://github.com/matprovo/project-threads',repo_branch:'mauvaise branche'}),/branche invalide/);
  // the attached repo reaches the coordinator context (prefixed to the first message)
  await p.openMain();await p.send('main','Salut');
  const firstMsg=f.sessions[p.record('main').session_id].messages[0].content;
  assert.match(firstMsg,/github\.com\/matprovo\/project-threads/);assert.match(firstMsg,/branche main/);
  p.dispose();
  // reopen: persisted
  const p2=mod.createProjects(sdk.host,f.ctx,()=>'repo2-'+(++n));await p2.load();
  assert.equal(p2.state.project.repo_url,'https://github.com/matprovo/project-threads');
  assert.equal(p2.state.project.repo_branch,'main');
  // detach: empty URL clears both (branch forced empty too)
  await p2.saveRepo({repo_url:'',repo_branch:'main'});
  pj=JSON.parse(f.files['project.json'].text);assert.equal(pj.repo_url,'');assert.equal(pj.repo_branch,'');
  // SCP form accepted
  await p2.saveRepo({repo_url:'git@github.com:matprovo/project-threads.git',repo_branch:''});
  assert.equal(JSON.parse(f.files['project.json'].text).repo_url,'git@github.com:matprovo/project-threads.git');
  p2.dispose();
});

test('switching a thread model natively keeps the same session_id and history, incl. the expensive-model confirm', async () => {
  const f = fixture();
  const sessions = {}; let n = 0; const calls = [];
  const snap = (s, omit) => { const x = sessions[s]; return {session_id:x.rt, stored_session_id:s, running:false, execution_generation:1,
    messages: omit ? undefined : x.messages, messages_omitted: !!omit, info:{profile_name:x.profile, cwd:'/srv/hermes-projects/test', title:x.title, model:x.model}}; };
  const h = {...f.h,
    requestProfile: async (r, m, p) => { calls.push([m, p]);
      if (m === 'session.create') { const s='stored-'+(++n); sessions[s]={rt:'rt-'+n, profile:r.targetProfile, messages:[{role:'user',content:'bonjour'}], title:p.title, model:'base-model'}; return snap(s); }
      if (m === 'session.resume') return snap(p.session_id, p.omit_messages);
      if (m === 'config.set' && p.key === 'model') {
        // Le cœur réel attend la chaîne du composer `<model> --provider <id>` (pickerModelMutation) ;
        // un pick sans --provider est refusé. On reproduit ce parsing pour garder le test honnête.
        const [model, ...flags] = String(p.value ?? '').trim().split(/\s+/);
        assert.ok(model && !model.startsWith('-') && flags[0] === '--provider' && flags[1], 'value doit être « <model> --provider <id> »');
        const s = Object.keys(sessions).find(k => sessions[k].rt === p.session_id);
        if (model === 'cher-modele' && !p.confirm_expensive_model) return {confirm_required:true, confirm_message:'Modèle coûteux.'};
        sessions[s].model = model; return {ok:true, session_id:p.session_id, execution_generation:1};
      }
      if (m === 'config.set' && p.key === 'reasoning') { const s = Object.keys(sessions).find(k => sessions[k].rt === p.session_id); sessions[s].effort = p.value; return {ok:true, value:p.value}; }
      throw Error('unexpected '+m);
    }
  };
  Object.assign(sdk.host, h);
  const p = mod.createProjects(sdk.host, f.ctx, ()=>'threadkey-switch');
  await p.load();
  const key = await p.newThread('alice','Cuisine','',[]);
  const before = p.record(key).session_id, rtBefore = p.state.views[key].runtime, msgsBefore = p.state.views[key].messages.length;

  const r1 = await p.switchModel(key, {model:'autre-modele', provider:'local-llm'});
  assert.equal(r1.ok, true); assert.equal(r1.model, 'autre-modele');
  assert.equal(p.record(key).session_id, before);                 // même identifiant durable
  assert.equal(p.state.views[key].runtime, rtBefore);             // même session runtime
  assert.equal(p.state.views[key].model, 'autre-modele');
  assert.equal(p.state.views[key].messages.length, msgsBefore);   // historique conservé
  const cs = calls.find(c => c[0]==='config.set' && c[1].key==='model');
  assert.equal(cs[1].session_id, rtBefore);
  assert.equal(cs[1].value, 'autre-modele --provider local-llm');   // forme chaîne attendue par le cœur

  // garde « modèle coûteux » : refus d'abord, resend confirmé ensuite, toujours le même fil
  const g1 = await p.switchModel(key, {model:'cher-modele', provider:'local-llm'});
  assert.equal(g1.confirm_required, true);
  assert.equal(p.state.views[key].model, 'autre-modele');         // rien appliqué sans accord
  const g2 = await p.switchModel(key, {model:'cher-modele', provider:'local-llm', confirm_expensive_model:true});
  assert.equal(g2.ok, true); assert.equal(p.record(key).session_id, before);
  assert.equal(p.state.views[key].model, 'cher-modele');

  await p.setThreadEffort(key, 'high');                           // sous-menu du sélecteur, même voie
  assert.equal(sessions[before].effort, 'high');
  assert.equal(p.record(key).session_id, before);
  p.dispose();
});

test('the coordinator (Coordinateur) switches its own model live without recreating the session', async () => {
  const f = fixture();
  const sessions = {}; let n = 0;
  const snap = (s, omit) => { const x = sessions[s]; return {session_id:x.rt, stored_session_id:s, running:false, execution_generation:1,
    messages: omit ? undefined : x.messages, messages_omitted: !!omit, info:{profile_name:x.profile, cwd:'/srv/hermes-projects/test', title:x.title, model:x.model}}; };
  const h = {...f.h,
    requestProfile: async (r, m, p) => {
      if (m === 'session.create') { const s='stored-'+(++n); sessions[s]={rt:'rt-'+n, profile:r.targetProfile, messages:[{role:'user',content:'bonjour'}], title:p.title, model:'base-model'}; return snap(s); }
      if (m === 'session.resume') return snap(p.session_id, p.omit_messages);
      if (m === 'config.set' && p.key === 'model') {
        const [model, ...flags] = String(p.value ?? '').trim().split(/\s+/);
        assert.ok(model && flags[0] === '--provider' && flags[1], 'value doit être « <model> --provider <id> »');
        const s = Object.keys(sessions).find(k => sessions[k].rt === p.session_id);
        sessions[s].model = model; return {ok:true, session_id:p.session_id, execution_generation:1};
      }
      throw Error('unexpected '+m);
    }
  };
  Object.assign(sdk.host, h);
  const p = mod.createProjects(sdk.host, f.ctx, ()=>'threadkey-main');
  await p.load();
  await p.openMain();
  const before = p.record('main').session_id, rtBefore = p.state.views.main.runtime, msgsBefore = p.state.views.main.messages.length;

  const r = await p.switchModel('main', {model:'modele-coordinateur', provider:'local-llm'});
  assert.equal(r.ok, true);
  assert.equal(p.record('main').session_id, before);          // Coordinateur garde son identifiant durable
  assert.equal(p.state.views.main.runtime, rtBefore);          // même session runtime
  assert.equal(p.state.views.main.model, 'modele-coordinateur');
  assert.equal(p.state.views.main.messages.length, msgsBefore);// historique conservé
  p.dispose();
});

test('the coordinator bot is configurable on a non-pilot project and routes to a real gateway bot; the pilot stays locked', async () => {
  // Pilote : le coordinateur reste `default` (Projet d’origine intact), impossible à changer.
  const fp = fixture(); Object.assign(sdk.host, fp.h);
  const pilot = mod.createProjects(sdk.host, fp.ctx, ()=>'k');
  await pilot.load();
  assert.equal(pilot.coordinatorBot(), 'default');
  await assert.rejects(() => pilot.setCoordinatorBot('alice'), /pilote/);
  assert.equal(pilot.coordinatorBot(), 'default');
  pilot.dispose();

  // Non-pilote sur une connexion où `default` n'est PAS routé (seuls alice/bob existent, comme le
  // pont distant) : openMain doit guider vers Réglages, puis choisir un bot routable débloque.
  const f = fixture();
  const projects = {projx: {'project.json':{text:JSON.stringify({id:'projx',name:'Projet X',main:null,threads:{},bots:['alice','bob'],default_bot:'alice'}),sha256:'seed'},'CONTEXT.md':{text:'# X',sha256:'seed'}}};
  let stamp = 0, next = 0; const snaps = new Map();
  const routes = ['alice','bob'].map(pr=>({connectionId:'local',profile:pr,targetProfile:pr,mode:'local'}));  // PAS de `default`
  const h = {...f.h, state: sdk.host.state,
    profileRoutes: async () => routes,
    requestProfile: async (route, method, params) => {
      if (method === 'session.create') { const id='dur-'+(++next); snaps.set(id,{session_id:'rt-'+next, stored_session_id:id, messages:[], info:{profile_name:route.targetProfile, cwd:params.cwd}}); return snaps.get(id); }
      if (method === 'session.resume') return snaps.get(params.session_id);
      throw Error('unexpected '+method);
    }};
  const ctx = {...f.ctx, rest: async (path, o) => {
    if (path === '/status') return {plugin:'hermes-projects',version:'9.9.9',multiproject:true,root:'/acc',legacy_root:'/srv/hermes-projects/test'};
    const [,,id,,file] = path.split('/');
    if (!projects[id]) throw Error('missing');
    if (!file) return {project:id, files:structuredClone(projects[id])};
    assert.equal(o.body.expected_sha256, projects[id][file].sha256);
    return projects[id][file] = {text:o.body.text, sha256:String(++stamp)};
  }};
  Object.assign(sdk.host, h);
  const p = mod.createProjects(h, ctx, ()=>'k2', {id:'projx', name:'Projet X'});
  await p.load();
  assert.equal(p.state.project.version, '9.9.9');                    // version = celle rapportée par /status (source unique plugin.yaml)
  assert.equal(JSON.parse(projects['projx']['project.json'].text).version, '9.9.9');
  assert.deepEqual(p.state.coordinatorChoices, ['alice','bob']);   // `default` absent de cette connexion
  assert.equal(p.coordinatorBot(), 'default');
  // Plus de cul-de-sac : le coordinateur bascule tout seul sur un bot joignable (le premier, sans
  // défaut dans settings.json), le choix est enregistré et une vraie session s'ouvre dessus.
  let v = await p.openMain();
  assert.equal(p.coordinatorBot(), 'alice');
  assert.match(p.state.coordNotice, /joignable.*Alice/);
  assert.equal(p.state.mainError, '');
  assert.equal(JSON.parse(projects['projx']['project.json'].text).coordinator_bot, 'alice');
  assert.ok(!p.state.project.bots.includes('alice'), 'le coordinateur n’est plus un bot délégué');
  assert.equal(p.record('main').bot, 'alice');
  assert.equal(snaps.get(p.record('main').session_id).info.profile_name, 'alice');

  await p.setCoordinatorBot('bob');                                 // choix manuel toujours possible
  assert.equal(p.coordinatorBot(), 'bob');
  v = await p.openMain();                                            // s’ouvre sur une vraie session bob
  assert.equal(p.record('main').bot, 'bob');
  assert.equal(snaps.get(p.record('main').session_id).info.profile_name, 'bob');
  assert.ok(v.runtime);
  p.dispose();
});

test('a project opens from a non-main active profile; sessions stay addressed to the project bots', async () => {
  // Bug : « il faut être sur le profil principal pour ouvrir un projet ». Le profil actif ne doit
  // choisir ni le coordinateur ni les fils (routes explicites) ; il ne sert qu'à ctx.rest.
  const f = fixture(); Object.assign(sdk.host, f.h);
  const before = sdk.host.state.profile.get();
  sdk.host.state.profile.set('bob');                                  // profil actif ≠ principal
  try {
    const p = mod.createProjects(sdk.host, f.ctx, ()=>'kprofile-'+Math.random().toString(36).slice(2,10));
    await p.load();
    assert.equal(p.state.phase, 'ready');
    const v = await p.openMain();
    assert.ok(v.runtime);
    assert.equal(p.record('main').bot, 'default');                    // pilote : toujours le principal
    assert.equal(f.sessions[p.record('main').session_id].profile, 'default', 'session coordinateur créée sur coordinator_bot, pas sur le profil actif');
    const key = await p.newThread('alice', 'Fil', 'Fais X', []);
    assert.equal(f.sessions[p.record(key).session_id].profile, 'alice');
    // Changer de profil pendant la vue : erreur claire (la page rouvre le projet), jamais une écriture
    // project.json sur un autre backend.
    sdk.host.state.profile.set('alice');
    await assert.rejects(() => p.saveViews([]), /profil Hermes actif a changé/);
    p.dispose();

    // Backend du plugin absent pour ce profil : message actionnable qui nomme le profil.
    const ctx = {...f.ctx, rest: async () => { const e = Error('404 Not Found'); e.status = 404; throw e; }};
    const q = mod.createProjects(sdk.host, ctx, ()=>'kprof2');
    await assert.rejects(() => q.load(), /profil actif \(Alice\).*Réglages → Plugins/);
    await assert.rejects(() => mod.projectsCatalog(ctx), /profil actif \(Alice\)/);
  } finally { sdk.host.state.profile.set(before); }
});

test('top controls are no-drag and the header reserves the native window-control area', async () => {
  // Point 1 + 5 (clic) : les contrôles du haut tombaient sous les boutons natifs de la fenêtre et
  // dans sa zone de glissement, qui avale les clics. On vérifie le marqueur « no-drag » et la réserve.
  const f = fixture(); Object.assign(sdk.host, f.h);
  const v = render(React.createElement(mod.ProjectsPage, {ctx: f.ctx}));
  await waitFor(() => v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  fireEvent.click(v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  await waitFor(() => v.getByRole('button', {name: 'Réglages du projet'}));
  // La barre d'en-tête réserve à droite la place des boutons natifs (fermer, etc.).
  assert.equal(v.getByTestId('project-header').style.paddingRight, '148px');
  // Les fils ne se créent plus à la main (Custom View) : le « + » du panneau ajoute une VUE.
  // Ce bouton, pris dans la barre de titre, est désormais marqué no-drag pour rester cliquable.
  assert.ok(v.getAllByRole('button', {name: 'Ajouter une vue'}).some(b => b.getAttribute('data-app-region') === 'no-drag'));
  v.unmount();
  // Le sélecteur de coordinateur (coin supérieur droit) porte le même marqueur.
  const p = {isPilot: false, state: {project: {coordinator_bot: 'alice'}, coordinatorChoices: ['alice', 'bob'], busy: {}},
    setCoordinatorBot: async () => {}, openMain: async () => {}};
  const cv = render(React.createElement(mod.CoordinatorBotPicker, {p, setNotice: () => {}}));
  const sel = cv.getByRole('combobox', {name: 'Bot du coordinateur'});
  assert.equal(sel.getAttribute('data-app-region'), 'no-drag');
  // <select> stylé (color-scheme + options aux couleurs explicites), jamais le Select du kit : ses items
  // exigent un Menu parent dans Hermes Desktop 1.0.x et la page entière plantait (0.8.23).
  assert.equal(sel.getAttribute('data-slot'), null);
  assert.equal(sel.style.colorScheme, 'light dark'); assert.ok(sel.querySelector('option').getAttribute('style').includes('--ui-text-primary'));
  assert.equal(cv.getByRole('combobox', {name: 'Bot du coordinateur'}).value, 'alice');
  cv.unmount();
  // Le pilote reste verrouillé : pas de sélecteur de coordinateur.
  const pilot = {isPilot: true, state: {project: {}, coordinatorChoices: [], busy: {}}};
  const pv = render(React.createElement(mod.CoordinatorBotPicker, {p: pilot, setNotice: () => {}}));
  assert.equal(pv.queryByRole('combobox', {name: 'Bot du coordinateur'}), null);
  pv.unmount();
});

test('the right panel resizes by dragging the separator (no blue slider), and persists', async () => {
  // Point 6 : on glisse la ligne de séparation elle-même ; plus de petit curseur bleu.
  const store = {threadsWidth: 400, panel: true};
  const f = fixture(); Object.assign(sdk.host, f.h);
  f.ctx.storage = {get: (k, d) => (k in store ? store[k] : d), set: (k, val) => { store[k] = val; }};
  const v = render(React.createElement(mod.ProjectsPage, {ctx: f.ctx}));
  await waitFor(() => v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  fireEvent.click(v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  const handle = await waitFor(() => v.getByRole('separator', {name: 'Redimensionner le panneau'}));
  // L'ancien curseur (input range) a disparu.
  assert.equal(v.queryByRole('slider'), null);
  const aside = handle.closest('aside');
  assert.equal(aside.style.width, '400px');
  // Glisser la poignée de 120 px vers la gauche élargit le panneau d'autant (panneau à droite).
  fireEvent.mouseDown(handle, {clientX: 1000});
  fireEvent.mouseMove(document, {clientX: 880});
  await waitFor(() => assert.equal(aside.style.width, '520px'));
  fireEvent.mouseUp(document);
  assert.equal(store.threadsWidth, 520, 'largeur persistée');
  // Bornée au maximum (690) même si on tire loin.
  fireEvent.mouseDown(handle, {clientX: 1000});
  fireEvent.mouseMove(document, {clientX: 200});
  await waitFor(() => assert.equal(aside.style.width, '690px'));
  fireEvent.mouseUp(document);
  // Clavier : flèches ajustent la largeur.
  fireEvent.keyDown(handle, {key: 'ArrowRight'});
  await waitFor(() => assert.equal(aside.style.width, '666px'));
  assert.equal(store.threadsWidth, 666);
  v.unmount();
});

test('generic install: no bot names or paths baked in; settings.json drives labels, roster and hidden profiles',async()=>{
  // 1) No settings: neutral labels, roster filled from the bots actually routable here.
  {
    const f=fixture();Object.assign(sdk.host,f.h);
    const p=mod.createProjects(sdk.host,f.ctx);await p.load();
    assert.equal(mod.botLabel('default'),'Agent principal');
    assert.equal(mod.botLabel('alice'),'Alice');
    assert.equal(p.state.project.name,'Projet d’origine');
    assert.equal(p.getRoot(),'/srv/hermes-projects/test','root comes from the backend, never a hard-coded home');
    p.dispose();
  }
  // 2) A non-pilot project with an empty roster gets the routable bots, minus hidden ones.
  {
    const f=fixture({labels:{alice:'Ada',default:'Main'},coordinator_label:'Mia',hidden_bots:['bob'],pilot_name:'Legacy'});
    const files={'project.json':{text:JSON.stringify({id:'demo',name:'Demo',bots:[],default_bot:'',coordinator_bot:'',threads:{},main:null}),sha256:'s0'},'CONTEXT.md':{text:'# Demo',sha256:'s1'}};
    const ctx={...f.ctx,rest:async(path,o)=>{
      if(path==='/status')return {plugin:'hermes-projects',multiproject:true,root:'/data/projects',legacy_root:null,
        settings:{labels:{alice:'Ada',default:'Main'},coordinator_label:'Mia',hidden_bots:['bob'],pilot_name:'Legacy'}};
      if(path==='/projects/demo')return {project:'demo',files:JSON.parse(JSON.stringify(files))};
      const m=path.match(/^\/projects\/demo\/files\/(.+)$/);
      if(o?.method==='PUT'){files[m[1]]={text:o.body.text,sha256:'n'+Math.random()};return files[m[1]];}
      return files[m[1]];}};
    Object.assign(sdk.host,f.h);
    const p=mod.createProjects(sdk.host,ctx,undefined,{id:'demo',name:'Demo'});await p.load();
    assert.equal(p.getRoot(),'/data/projects/demo');
    assert.equal(mod.botLabel('alice'),'Ada');assert.equal(mod.botLabel('default'),'Main');
    assert.equal(p.coordinatorLabel,'Mia');
    assert.deepEqual(p.state.project.bots,['alice'],'hidden profile never offered');
    assert.equal(p.state.project.default_bot,'alice');
    assert.ok(!p.state.coordinatorChoices.includes('bob'));
    assert.deepEqual(JSON.parse(files['project.json'].text).bots,['alice'],'roster persisted');
    p.dispose();
  }
  mod.applySettings(null);
});

test('aucun bot codé en dur : coordinateur par défaut = settings.json, sinon le profil racine de Hermes', async () => {
  mod.applySettings(null);
  assert.equal(mod.fallbackCoordinator(), 'default', 'sans réglage : profil racine de Hermes');
  mod.applySettings({default_coordinator_bot: 'zoe'});
  assert.equal(mod.fallbackCoordinator(), 'zoe', 'réglage de cette installation');
  mod.applySettings(null);
  const src = fs.readFileSync(new URL('../desktop/plugin.js', import.meta.url), 'utf8').toLowerCase();
  for (const name of ['gpt-', 'qwen', 'profile 2'])
    assert.ok(!src.includes(name), 'nom figé dans le plugin : ' + name);
  // Names of one real installation's agents, kept out of the public repository as SHA-256 digests.
  const {createHash} = await import('node:crypto');
  const digests = [[6, 'dda820158d142a0b73380cd3efa9ff7d9fa11336e9ba4b3693098964537d61a3'], [6, 'e23c3d7ff76f6e6235ce091f2fcd5fd35748677799d1637acf5ba2bca350e258'],
    [5, '41fdd3314341c016d11a8f63bbd66a3bc1f2e3115cfb64824fb875fc79ab41d3'], [6, '5e0176c9d2070a5a2a22bf74b4abed303654690d58d64221ccbd022af827abc4']];
  for (const [size, digest] of digests) {
    let hit = false;
    for (let i = 0; i + size <= src.length && !hit; i++) hit = /^[a-z]+$/.test(src.slice(i, i + size)) && createHash('sha256').update(src.slice(i, i + size)).digest('hex') === digest;
    assert.ok(!hit, 'nom figé dans le plugin (empreinte ' + digest.slice(0, 8) + ')');
  }
});

test('design natif Hermes : kit du SDK détecté, utilisé, et replis honnêtes sur une build sans kit', async () => {
  // nativeKit() lit le module SDK : vide = tout en repli, liste exacte des absents.
  const none = mod.nativeKit({});
  assert.equal(none.native.length, 0);
  assert.ok(none.missing.includes('Dialog') && none.missing.includes('composerSurfaceRing'));
  assert.deepEqual(mod.nativeKit({Tabs: 1, TabsList: 1}).native, [], 'Tabs exige Tabs + TabsList + TabsTrigger');
  const kit = mod.nativeKit();
  const f = fixture(); Object.assign(sdk.host, f.h);
  const v = render(React.createElement(mod.ProjectsPage, {ctx: f.ctx}));
  await waitFor(() => v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  fireEvent.click(v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  const box = await waitFor(() => v.getByRole('textbox', {name: 'Écrire à Agent principal…'}));
  const surface = box.closest('[data-slot="composer-surface"]');
  assert.ok(surface, 'le composer porte la surface du composer Hermes');
  fireEvent.click(v.getByRole('button', {name: 'Réglages du projet'}));
  const dialog = await waitFor(() => v.getByRole('dialog', {name: 'Réglages du projet'}));
  const note = within(dialog).getByTestId('native-kit').textContent;
  if (process.env.SDK_MOCK === 'min') {
    assert.deepEqual(kit.native, ['Button', 'Textarea'], 'build ancienne : Button et Textarea seulement');
    assert.ok(!surface.className.includes('composer-ring'));
    assert.match(note, /absents de cette version du Desktop/);
    assert.equal(dialog.getAttribute('data-slot'), null, 'repli : dialogue en ligne');
  } else {
    assert.deepEqual(kit.missing, [], 'Desktop récent : tout le kit est natif');
    assert.ok(surface.className.includes('composer-ring'), 'anneau composerSurfaceRing natif');
    // Champ vide : le bouton rond principal lance la conversation vocale (comme le natif) ; brouillon : Envoyer.
    const prim = v.queryByTestId('voice-chat-button') || v.getByRole('button', {name: 'Envoyer'});
    assert.ok(prim.className.includes('primary-icon-btn'), 'bouton rond natif');
    assert.equal(dialog.getAttribute('data-slot'), 'dialog-content', 'Dialog natif');
    assert.ok(within(dialog).getByRole('tablist', {name: 'Sections des réglages'}).closest('[data-slot="tabs"]'), 'Tabs natifs');
    assert.match(note, /13\/13 composants natifs/);
  }
  // Échap ferme la modale dans les deux chemins.
  fireEvent.keyDown(document, {key: 'Escape'});
  await waitFor(() => assert.equal(v.queryByRole('dialog', {name: 'Réglages du projet'}), null));
  // Aucune couleur codée en dur dans le plugin : tout passe par les variables de thème.
  const src = fs.readFileSync(new URL('../desktop/plugin.js', import.meta.url), 'utf8');
  assert.equal(/#[0-9a-fA-F]{3,6}\b|rgba?\(/.test(src), false, 'pas de #hex ni rgb() : var(--ui-*) uniquement');
  v.unmount();
});


test('describeSchedule renders common cron/interval expressions and leaves unknown ones raw',()=>{
  assert.equal(mod.describeSchedule('0 9 * * 1-5'),'Chaque jour ouvré à 09:00');
  assert.equal(mod.describeSchedule('30 8 * * *'),'Chaque jour à 08:30');
  assert.equal(mod.describeSchedule('0 9 * * 1'),'Chaque lundi à 09:00');
  assert.equal(mod.describeSchedule('every 2h'),'Toutes les 2 h');
  assert.equal(mod.describeSchedule('30m'),'Toutes les 30 min');
  assert.equal(mod.describeSchedule('*/15 * * * *'),'Toutes les 15 min');
  assert.equal(mod.describeSchedule('0 0 1 * *'),'Le 1 de chaque mois à 00:00');
  assert.equal(mod.describeSchedule('0 9 1-7 * 1'),'0 9 1-7 * 1');
  const v=mod.sanitizeViews([{kind:'schedules',name:'Tâches planifiées'},{kind:'schedules',name:'bis'},{name:'Urgents'}]);
  assert.deepEqual(v.map(x=>x.kind||'filter'),['schedules','filter'],'une seule vue Tâches planifiées');
});

// Backend simulé : hermes cron n'est JAMAIS appelé pour de vrai ; on vérifie que l'UI passe par
// les routes /schedules du plugin et affiche la limite (Bot Chat, pas la session de projet).
function cronFixture({available=true,reason=''}={}){
  const f=fixture({labels:{alice:'Alice'}});const jobs=[];let n=0;
  const base=f.ctx.rest;
  f.ctx.rest=async(path,o)=>{
    if(path==='/projects/test/schedules'&&(!o||!o.method||o.method==='GET')){f.calls.push(['rest','GET',path]);return {available,reason,deliver:'bot-chat:default',coordinator_bot:'default',tag:'[project:test]',jobs:jobs.map(j=>({...j}))};}
    if(path==='/projects/test/schedules'&&o.method==='POST'){f.calls.push(['rest','POST',path,o.body]);if(!available){const e=Error(reason);e.status=501;throw e;}
      const j={id:'job'+(++n),name:o.body.name,schedule:o.body.schedule,prompt:o.body.prompt,deliver:'bot-chat:default',paused:false,last_run:null,next_run:'2026-12-12T14:00:00Z'};jobs.push(j);return {job:j};}
    const m=path.match(/^\/projects\/test\/schedules\/([^/]+)\/(pause|resume|remove)$/);
    if(m){f.calls.push(['rest','POST',path]);const i=jobs.findIndex(j=>j.id===m[1]);if(m[2]==='remove')jobs.splice(i,1);else jobs[i].paused=m[2]==='pause';return {jobs:jobs.map(j=>({...j}))};}
    return base(path,o);
  };
  return {...f,jobs};
}
async function openSchedules(f){
  const v=render(React.createElement(mod.ProjectsPage,{ctx:f.ctx}));
  await waitFor(()=>v.getByRole('button',{name:'Ouvrir Projet d’origine'}));
  fireEvent.click(v.getByRole('button',{name:'Ouvrir Projet d’origine'}));
  await waitFor(()=>v.getByRole('button',{name:'Ajouter une vue'}));
  fireEvent.click(v.getByRole('button',{name:'Ajouter une vue'}));
  const dlg=await waitFor(()=>v.getByRole('dialog',{name:'Ajouter une vue'}));
  fireEvent.click(within(dlg).getByRole('button',{name:/Ajouter « Tâches planifiées »/}));
  const panel=await waitFor(()=>v.getByRole('region',{name:'Tâches planifiées'}));
  return {v,panel};
}

test('scheduled tasks view: added from « + », lists/creates/pauses/removes via hermes cron routes, honest on delivery', async () => {
  const f=cronFixture();Object.assign(sdk.host,f.h);
  const {v,panel}=await openSchedules(f);
  assert.equal(JSON.parse(f.files['project.json'].text).views[0].kind,'schedules','la vue est persistée dans project.json');
  await waitFor(()=>v.getByRole('tab',{name:'Tâches planifiées'}));
  assert.match(panel.textContent,/Bot Chat de Agent principal, pas dans cette conversation de projet/);
  await waitFor(()=>within(panel).getByText('Aucune tâche planifiée pour ce projet.'));
  fireEvent.change(within(panel).getByRole('textbox',{name:'Nom de la tâche'}),{target:{value:'Revue du matin'}});
  fireEvent.change(within(panel).getByRole('textbox',{name:'Consigne de la tâche'}),{target:{value:'Résume les fils bloqués.'}});
  fireEvent.change(within(panel).getByRole('combobox',{name:'Fréquence prédéfinie'}),{target:{value:'0 8 * * *'}});
  assert.equal(within(panel).getByRole('textbox',{name:'Planification'}).value,'0 8 * * *');
  fireEvent.click(within(panel).getByRole('button',{name:'Créer la tâche'}));
  const card=await waitFor(()=>within(panel).getByRole('article',{name:'Tâche Revue du matin'}));
  assert.deepEqual(f.calls.find(c=>c[1]==='POST'&&c[2]==='/projects/test/schedules')[3],{name:'Revue du matin',schedule:'0 8 * * *',prompt:'Résume les fils bloqués.'});
  assert.match(card.textContent,/Chaque jour à 08:00/);assert.match(card.textContent,/bot-chat:default/);assert.match(card.textContent,/Active/);
  fireEvent.click(within(card).getByRole('button',{name:'Mettre en pause'}));
  await waitFor(()=>assert.match(within(panel).getByRole('article',{name:'Tâche Revue du matin'}).textContent,/En pause/));
  fireEvent.click(within(panel).getByRole('button',{name:'Réactiver'}));
  await waitFor(()=>within(panel).getByRole('button',{name:'Mettre en pause'}));
  fireEvent.click(within(panel).getByRole('button',{name:'Supprimer'}));
  assert.equal(f.jobs.length,1,'pas de suppression sans confirmation');
  fireEvent.click(within(panel).getByRole('button',{name:'Confirmer la suppression'}));
  await waitFor(()=>within(panel).getByText('Aucune tâche planifiée pour ce projet.'));
  assert.equal(f.calls.filter(c=>c[0]!=='rest'&&/cron/.test(c[1])).length,0,'aucun appel gateway pour cron');
  v.unmount();
});

test('scheduled tasks view shows the exact limit and no create form when hermes cron is unreachable', async () => {
  const f=cronFixture({available:false,reason:'Commande `hermes` introuvable sur la machine du backend'});Object.assign(sdk.host,f.h);
  const {v,panel}=await openSchedules(f);
  await waitFor(()=>within(panel).getByRole('alert'));
  assert.match(within(panel).getByRole('alert').textContent,/hermes` introuvable/);
  assert.equal(within(panel).queryByRole('button',{name:'Créer la tâche'}),null,'pas de bouton mort');
  v.unmount();
});

// Non-régression du chevauchement signalé dans « Réglages du projet » (0.6.5) : le corps de chaque
// onglet défile dans un conteneur borné, et ses sections s'empilent dans une colonne SANS hauteur
// imposée. jsdom ne calcule pas la mise en page : on vérifie donc la structure qui la garantit.
test('settings tabs stack their sections in an unconstrained column (no overlap), in every tab', async () => {
  const f=fixture();Object.assign(sdk.host,f.h);
  const v=render(React.createElement(mod.ProjectsPage,{ctx:f.ctx}));
  await waitFor(()=>v.getByRole('button',{name:'Ouvrir Projet d’origine'}));
  fireEvent.click(v.getByRole('button',{name:'Ouvrir Projet d’origine'}));
  await waitFor(()=>v.getByRole('button',{name:'Réglages du projet'}));
  fireEvent.click(v.getByRole('button',{name:'Réglages du projet'}));
  const dialog=await waitFor(()=>v.getByRole('dialog',{name:'Réglages du projet'}));
  for(const tab of ['Général','Moteur et agents','Contexte & mémoire','Environnement']){
    const trigger=within(dialog).queryByRole('tab',{name:tab}) || within(dialog).getByRole('tab',{name:new RegExp(tab.split(' ')[0])});
    fireEvent.click(trigger);
    const panes=await waitFor(()=>{const x=dialog.querySelectorAll('[data-testid="scroll-pane"]');assert.equal(x.length,1,tab+': one scroll pane');return x;});
    const pane=panes[0], stack=pane.firstElementChild;
    assert.equal(pane.children.length,1,tab+': the scroll pane wraps a single stack');
    assert.equal(stack.dataset.testid,'pane-stack',tab);
    // Le conteneur défilant n'est PAS une colonne flex (c'est ce qui écrasait les sections).
    assert.notEqual(pane.style.display,'flex',tab+': scroll pane is not a flex column');
    assert.equal(pane.style.overflowY,'auto',tab);
    // La colonne interne grandit avec son contenu : aucune hauteur, aucun overflow, aucun flex-shrink imposé.
    assert.equal(stack.style.display,'flex',tab);assert.equal(stack.style.flexDirection,'column',tab);
    for(const k of ['height','maxHeight','overflow','overflowY','flex','flexShrink'])assert.equal(stack.style[k],'',tab+': stack has no '+k);
    assert.ok(stack.style.gap,tab+': sections are spaced by gap');
    // Aucune section positionnée en absolu dans le corps.
    for(const el of stack.querySelectorAll('*'))assert.notEqual(el.style.position,'absolute',tab+': no absolute block');
  }
  // Les sections Agents / Modèles sont deux enfants frères (empilés, pas imbriqués) dans la section Moteur.
  fireEvent.click(within(dialog).getByRole('tab',{name:'Moteur et agents'}));
  const stack=await waitFor(()=>dialog.querySelector('[data-testid="pe-agents"]'));
  const sections=[...stack.children].filter(e=>e.tagName==='SECTION');
  assert.equal(sections.length,2);
  v.unmount();
});

test('coordinator composer shows model + reasoning like the real chat and switches live (same session)', async () => {
  const f = fixture();
  // La session expose model/provider/reasoning_effort comme session.info du cœur.
  const base = f.h.requestProfile;
  const info = {};
  const h = {...f.h,
    requestProfile: async (r, m, p) => {
      if (m === 'config.set') {
        const s = Object.keys(f.sessions).find(k => f.sessions[k].rt === p.session_id);
        info[s] = info[s] || {};
        if (p.key === 'model') info[s].model = String(p.value).split(/\s+/)[0];
        if (p.key === 'reasoning') info[s].reasoning_effort = p.value || '';
        return {ok: true};
      }
      const out = await base(r, m, p);
      if (out?.stored_session_id) out.info = {...out.info, model: 'gpt-x', provider: 'prov', reasoning_effort: 'medium', ...(info[out.stored_session_id] || {})};
      return out;
    }};
  Object.assign(sdk.host, h);
  const v = render(React.createElement(mod.ProjectsPage, {ctx: f.ctx}));
  await waitFor(() => v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  fireEvent.click(v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  // La barre du composer coordinateur porte le modèle ET la réflexion, à droite, avant l'envoi.
  const bar = await waitFor(() => v.getByTestId('composer-model-bar'));
  assert.ok(bar.closest('[data-plugin-composer]'), 'la barre vit DANS le composer');
  await waitFor(() => assert.equal(within(bar).getByTestId('model-pill').textContent, 'gpt-x'));
  assert.equal(within(bar).getByTestId('reasoning-pill').textContent, 'Med');
  const sid = Object.keys(f.sessions)[0], rt = f.sessions[sid].rt;
  // Modèle : le ModelCatalogMenu natif s'ouvre ; un choix change le modèle SANS recréer la session.
  fireEvent.click(within(bar).getByTestId('model-pill'));
  const menu = await waitFor(() => bar.querySelector('[data-model-menu]'));
  // Desktop 1.0 : le menu natif exige son Menu parent (doublure stricte) ; la page ne plante pas.
  assert.equal(v.queryByTestId('render-guard'), null);
  assert.equal(v.queryByTestId('model-menu-failed'), null);
  assert.equal(menu.__controller.current.model, 'gpt-x');
  assert.equal(menu.__controller.current.provider, 'prov');
  await React.act(async () => { assert.equal(await menu.__controller.select('autre', 'prov'), true); });
  await waitFor(() => assert.equal(within(bar).getByTestId('model-pill').textContent, 'autre'));
  assert.equal(Object.keys(f.sessions).length, 1);
  assert.equal(f.sessions[sid].rt, rt);
  // Réflexion : la liste des niveaux Hermes, écrit via config.set reasoning sur la même session.
  fireEvent.click(within(bar).getByTestId('reasoning-pill'));
  const high = await waitFor(() => within(bar).getByRole('menuitemradio', {name: 'High'}));
  await React.act(async () => { fireEvent.click(high); });
  await waitFor(() => assert.equal(within(bar).getByTestId('reasoning-pill').textContent, 'High'));
  assert.equal(Object.keys(f.sessions).length, 1);
  v.unmount();
});

test('effortLabel uses the core short labels', () => {
  assert.equal(mod.effortLabel('medium'), 'Med');
  assert.equal(mod.effortLabel('none'), 'Off');
  assert.equal(mod.effortLabel(''), 'Med');
  assert.equal(mod.effortLabel('xhigh'), 'XHigh');
});

function memStorage(){const m=new Map();return {get:(k,d)=>m.has(k)?m.get(k):d,set:(k,v)=>m.set(k,v),m};}
function pinSpy(){const calls=[];return {calls,sessions:{pin:(id,on=true,i)=>calls.push([id,on])}};}

test('pin helpers: native pin of the coordinator session, pending without one, unpin only our own pins',()=>{
  const ctx={storage:memStorage()}, h=pinSpy();
  assert.equal(mod.setProjectPinned(ctx,h,{id:'alpha',name:'Alpha',session:''},true),'pending');
  assert.deepEqual(h.calls,[],'no session yet: nothing pinned natively, nothing faked');
  assert.equal(mod.isProjectPinned(ctx,'alpha'),true);
  mod.syncProjectPin(ctx,h,{id:'alpha',name:'Alpha',session:'sess-a'});
  assert.deepEqual(h.calls,[['sess-a',true]],'pinned as soon as the coordinator conversation exists');
  assert.deepEqual(mod.projectForSession(ctx,'sess-a'),{id:'alpha',name:'Alpha'});
  mod.syncProjectPin(ctx,h,{id:'alpha',name:'Alpha',session:'sess-a'});
  assert.equal(h.calls.length,1,'idempotent');
  mod.syncProjectPin(ctx,h,{id:'alpha',name:'Alpha',session:'sess-b'});
  assert.deepEqual(h.calls.slice(1),[['sess-a',false],['sess-b',true]],'the pin follows a recreated coordinator session');
  assert.equal(mod.setProjectPinned(ctx,h,{id:'alpha',name:'Alpha',session:'sess-b'},false),'unpinned');
  assert.deepEqual(h.calls.at(-1),['sess-b',false]);
  // A project the plugin never pinned: unpinning must not touch the user's own pins.
  const before=h.calls.length;
  mod.setProjectPinned(ctx,h,{id:'beta',name:'Beta',session:'user-pinned'},false);
  assert.equal(h.calls.length,before,'never unpins a session the plugin did not pin');
  mod.syncProjectPin(ctx,h,{id:'gamma',name:'Gamma',session:'sess-g'});
  assert.equal(h.calls.length,before,'sync never pins an unpinned project');
});

test('pin helpers: an old Desktop without host.sessions.pin is reported, not simulated',()=>{
  const ctx={storage:memStorage()};
  assert.equal(mod.canPinNatively({}),false);
  assert.equal(mod.setProjectPinned(ctx,{},{id:'alpha',name:'Alpha',session:'s'},true),'unsupported');
  assert.equal(mod.pinnedProjects(ctx)[0].native,false);
});

test('gallery: pin a project to Chats, pinned first, coordinator row badge reopens it',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const spy=pinSpy();sdk.host.sessions=spy.sessions;
  const navs=[];sdk.host.navigate=to=>navs.push(to);
  f.ctx.storage=memStorage();
  const v=render(React.createElement(mod.ProjectsPage,{ctx:f.ctx}));
  const pinBtn=await waitFor(()=>v.getByRole('button',{name:'Épingler Projet d’origine dans Chats'}));
  fireEvent.click(pinBtn);
  await waitFor(()=>v.getByRole('button',{name:'Désépingler Projet d’origine de Chats'}));
  assert.match(v.container.textContent,/Épinglé/);
  fireEvent.click(v.getByRole('button',{name:'Ouvrir Projet d’origine'}));
  // Opening the project creates the coordinator session: the pin moves onto it, natively.
  await waitFor(()=>assert.ok(spy.calls.some(([id,on])=>on&&/^stored-/.test(id)),JSON.stringify(spy.calls)));
  const sid=spy.calls.find(([,on])=>on)[0];
  await waitFor(()=>v.getByRole('button',{name:'Désépingler Projet d’origine de Chats'}));
  v.unmount();
  // The sidebar row slot decorates that coordinator row and navigates to the project.
  const b=render(React.createElement(mod.ProjectRowBadge,{ctx:f.ctx,sessionId:sid}));
  fireEvent.click(b.getByRole('button',{name:'Ouvrir le projet Projet d’origine'}));
  assert.deepEqual(navs,['/projects?project=test']);
  b.unmount();
  const none=render(React.createElement(mod.ProjectRowBadge,{ctx:f.ctx,sessionId:'someone-else'}));
  assert.equal(none.container.innerHTML,'','other rows are left untouched');none.unmount();
  delete sdk.host.sessions;delete sdk.host.navigate;
});

// ---------------------------------------------------------------------------
// Voix dans le composer (0.6.9) : dictée par la route native /api/audio/transcribe, conversation vocale
// sur la même session, aucun bouton quand le Desktop n'expose pas la capacité.
function voiceEnv(transcript='bonjour assistant'){
  const api=[];let access=true;
  const bridge={requestMicrophoneAccess:async()=>access,api:async req=>{api.push(req);return {ok:true,transcript:'  '+transcript+'  ',provider:'local'};}};
  class FakeRecorder{constructor(stream){this.stream=stream;this.state='inactive';this.mimeType='audio/webm';}
    start(){this.state='recording';}
    stop(){this.state='inactive';this.ondataavailable?.({data:new Blob([new Uint8Array([1,2,3])],{type:'audio/webm'})});this.onstop?.();}}
  const tracks=[];const media={getUserMedia:async()=>({getTracks:()=>[{stop(){tracks.push('stopped');}}]})};
  const install=()=>{window.hermesDesktop=bridge;globalThis.MediaRecorder=FakeRecorder;Object.defineProperty(navigator,'mediaDevices',{value:media,configurable:true});};
  const remove=()=>{delete window.hermesDesktop;delete globalThis.MediaRecorder;delete navigator.mediaDevices;};
  return {bridge,api,tracks,install,remove,deny:()=>{access=false;}};
}

test('voice capability detection: dictation needs the native bridge + mic APIs, live voice only when exposed',()=>{
  const env=voiceEnv();
  assert.equal(mod.dictationSupport(null,globalThis),false);
  assert.equal(mod.dictationSupport({api(){}},globalThis),false,'no requestMicrophoneAccess → no mic button');
  env.install();
  try{assert.equal(mod.dictationSupport(env.bridge,globalThis),true);}finally{env.remove();}
  assert.equal(mod.liveVoiceEntry({}),null,'SDK v0.23.6: no voice entry for plugins');
  assert.equal(mod.liveVoiceEntry({composer:{getDraft(){},setDraft(){},insertText(){},submit(){},focus(){}}}),null);
  const seen=[];const entry=mod.liveVoiceEntry({voice:{startConversation:a=>{seen.push(a);return 'started';}}});
  assert.equal(typeof entry,'function');assert.equal(entry({storedSessionId:'s'}),'started');assert.deepEqual(seen,[{storedSessionId:'s'}]);
});

test('p.transcribe goes through the native /api/audio/transcribe route on the session connection + profile, sends nothing',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);const env=voiceEnv();
  const p=mod.createProjects(sdk.host,f.ctx,()=>'vk-1',{desktop:env.bridge});
  await p.load();await p.openMain();
  const before=f.calls.filter(c=>c[1]==='prompt.submit').length;
  const text=await p.transcribe('main',new Blob([new Uint8Array([104,105])],{type:'audio/webm;codecs=opus'}));
  assert.equal(text,'bonjour assistant');
  assert.equal(env.api.length,1);
  const req=env.api[0];
  assert.equal(req.path,'/api/audio/transcribe');assert.equal(req.method,'POST');
  assert.equal(req.connectionId,'local');assert.equal(req.profile,'default');assert.equal(req.priority,'foreground');
  assert.equal(req.body.data_url,'data:audio/webm;codecs=opus;base64,aGk=');assert.equal(req.body.mime_type,'audio/webm;codecs=opus');
  assert.ok(req.timeoutMs>=180000);
  assert.equal(f.calls.filter(c=>c[1]==='prompt.submit').length,before,'dictation never submits to the agent');
  await assert.rejects(mod.createProjects(sdk.host,f.ctx,()=>'x',{desktop:{}}).transcribe('main',new Blob([])),/pas disponible/);
  p.dispose();
});

test('coordinator composer: mic dictates into the field (no auto-send), voice chat opens the same session natively',async()=>{
  const f=fixture();const opened=[];
  Object.assign(sdk.host,f.h,{openSession:async(id,o)=>{opened.push([id,o.route.targetProfile]);}});
  const env=voiceEnv('ajoute un test');env.install();
  try{
    const v=render(React.createElement(mod.ProjectsPage,{ctx:f.ctx}));
    await waitFor(()=>v.getByRole('button',{name:'Ouvrir Projet d’origine'}));
    fireEvent.click(v.getByRole('button',{name:'Ouvrir Projet d’origine'}));
    const mic=await waitFor(()=>v.getByTestId('dictation-button'));
    const composer=mic.closest('[data-plugin-composer]');
    assert.ok(composer,'le micro vit DANS le composer du coordinateur');
    assert.equal(mic.getAttribute('aria-label'),'Dicter (voix → texte)');
    const field=within(composer).getByRole('textbox');
    fireEvent.change(field,{target:{value:'Salut'}});
    await React.act(async()=>{fireEvent.click(mic);});
    await waitFor(()=>assert.equal(v.getByTestId('dictation-button').getAttribute('data-phase'),'recording'));
    assert.equal(v.getByTestId('dictation-button').getAttribute('aria-label'),'Arrêter et transcrire');
    const submits=f.calls.filter(c=>c[1]==='prompt.submit').length;
    await React.act(async()=>{fireEvent.click(v.getByTestId('dictation-button'));});
    await waitFor(()=>assert.equal(field.value,'Salut ajoute un test'));
    assert.equal(v.getByTestId('dictation-button').getAttribute('data-phase'),'idle');
    assert.equal(env.api[0].path,'/api/audio/transcribe');
    assert.deepEqual(env.tracks,['stopped'],'le micro est relâché');
    assert.equal(f.calls.filter(c=>c[1]==='prompt.submit').length,submits,'rien envoyé sans clic sur Envoyer');
    // Conversation vocale : pas d'entrée vocale plugin en v0.23.6 → ouvre la MÊME session dans le chat natif.
    // Le bouton rond principal devient « conversation vocale » quand le champ est vide (comme le natif).
    assert.equal(within(composer).queryByTestId('voice-chat-button'),null,'brouillon présent : le bouton rond envoie');
    fireEvent.change(field,{target:{value:''}});
    const vc=within(composer).getByTestId('voice-chat-button');
    assert.match(vc.getAttribute('aria-label'),/chat Hermes/);
    await React.act(async()=>{fireEvent.click(vc);});
    const sid=Object.keys(f.sessions)[0];
    await waitFor(()=>assert.deepEqual(opened,[[sid,'default']]));
    assert.equal(Object.keys(f.sessions).length,1,'aucune session recréée');
    v.unmount();
  }finally{env.remove();}
});

test('mic refused or no native bridge: honest message, no dead mic button',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const env=voiceEnv();env.install();env.deny();
  try{
    const v=render(React.createElement(mod.ProjectsPage,{ctx:f.ctx}));
    await waitFor(()=>v.getByRole('button',{name:'Ouvrir Projet d’origine'}));
    fireEvent.click(v.getByRole('button',{name:'Ouvrir Projet d’origine'}));
    const mic=await waitFor(()=>v.getByTestId('dictation-button'));
    await React.act(async()=>{fireEvent.click(mic);});
    await waitFor(()=>v.getByText(/accès au micro a été refusé/));
    assert.equal(env.api.length,0);
    v.unmount();
  }finally{env.remove();}
  const v2=render(React.createElement(mod.ProjectsPage,{ctx:fixture().ctx}));
  await waitFor(()=>v2.getByRole('button',{name:'Ouvrir Projet d’origine'}));
  fireEvent.click(v2.getByRole('button',{name:'Ouvrir Projet d’origine'}));
  await waitFor(()=>v2.getByTestId('composer-model-bar'));
  assert.equal(v2.queryByTestId('dictation-button'),null,'sans pont natif : pas de micro');
  v2.unmount();
});

// ---------------------------------------------------------------------------
// Working folder chosen by the person (0.6.10): create in an existing folder, change it in
// Settings → Environment with confirmation, bad paths refused, the original project untouched.
function workdirFixture() {
  const f = fixture();
  const root = '/data/projects', legacyRoot = '/data/test';
  const projects = {test: f.files};
  const snapshots = new Map(), calls = [];
  let next = 0, stamp = 0;
  const FOLDERS = {
    '/home/u/Dev/repo': {path: '/home/u/Dev/repo', writable: true, git: {origin: 'https://github.com/owner/repo.git', branch: 'main'}},
    '/home/u/Dev/repo/': {path: '/home/u/Dev/repo', writable: true, git: {origin: 'https://github.com/owner/repo.git', branch: 'main'}},
    '/home/u/Dev/other': {path: '/home/u/Dev/other', writable: false, git: null}
  };
  const refuse = code => Object.assign(Error('HTTP 422: {"detail":"' + code + '"}'), {status: 422});
  const check = p => { if (FOLDERS[p]) return {...FOLDERS[p], machine: 'hermes-box'}; if (p === '/' || p === '~') throw refuse('workdir.dangerous'); if (!p.startsWith('/')) throw refuse('workdir.relative'); throw refuse('workdir.notFound'); };
  const h = {...f.h, state: sdk.host.state,
    requestProfile: async (route, method, params) => {
      calls.push([method, params]);
      if (method === 'session.create') {
        const id = 'durable-' + (++next);
        snapshots.set(id, {session_id: 'runtime-' + next, stored_session_id: id, messages: [], info: {profile_name: route.targetProfile, cwd: params.cwd}});
        return snapshots.get(id);
      }
      if (method === 'session.resume') return snapshots.get(params.session_id);
      if (method === 'prompt.submit') return {status: 'accepted'};
      throw Error('Unexpected ' + method);
    }};
  const ctx = {...f.ctx,
    files: {...f.ctx.files, requestFolder: async () => ({ok: true, folder: {id: 'g1', name: 'repo', path: '/home/u/Dev/repo'}})},
    rest: async (path, o) => {
      calls.push(['rest', o?.method || 'GET', path, o?.body]);
      if (path === '/status') return {plugin: 'hermes-projects', multiproject: true, workdir: true, machine: 'hermes-box', root, legacy_root: legacyRoot};
      if (path === '/workdir/check') return check(o.body.path);
      if (path === '/projects' && o?.method === 'POST') {
        const {id, name, workdir} = o.body;
        const seed = {id, name, main: null, threads: {}, bots: ['alice'], default_bot: 'alice'};
        if (workdir) seed.workdir = check(workdir).path;
        projects[id] = {'project.json': {text: JSON.stringify(seed), sha256: 'seed'}, 'CONTEXT.md': {text: '# ' + name, sha256: 'seed'}};
        return {project: id};
      }
      if (path === '/projects') return {projects: Object.entries(projects).map(([id, files]) => ({id, name: id === 'test' ? 'Projet d’origine' : JSON.parse(files['project.json'].text).name}))};
      const [, , id, , file] = path.split('/');
      if (!projects[id]) throw Error('missing project');
      if (!file) return {project: id, files: structuredClone(projects[id])};
      if (o?.method === 'PUT') {
        const doc = JSON.parse(o.body.text);
        if (file === 'project.json' && doc.workdir) { if (id === 'test') throw refuse('workdir.pilot'); const prev = JSON.parse(projects[id][file].text).workdir; if (doc.workdir !== prev && check(doc.workdir).path !== doc.workdir) throw refuse('workdir.notCanonical'); }
        assert.equal(o.body.expected_sha256, projects[id][file].sha256);
        return projects[id][file] = {text: o.body.text, sha256: String(++stamp)};
      }
      return projects[id][file];
    }};
  return {f, h, ctx, projects, snapshots, calls, root, legacyRoot};
}

test('native Chats: one main per project, worker history separate, explicit filing wins', async () => {
  const w = workdirFixture(); Object.assign(sdk.host, w.h);
  await mod.createProject(w.ctx, 'Chantier', '', '', 'full');
  const folders = [{name:'Chantier', id:'personal'}], writes = [], creates = [];
  const gateway = w.h.requestProfile;
  w.h.requestProfile = async (route, method, params) => {
    if (method === 'projects.list') return {projects:folders};
    if (method === 'projects.create') {
      const project = {...params, id:'folder-' + folders.length};
      folders.push(project);
      return {project};
    }
    if (method === 'session.create') creates.push(params);
    return gateway(route, method, params);
  };
  let membership = null, n = 0;
  const desktop = {api: async o => {
    const sid = o.path.split('/')[3];
    if (o.method === 'GET') return {session_id:sid, exists:true, runtime_revision:23, runtime_generation:9, project_id:membership};
    writes.push(o);
    membership = o.body.project_membership.project_id;
    return {project_id:membership};
  }};
  const make = () => mod.createProjects(w.h,w.ctx,()=> 'native-xyz-' + (++n),{id:'chantier', desktop});
  const p = make(); await p.load(); await p.openMain();
  assert.equal(creates[0].project_id, 'folder-1');
  assert.equal(folders[1].use, false);
  assert.deepEqual(folders[1].folders, []);
  assert.equal(folders[1].profile, 'default');
  const sid = p.record('main').session_id;
  await p.openMain(); await p.openMain();
  assert.equal(writes.length, 1);
  assert.equal(writes[0].body.expected_revision,23);
  assert.equal(writes[0].body.expected_generation,9);
  assert.equal(writes[0].body.project_membership.project_id,'folder-1');
  assert.equal(writes[0].path,'/api/sessions/'+sid);
  for (const manual of ['', 'personal']) {
    membership = manual;
    await p.openMain();
    assert.equal(writes.length,1);
  }
  await p.newThread('alice','Worker','',[]);
  assert.equal(creates[1].project_id,'folder-2');
  assert.equal(folders[2].profile, 'alice');
  p.dispose();
  const q=make(); await q.load(); await q.openMain();
  assert.equal(q.record('main').session_id,sid);
  assert.equal(creates.length,2);
  assert.equal(folders.length,3);
  q.dispose();
});

test('two Desktops filing at once use the winning native folder, never archive the winner', async () => {
  const w=workdirFixture(); Object.assign(sdk.host,w.h);
  await mod.createProject(w.ctx, 'Chantier', '', '', 'full');
  const gateway=w.h.requestProfile, folders=[], archived=[];
  w.h.requestProfile=async (route,method,params)=>{
    if (method==='projects.list') return {projects:folders};
    if (method==='projects.create') {
      folders.push({...params,id:'peer'}, {...params,id:'mine',slug:params.slug+'-2'});
      return {project:folders[1]};
    }
    if (method==='projects.project_sessions') return {project:{id:params.project_id,sessionCount:0}};
    if (method==='projects.archive') {archived.push(params.id); return {};}
    return gateway(route,method,params);
  };
  const p=mod.createProjects(w.h,w.ctx,()=> 'desktop-1',{id:'chantier',desktop:{api: async()=>{}}});
  await p.load(); await p.openMain();
  assert.deepEqual(archived,['mine']);
  assert.equal(w.calls.find(c=>c[0]==='session.create')[1].project_id,'peer');
  p.dispose();
});

test('a final write conflict never exposes a discarded coordinator runtime', async () => {
  const w=workdirFixture(); Object.assign(sdk.host,w.h);
  await mod.createProject(w.ctx, 'Chantier', '', '', 'full');
  const rest=w.ctx.rest;
  let lost=false;
  w.ctx.rest=async(path,o)=>{
    if (!lost && path.endsWith('project.json') && o?.method==='PUT' && JSON.parse(o.body.text).main?.session_id) {
      lost=true;
      const file=w.projects.chantier['project.json'], doc=JSON.parse(file.text);
      doc.main.session_id='peer'; doc.main.request_id='peer-request';
      file.text=JSON.stringify(doc); file.sha256='peer-revision';
      throw Object.assign(Error('Revision conflict'),{status:409});
    }
    return rest(path,o);
  };
  const p=mod.createProjects(w.h,w.ctx,()=> 'desktop-1',{id:'chantier'});
  await p.load();
  await assert.rejects(()=>p.openMain(),/identifiant durable/);
  assert.equal(p.record('main').session_id,'peer');
  assert.equal(p.state.views.main?.runtime,undefined);
  p.dispose();
});

test('a stale Desktop cannot replace a coordinator on a project.json revision conflict', async () => {
  const w = workdirFixture(); Object.assign(sdk.host, w.h);
  await mod.createProject(w.ctx, 'Chantier', '', '', 'full');
  const rest = w.ctx.rest;
  w.ctx.rest = async (path,o) => {
    if (o?.method === 'PUT' && path.endsWith('project.json') && o.body.expected_sha256 !== w.projects.chantier['project.json'].sha256)
      throw Object.assign(Error('Revision conflict'), {status:409});
    return rest(path,o);
  };
  const make = key => mod.createProjects(w.h,w.ctx,()=>key,{id:'chantier'});
  const a = make('desktop-1'), b = make('desktop-2');
  await a.load(); await b.load(); await a.openMain();
  await b.openMain();
  assert.equal(a.record('main').session_id,b.record('main').session_id);
  assert.equal(w.calls.filter(c=>c[0]==='session.create').length,1);
  a.dispose(); b.dispose();
});

test('workdirError translates backend codes; repoKey compares https and scp forms', () => {
  assert.equal(mod.workdirError(Object.assign(Error('HTTP 422: {"detail":"workdir.dangerous"}'), {status: 422})), 'Refusé : les dossiers protégés ne peuvent pas servir de dossier de travail. Choisis un sous-dossier de projet.');
  assert.equal(mod.workdirError(Error('autre')), 'autre');
  assert.equal(mod.repoKey('https://github.com/Owner/Repo.git'), mod.repoKey('git@github.com:owner/repo'));
  assert.notEqual(mod.repoKey('https://github.com/owner/repo'), mod.repoKey('https://github.com/owner/other'));
});

test('a project is created in a chosen existing folder (native picker), a dangerous path is refused, sessions start there', async () => {
  const w = workdirFixture(); Object.assign(sdk.host, w.h);
  const view = render(React.createElement(mod.ProjectsPage, {ctx: w.ctx}));
  await waitFor(() => view.getByRole('button', {name: 'Nouveau projet'}));
  fireEvent.click(view.getByRole('button', {name: 'Nouveau projet'}));
  fireEvent.change(view.getByTestId('new-project-bot-mode'),{target:{value:'full'}});
  fireEvent.change(view.getByRole('textbox', {name: 'Nom du projet'}), {target: {value: 'Mon Depot'}});
  const folder = view.getByRole('textbox', {name: 'Dossier de travail du nouveau projet'});
  assert.match(view.container.textContent, /vérifié sur hermes-box/);
  // refusal: "/" is never accepted, nothing is created
  fireEvent.change(folder, {target: {value: '/'}});
  fireEvent.click(view.getByRole('button', {name: 'Créer'}));
  await waitFor(() => assert.match(view.getByRole('alert').textContent, /Refusé : les dossiers protégés/));
  assert.equal(w.projects['mon-depot'], undefined);
  // native folder picker fills the field, then creation stores the canonical folder
  fireEvent.click(view.getByRole('button', {name: /Parcourir/}));
  await waitFor(() => assert.equal(folder.value, '/home/u/Dev/repo'));
  fireEvent.click(view.getByRole('button', {name: 'Créer'}));
  await waitFor(() => assert.equal(JSON.parse(w.projects['mon-depot']['project.json'].text).main?.session_id, 'durable-1'));
  assert.equal(JSON.parse(w.projects['mon-depot']['project.json'].text).workdir, '/home/u/Dev/repo');
  assert.equal(w.snapshots.get('durable-1').info.cwd, '/home/u/Dev/repo');   // coordinator starts in the chosen folder
  view.unmount();
  // a project created without a folder keeps the managed one
  await mod.createProject(w.ctx, 'Sans Dossier', '', '', 'full');
  assert.equal(JSON.parse(w.projects['sans-dossier']['project.json'].text).workdir, undefined);
  const p = mod.createProjects(w.h, w.ctx, () => 'k-1', {id: 'sans-dossier', name: 'Sans Dossier'});
  await p.load(); await p.openMain();
  assert.equal(p.getRoot(), w.root + '/sans-dossier');
  assert.equal(w.snapshots.get(p.record('main').session_id).info.cwd, w.root + '/sans-dossier');
  p.dispose();
});

test('changing the folder keeps every session and its history; new threads start in the new folder; back to managed', async () => {
  const w = workdirFixture(); Object.assign(sdk.host, w.h);
  await mod.createProject(w.ctx, 'Chantier', '', '', 'full');
  let n = 0;
  const p = mod.createProjects(w.h, w.ctx, () => 'workdirkey-' + (++n), {id: 'chantier', name: 'Chantier'});
  await p.load(); await p.openMain();
  const mainId = p.record('main').session_id;
  const t1 = await p.newThread('alice', 'Avant', '', []);
  assert.equal(p.record(t1).cwd, w.root + '/chantier');
  // bad paths refused, nothing written
  await assert.rejects(() => p.setWorkdir('/'), {status: 422});
  await assert.rejects(() => p.setWorkdir('relatif/x'), /workdir\.relative/);
  assert.equal(JSON.parse(w.projects.chantier['project.json'].text).workdir, undefined);
  // change: canonical path stored, new thread starts there, the old one keeps its folder and id
  await p.setWorkdir('/home/u/Dev/repo/');
  assert.equal(JSON.parse(w.projects.chantier['project.json'].text).workdir, '/home/u/Dev/repo');
  assert.equal(p.getRoot(), '/home/u/Dev/repo'); assert.equal(p.getManagedRoot(), w.root + '/chantier');
  const t2 = await p.newThread('alice', 'Après', '', []);
  assert.equal(w.snapshots.get(p.record(t2).session_id).info.cwd, '/home/u/Dev/repo');
  const creates = w.calls.filter(c => c[0] === 'session.create').length;
  p.dispose();
  // reopen: same sessions, nothing recreated, the old thread (old folder) still opens
  const r = mod.createProjects(w.h, w.ctx, undefined, {id: 'chantier', name: 'Chantier'});
  await r.load(); await r.openMain(); await r.openThread(t1); await r.openThread(t2);
  assert.equal(r.record('main').session_id, mainId);
  assert.equal(w.calls.filter(c => c[0] === 'session.create').length, creates);
  // the coordinator context names the folder new threads work in
  await r.send('main', 'Salut');
  const sent = w.calls.filter(c => c[0] === 'prompt.submit').pop()[1].text;
  assert.match(sent, /\/home\/u\/Dev\/repo/);
  // back to the managed folder: key removed, sessions still open
  await r.setWorkdir('');
  assert.equal('workdir' in JSON.parse(w.projects.chantier['project.json'].text), false);
  assert.equal(r.getRoot(), w.root + '/chantier');
  await r.openThread(t2);
  r.dispose();
});

test('Settings → Environment: check, explain, confirm, then change the folder; repository coherence; the original project stays locked', async () => {
  const w = workdirFixture(); Object.assign(sdk.host, w.h);
  await mod.createProject(w.ctx, 'Atelier', '', '', 'full');
  const pj = JSON.parse(w.projects.atelier['project.json'].text); pj.repo_url = 'https://github.com/owner/autre'; w.projects.atelier['project.json'].text = JSON.stringify(pj);
  const v = render(React.createElement(mod.ProjectsPage, {ctx: w.ctx}));
  await waitFor(() => v.getByRole('button', {name: 'Ouvrir Atelier'}));
  fireEvent.click(v.getByRole('button', {name: 'Ouvrir Atelier'}));
  await waitFor(() => v.getByRole('button', {name: 'Réglages du projet'}));
  fireEvent.click(v.getByRole('button', {name: 'Réglages du projet'}));
  const dialog = await waitFor(() => v.getByRole('dialog', {name: 'Réglages du projet'}));
  fireEvent.click(within(dialog).getByRole('tab', {name: /Environnement/}));
  await waitFor(() => within(dialog).getByRole('region', {name: 'Dossier du projet'}));
  assert.equal(within(dialog).getByRole('textbox', {name: 'Dossier de travail'}).value, w.root + '/atelier');
  assert.match(dialog.textContent, /Dossier géré par le plugin/);
  // a refused path shows the translated reason
  fireEvent.change(within(dialog).getByRole('textbox', {name: 'Chemin du dossier du projet'}), {target: {value: '~'}});
  fireEvent.click(within(dialog).getByRole('button', {name: 'Vérifier le dossier'}));
  await waitFor(() => assert.match(within(dialog).getByRole('alert').textContent, /Refusé/));
  // check a real folder: canonical path, git origin, mismatch with the attached repository
  fireEvent.change(within(dialog).getByRole('textbox', {name: 'Chemin du dossier du projet'}), {target: {value: '/home/u/Dev/repo/'}});
  fireEvent.click(within(dialog).getByRole('button', {name: 'Vérifier le dossier'}));
  const box = await waitFor(() => { const b = dialog.querySelector('[data-testid="workdir-check"]'); assert.ok(b); return b; });
  assert.match(box.textContent, /Dossier valide : \/home\/u\/Dev\/repo/);
  assert.match(box.textContent, /origin https:\/\/github\.com\/owner\/repo\.git, branche main/);
  assert.match(box.textContent, /n’est pas l’origin de ce dossier/);
  // nothing changes before confirmation
  fireEvent.click(within(dialog).getByRole('button', {name: 'Utiliser ce dossier'}));
  const confirm = within(dialog).getByRole('alertdialog', {name: 'Changer le dossier du projet ?'});
  assert.match(confirm.textContent, /Rien n’est déplacé, copié ni supprimé/);
  assert.match(confirm.textContent, /gardent leur session, leur historique/);
  assert.equal(JSON.parse(w.projects.atelier['project.json'].text).workdir, undefined);
  fireEvent.click(within(confirm).getByRole('button', {name: 'Annuler'}));
  assert.equal(within(dialog).queryByRole('alertdialog'), null);
  fireEvent.click(within(dialog).getByRole('button', {name: 'Utiliser ce dossier'}));
  fireEvent.click(within(dialog).getByRole('button', {name: 'Changer de dossier'}));
  await waitFor(() => assert.equal(JSON.parse(w.projects.atelier['project.json'].text).workdir, '/home/u/Dev/repo'));
  await waitFor(() => assert.equal(within(dialog).getByRole('textbox', {name: 'Dossier de travail'}).value, '/home/u/Dev/repo'));
  assert.match(dialog.textContent, /Dossier choisi par toi/);
  v.unmount();

  // The original project: shown read-only, no change controls, refused by the controller, file never gets a folder.
  const pilot = mod.createProjects(w.h, w.ctx, undefined, {id: 'test'});
  await pilot.load();
  assert.equal(pilot.getRoot(), w.legacyRoot);
  assert.equal(pilot.workdirSupported, false);
  await assert.rejects(() => pilot.setWorkdir('/home/u/Dev/repo'), /Le projet d’origine garde son dossier/);
  assert.equal('workdir' in JSON.parse(w.projects.test['project.json'].text), false);
  const pv = render(React.createElement(mod.ProjectsPage, {ctx: w.ctx}));
  await waitFor(() => pv.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  fireEvent.click(pv.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  await waitFor(() => pv.getByRole('button', {name: 'Réglages du projet'}));
  fireEvent.click(pv.getByRole('button', {name: 'Réglages du projet'}));
  const pd = await waitFor(() => pv.getByRole('dialog', {name: 'Réglages du projet'}));
  fireEvent.click(within(pd).getByRole('tab', {name: /Environnement/}));
  await waitFor(() => assert.match(pd.textContent, /Le projet d’origine garde son dossier : il ne peut pas être déplacé/));
  assert.equal(within(pd).queryByRole('button', {name: 'Vérifier le dossier'}), null);
  assert.equal(within(pd).getByRole('textbox', {name: 'Dossier de travail'}).value, w.legacyRoot);
  pv.unmount(); pilot.dispose();
});

test('boîte d’entrée : enveloppe + splitPrompt (provenance, contexte avant, rétro-compat)',()=>{
  assert.match(mod.wrapOutOfBand('alice','Salut'),/^\[OUT-OF-BAND USER MESSAGE from=alice\]\nSalut\n\[\/OUT-OF-BAND USER MESSAGE\]$/);
  assert.ok(!/from=/.test(mod.wrapOutOfBand('Nom Invalide','x')));
  assert.equal(mod.splitPrompt('bonjour').via,'');
  const a=mod.splitPrompt(mod.wrapOutOfBand('bob','Fais X'));assert.equal(a.body,'Fais X');assert.equal(a.via,'bob');
  const withCtx=mod.t('prompt.ctxOpen')+'P — CONTEXT.md]\nrôle\n'+mod.t('prompt.ctxClose')+'\n\n'+mod.wrapOutOfBand('alice','Corrige Y');
  const b=mod.splitPrompt(withCtx);assert.equal(b.body,'Corrige Y');assert.equal(b.via,'alice');assert.equal(b.context,true);
  assert.equal(mod.splitPrompt('[OUT-OF-BAND USER MESSAGE — annotation]\nPour X\n[/OUT-OF-BAND USER MESSAGE]').body,'Pour X');
});

test('boîte d’entrée : une tâche de bot arrive chez le coordinateur « en ton nom », s’affiche avec la provenance, puis est acquittée',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const inbox=[{id:'in-1',from:'alice',text:'Corrige l’export CSV.',chantier:'csv-export',at:'now'}],acked=[];
  const base=f.ctx.rest;
  f.ctx.rest=async(path,o)=>{
    if(path==='/status')return {...await base(path,o),inbox_enabled:true};
    if(path==='/projects/test/inbox')return {enabled:true,items:inbox.slice(),pending:inbox.length};
    if(path==='/projects/test/inbox/ack'){for(const id of o.body.ids){const i=inbox.findIndex(x=>x.id===id);if(i>=0){acked.push(id);inbox.splice(i,1);}}return {acked:o.body.ids.length,pending:inbox.length};}
    return base(path,o);};
  let n=0;const p=mod.createProjects(sdk.host,f.ctx,()=>'k-'+(++n));
  await p.load();await p.openMain();
  p.state.views.main.running=true;assert.equal(await p.drainInbox(),0,'un tour en cours diffère la livraison');
  p.state.views.main.running=false;
  assert.equal(await p.drainInbox(),1);
  assert.deepEqual(acked,['in-1']);
  const sess=Object.values(f.sessions).find(s=>s.rt===p.state.views.main.runtime);
  const last=sess.messages.at(-1).content;
  assert.match(last,/\[OUT-OF-BAND USER MESSAGE from=alice\]/);
  const parsed=mod.splitPrompt(last);
  assert.equal(parsed.via,'alice');assert.match(parsed.body,/Corrige l’export CSV\./);assert.match(parsed.body,/chantier : csv-export/);
  assert.equal(p.state.inbox.pending,0);
  assert.equal(await p.drainInbox(),0,'file vide');
  // Rendu : bulle « Déposé par Alice en ton nom » dans la colonne du coordinateur, et la section Réglages honnête.
  const v=render(React.createElement(mod.ProjectsPage,{ctx:f.ctx,controller:p}));
  fireEvent.click(await waitFor(()=>v.getAllByRole('button').find(b=>/Ouvrir/.test(b.getAttribute('aria-label')||''))||assert.fail('cartes pas encore chargées')));
  await waitFor(()=>v.getByText('Déposé par Alice en ton nom',{exact:false}));
  fireEvent.click(v.getByRole('button',{name:'Réglages du projet'}));
  const dlg=await waitFor(()=>v.getByRole('dialog'));
  fireEvent.click(within(dlg).getByRole('tab',{name:'Environnement'}));
  const sec=await waitFor(()=>within(dlg).getByRole('region',{name:'Boîte d’entrée des bots'}));
  assert.match(sec.textContent,/Activée/);
  assert.match(sec.textContent,/Desktop fermé, les tâches attendent/);
  assert.equal(within(sec).getByRole('textbox',{name:mod.t('inbox.cmdAria')}).value,mod.inboxCommand('test'));
  // Bots autorisés : liste vide = ouverte à tous, avertissement visible ; la liste se valide et s’enregistre.
  const state=within(sec).getByTestId('inbox-allowed-state');
  assert.equal(state.getAttribute('role'),'alert');assert.match(state.textContent,/Ouverte à tous les bots/);
  const field=within(sec).getByRole('textbox',{name:mod.t('inbox.allowedAria')});
  const save=within(sec).getByRole('button',{name:'Enregistrer les bots autorisés'});
  assert.ok(save.disabled,'rien à enregistrer');
  fireEvent.change(field,{target:{value:'alice, Nom@Invalide'}});
  await waitFor(()=>within(sec).getByText(/Pas un identifiant de profil Hermes/));
  assert.ok(within(sec).getByRole('button',{name:'Enregistrer les bots autorisés'}).disabled,'une valeur invalide bloque l’enregistrement');
  fireEvent.change(field,{target:{value:'Alice bob, alice'}});
  fireEvent.click(within(sec).getByRole('button',{name:'Enregistrer les bots autorisés'}));
  await waitFor(()=>assert.deepEqual(p.state.project.inbox_allowed_from,['alice','bob']));
  await waitFor(()=>assert.match(within(sec).getByTestId('inbox-allowed-state').textContent,/Seuls ces bots peuvent déposer ici : alice, bob/));
  assert.equal(within(sec).getByTestId('inbox-allowed-state').getAttribute('role'),null);
  // Vider la liste retire la clé (retour au comportement ouvert).
  assert.deepEqual(await p.saveInboxSenders([]),[]);
  assert.ok(!('inbox_allowed_from' in p.state.project));
  await assert.rejects(()=>p.saveInboxSenders(['Nom@Invalide']),/Pas un identifiant/);
  assert.deepEqual(mod.parseAllowedSenders('a b;c,,a'),{list:['a','b','c'],bad:[]});
  v.unmount();p.dispose();
});

test('boîte d’entrée désactivée : aucune requête de file, la section explique comment l’activer',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const p=mod.createProjects(sdk.host,f.ctx,()=>'z');
  await p.load();await p.openMain();
  assert.equal(await p.drainInbox(),0);
  assert.ok(!f.calls.some(c=>c[0]==='rest'&&/inbox/.test(c[2])),'pas d’appel inbox quand le pont est désactivé');
  p.dispose();
});

// ---------------------------------------------------------------------------
// Archive / delete a project (0.6.12): Danger zone in Settings → General, Archived view in the gallery.
function lifecycleFixture() {
  const w = workdirFixture();
  const store = {};
  const deletes = [], archives = [];
  const seed = (id, name, extra = {}) => { w.projects[id] = {'project.json': {text: JSON.stringify({id, name, main: null, threads: {}, bots: ['alice'], default_bot: 'alice', ...extra}), sha256: 'seed-' + id}, 'CONTEXT.md': {text: '# ' + name, sha256: 'c-' + id}}; };
  seed('demo', 'Demo CRM', {workdir: '/home/u/Dev/repo', threads: {'thread-aaaaaaaa': {session_id: 'stored-t1', bot: 'alice', title: 'Export CSV', status: 'active'}}});
  seed('atelier', 'Atelier');
  const doc = id => JSON.parse(w.projects[id]['project.json'].text);
  const base = w.ctx.rest;
  const ctx = {...w.ctx, storage: {get: (k, d) => (k in store ? store[k] : d), set: (k, v) => { store[k] = v; }},
    rest: async (path, o) => {
      if (path === '/status') return {...await base(path, o), lifecycle: true};
      if (path === '/projects' && !o?.method) return {projects: Object.keys(w.projects).map(id => ({id, name: id === 'test' ? 'Projet d’origine' : doc(id).name, archived: id !== 'test' && doc(id).archived === true}))};
      let m = path.match(/^\/projects\/([a-z0-9-]+)\/archive$/);
      if (m) {
        archives.push([m[1], o.body.archived]);
        if (m[1] === 'test') throw Object.assign(Error('HTTP 403: {"detail":"project.pilot"}'), {status: 403});
        const d = doc(m[1]); if (o.body.archived) d.archived = true; else delete d.archived;
        w.projects[m[1]]['project.json'] = {text: JSON.stringify(d), sha256: 'a' + archives.length};
        return {project: m[1], archived: o.body.archived};
      }
      m = path.match(/^\/projects\/([a-z0-9-]+)\/delete$/);
      if (m) {
        const id = m[1], d = doc(id);
        const sessions = [...(d.main?.session_id ? [{key: 'main', session_id: d.main.session_id, status: d.main.status || ''}] : []),
          ...Object.entries(d.threads || {}).map(([key, r]) => ({key, session_id: r.session_id, title: r.title, status: r.status}))];
        if (!o?.method) return {project: id, name: d.name, managed_dir: '/data/projects/' + id, files: ['CONTEXT.md', 'project.json'], trash_dir: '/data/.trash',
          jobs: [{id: 'j1', name: 'Daily'}], cron_error: '', sessions, running: sessions.filter(s => ['creating', 'active'].includes(s.status)), workdir: d.workdir || ''};
        deletes.push(o.body);
        if (o.body.confirm_name !== d.name) throw Object.assign(Error('HTTP 422: {"detail":"project.confirmName"}'), {status: 422});
        delete w.projects[id];
        return {project: id, deleted: true, trashed_to: '/data/.trash/' + id + '-20261211-204500', removed_jobs: ['Daily'], sessions_detached: sessions.map(s => s.session_id), workdir_kept: d.workdir || ''};
      }
      return base(path, o);
    }};
  return {...w, ctx, store, deletes, archives};
}

test('delete: Danger zone → exact plan, typed name, running threads acknowledged, moved to trash, sessions only detached, unpinned', async () => {
  const w = lifecycleFixture(); Object.assign(sdk.host, w.h);
  w.store.pinnedProjects = [{id: 'demo', name: 'Demo CRM', session: 'stored-main-demo', native: false}];
  w.store.projectSessions = {'stored-main-demo': {id: 'demo', name: 'Demo CRM'}};
  const view = render(React.createElement(mod.ProjectsPage, {ctx: w.ctx}));
  fireEvent.click(await waitFor(() => view.getByRole('button', {name: 'Ouvrir Demo CRM'})));
  fireEvent.click(await waitFor(() => view.getByRole('button', {name: 'Réglages du projet'})));
  const zone = await waitFor(() => view.getByRole('region', {name: 'Zone de danger'}));
  fireEvent.click(within(zone).getByRole('button', {name: 'Supprimer le projet…'}));
  const plan = await waitFor(() => view.getByTestId('delete-plan'));
  // What goes, what stays — from the backend's plan, not guessed.
  assert.match(plan.textContent, /dossier du projet géré par le plugin, déplacé vers la corbeille : \/data\/projects\/demo/);
  assert.match(plan.textContent, /CONTEXT\.md, project\.json/);
  assert.match(plan.textContent, /tâches planifiées \(hermes cron\) : Daily/);
  assert.match(plan.textContent, /Son épingle dans Chats/);
  assert.match(plan.textContent, /récupérer à la main depuis \/data\/\.trash sur hermes-box/);
  assert.match(plan.textContent, /Les 2 conversations Hermes .* seulement détachées, elles restent dans Chats/);
  assert.match(plan.textContent, /Ton dossier de travail et son dépôt git : \/home\/u\/Dev\/repo/);
  const dialog = view.getAllByRole('dialog').at(-1);
  assert.match(within(dialog).getAllByRole('alert')[0].textContent, /Ces fils tournent encore : Export CSV/);
  const submit = within(dialog).getByRole('button', {name: 'Supprimer le projet'});
  const field = within(dialog).getByRole('textbox', {name: 'Nom du projet pour confirmer la suppression'});
  fireEvent.change(field, {target: {value: 'demo'}});
  assert.equal(submit.disabled, true);                       // wrong name
  fireEvent.change(field, {target: {value: 'Demo CRM'}});
  assert.equal(submit.disabled, true);                       // running thread not acknowledged
  fireEvent.click(within(dialog).getByRole('checkbox', {name: 'Je comprends, supprimer quand même'}));
  assert.equal(submit.disabled, false);
  fireEvent.click(submit);
  await waitFor(() => assert.match(view.getByRole('status').textContent, /Projet Demo CRM supprimé\. Son dossier est dans la corbeille : \/data\/\.trash\/demo-/));
  assert.deepEqual(w.deletes, [{confirm_name: 'Demo CRM', allow_running: true}]);
  await waitFor(() => view.getByRole('button', {name: 'Ouvrir Atelier'}));
  await waitFor(() => assert.ok(!view.queryByRole('button', {name: 'Ouvrir Demo CRM'})));
  // Unpinned and badge forgotten; no Hermes session was deleted, archived or interrupted.
  assert.deepEqual(w.store.pinnedProjects, []);
  assert.deepEqual(w.store.projectSessions, {});
  assert.ok(!w.calls.some(c => /delete|archive|interrupt|close/i.test(String(c[0]))));
  view.unmount();
});

test('archive hides from the gallery, Archived view restores; the original project offers neither', async () => {
  const w = lifecycleFixture(); Object.assign(sdk.host, w.h);
  const view = render(React.createElement(mod.ProjectsPage, {ctx: w.ctx}));
  fireEvent.click(await waitFor(() => view.getByRole('button', {name: 'Ouvrir Atelier'})));
  fireEvent.click(await waitFor(() => view.getByRole('button', {name: 'Réglages du projet'})));
  const zone = await waitFor(() => view.getByRole('region', {name: 'Zone de danger'}));
  fireEvent.click(within(zone).getByRole('button', {name: 'Archiver le projet'}));
  await waitFor(() => assert.match(view.getByRole('status').textContent, /Projet Atelier archivé/));
  assert.deepEqual(w.archives, [['atelier', true]]);
  await waitFor(() => assert.ok(!view.queryByRole('button', {name: 'Ouvrir Atelier'})));
  assert.ok(w.projects.atelier);                              // nothing removed
  fireEvent.click(view.getByRole('tab', {name: /Archivés \(1\)/}));
  const card = await waitFor(() => view.getByTestId('archived-card'));
  fireEvent.click(within(card).getByRole('button', {name: 'Restaurer Atelier'}));
  await waitFor(() => assert.match(view.getByRole('status').textContent, /Projet Atelier restauré/));
  assert.deepEqual(w.archives.at(-1), ['atelier', false]);
  fireEvent.click(view.getByRole('tab', {name: 'Projets'}));
  await waitFor(() => view.getByRole('button', {name: 'Ouvrir Atelier'}));
  // Original project: Danger zone explains, no archive/delete button.
  fireEvent.click(view.getByRole('button', {name: /Ouvrir Projet d’origine|Ouvrir Test Lot 0/}));
  fireEvent.click(await waitFor(() => view.getByRole('button', {name: 'Réglages du projet'})));
  const pz = await waitFor(() => view.getByRole('region', {name: 'Zone de danger'}));
  assert.match(pz.textContent, /Le projet d’origine ne peut être ni archivé ni supprimé/);
  assert.equal(within(pz).queryAllByRole('button').length, 0);
  assert.equal(w.deletes.length, 0);
  view.unmount();
});

test('lifecycleError translates backend codes, leaves other errors as they are', () => {
  assert.equal(mod.lifecycleError(Error('HTTP 403: {"detail":"project.pilot"}')), 'Le projet d’origine ne peut être ni archivé ni supprimé.');
  assert.equal(mod.lifecycleError(Error('HTTP 409: {"detail":"project.running"}')), 'Des fils tournent encore : confirme que tu veux supprimer quand même.');
  assert.equal(mod.lifecycleError(Error('project.json id must match')), 'project.json id must match');
});

test('a coordinator conversation created from another Desktop connection resumes here or reports the failure without replacing the chat', async () => {
  // Bug multi-postes : le projet a été ouvert la 1re fois sur le Desktop de la machine des bots (route « host-local »). Depuis
  // le portable (connexion « local » ici, pont HTTPS en vrai) la route diffère : avant, « aucune
  // reprise de remplacement » et chargement infini.
  const mk = ({sessionExists, pilot}) => {
    const f = fixture();
    const id = pilot ? 'test' : 'crm';
    const oldRoute = {connectionId:'host-local', profile:'default', targetProfile:'default', mode:'local'};
    const main = {session_id:'dur-old', bot:'default', route:oldRoute, status:'idle', cwd:'/acc/'+id};
    const projects = {[id]: {'project.json':{text:JSON.stringify({id, name: pilot ? 'Pilote' : 'CRM', main, threads:{}, bots:['alice'], default_bot:'alice'}),sha256:'seed'},'CONTEXT.md':{text:'# C',sha256:'seed'}}};
    let stamp = 0, next = 0; const snaps = new Map(), calls = [];
    if (sessionExists) snaps.set('dur-old', {session_id:'rt-old', stored_session_id:'dur-old', messages:[{role:'assistant',content:'historique'}], info:{profile_name:'default', cwd:'/acc/'+id}});
    const routes = ['default','alice'].map(pr=>({connectionId:'local',profile:pr,targetProfile:pr,mode:'local'}));
    const h = {...f.h, state: sdk.host.state, profileRoutes: async () => routes,
      requestProfile: async (route, method, params) => {
        calls.push([route.connectionId, method, params.session_id]);
        if (method === 'session.create') { const sid='dur-'+(++next); snaps.set(sid,{session_id:'rt-'+next, stored_session_id:sid, messages:[], info:{profile_name:route.targetProfile, cwd:params.cwd}}); return snaps.get(sid); }
        if (method === 'session.resume') { const s = snaps.get(params.session_id); if (!s) throw Error('session not found'); return s; }
        if (method === 'prompt.submit') return {status:'accepted'};
        throw Error('unexpected '+method);
      }};
    const ctx = {...f.ctx, rest: async (path, o) => {
      if (path === '/status') return {plugin:'hermes-projects',version:'9.9.9',multiproject:true,root:'/acc',legacy_root:'/acc/test'};
      const [,,pid,,file] = path.split('/');
      if (!projects[pid]) throw Error('missing');
      if (!file) return {project:pid, files:structuredClone(projects[pid])};
      return projects[pid][file] = {text:o.body.text, sha256:String(++stamp)};
    }};
    Object.assign(sdk.host, h);
    const p = mod.createProjects(h, ctx, ()=>'k'+id, pilot ? undefined : {id, name:'CRM'});
    return {p, projects, id, calls, snaps};
  };

  // 1) La session existe sur ce Hermes : même session reprise par la nouvelle route, project.json intact.
  let {p, projects, id, calls} = mk({sessionExists: true});
  await p.load();
  const before = projects[id]['project.json'].text;
  const v = await p.openMain();
  assert.equal(v.stored, 'dur-old');
  assert.equal(p.record('main').session_id, 'dur-old');
  assert.equal(p.state.mainError, '');
  assert.equal(projects[id]['project.json'].text, before, 'la route mémorisée n’est pas réécrite');
  await p.send('main', 'Bonjour');                                   // l’envoi passe par la route vérifiée
  assert.ok(calls.some(c => c[0] === 'local' && c[1] === 'prompt.submit'));
  p.dispose();

  // 2) Temporary route failure must never fork an existing main.
  ({p, projects, id, calls} = mk({sessionExists: false}));
  await p.load();
  const original = projects[id]['project.json'].text;
  await assert.rejects(() => p.openMain(), /joignable/);
  assert.equal(p.record('main').session_id, 'dur-old');
  assert.equal(projects[id]['project.json'].text, original);
  assert.ok(!calls.some(c => c[1] === 'session.create'));
  p.dispose();

  // 3) Projet d’origine : jamais recréé automatiquement ; erreur lisible au lieu d’un chargement infini.
  ({p, projects, id} = mk({sessionExists: false, pilot: true}));
  await p.load();
  const pilotBefore = projects[id]['project.json'].text;
  await assert.rejects(() => p.openMain(), /joignable/);
  assert.match(p.state.mainError, /joignable/);
  assert.equal(projects[id]['project.json'].text, pilotBefore);
  p.dispose();
});

// ── Pièces jointes du composer coordinateur : coller / déposer / trombone → voie native ──
test('upload helpers: data URL → base64, files from a clipboard (files or items), kind/name/size limit', async () => {
  const W = globalThis.window;
  assert.equal(mod.base64FromDataUrl('data:image/png;base64,QUJD'), 'QUJD');
  assert.equal(mod.base64FromDataUrl('nope'), '');
  const png = new W.File([new Uint8Array([137, 80, 78, 71])], 'image.png', {type: 'image/png'});
  assert.deepEqual(mod.filesFromTransfer({files: [png], items: []}), [png]);
  // Capture collée : seulement dans items (kind 'file').
  assert.deepEqual(mod.filesFromTransfer({files: [], items: [{kind: 'string', getAsFile: () => null}, {kind: 'file', getAsFile: () => png}]}), [png]);
  assert.deepEqual(mod.filesFromTransfer(null), []);
  const up = await mod.readUpload(png);
  assert.equal(up.kind, 'image');
  assert.match(up.name, /^pasted-.*\.png$/, 'une capture « image.png » reçoit un nom lisible');
  assert.match(up.dataUrl, /^data:image\/png;base64,/);
  const txt = await mod.readUpload(new W.File(['bonjour'], 'notes.txt', {type: 'text/plain'}));
  assert.equal(txt.kind, 'file'); assert.equal(txt.name, 'notes.txt');
  const big = {name: 'gros.png', type: 'image/png', size: mod.UPLOAD_MAX_BYTES + 1};
  await assert.rejects(mod.readUpload(big), /trop volumineux/);
});

function uploadHost(f, {failImage} = {}) {
  const base = f.h.requestProfile;
  return {...f.h, requestProfile: async (r, m, p) => {
    if (m === 'image.attach_bytes') { f.calls.push([r.targetProfile, m, p]); if (failImage) throw Error('unknown method image.attach_bytes'); return {attached: true, path: '/home/h/.hermes/images/upload_1.png', name: 'upload_1.png'}; }
    if (m === 'file.attach') { f.calls.push([r.targetProfile, m, p]); return {attached: true, name: p.name, path: '/w/' + p.name, ref_text: '@file:.hermes/attachments/' + p.name}; }
    if (m === 'image.detach') { f.calls.push([r.targetProfile, m, p]); return {detached: true}; }
    return base(r, m, p);
  }};
}

test('coordinator composer: paste an image + drop a file → preview, then native image.attach_bytes / file.attach before prompt.submit on the SAME session', async () => {
  const f = fixture(); const W = globalThis.window;
  Object.assign(sdk.host, uploadHost(f));
  const v = render(React.createElement(mod.ProjectsPage, {ctx: f.ctx}));
  await waitFor(() => v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  fireEvent.click(v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  const field = await waitFor(() => { const b = v.getByRole('textbox', {name: 'Écrire à Agent principal…'}); assert.ok(!b.disabled); return b; });
  const composer = field.closest('[data-plugin-composer]');
  assert.ok(within(composer).getByTestId('composer-attach'), 'bouton trombone dans le composer');
  // Coller du TEXTE : comportement normal, aucune pièce jointe.
  fireEvent.paste(field, {clipboardData: {files: [], items: [{kind: 'string', getAsFile: () => null}], types: ['text/plain']}});
  assert.equal(within(composer).queryByTestId('composer-uploads'), null);
  // Coller une IMAGE (Ctrl+V d'une capture).
  const png = new W.File([new Uint8Array([137, 80, 78, 71, 13, 10])], 'image.png', {type: 'image/png'});
  await React.act(async () => { fireEvent.paste(field, {clipboardData: {files: [], items: [{kind: 'file', getAsFile: () => png}], types: ['Files']}}); });
  const thumb = await waitFor(() => within(composer).getByTestId('upload-image'));
  assert.match(thumb.querySelector('img').getAttribute('src'), /^data:image\/png;base64,/, 'aperçu de l’image');
  // Glisser-déposer un fichier texte.
  const md = new W.File(['# plan'], 'plan.md', {type: 'text/markdown'});
  fireEvent.dragOver(composer, {dataTransfer: {types: ['Files'], files: [md]}});
  assert.ok(composer.hasAttribute('data-drop-over'), 'zone de dépôt visible');
  await React.act(async () => { fireEvent.drop(composer, {dataTransfer: {types: ['Files'], files: [md]}}); });
  await waitFor(() => within(composer).getByTestId('upload-file'));
  // Retirer puis remettre n'est pas nécessaire : on envoie SANS texte (image + fichier suffisent).
  const send = within(composer).getByRole('button', {name: 'Envoyer'});
  assert.ok(!send.disabled, 'envoi possible avec seulement des pièces jointes');
  const sid = Object.keys(f.sessions)[0], rt = f.sessions[sid].rt;
  await React.act(async () => { fireEvent.click(send); });
  await waitFor(() => assert.ok(f.calls.some(c => c[1] === 'prompt.submit')));
  const order = f.calls.filter(c => ['image.attach_bytes', 'file.attach', 'prompt.submit'].includes(c[1]));
  assert.deepEqual(order.map(c => c[1]), ['image.attach_bytes', 'file.attach', 'prompt.submit'], 'pièces jointes AVANT le tour');
  const [img, file, sub] = order.map(c => c[2]);
  assert.equal(img.session_id, rt); assert.equal(file.session_id, rt); assert.equal(sub.session_id, rt);
  assert.equal(img.content_base64, Buffer.from([137, 80, 78, 71, 13, 10]).toString('base64'));
  assert.match(img.filename, /^pasted-.*\.png$/);
  assert.equal(file.name, 'plan.md'); assert.match(file.data_url, /^data:text\/markdown;base64,/);
  assert.match(sub.text, /@file:\.hermes\/attachments\/plan\.md$/, 'la référence @file: est dans le message');
  assert.deepEqual(sub.attachments, [{path: '/home/h/.hermes/images/upload_1.png', mime: 'image/png'}], 'gateway ≥1.0 : l’image est NOMMÉE dans prompt.submit (sinon un client desktop ne la joint pas)');
  assert.equal(Object.keys(f.sessions).length, 1, 'aucune session recréée');
  // Composer vidé, l'image s'affiche dans la conversation.
  await waitFor(() => assert.equal(within(composer).queryByTestId('composer-uploads'), null));
  await waitFor(() => v.getByTestId('message-images'));
  v.unmount();
});

test('an image alone gets the native default question; a refused attach sends nothing and keeps the preview', async () => {
  const W = globalThis.window;
  // 1) Image seule → question par défaut (comme le composer natif).
  let f = fixture(); Object.assign(sdk.host, uploadHost(f));
  let v = render(React.createElement(mod.ProjectsPage, {ctx: f.ctx}));
  await waitFor(() => v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  fireEvent.click(v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  let field = await waitFor(() => { const b = v.getByRole('textbox', {name: 'Écrire à Agent principal…'}); assert.ok(!b.disabled); return b; });
  let composer = field.closest('[data-plugin-composer]');
  const png = () => new W.File([new Uint8Array([1, 2, 3])], 'ecran.png', {type: 'image/png'});
  await React.act(async () => { fireEvent.change(within(composer).getByTestId('composer-file-input'), {target: {files: [png()]}}); });
  await waitFor(() => within(composer).getByTestId('upload-image'));
  await React.act(async () => { fireEvent.click(within(composer).getByRole('button', {name: 'Envoyer'})); });
  await waitFor(() => assert.ok(f.calls.some(c => c[1] === 'prompt.submit')));
  assert.match(f.calls.find(c => c[1] === 'prompt.submit')[2].text, /Que vois-tu sur cette image \?$/);
  v.unmount();
  // 2) Gateway sans image.attach_bytes → message clair, RIEN envoyé, l'aperçu reste.
  f = fixture(); Object.assign(sdk.host, uploadHost(f, {failImage: true}));
  v = render(React.createElement(mod.ProjectsPage, {ctx: f.ctx}));
  await waitFor(() => v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  fireEvent.click(v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  field = await waitFor(() => { const b = v.getByRole('textbox', {name: 'Écrire à Agent principal…'}); assert.ok(!b.disabled); return b; });
  composer = field.closest('[data-plugin-composer]');
  fireEvent.change(field, {target: {value: 'regarde ça'}});
  await React.act(async () => { fireEvent.drop(composer, {dataTransfer: {types: ['Files'], files: [png()]}}); });
  await waitFor(() => within(composer).getByTestId('upload-image'));
  await React.act(async () => { fireEvent.click(within(composer).getByRole('button', {name: 'Envoyer'})); });
  await waitFor(() => assert.match(v.getAllByRole('alert').map(a => a.textContent).join(' '), /n’a pas accepté la pièce jointe ecran\.png.*unknown method/));
  assert.equal(f.calls.filter(c => c[1] === 'prompt.submit').length, 0, 'aucun tour envoyé');
  assert.ok(within(composer).getByTestId('upload-image'), 'l’aperçu reste pour réessayer');
  assert.equal(field.value, 'regarde ça', 'le texte reste aussi');
  v.unmount();
});

// ── Détails du chat : « Nouveau », réactions, répondre (citation / question à côté), Ctrl+V hors champ ──
test('quote helpers and reactions read from display_metadata', () => {
  assert.equal(mod.quoteBlock('a\nb'), '> a\n> b');
  assert.deepEqual(mod.splitQuote('> a\n> b\n\nsuite'), {quote: 'a\nb', rest: 'suite'});
  assert.deepEqual(mod.splitQuote('rien'), {quote: '', rest: 'rien'});
  assert.deepEqual(mod.messageReactions({display_metadata: JSON.stringify({reactions: [{emoji: '👍', author: 'user'}]})}), [{emoji: '👍', author: 'user'}]);
  assert.deepEqual(mod.messageReactions({reactions: [{emoji: '❤️', author: 'agent'}]}), [{emoji: '❤️', author: 'agent'}]);
  assert.deepEqual(mod.messageReactions({}), []);
  const prior = [{role: 'user', content: 'x', images: [{name: 'a.png', src: 'data:'}]}];
  assert.deepEqual(mod.keepLocalImages(prior, [{role: 'user', text: 'x'}])[0].images, [{name: 'a.png', src: 'data:'}]);
});

function chatHost(f, extra = {}) {
  const base = f.h.requestProfile;
  return {...f.h, requestProfile: async (r, m, p) => {
    if (m === 'message.react') { f.calls.push([r.targetProfile, m, p]); return {row_id: p.row_id ?? 7, reactions: p.emoji ? [{emoji: p.emoji, author: 'user', at: 1}] : []}; }
    if (m === 'prompt.btw') { f.calls.push([r.targetProfile, m, p]); return {task_id: 'btw_1'}; }
    if (extra[m]) return extra[m](r, m, p);
    const out = await base(r, m, p);
    if (out?.messages) out.messages = out.messages.map((x, i) => ({...x, row_id: i + 1}));
    return out;
  }};
}
async function openPilot(f) {
  const v = render(React.createElement(mod.ProjectsPage, {ctx: f.ctx}));
  await waitFor(() => v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  fireEvent.click(v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  const field = await waitFor(() => { const b = v.getByRole('textbox', {name: 'Écrire à Agent principal…'}); assert.ok(!b.disabled); return b; });
  return {v, field, composer: field.closest('[data-plugin-composer]')};
}

test('coordinator chat: react with an emoji (native message.react), reply with a quote, side question (prompt.btw) outside history', async () => {
  const f = fixture(); Object.assign(sdk.host, chatHost(f));
  const store = new Map(); f.ctx.storage = {get: (k, d) => store.has(k) ? store.get(k) : d, set: (k, v) => store.set(k, v)};
  const {v, field, composer} = await openPilot(f);
  fireEvent.change(field, {target: {value: 'Premier message'}});
  await React.act(async () => { fireEvent.click(within(composer).getByRole('button', {name: 'Envoyer'})); });
  const sid = Object.keys(f.sessions)[0], rt = f.sessions[sid].rt;
  const done = async txt => { await React.act(async () => { f.sessions[sid].messages.push({role: 'assistant', content: txt}); f.emit({type: 'message.complete', session_id: rt, payload: {text: txt}}); }); await waitFor(() => assert.ok(!field.disabled)); };
  await done('Bien reçu.');
  const row = await waitFor(() => v.getAllByTestId('message-actions')[0]);
  // Réaction rapide → RPC natif sur la même session, chip affichée.
  fireEvent.click(within(row).getByRole('button', {name: 'Ajouter une réaction'}));
  await React.act(async () => { fireEvent.click(within(row).getByRole('menuitem', {name: 'Réagir 👍'})); });
  const react = await waitFor(() => f.calls.find(c => c[1] === 'message.react'));
  assert.equal(react[2].session_id, rt); assert.equal(react[2].emoji, '👍'); assert.equal(react[2].author, 'user'); assert.ok(react[2].row_id === 1 || react[2].newest_role === 'user', 'ligne visée (row_id ou plus récente)');
  await waitFor(() => assert.match(v.getByTestId('message-reactions').textContent, /👍/));
  // Re-taper la même retire (emoji null).
  await React.act(async () => { fireEvent.click(within(v.getByTestId('message-reactions')).getByRole('button')); });
  await waitFor(() => assert.equal(f.calls.filter(c => c[1] === 'message.react').at(-1)[2].emoji, null));
  // Répondre dans la conversation : bandeau, puis message envoyé avec la citation « > ».
  fireEvent.click(within(v.getAllByTestId('message-actions')[0]).getByRole('button', {name: 'Répondre à ce message'}));
  const banner = await waitFor(() => within(composer).getByTestId('composer-reply'));
  assert.match(banner.textContent, /Premier message/);
  fireEvent.change(field, {target: {value: 'précision'}});
  await React.act(async () => { fireEvent.click(within(composer).getByRole('button', {name: 'Envoyer'})); });
  await waitFor(() => assert.equal(f.calls.filter(c => c[1] === 'prompt.submit').length, 2));
  assert.match(f.calls.filter(c => c[1] === 'prompt.submit').at(-1)[2].text, /> Premier message\n\nprécision$/);
  await waitFor(() => assert.equal(within(composer).queryByTestId('composer-reply'), null));
  await waitFor(() => assert.ok(v.getAllByTestId('message-quote').length));
  await done('Noté.');
  // Question à côté : prompt.btw, PAS de prompt.submit, réponse via btw.complete.
  fireEvent.click(within(v.getAllByTestId('message-actions')[0]).getByRole('button', {name: 'Répondre à ce message'}));
  fireEvent.click(within(composer).getByRole('radio', {name: 'Question à côté'}));
  fireEvent.change(field, {target: {value: 'c’est quoi déjà ?'}});
  await React.act(async () => { fireEvent.click(within(composer).getByRole('button', {name: 'Envoyer'})); });
  const btw = await waitFor(() => f.calls.find(c => c[1] === 'prompt.btw'));
  assert.equal(btw[2].session_id, rt); assert.match(btw[2].text, /^> Premier message\n\nc’est quoi déjà \?$/);
  assert.equal(f.calls.filter(c => c[1] === 'prompt.submit').length, 2, 'rien dans l’historique');
  await waitFor(() => assert.match(v.getByTestId('aside').textContent, /répond à côté/));
  await React.act(async () => { f.emit({type: 'btw.complete', session_id: rt, payload: {task_id: 'btw_1', question: 'x', text: 'Réponse à côté.'}}); });
  await waitFor(() => assert.match(v.getByTestId('aside').textContent, /Réponse à côté\./));
  assert.equal(store.get('asides:' + sid).length, 1, 'gardée pour la réouverture');
  v.unmount();
});

test('« Nouveau » marks the first unseen message on reopen; Ctrl+V outside the field lands in the coordinator composer', async () => {
  const f = fixture(); Object.assign(sdk.host, chatHost(f));
  const store = new Map(); f.ctx.storage = {get: (k, d) => store.has(k) ? store.get(k) : d, set: (k, v) => store.set(k, v)};
  let {v, field, composer} = await openPilot(f);
  fireEvent.change(field, {target: {value: 'un'}});
  await React.act(async () => { fireEvent.click(within(composer).getByRole('button', {name: 'Envoyer'})); });
  const sid = Object.keys(f.sessions)[0];
  await waitFor(() => assert.equal(store.get('seen:' + sid), 1));
  assert.equal(v.queryByTestId('new-divider'), null, 'rien de nouveau pendant qu’on regarde');
  v.unmount();
  // Pendant l'absence : une réponse arrive.
  f.sessions[sid].messages.push({role: 'assistant', content: 'réponse arrivée'});
  ({v, field, composer} = await openPilot(f));
  const div = await waitFor(() => v.getByTestId('new-divider'));
  assert.equal(div.textContent, 'Nouveau');
  // Coller une capture alors que le curseur est sur la conversation (pas dans le champ).
  const W = globalThis.window;
  const png = new W.File([new Uint8Array([1, 2])], 'image.png', {type: 'image/png'});
  const ev = new W.Event('paste', {bubbles: true, cancelable: true});
  ev.clipboardData = {files: [png], items: [], types: ['Files']};
  let nativeGotIt = false; const native = () => { nativeGotIt = true; };
  W.addEventListener('paste', native);
  await React.act(async () => { document.body.dispatchEvent(ev); });
  W.removeEventListener('paste', native);
  await waitFor(() => within(composer).getByTestId('upload-image'));
  assert.ok(ev.defaultPrevented); assert.equal(nativeGotIt, false, 'le composer natif de Hermes ne la reçoit pas');
  v.unmount();
});

test('an older gateway that refuses `attachments` gets the same turn without it (staged images are consumed there)', async () => {
  const f = fixture(); const W = globalThis.window;
  const up = uploadHost(f);
  const base = up.requestProfile; let refused = 0;
  Object.assign(sdk.host, {...up, requestProfile: async (r, m, p) => {
    if (m === 'prompt.submit' && 'attachments' in p) { refused++; throw Error('invalid params for prompt.submit: attachments: Extra inputs are not permitted'); }
    return base(r, m, p);
  }});
  const {v, composer} = await openPilot(f);
  await React.act(async () => { fireEvent.change(within(composer).getByTestId('composer-file-input'), {target: {files: [new W.File([new Uint8Array([1])], 'a.png', {type: 'image/png'})]}}); });
  await waitFor(() => within(composer).getByTestId('upload-image'));
  await React.act(async () => { fireEvent.click(within(composer).getByRole('button', {name: 'Envoyer'})); });
  await waitFor(() => assert.equal(f.calls.filter(c => c[1] === 'prompt.submit').length, 1));
  assert.equal(refused, 1);
  assert.equal(f.calls.filter(c => c[1] === 'image.detach').length, 0, 'image gardée en file pour le tour');
  v.unmount();
});

test('thread report: a delegated thread that ends reports back to the coordinator, which summarizes it in the main chat; typed turns do not',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  let n=0;const p=mod.createProjects(sdk.host,f.ctx,()=>'reportkey-'+(++n));
  await p.load();await p.openMain();
  await p.send('main','Corrige l’export');
  const mainRt=p.state.views.main.runtime;const mainSess=f.sessions[p.record('main').session_id];
  f.emit({type:'message.complete',session_id:mainRt,profile:'default',seq:10,payload:{text:'Je confie.\n```hermes-delegate\n{"bot":"alice","chantier":"export","title":"Export CSV","task":"Corrige l’export."}\n```'}});
  const key=await until(()=>{const t=Object.keys(p.state.project.threads);return t.length===1&&p.record(t[0]).session_id&&t[0];});
  assert.equal(p.record(key).report_pending,true,'delegated turn flagged in project.json');
  const thRt=p.state.views[key].runtime;const before=mainSess.messages.length;
  // the thread finishes → ONE report reaches the real coordinator session
  f.emit({type:'message.complete',session_id:thRt,profile:'alice',seq:1,payload:{text:'Export corrigé, 3 tests verts.\n\nDétails…'}});
  await until(()=>mainSess.messages.length===before+1);
  const sent=mainSess.messages.at(-1).content;
  assert.match(sent,/\[THREAD REPORT thread=thread-reportkey-\S+ bot=alice status=done ref=[0-9a-f]{8} title=Export CSV\]/);
  assert.match(sent,/Export corrigé, 3 tests verts\./);assert.match(sent,/« Export CSV »/);
  const parts=mod.splitPrompt(sent);
  assert.deepEqual(parts.report,{key,bot:'alice',status:'done',title:'Export CSV',answer:'Export corrigé, 3 tests verts.\n\nDétails…'});
  await until(()=>!p.record(key).report_pending&&p.record(key).status==='idle');
  await until(()=>!JSON.parse(f.files['project.json'].text).threads[key].reports_owed);   // delivered: no longer owed
  assert.match(p.record(key).summary,/Export corrigé/);
  // a turn the person types in the thread is NOT reported
  await p.send(key,'Merci, ajoute un test');
  assert.equal(JSON.parse(f.files['project.json'].text).threads[key].report_pending,false,'private even after a reload');
  f.emit({type:'message.complete',session_id:thRt,profile:'alice',seq:2,payload:{text:'Test ajouté.'}});
  await until(()=>p.record(key).summary==='Test ajouté.');
  await new Promise(z=>setTimeout(z,50));
  assert.equal(mainSess.messages.length,before+1,'no report for a typed turn');
  assert.equal(p.record(key).summary_private,true);
  assert.match(p.record(key).delegated_summary,/Export corrigé/);
  // a failed delegated turn reports with status=error
  f.emit({type:'message.complete',session_id:mainRt,profile:'default',seq:11,payload:{text:'```hermes-delegate\n{"bot":"alice","chantier":"export","task":"Relance."}\n```'}});
  await until(()=>p.record(key).report_pending===true);
  await until(()=>!p.state.busy[key]);
  // (a usage-limit stop is continued instead of reported: see the « usage limit » test)
  f.emit({type:'message.complete',session_id:thRt,profile:'alice',seq:3,payload:{status:'error',error:'provider crashed'}});
  await until(()=>mainSess.messages.length===before+2);
  assert.match(mainSess.messages.at(-1).content,/status=error/);assert.match(mainSess.messages.at(-1).content,/provider crashed/);
  p.dispose();
});

test('thread report (Hermes Native): a delegated report the window could not deliver stays owed in project.json and another window sends it once',async()=>{
  // Académie Sophie, 2026-12-29: the Desktop cleared report_pending at the end of a delegated Sophie turn
  // and kept the report only in its own storage; it never reached the coordinator and the
  // Desktop-closed job could not see it any more.
  const f=fixture();Object.assign(sdk.host,f.h);
  let n=0;const p=mod.createProjects(sdk.host,f.ctx,()=>'owedkey-'+(++n));
  await p.load();await p.openMain();
  await p.send('main','Atelier 01');
  const mainRt=p.state.views.main.runtime;const mainSess=f.sessions[p.record('main').session_id];
  f.emit({type:'message.complete',session_id:mainRt,profile:'default',seq:10,payload:{text:'Je confie.\n```hermes-delegate\n{"bot":"alice","chantier":"atelier-01","title":"Atelier 01","task":"Prends ta décision."}\n```'}});
  const key=await until(()=>{const t=Object.keys(p.state.project.threads);return t.length===1&&p.record(t[0]).session_id&&t[0];});
  await until(()=>!p.state.busy.main&&!p.state.views.main.running);
  const before=mainSess.messages.length;
  // the coordinator is busy when the thread ends: the report cannot go now
  mainSess.running=true;p.state.views.main.running=true;
  f.emit({type:'message.complete',session_id:p.state.views[key].runtime,profile:'alice',seq:1,payload:{text:'Ma décision : plan en 3 étapes.'}});
  await until(()=>!p.record(key).report_pending&&p.record(key).status==='idle');
  await new Promise(z=>setTimeout(z,50));
  assert.equal(mainSess.messages.length,before,'not delivered yet');
  const owed=JSON.parse(f.files['project.json'].text).threads[key].reports_owed;
  assert.equal(owed?.length,1,'owed in project.json, not only in this window');
  assert.equal(owed[0].status,'done');assert.match(owed[0].text,/Ma décision/);
  assert.deepEqual(mod.owedReports({reports_owed:owed}),owed);
  // this window goes away with its local queue (reload, closed, another computer)
  p.dispose();mainSess.running=false;
  const p2=mod.createProjects(sdk.host,f.ctx,()=>'owedkey2-'+(++n));
  await p2.load();await p2.openMain();await p2.drainReports();
  await until(()=>mainSess.messages.length===before+1);
  const sent=mainSess.messages.at(-1).content;
  assert.match(sent,new RegExp('^\\[THREAD REPORT thread='+key+' bot=alice status=done ref='+owed[0].ref+' '));
  assert.match(sent,/Ma décision : plan en 3 étapes\./);
  await until(()=>!JSON.parse(f.files['project.json'].text).threads[key].reports_owed);
  await p2.drainReports();await new Promise(z=>setTimeout(z,50));
  assert.equal(mainSess.messages.length,before+1,'sent once');
  p2.dispose();
});

test('thread report: request the missing result once on receipt, without re-running the thread',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const notifications=[];
  f.ctx.os={notify:notice=>notifications.push(notice)};
  const entry={key:'thread-aaaa1111',bot:'alice',title:'Calcul',status:'done',text:'37 × 13 = 481.',at:'t'};
  f.ctx.storage.get=(k,d)=>k.startsWith('reports:')?[entry]:d;
  const p=mod.createProjects(sdk.host,f.ctx,()=>'receipt1234');
  await p.load();await p.setNotify('off');await p.openMain();await p.drainReports();
  const main=f.sessions[p.record('main').session_id];
  const ack=seq=>{
    const text='Calcul — résultat vérifié et consigné.';
    main.messages.push({role:'assistant',content:text});
    f.emit({type:'message.complete',session_id:main.rt,profile:'default',seq,payload:{text}});
  };
  ack(1);
  await until(()=>main.messages.length===3);
  assert.match(main.messages[2].content,/Suivi automatique du projet/);
  assert.equal(mod.receiptOnly('Résultat vérifié, 481.',entry.text),false);
  assert.equal(mod.receiptOnly('Vérifié, vert.','Vert.'),false);
  await until(()=>!p.state.busy.main);
  ack(2);
  await new Promise(resolve=>setTimeout(resolve,30));
  assert.equal(main.messages.length,4);
  assert.deepEqual(notifications,[],'the reply stays in chat when OS notifications are off');
  p.dispose();
});

test('project receipt recognizes inflections without asking twice for a visible result',()=>{
  for(const reply of ['Les deux retours sont vérifiés et consignés.', 'Réponses reçues.', 'Vérifiée et notée.'])
    assert.equal(mod.receiptOnly(reply,'La couleur est le vert.'),true,reply);
  assert.equal(mod.receiptOnly('Vérifiés, les deux sont verts.', 'Les feux sont verts.'),false);
  assert.equal(mod.receiptOnly('Reçus, total 42.', '42'),false);
  assert.equal(mod.receiptOnly('Réponses consignées. Relancer ?', 'Vert'),false);
});

for(const outcome of ['receipt','answer','newer','other-session','other-report']) test('project receipt survives a reopen only for the last matching report: '+outcome,async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const entry={key:'thread-aaaa1111',bot:'alice',title:'Calcul',status:'done',text:'37 × 13 = 481.',at:'t'};
  const data=new Map([['reports:test',[entry]]]);
  f.ctx.storage={get:(k,d)=>data.has(k)?structuredClone(data.get(k)):d,set:(k,v)=>data.set(k,structuredClone(v))};
  let n=0;
  const make=()=>mod.createProjects(sdk.host,f.ctx,()=>'reopen-'+(++n));
  const p=make();
  await p.load();await p.openMain();await p.drainReports();
  const main=f.sessions[p.record('main').session_id];
  assert.equal(main.messages.length,1);
  const envelope=main.messages[0].content;
  assert.match(envelope,/THREAD REPORT/);
  p.dispose();
  main.messages.push({role:'assistant',content:outcome==='answer'?'Vérifié, 481.':'Retour vérifié et consigné.'});
  if(outcome==='newer')main.messages.push({role:'user',content:'Autre question'},{role:'assistant',content:'Reçu.'});
  if(outcome==='other-session'){
    const file=f.files['project.json'],doc=JSON.parse(file.text);
    doc.main.session_id='different';
    f.sessions.different={...main,rt:'rt-different'};
    file.text=JSON.stringify(doc);
  }
  if(outcome==='other-report')main.messages[0].content=envelope.replace('481','482');
  const count=main.messages.length;
  const stale=make();
  await stale.load();await stale.openMain();
  for(let i=0;i<2;i++){
    const next=make();
    await next.load();await next.openMain();await next.drainReports();
    if(i===0&&outcome==='receipt'){
      assert.equal(main.messages.length,count+1);
      assert.match(main.messages.at(-1).content,/Suivi automatique du projet/);
      assert.ok(!main.messages.at(-1).content.includes('481'));
      main.messages.push({role:'assistant',content:'Retour vérifié.'});
    }
    next.dispose();
  }
  await stale.drainReports();
  stale.dispose();
  assert.equal(main.messages.length,count+(outcome==='receipt'?2:0));
  assert.equal(main.messages.filter(m=>m.content.includes('[THREAD REPORT thread=')).length,1);
});

for (const delivered of [false,true]) test('thread report retry checks durable history after lost acknowledgement, delivered='+delivered,async()=>{
  const f=fixture(),request=f.h.requestProfile;
  let failed=false;
  f.h.requestProfile=async(r,m,params)=>{
    if(m==='prompt.submit'&&!failed){
      failed=true;
      if(delivered) await request(r,m,params);
      throw Error('offline');
    }
    return request(r,m,params);
  };
  Object.assign(sdk.host,f.h);
  const entry={key:'thread-aaaa1111',bot:'alice',title:'Calcul',status:'done',text:'Résultat 42',at:'t'};
  f.ctx.storage.get=(k,d)=>k.startsWith('reports:')?[entry]:d;
  const p=mod.createProjects(sdk.host,f.ctx,()=>'retry1234');
  await p.load();await p.openMain();
  const main=f.sessions[p.record('main').session_id];
  await p.drainReports();
  assert.equal(failed,true);
  assert.equal(main.messages.length,delivered?1:0);
  await p.drainReports();
  assert.equal(main.messages.length,1);
  assert.equal(p.state.views.main.uncertain,false);
  assert.match(main.messages[0].content,/Résultat 42/);
  await p.drainReports();
  assert.equal(main.messages.length,1);
  p.dispose();
});

test('thread report catch-up: a delegated thread that ended while the project was closed is reconciled and reported on open',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  f.sessions['stored-main']={rt:'rt-main',profile:'default',messages:[{role:'user',content:'go'},{role:'assistant',content:'Je confie.'}],title:'Coordinateur'};
  f.sessions['stored-th']={rt:'rt-th',profile:'alice',messages:[{role:'user',content:'Corrige.'},{role:'assistant',content:'Les deux correctifs sont faits.'}],title:'Correctifs'};
  f.files['project.json'].text=JSON.stringify({id:'test',fixture_id:'c58082f6-b4b6',name:'Test Lot 0',bots:['alice','bob'],default_bot:'alice',
    main:{session_id:'stored-main',bot:'default',route:{connectionId:'local',profile:'default',targetProfile:'default'},status:'idle',title:'Coordinateur',cwd:'/srv/hermes-projects/test'},
    threads:{'thread-aaaa1111':{session_id:'stored-th',bot:'alice',route:{connectionId:'local',profile:'alice',targetProfile:'alice'},status:'active',title:'Correctifs',summary:'',cwd:'/srv/hermes-projects/test'}},
    chantiers:{correctifs:'thread-aaaa1111'}});
  const p=mod.createProjects(sdk.host,f.ctx,()=>'x'+Math.random().toString(16).slice(2,10));
  await p.load();await p.openMain();await p.drainReports();
  await until(()=>p.record('thread-aaaa1111').status==='idle');
  assert.match(p.record('thread-aaaa1111').summary,/Les deux correctifs/);
  await until(()=>f.sessions['stored-main'].messages.some(m=>/THREAD REPORT thread=thread-aaaa1111 bot=alice status=done/.test(m.content)));
  assert.equal(f.sessions['stored-main'].messages.filter(m=>/THREAD REPORT/.test(m.content)).length,1,'reported once');
  p.dispose();
});

test('thread report catch-up keeps a personal turn private on a delegated chantier',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  let n=0;
  const make=()=>mod.createProjects(sdk.host,f.ctx,()=>'personal-'+(++n));
  const p=make();
  await p.load();await p.openMain();
  const key=await p.newThread('alice','Calcul','Un essai',[]);
  const main=f.sessions[p.record('main').session_id];
  const session=f.sessions[p.record(key).session_id];
  const file=f.files['project.json'], project=JSON.parse(file.text);
  project.chantiers={calcul:key};
  file.text=JSON.stringify(project);
  p.dispose();
  session.messages.push({role:'assistant',content:'Réponse privée.\n```hermes-memory\n{"remember":"Secret local"}\n```'});
  const resumed=make();
  await resumed.load();await resumed.openMain();
  await until(()=>resumed.record(key).summary==='Réponse privée.');
  await resumed.drainReports();
  assert.equal(main.messages.length,0);
  assert.ok(!f.files['MEMORY.md']?.text?.includes('Secret local'));
  await resumed.send('main','Bilan ?');
  assert.match(main.messages.at(-1).content,/Calcul/);
  assert.ok(!main.messages.at(-1).content.includes('Réponse privée.'),'private summary leaked on context refresh');
  resumed.dispose();
});

test('supervisor relaunch: reopening before admission never reports the previous answer',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  let n=0;
  const make=()=>mod.createProjects(sdk.host,f.ctx,()=>'ticket-'+(++n));
  const p=make();
  await p.load();await p.openMain();
  const key=await p.newThread('alice','Calcul','Question privée',[]);
  const main=f.sessions[p.record('main').session_id], thread=f.sessions[p.record(key).session_id];
  p.dispose();
  thread.messages.push({role:'assistant',content:'Ancienne réponse.'});
  const project=JSON.parse(f.files['project.json'].text), rec=project.threads[key];
  Object.assign(rec,{status:'active',report_pending:true,report_turn:'next',relaunch_seq:0});
  f.files['project.json']={text:JSON.stringify(project),sha256:'claimed'};
  const reopened=make();
  await reopened.load();await reopened.openMain();
  await new Promise(resolve=>setTimeout(resolve,40));
  assert.equal(main.messages.length,0,'no stale report');
  assert.equal(reopened.record(key).relaunch_seq,0);
  await assert.rejects(reopened.send(key,'Nouvelle question'),/en cours/);
  thread.messages.push({role:'user',content:'Calcule.'},{role:'assistant',content:'42'});
  main.messages.push({role:'assistant',content:'Calcul terminé, 42.'});
  delete rec.relaunch_seq;delete rec.report_pending;
  Object.assign(rec,{status:'idle',summary:'42'});
  f.files['project.json']={text:JSON.stringify(project),sha256:'settled'};
  assert.equal(await reopened.pollExternal(),true);
  assert.equal(reopened.record(key).summary,'42');
  assert.equal(reopened.state.views.main.messages.at(-1).content,'Calcul terminé, 42.');
  assert.equal(main.messages.length,1,'supervisor already delivered');
  reopened.dispose();
});

test('ACP: fold a delivered report only after a matching final reply, keep the source accessible', () => {
  const key='thread-bbbb2222', title='Vérification du panneau', answer='Le calcul donne **6 926**.\n\nVérification faite.';
  const record={title,harness:'claude-code',transport:'acp',status:'idle'};
  const envelope=(status='done',text=answer)=>({role:'user',content:mod.wrapThreadReport({key,bot:'default',title,status,text})});
  const response={role:'assistant',content:title+' — résultat de Claude Code : 6 926.'};
  const draw=(messages,rec=record)=>React.createElement(mod.Transcript,{view:{messages},project:{threads:{[key]:rec}},name:'Jarvis'});
  const v=render(draw([envelope()]));
  assert.ok(v.getByTestId('report-answer'));
  const delivered=()=>draw([envelope(),response]);
  v.rerender(delivered());
  assert.equal(v.queryByTestId('report-answer'),null);
  assert.equal(v.container.textContent.split('6 926').length,2,'one visible result');
  assert.ok(v.getByTestId('thread-link'));
  fireEvent.click(v.getByRole('button',{name:'Voir tout le retour'}));
  v.rerender(delivered());
  assert.match(v.getByTestId('report-answer').textContent,/Vérification faite/);
  fireEvent.click(v.getByRole('button',{name:'Réduire'}));
  assert.equal(v.queryByTestId('report-answer'),null);
  for(const status of ['error','waiting','blocked','review']){
    v.rerender(draw([envelope(status),response]));
    assert.ok(v.getByTestId('report-answer'),status);
  }
  for(const content of [title+' reçu.',title+' : 6 9260.', 'Autre fil : 6 926.', '']){
    v.rerender(draw([envelope(),{role:'assistant',content}]));
    assert.ok(v.getByTestId('report-answer'),content);
  }
  v.rerender(draw([envelope(),{role:'user',content:'Message suivant'},response]));
  assert.ok(v.getByTestId('report-answer'));
  v.rerender(draw([response,envelope()]));
  assert.ok(v.getByTestId('report-answer'),'a reply before a report is not its answer');
  v.rerender(draw([envelope('done','Premier résultat'),envelope(),response]));
  assert.equal(v.getAllByTestId('report-answer').length,1);
  assert.equal(v.getByTestId('report-answer').textContent,'Premier résultat');
  v.rerender(delivered());
  v.rerender(draw([envelope(),response],{...record,status:'active'}));
  assert.equal(v.queryByTestId('report-answer')?.textContent,undefined,'a private follow-up must not reopen a delivered report');
  v.rerender(draw([envelope('done','4055'),{role:'assistant',content:title+' : 4055.'}]));
  assert.equal(v.queryByTestId('report-answer'),null);
  v.unmount();
});

test('thread report row: the coordinator chat shows « Retour du fil » with a button that opens the thread on the right',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const report=mod.wrapThreadReport({key:'thread-bbbb2222',bot:'alice',title:'Export CSV',status:'done',text:'Export corrigé.'});
  f.sessions['stored-main']={rt:'rt-main',profile:'default',messages:[{role:'user',content:report},{role:'assistant',content:'Alice a corrigé l’export : voir le fil Export CSV.'}],title:'Coordinateur'};
  f.sessions['stored-th']={rt:'rt-th',profile:'alice',messages:[{role:'user',content:'Corrige.'},{role:'assistant',content:'Export corrigé.'}],title:'Export CSV'};
  f.files['project.json'].text=JSON.stringify({id:'test',fixture_id:'c58082f6-b4b6',name:'Test Lot 0',bots:['alice','bob'],default_bot:'alice',
    main:{session_id:'stored-main',bot:'default',route:{connectionId:'local',profile:'default',targetProfile:'default'},status:'idle',title:'Coordinateur',cwd:'/srv/hermes-projects/test'},
    threads:{'thread-bbbb2222':{session_id:'stored-th',bot:'alice',route:{connectionId:'local',profile:'alice',targetProfile:'alice'},status:'idle',title:'Export CSV',summary:'Export corrigé.',cwd:'/srv/hermes-projects/test'}},
    chantiers:{export:'thread-bbbb2222'}});
  const pc=mod.createProjects(sdk.host,f.ctx,()=>'y'+Math.random().toString(16).slice(2,10));
  const v=render(React.createElement(mod.ProjectsPage,{ctx:f.ctx,controller:pc}));
  await waitFor(()=>v.getByRole('button',{name:'Ouvrir Projet d’origine'}));
  fireEvent.click(v.getByRole('button',{name:'Ouvrir Projet d’origine'}));
  const row=await waitFor(()=>v.getByTestId('thread-report'));
  assert.equal(row.getAttribute('aria-label'),'Retour du fil « Export CSV » (Alice) · terminé');
  const link=within(row).getByTestId('thread-link');
  assert.match(link.textContent,/^\s*Export CSV/);
  assert.ok(!/⌒/.test(link.textContent),'no spinner-like glyph');
  assert.match(within(row).getByTestId('report-answer').textContent,/Export corrigé\./,'the thread\'s answer is shown as text');
  assert.ok(!/THREAD REPORT|Réponse finale du fil/.test(row.textContent),'no raw envelope');
  assert.equal(within(row).queryByTestId('thread-peek'),null);
  fireEvent.mouseEnter(link);
  const peek=within(row).getByTestId('thread-peek');
  assert.match(within(peek).getByTestId('peek-status').textContent,/Terminé/);
  assert.match(peek.textContent,/Export CSV/);assert.match(peek.textContent,/Alice/);
  assert.match(within(peek).getByTestId('peek-gist').textContent,/Export corrigé\./);
  assert.ok(!/résultat exact/.test(v.getByRole('region',{name:'Agent principal'}).textContent),'the instruction to the coordinator is not shown as a user bubble');
  // the coordinator's own message names the thread → a link to it, too
  const mentions=await waitFor(()=>v.getByTestId('thread-mentions'));
  assert.equal(within(mentions).getByTestId('thread-link').getAttribute('data-thread'),'thread-bbbb2222');
  assert.ok(within(mentions).getByTestId('thread-link').querySelector('[data-tone]'),'a named thread shows its state dot, not a spinner');
  fireEvent.click(within(peek).getByRole('button',{name:'Ouvrir le fil'}));
  await waitFor(()=>v.getByRole('button',{name:'Retour aux fils'}));
  const draft=await v.findByPlaceholderText(/Alice…/);
  fireEvent.change(draft,{target:{value:'Brouillon privé'}});
  fireEvent.click(v.getByRole('button',{name:'Retour à Agent principal'}));
  assert.equal(document.activeElement,row);
  assert.equal(draft.value,'Brouillon privé');
  assert.equal(f.sessions['stored-main'].messages.length,2);
  v.unmount();pc.dispose();
});

test('fil : liens de PR détectés (toute forge), fils cités, long retour replié, délégation = lien avec bulle', () => {
  assert.deepEqual(mod.prLinks('voir https://github.com/o/r/pull/22, https://gitlab.example/g/p/-/merge_requests/7 et https://github.com/o/r/pull/22 ; pas https://github.com/o/r/issues/3'),
    [{url:'https://github.com/o/r/pull/22',label:'#22'},{url:'https://gitlab.example/g/p/-/merge_requests/7',label:'#7'}]);
  const threads={'thread-a':{title:'Export CSV'},'thread-b':{title:'Recette B'},'thread-c':{title:'ok'}};
  assert.deepEqual(mod.mentionedThreads('Le fil export csv est fini, Recette B aussi. ok.',threads,['thread-b']).map(x=>x.key),['thread-a'],'title match, skip, 4 letters minimum');
  const long='Début. '+'x'.repeat(900)+' FIN';
  const v=render(React.createElement(mod.ReportCard,{report:{key:'thread-a',bot:'alice',status:'done',title:'Export CSV',answer:long+'\nPR : https://github.com/o/r/pull/9'},onOpenThread:()=>{}}));
  assert.ok(!/FIN/.test(v.getByTestId('report-answer').textContent),'folded');
  fireEvent.click(v.getByRole('button',{name:'Voir tout le retour'}));
  assert.match(v.getByTestId('report-answer').textContent,/FIN/);
  fireEvent.mouseEnter(v.getByTestId('thread-link'));
  const pr=v.getByTestId('card-pr');assert.equal(pr.textContent,'#9');assert.equal(pr.getAttribute('href'),'https://github.com/o/r/pull/9');assert.equal(pr.getAttribute('target'),'_blank');
  assert.ok(v.getByRole('button',{name:'Voir la PR'}));
  v.unmount();
});

test('thread report: envelope from the Desktop-closed script (other language, leading blank, long answer) is recognized', () => {
  const env='\n[THREAD REPORT thread=thread-dddd4444 bot=bob status=error ref=0a1b2c3d title=Recette B]\nThe thread “Recette B” (Bob) you delegated has failed.\n\nFinal answer of the thread:\nLigne 1\n- point **gras**\n[/THREAD REPORT]\n';
  const r=mod.splitPrompt(env).report;
  assert.ok(r,'recognized');
  assert.deepEqual([r.key,r.bot,r.status,r.title,r.answer],['thread-dddd4444','bob','error','Recette B','Ligne 1\n- point **gras**']);
  const own=mod.unwrapThreadReport(mod.wrapThreadReport({key:'thread-eeee5555',bot:'alice',title:'T',status:'done',text:'Fait.\n```hermes-delegate\n{}\n```'}));
  assert.equal(own.answer,'Fait.');
  assert.equal(mod.unwrapThreadReport('Bonjour [THREAD REPORT thread=x bot=y status=done title=z]\nfoo\n[/THREAD REPORT]'),null,'only at the start of the message');
});

test('thread report ref: same hash as scripts/project-retour.py; a report already posted (Desktop closed) is not posted again',async()=>{
  assert.equal(mod.reportRef('Les deux correctifs sont faits.'),'bfaf7692');
  assert.equal(mod.reportRef('  Éé — ok\r\n'),'81b9b0b3');
  const f=fixture();Object.assign(sdk.host,f.h);
  const done=mod.wrapThreadReport({key:'thread-cccc3333',bot:'alice',title:'Correctifs',status:'done',text:'Les deux correctifs sont faits.'});
  assert.match(done,/ ref=bfaf7692 /);
  f.sessions['stored-main']={rt:'rt-main',profile:'default',messages:[{role:'user',content:done},{role:'assistant',content:'Résumé.'}],title:'Coordinateur'};
  f.sessions['stored-th']={rt:'rt-th',profile:'alice',messages:[{role:'user',content:'Corrige.'},{role:'assistant',content:'Les deux correctifs sont faits.'}],title:'Correctifs'};
  f.files['project.json'].text=JSON.stringify({id:'test',fixture_id:'c58082f6-b4b6',name:'Test Lot 0',bots:['alice','bob'],default_bot:'alice',
    main:{session_id:'stored-main',bot:'default',route:{connectionId:'local',profile:'default',targetProfile:'default'},status:'idle',title:'Coordinateur',cwd:'/srv/hermes-projects/test'},
    threads:{'thread-cccc3333':{session_id:'stored-th',bot:'alice',route:{connectionId:'local',profile:'alice',targetProfile:'alice'},status:'active',report_pending:true,title:'Correctifs',summary:'',cwd:'/srv/hermes-projects/test'}},
    chantiers:{correctifs:'thread-cccc3333'}});
  const p=mod.createProjects(sdk.host,f.ctx,()=>'z'+Math.random().toString(16).slice(2,10));
  await p.load();await p.openMain();
  await until(()=>p.record('thread-cccc3333').status==='idle'&&!p.record('thread-cccc3333').report_pending);
  await p.drainReports();await new Promise(z=>setTimeout(z,30));await p.drainReports();
  assert.equal(f.sessions['stored-main'].messages.filter(m=>/THREAD REPORT/.test(m.content)).length,1,'not posted twice');
  p.dispose();
});

test('coordinator autonomy: rules say delegate without waiting for a go; context re-sent every 12 turns and when the rules change',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const p=mod.createProjects(sdk.host,f.ctx,()=>'auto'+Math.random().toString(16).slice(2,10));
  await p.load();await p.openMain();
  const sess=()=>f.sessions[p.record('main').session_id].messages;
  let seq=100;
  const turn=async txt=>{await p.send('main',txt);f.emit({type:'message.complete',session_id:p.state.views.main.runtime,profile:'default',seq:++seq,payload:{text:'ok'}});await until(()=>p.state.views.main.running===false&&!p.state.busy.main);};
  await turn('t0');
  assert.match(sess()[0].content,/n’attends pas de « go »/);assert.match(sess()[0].content,/UNE question claire oui\/non/);
  for(let i=1;i<=13;i++) await turn('t'+i);
  const withCtx=sess().map((m,i)=>/\[Contexte du projet/.test(m.content)?i:-1).filter(i=>i>=0);
  assert.deepEqual(withCtx,[0,13],'context at the first turn, then again after 12 turns without it');
  p.dispose();
});

test('back-and-forth: coordinator relaunches the same thread automatically, at most MAX_AUTO_ROUNDS times; the person stepping in resets it; a directive never runs twice',async()=>{
  assert.equal(mod.delegationRef({bot:'alice',chantier:'export',task:' Ajoute un test. '}),'1d541752','same ref as scripts/project-retour.py');
  const f=fixture();Object.assign(sdk.host,f.h);
  let n=0;const p=mod.createProjects(sdk.host,f.ctx,()=>'loopkey-'+(++n));
  await p.load();await p.openMain();
  await p.send('main','Corrige l’export');
  const mainRt=p.state.views.main.runtime;let seq=10;
  const coord=async txt=>{f.emit({type:'message.complete',session_id:mainRt,profile:'default',seq:++seq,payload:{text:txt}});};
  await coord('```hermes-delegate\n{"bot":"alice","chantier":"export","title":"Export","task":"Corrige."}\n```');
  const key=await until(()=>{const t=Object.keys(p.state.project.threads);return t.length===1&&p.record(t[0]).session_id&&t[0];});
  const th=f.sessions[p.record(key).session_id];const thRt=p.state.views[key].runtime;let tseq=0;
  await until(()=>!p.state.busy[key]&&!p.state.busy.new);
  // the thread ends → report → the coordinator relaunches the same thread, again and again
  for(let i=1;i<=mod.MAX_AUTO_ROUNDS;i++){
    f.emit({type:'message.complete',session_id:thRt,profile:'alice',seq:++tseq,payload:{text:'Même réponse.'}});
    await until(()=>p.state.views.main.running===true);
    await coord('Suite.\n```hermes-delegate\n{"bot":"alice","chantier":"export","task":"Étape '+(i+1)+'."}\n```');
    await until(()=>th.messages.some(m=>m.content.includes('Étape '+(i+1)+'.')));
    await until(()=>p.record(key).auto_rounds===i&&!p.state.busy[key]);
  }
  const reports=f.sessions[p.record('main').session_id].messages.filter(m=>m.content.includes('[THREAD REPORT '));
  assert.equal(reports.length,mod.MAX_AUTO_ROUNDS,'one delivery per turn even with identical text');
  assert.equal(new Set(reports.map(m=>m.content.match(/ ref=([0-9a-f]{8}) /)[1])).size,reports.length);
  // limit reached: the next relaunch is not sent, a notice says why
  f.emit({type:'message.complete',session_id:thRt,profile:'alice',seq:++tseq,payload:{text:'Encore.'}});
  await until(()=>p.state.views.main.running===true);
  const before=th.messages.length;
  await coord('```hermes-delegate\n{"bot":"alice","chantier":"export","task":"Étape de trop."}\n```');
  await until(()=>p.state.delegations.some(d=>d.error&&/arrêté après 6 relances/.test(d.error)));
  assert.equal(th.messages.length,before,'no 7th relaunch');
  // the same directive replayed (reload, catch-up) never runs twice
  await coord('Suite.\n```hermes-delegate\n{"bot":"alice","chantier":"export","task":"Étape 2."}\n```');
  await new Promise(z=>setTimeout(z,50));
  assert.equal(th.messages.filter(m=>m.content.includes('Étape 2.')).length,1);
  // the person writes to the coordinator → counters back to zero
  await until(()=>p.state.views.main.running===false&&!p.state.busy.main);
  await p.send('main','Continue encore un peu');
  await until(()=>p.record(key).auto_rounds===0);
  p.dispose();
});

test('fil occupé : la consigne du coordinateur attend la fin du tour (pas de « tour déjà en cours »), puis part une seule fois',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  let n=0;const p=mod.createProjects(sdk.host,f.ctx,()=>'busykey-'+(++n));
  await p.load();await p.openMain();
  await p.send('main','Corrige l’export');
  const mainRt=p.state.views.main.runtime;let seq=10;
  const coord=async txt=>{f.emit({type:'message.complete',session_id:mainRt,profile:'default',seq:++seq,payload:{text:txt}});};
  await coord('```hermes-delegate\n{"bot":"alice","chantier":"export","title":"Export","task":"Corrige."}\n```');
  const key=await until(()=>{const t=Object.keys(p.state.project.threads);return t.length===1&&p.record(t[0]).session_id&&t[0];});
  const th=f.sessions[p.record(key).session_id];const thRt=p.state.views[key].runtime;
  await until(()=>!p.state.busy[key]&&!p.state.busy.new);
  // the thread is still working (its first turn has not ended) and the coordinator relaunches it
  th.running=true;p.state.views[key].running=true;
  await until(()=>p.state.views.main.running===false&&!p.state.busy.main);
  await p.send('main','Et ajoute un test');
  await coord('```hermes-delegate\n{"bot":"alice","chantier":"export","task":"Ajoute un test."}\n```');
  await until(()=>p.state.delegations.some(d=>d.queued));
  assert.ok(!p.state.delegations.some(d=>d.error),'no refusal');
  assert.deepEqual(p.record(key).pending_followups.map(x=>x.task),['Ajoute un test.']);
  assert.ok(!th.messages.some(m=>m.content.includes('Ajoute un test.')),'not sent during the turn');
  // the turn ends → the waiting instruction goes out, once
  th.running=false;f.emit({type:'message.complete',session_id:thRt,profile:'alice',seq:1,payload:{text:'Corrigé.'}});
  await until(()=>th.messages.some(m=>m.content.includes('Ajoute un test.')));
  await until(()=>!p.record(key).pending_followups);
  assert.equal(th.messages.filter(m=>m.content.includes('Ajoute un test.')).length,1);
  p.dispose();
});

test('catch-up on open: a relaunch the coordinator wrote while Desktop was closed runs once; old history is only recorded',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const old='```hermes-delegate\n{"bot":"alice","chantier":"correctifs","task":"Ancienne consigne."}\n```';
  f.sessions['stored-main']={rt:'rt-main',profile:'default',messages:[{role:'user',content:'go'},{role:'assistant',content:old}],title:'Coordinateur'};
  f.sessions['stored-th']={rt:'rt-th',profile:'alice',messages:[{role:'user',content:'Ancienne consigne.'},{role:'assistant',content:'Fait.'}],title:'Correctifs'};
  const pj={id:'test',fixture_id:'c58082f6-b4b6',name:'Test Lot 0',bots:['alice','bob'],default_bot:'alice',
    main:{session_id:'stored-main',bot:'default',route:{connectionId:'local',profile:'default',targetProfile:'default'},status:'idle',title:'Coordinateur',cwd:'/srv/hermes-projects/test'},
    threads:{'thread-eeee5555':{session_id:'stored-th',bot:'alice',route:{connectionId:'local',profile:'alice',targetProfile:'alice'},status:'idle',title:'Correctifs',summary:'Fait.',cwd:'/srv/hermes-projects/test'}},
    chantiers:{correctifs:'thread-eeee5555'}};
  f.files['project.json'].text=JSON.stringify(pj);
  let p=mod.createProjects(sdk.host,f.ctx,()=>'c'+Math.random().toString(16).slice(2,10));
  await p.load();await p.openMain();await p.catchUpDelegations();
  await until(()=>Array.isArray(p.state.project.main.delegated_refs));
  assert.equal(f.sessions['stored-th'].messages.length,2,'history never replayed (first run only records)');
  p.dispose();
  // Desktop closed: the coordinator answered a report with a relaunch
  f.sessions['stored-main'].messages.push({role:'user',content:'[THREAD REPORT …]'},{role:'assistant',content:'Je relance.\n```hermes-delegate\n{"bot":"alice","chantier":"correctifs","task":"Ajoute les tests."}\n```'});
  p=mod.createProjects(sdk.host,f.ctx,()=>'d'+Math.random().toString(16).slice(2,10));
  await p.load();await p.openMain();await p.catchUpDelegations();
  await until(()=>f.sessions['stored-th'].messages.some(m=>m.content.includes('Ajoute les tests.')));
  await until(()=>p.record('thread-eeee5555').report_pending===true&&p.record('thread-eeee5555').auto_rounds===1);
  await new Promise(z=>setTimeout(z,30));await p.catchUpDelegations();await new Promise(z=>setTimeout(z,30));
  assert.equal(f.sessions['stored-th'].messages.filter(m=>m.content.includes('Ajoute les tests.')).length,1,'once');
  p.dispose();
});

// ---------------------------------------------------------------------------
// Gallery redesign (0.7.0): header + « Nouveau projet », search, sort, pinned first, rich cards.
function galleryFixture(rows) {
  const w = workdirFixture();
  const store = {};
  const ctx = {...w.ctx, storage: {get: (k, d) => (k in store ? store[k] : d), set: (k, v) => { store[k] = v; }},
    rest: async (path, o) => (path === '/projects' && !o?.method) ? {projects: rows} : w.ctx.rest(path, o)};
  return {...w, ctx, store};
}
const iso = minutesAgo => new Date(Date.now() - minutesAgo * 60000).toISOString();

test('gallery: projectThreadStats buckets threads like the thread list; sortProjects by activity or name', () => {
  const s = mod.projectThreadStats({threads: [{status: 'active'}, {status: 'creating', unread: true}, {status: 'idle', review: 'awaiting_input'}, {status: 'error'}, {status: 'idle', review: 'ready_review', unread: true}, {status: 'idle'}, null]});
  assert.equal(s.total, 6); assert.equal(s.unread, 2);
  assert.deepEqual(s.counts, {waiting: 1, blocked: 0, error: 1, review: 1, running: 2, done: 1, closed: 0});
  assert.deepEqual(mod.projectThreadStats({}).total, 0);
  const list = [{name: 'beta', updated_at: iso(60)}, {name: 'Alpha', updated_at: iso(5)}, {name: 'gamma'}];
  assert.deepEqual(mod.sortProjects(list).map(e => e.name), ['Alpha', 'beta', 'gamma']);
  assert.deepEqual(mod.sortProjects(list, 'name').map(e => e.name), ['Alpha', 'beta', 'gamma']);
  assert.deepEqual(mod.sortProjects([{name: 'b', updated_at: iso(1)}, {name: 'a', updated_at: iso(90)}]).map(e => e.name), ['b', 'a']);
});

test('gallery: header with Nouveau projet, rich cards (goal, repo, coordinator, thread states, unread, activity), search, sort, pinned section', async () => {
  const rows = [
    {id: 'test', name: 'Projet d’origine', coordinator: 'default', session: null, threads: [], updated_at: iso(3000)},
    {id: 'crm', name: 'CRM', coordinator_bot: 'alice', goal: 'Refaire le CRM des électros', repo_url: 'https://github.com/acme/crm.git', repo_branch: 'main', updated_at: iso(120),
      threads: [{status: 'active'}, {status: 'active'}, {status: 'idle', review: 'awaiting_input'}, {status: 'idle', unread: true}]},
    {id: 'hermes-dev', name: 'Hermes Dev', coordinator_bot: 'bob', workdir: '/home/u/Dev/hermes/agent', updated_at: iso(2), threads: [{status: 'error'}]},
    {id: 'vieux', name: 'Vieux', archived: true, threads: []}
  ];
  const g = galleryFixture(rows); Object.assign(sdk.host, g.h);
  const v = render(React.createElement(mod.ProjectsPage, {ctx: g.ctx}));
  await waitFor(() => v.getByRole('button', {name: 'Ouvrir CRM'}));
  // Header: page title and a visible primary action.
  assert.equal(v.getByRole('heading', {level: 1}).textContent, 'Projets');
  const header = v.getByTestId('gallery-header');
  assert.ok(within(header).getByRole('button', {name: 'Nouveau projet'}));
  // Rich card.
  const crm = v.getByRole('button', {name: 'Ouvrir CRM'});
  assert.match(crm.textContent, /Refaire le CRM des électros/);
  assert.match(crm.textContent, /acme\/crm · main/);
  assert.match(crm.textContent, /Alice/, 'coordinator label comes from the project, not a fixed name');
  assert.match(crm.textContent, /4 fils/);
  assert.match(crm.textContent, /2 en cours/);
  assert.match(crm.textContent, /1 attend ta réponse/);
  assert.match(within(crm).getByTestId('card-unread').textContent, /1 nouveau retour/);
  assert.match(crm.textContent, /Actif il y a 2 h/);
  const dev = v.getByRole('button', {name: 'Ouvrir Hermes Dev'});
  assert.match(dev.textContent, /…\/hermes\/agent/);
  assert.match(dev.textContent, /1 en erreur/);
  assert.match(v.getByRole('button', {name: 'Ouvrir Projet d’origine'}).textContent, /Pas encore de description/);
  // Recent activity first; archived hidden; Archived tab offered.
  const order = () => v.getAllByRole('button', {name: /^Ouvrir /}).map(b => b.getAttribute('aria-label'));
  assert.deepEqual(order(), ['Ouvrir Hermes Dev', 'Ouvrir CRM', 'Ouvrir Projet d’origine']);
  assert.equal(v.queryByRole('button', {name: 'Ouvrir Vieux'}), null);
  assert.ok(v.getByText('Archivés (1)'));
  // Sort by name.
  fireEvent.change(v.getByRole('combobox', {name: 'Trier les projets'}), {target: {value: 'name'}});
  assert.deepEqual(order(), ['Ouvrir CRM', 'Ouvrir Hermes Dev', 'Ouvrir Projet d’origine']);
  // Search on name, goal, repo, folder.
  const search = v.getByLabelText('Rechercher un projet');
  fireEvent.change(search, {target: {value: 'électros'}});
  assert.deepEqual(order(), ['Ouvrir CRM']);
  fireEvent.change(search, {target: {value: 'hermes/agent'}});
  assert.deepEqual(order(), ['Ouvrir Hermes Dev']);
  fireEvent.change(search, {target: {value: 'zzz'}});
  assert.match(v.getByRole('status').textContent, /Aucun projet ne correspond à « zzz »/);
  fireEvent.change(search, {target: {value: ''}});
  // Pinned section first.
  fireEvent.click(v.getByRole('button', {name: 'Épingler Projet d’origine dans Chats'}));
  await waitFor(() => v.getByRole('region', {name: 'Épinglés'}));
  assert.deepEqual(within(v.getByRole('region', {name: 'Épinglés'})).getAllByRole('button', {name: /^Ouvrir /}).map(b => b.getAttribute('aria-label')), ['Ouvrir Projet d’origine']);
  assert.ok(v.getByRole('region', {name: 'Tous les projets'}));
  // « Nouveau projet » opens a dialog with the creation form.
  fireEvent.click(within(header).getByRole('button', {name: 'Nouveau projet'}));
  const dlg = await waitFor(() => v.getByRole('dialog', {name: 'Nouveau projet'}));
  assert.ok(within(dlg).getByLabelText('Nom du projet'));
  fireEvent.click(within(dlg).getByRole('button', {name: 'Annuler'}));
  await waitFor(() => assert.equal(v.queryByRole('dialog'), null));
  v.unmount();
});

test('gallery: empty install shows a real empty state with a create button', async () => {
  const g = galleryFixture([]); Object.assign(sdk.host, g.h);
  const v = render(React.createElement(mod.ProjectsPage, {ctx: g.ctx}));
  const empty = await waitFor(() => v.getByTestId('gallery-empty'));
  assert.match(empty.textContent, /Aucun projet pour l’instant/);
  assert.equal(v.queryByRole('combobox', {name: 'Trier les projets'}), null);
  fireEvent.click(within(empty).getByRole('button', {name: 'Créer un projet'}));
  await waitFor(() => v.getByRole('dialog', {name: 'Nouveau projet'}));
  v.unmount();
});

// ── Commandes « / » et mentions « @ » (0.7.1) ─────────────────────────────────────────────────
const CATALOG = {
  pairs: [['/status', 'Show session info'], ['/new', 'Start a new session'], ['/title', 'Set a title'], ['/personality', 'Set a personality'], ['/browser', 'Terminal browser'], ['/work', 'Run the work skill'], ['/deploy', 'Quick: deploy']],
  canon: {'/status': '/status', '/new': '/new', '/reset': '/new', '/title': '/title', '/personality': '/personality', '/browser': '/browser'},
  commands: {'/status': {argument_mode: null, desktop: null, slash_exec: true}, '/new': {argument_mode: null, desktop: null, slash_exec: false}, '/reset': {argument_mode: null, desktop: null, slash_exec: false},
    '/title': {argument_mode: 'text', desktop: null, slash_exec: true}, '/personality': {argument_mode: 'options', desktop: null, slash_exec: true}, '/browser': {argument_mode: null, desktop: 'terminal', slash_exec: true}},
  categories: [{name: 'Session', pairs: [['/status', 'Show session info'], ['/new', 'Start a new session'], ['/title', 'Set a title']]}, {name: 'Configuration', pairs: [['/personality', 'Set a personality'], ['/browser', 'Terminal browser']]}, {name: 'User commands', pairs: [['/deploy', 'Quick: deploy']]}],
  retired: {'/hatch': '/hatch a été remplacée par /pet hatch.'}, skills: {'/work': {usage: 3}}
};
function slashHost(f, extra = {}) {
  return chatHost(f, {
    'commands.catalog': (r, m, p) => { f.calls.push([r.targetProfile, m, p]); return CATALOG; },
    'complete.slash': (r, m, p) => { f.calls.push([r.targetProfile, m, p]);
      if (p.text.startsWith('/personality ')) return {items: [{text: 'pirate', display: 'pirate', meta: 'Arr'}, {text: 'sage', meta: 'Calme'}], replace_from: 13};
      return {items: [{text: '/status', display: '/status', meta: [['', 'Show session, model, token, and context info']], kind: 'command'}, {text: '/work', meta: 'Run the work skill', kind: 'skill'}, {text: '/browser', meta: 'x', kind: 'command'}].filter(i => i.text.startsWith(p.text.trim())), replace_from: 1}; },
    'complete.path': (r, m, p) => { f.calls.push([r.targetProfile, m, p]);
      if (p.word === '@folder:src/') return {items: [{text: '@file:src/a.ts', display: 'a.ts', meta: 'fichier'}]};
      return {items: p.word.startsWith('@sr') ? [{text: '@folder:src/', display: 'src/', meta: 'dossier'}, {text: '@file:sr.md', meta: ''}] : []}; },
    'slash.exec': (r, m, p) => { f.calls.push([r.targetProfile, m, p]);
      if (p.command === 'status') return {output: 'Session: ok\nModel: m1'};
      if (p.command === 'undo') return {type: 'prefill', message: 'mon ancien message', notice: '↶ Annulé.'};
      const e = Error('not owned by slash.exec'); e.code = 4011; throw e; },
    'command.dispatch': (r, m, p) => { f.calls.push([r.targetProfile, m, p]);
      if (p.name === 'work') return {type: 'skill', name: 'work', message: 'CORPS-DE-LA-COMPETENCE ' + p.arg, display: '/work ' + p.arg};
      if (p.name === 'deploy') return {type: 'exec', output: 'déployé'};
      throw Error('not a quick/plugin/skill command: ' + p.name); },
    ...extra
  });
}
const key = (el, k, o = {}) => React.act(async () => { fireEvent.keyDown(el, {key: k, ...o}); });
const typeIn = async (el, value) => { await React.act(async () => { fireEvent.change(el, {target: {value}}); }); };

test('slash/mention helpers: parse, trigger, visibility from the live catalog, completion rows', () => {
  assert.deepEqual(mod.parseSlash('/Title  Mon  titre '), {name: 'title', arg: 'Mon  titre'});
  assert.deepEqual(mod.parseSlash('/'), {name: '', arg: ''});
  assert.ok(mod.SLASH_COMMAND_RE.test('/status') && mod.SLASH_COMMAND_RE.test('/work fix') && !mod.SLASH_COMMAND_RE.test('/usr/local') && !mod.SLASH_COMMAND_RE.test('voir /status'));
  assert.deepEqual(mod.composerTrigger('/sta', 4), {kind: 'slash', text: '/sta', start: 0});
  assert.equal(mod.composerTrigger('/usr/lo', 7), null, 'un chemin n’est pas une commande');
  assert.equal(mod.composerTrigger('bonjour /sta', 12), null, 'commande seulement en tête, comme le natif');
  assert.deepEqual(mod.composerTrigger('voir @src/a', 11), {kind: 'at', query: 'src/a', start: 5});
  assert.equal(mod.composerTrigger('mail a@b', 8), null, 'une adresse n’est pas une mention');
  assert.ok(mod.slashOffered(CATALOG, '/status'));
  assert.ok(!mod.slashOffered(CATALOG, '/new') && !mod.slashOffered(CATALOG, '/reset'), 'non exécutable hors de l’app (slash_exec:false)');
  assert.ok(!mod.slashOffered(CATALOG, '/browser'), 'réservée au terminal (desktop)');
  assert.ok(mod.slashOffered(CATALOG, '/work') && mod.slashOffered(CATALOG, '/deploy'), 'extensions toujours proposées');
  const all = mod.catalogItems(CATALOG);
  assert.deepEqual(all.map(i => i.text), ['/status', '/title', '/personality', '/deploy', '/work']);
  assert.deepEqual([...new Set(all.map(i => i.group))], ['Session', 'Configuration', 'User commands', 'skills']);
  assert.equal(all.find(i => i.text === '/personality').args, true);
  const rows = mod.slashCompletionItems('/', {items: [{text: '/work', kind: 'skill'}, {text: '/status', meta: [['', 'Info']], kind: 'command'}, {text: '/new', kind: 'command'}]}, CATALOG);
  assert.deepEqual(rows.map(r => [r.text, r.group, r.meta]), [['/status', 'commands', 'Info'], ['/work', 'skills', '']]);
  assert.deepEqual(mod.slashCompletionItems('/new', {items: [{text: '/new'}]}, CATALOG).map(r => r.text), ['/new'], 'tapée en entier : visible (Entrée explique la limite)');
  const args = mod.slashCompletionItems('/personality pi', {items: [{text: 'pirate', meta: 'Arr'}], replace_from: 13}, CATALOG);
  assert.deepEqual(args.map(r => [r.text, r.display, r.group]), [['/personality pirate', 'pirate', 'options']]);
  assert.deepEqual(mod.pathCompletionItems('src', {items: [{text: '@folder:src/', meta: 'dossier'}]}).map(r => [r.text, r.display]), [['@folder:src/', 'src/']]);
  assert.deepEqual(mod.pathCompletionItems('fi', {items: []}).map(r => r.text), ['@file:'], 'sans réponse : débuts de référence du cœur');
});

test('coordinator composer: « / » opens the native command list (catalog, groups, preview), arrows + Enter pick, Enter runs slash.exec on the SAME session — nothing sent to the model', async () => {
  const f = fixture(); Object.assign(sdk.host, slashHost(f));
  const {v, field, composer} = await openPilot(f);
  const sid = await waitFor(() => { const x = Object.keys(f.sessions)[0]; assert.ok(x); return x; }), rt = f.sessions[sid].rt;
  await typeIn(field, '/');
  const list = await waitFor(() => { const l = within(composer).getByRole('listbox', {name: 'Commandes'}); assert.ok(within(l).getAllByRole('option').length >= 4); return l; });
  const cat = f.calls.find(c => c[1] === 'commands.catalog');
  assert.equal(cat[2].session_id, rt, 'catalogue de la session (compétences du projet)');
  const names = within(list).getAllByRole('option').map(o => o.textContent);
  assert.ok(names.some(n => n.startsWith('/status')) && names.some(n => n.startsWith('/work')) && names.some(n => n.startsWith('/deploy')));
  assert.ok(!names.some(n => n.startsWith('/new')) && !names.some(n => n.startsWith('/browser')), 'rien de ce que le gateway refuse ou réserve au terminal');
  assert.match(list.textContent, /Session/); assert.match(list.textContent, /Compétences/);
  assert.equal(within(composer).getByTestId('completion-preview').textContent, 'Show session info', 'aperçu de la description');
  await key(field, 'ArrowDown');
  assert.equal(within(list).getAllByRole('option')[1].getAttribute('aria-selected'), 'true');
  assert.equal(within(composer).getByTestId('completion-preview').textContent, 'Set a title');
  await key(field, 'ArrowUp');
  // Taper filtre via complete.slash ; Entrée prend la ligne → « /status » dans le champ, liste fermée.
  await typeIn(field, '/sta');
  await waitFor(() => assert.ok(f.calls.some(c => c[1] === 'complete.slash' && c[2].text === '/sta' && c[2].session_id === rt)));
  await waitFor(() => assert.deepEqual(within(composer).getAllByTestId('completion-item').map(o => o.textContent.split(' ')[0].replace(/Show.*/, '')), ['/status']));
  await key(field, 'Enter');
  await waitFor(() => assert.equal(field.value, '/status '));
  assert.equal(within(composer).queryByRole('listbox'), null);
  assert.equal(f.calls.filter(c => c[1] === 'slash.exec').length, 0, 'choisir ne lance rien');
  // Entrée envoie : slash.exec sur la même session, résultat en carte, pas de tour.
  await key(field, 'Enter');
  const ex = await waitFor(() => f.calls.find(c => c[1] === 'slash.exec'));
  assert.deepEqual([ex[0], ex[2].session_id, ex[2].command], ['default', rt, 'status']);
  await waitFor(() => assert.match(v.getByTestId('command-note').textContent, /\/status[\s\S]*Session: ok/));
  assert.equal(f.calls.filter(c => c[1] === 'prompt.submit').length, 0, 'rien envoyé au modèle');
  assert.equal(field.value, '');
  // Échap ferme la liste sans rien effacer.
  await typeIn(field, '/');
  await waitFor(() => within(composer).getByRole('listbox'));
  await key(field, 'Escape');
  assert.equal(within(composer).queryByRole('listbox'), null); assert.equal(field.value, '/');
  // Masquer la carte.
  fireEvent.click(within(v.getByTestId('command-note')).getByRole('button', {name: 'Masquer ce résultat de commande'}));
  await waitFor(() => assert.equal(v.queryByTestId('command-note'), null));
  assert.equal(Object.keys(f.sessions).length, 1, 'aucune session recréée');
  v.unmount();
});

test('slash execution: skill via command.dispatch is a real turn on the same session; quick command output; prefill back in the field; app-only and retired commands explained, never sent', async () => {
  const f = fixture(); Object.assign(sdk.host, slashHost(f));
  const {v, field, composer} = await openPilot(f);
  const sid = await waitFor(() => { const x = Object.keys(f.sessions)[0]; assert.ok(x); return x; }), rt = f.sessions[sid].rt;
  const send = () => React.act(async () => { fireEvent.click(within(composer).getByRole('button', {name: 'Envoyer'})); });
  // Compétence : slash.exec refuse → command.dispatch → tour normal avec le corps, bulle = l'appel.
  await typeIn(field, '/work corrige le bug'); await send();
  const sub = await waitFor(() => f.calls.find(c => c[1] === 'prompt.submit'));
  assert.equal(sub[2].session_id, rt); assert.match(sub[2].text, /CORPS-DE-LA-COMPETENCE corrige le bug/);
  const disp = f.calls.find(c => c[1] === 'command.dispatch');
  assert.deepEqual([disp[2].session_id, disp[2].name, disp[2].arg], [rt, 'work', 'corrige le bug']);
  await waitFor(() => v.getByText('/work corrige le bug'));
  assert.ok(!v.queryByText(/CORPS-DE-LA-COMPETENCE/), 'le corps de la compétence n’est pas affiché');
  await React.act(async () => { f.sessions[sid].messages.push({role: 'assistant', content: 'ok'}); f.emit({type: 'message.complete', session_id: rt, payload: {text: 'ok'}}); });
  await waitFor(() => assert.ok(!field.disabled));
  // Commande rapide (quick_commands) : sortie en carte.
  await typeIn(field, '/deploy'); await send();
  await waitFor(() => assert.match(v.getAllByTestId('command-note').at(-1).textContent, /déployé/));
  // /undo → prefill : le message revient dans le champ, rien n'est envoyé.
  const before = f.calls.filter(c => c[1] === 'prompt.submit').length;
  await typeIn(field, '/undo'); await send();
  await waitFor(() => assert.equal(field.value, 'mon ancien message'));
  assert.match(v.getAllByTestId('command-note').at(-1).textContent, /Annulé/);
  // /new (et son alias /reset) : le catalogue dit « non exécutable ici » → expliqué, jamais envoyé.
  await typeIn(field, '/reset'); await send();
  await waitFor(() => assert.match(v.getAllByTestId('command-note').at(-1).textContent, /\/reset est gérée par l’app Hermes/));
  assert.ok(!f.calls.some(c => ['slash.exec', 'command.dispatch'].includes(c[1]) && /reset|new/.test(c[2].command || c[2].name)));
  // Commande retirée : la notice du cœur.
  await typeIn(field, '/hatch'); await send();
  await waitFor(() => assert.match(v.getAllByTestId('command-note').at(-1).textContent, /pet hatch/));
  // Inconnue : l'erreur de slash.exec, pas le bruit de routage.
  await typeIn(field, '/zzz'); await send();
  await waitFor(() => assert.match(v.getAllByTestId('command-note').at(-1).textContent, /Erreur : not owned by slash\.exec/));
  assert.equal(f.calls.filter(c => c[1] === 'prompt.submit').length, before, 'aucun tour pour ces commandes');
  assert.equal(Object.keys(f.sessions).length, 1);
  v.unmount();
});

test('coordinator composer: « @ » lists files from complete.path; a folder keeps the list open on its children; the picked @file: reference goes in the message', async () => {
  const f = fixture(); Object.assign(sdk.host, slashHost(f));
  const {v, field, composer} = await openPilot(f);
  const sid = await waitFor(() => { const x = Object.keys(f.sessions)[0]; assert.ok(x); return x; }), rt = f.sessions[sid].rt;
  await typeIn(field, 'regarde @sr');
  const list = await waitFor(() => within(composer).getByRole('listbox', {name: 'Fichiers et dossiers'}));
  const req = await waitFor(() => { const c = f.calls.find(c => c[1] === 'complete.path'); assert.ok(c); return c; });
  assert.deepEqual([req[2].session_id, req[2].word], [rt, '@sr']);
  await waitFor(() => assert.equal(within(list).getAllByRole('option').length, 2));
  assert.equal(within(composer).getByTestId('completion-preview').textContent, 'dossier');
  await key(field, 'Tab');
  await waitFor(() => assert.equal(field.value, 'regarde @folder:src/'));
  await waitFor(() => assert.ok(f.calls.some(c => c[1] === 'complete.path' && c[2].word === '@folder:src/')), 'le dossier liste ses enfants');
  await waitFor(() => assert.match(within(composer).getByRole('listbox').textContent, /a\.ts/));
  fireEvent.mouseDown(within(composer).getAllByTestId('completion-item')[0]);
  await waitFor(() => assert.equal(field.value, 'regarde @file:src/a.ts '));
  assert.equal(within(composer).queryByRole('listbox'), null);
  await typeIn(field, field.value + 'stp');
  await waitFor(() => assert.equal(within(composer).queryByRole('listbox'), null));
  await key(field, 'Enter');
  const sub = await waitFor(() => f.calls.find(c => c[1] === 'prompt.submit'));
  assert.match(sub[2].text, /regarde @file:src\/a\.ts stp$/);
  assert.equal(f.calls.filter(c => c[1] === 'slash.exec').length, 0);
  v.unmount();
});

test('thread composer: the same « / » list and execution run on the THREAD session (its bot), not the coordinator', async () => {
  const f = fixture(); Object.assign(sdk.host, slashHost(f));
  let dk = 0; const pc = mod.createProjects(sdk.host, f.ctx, () => 'slashkey-' + (++dk));
  const v = render(React.createElement(mod.ProjectsPage, {ctx: f.ctx, controller: pc}));
  await waitFor(() => v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  fireEvent.click(v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  await waitFor(() => assert.ok(pc.state.views.main?.runtime));
  const mainRt = pc.state.views.main.runtime;
  f.emit({type: 'message.complete', session_id: mainRt, profile: 'default', seq: 10, payload: {text: '```hermes-delegate\n{"bot":"alice","chantier":"c","title":"Fil A","task":"Fais A."}\n```'}});
  const k = await until(() => { const t = Object.keys(pc.state.project.threads); return t.length === 1 && pc.record(t[0]).session_id && t[0]; });
  await waitFor(() => v.getByRole('button', {name: 'Retour aux fils'}));
  await until(() => pc.state.views[k] && pc.state.views[k].running === false);
  const trt = pc.state.views[k].runtime;
  const tfield = await waitFor(() => { const b = v.getByRole('textbox', {name: 'Répondre à Alice…'}); assert.ok(!b.disabled); return b; });
  const tcomp = tfield.closest('[data-plugin-composer]');
  await typeIn(tfield, '/st');
  await waitFor(() => within(tcomp).getByRole('listbox', {name: 'Commandes'}));
  const cs = await waitFor(() => { const c = f.calls.filter(c => c[1] === 'complete.slash').at(-1); assert.ok(c); return c; });
  await waitFor(() => assert.equal(within(tcomp).getAllByTestId('completion-item').length, 1));
  assert.deepEqual([cs[0], cs[2].session_id], ['alice', trt]);
  await key(tfield, 'Enter'); await key(tfield, 'Enter');
  const ex = await waitFor(() => f.calls.find(c => c[1] === 'slash.exec'));
  assert.deepEqual([ex[0], ex[2].session_id, ex[2].command], ['alice', trt, 'status']);
  await waitFor(() => assert.match(v.getAllByTestId('command-note').at(-1).textContent, /Session: ok/));
  assert.notEqual(trt, mainRt);
  v.unmount(); pc.dispose();
});

// ---------------------------------------------------------------------------
// Images livrées par les bots (MEDIA:<chemin>) : vignette en ligne, agrandissement, repli.
const PNG='data:image/png;base64,iVBORw0KGgo=';
test('splitMedia : MEDIA:, ![](chemin local), ponctuation, blocs de code ignorés',()=>{
  const parts=mod.splitMedia('Capture du test :\nMEDIA:/home/u/p/work/capture_ecran.png\nFin.');
  assert.deepEqual(parts.map(x=>x.type),['text','media','text']);
  assert.equal(parts[1].path,'/home/u/p/work/capture_ecran.png');assert.equal(parts[1].image,true);
  assert.equal(mod.splitMedia('voir MEDIA:/tmp/a.png.')[1].path,'/tmp/a.png');
  assert.equal(mod.splitMedia('MEDIA:"/tmp/mon fichier.jpg"')[0].path,'/tmp/mon fichier.jpg');
  assert.equal(mod.splitMedia('`MEDIA:/tmp/b.webp`')[0].path,'/tmp/b.webp');
  const md=mod.splitMedia('Voici ![schéma](/srv/x/schema.png) ok');assert.equal(md[1].path,'/srv/x/schema.png');assert.equal(md[1].alt,'schéma');
  assert.equal(mod.splitMedia('![web](https://ex.com/a.png)').length,1,'image web : laissée au Markdown');
  assert.equal(mod.splitMedia('```\nMEDIA:/tmp/a.png\n```')[0].type,'text','exemple dans un bloc de code');
  assert.equal(mod.splitMedia('MEDIA:rapport').length,1,'pas un chemin');
  const pdf=mod.splitMedia('MEDIA:/tmp/rapport.pdf');assert.equal(pdf[0].image,false);
  assert.equal(mod.mediaAsNames('Capture :\nMEDIA:/a/b/c.png'),'Capture :\n[c.png]');
  assert.equal(mod.summarize('MEDIA:/a/b/c.png\nsuite'),'[c.png]');
  assert.equal(mod.mediaErrorCode(Error('403: media.outside')),'outside');
  assert.equal(mod.mediaErrorCode(Error('404 Not Found')),'missingRoute');
});

test('carte de retour : MEDIA: devient une vignette cliquable qui s’agrandit, lue par le backend du projet',async()=>{
  const asked=[];const read=async p=>{asked.push(p);return {name:'cap.png',mime:'image/png',bytes:8,data_url:PNG};};
  const report={key:'thread-x',bot:'alice',title:'Pilote',status:'done',answer:'Capture du test :\nMEDIA:/home/u/projets/p/work/cap.png'};
  const v=render(React.createElement(mod.MediaContext.Provider,{value:{read,key:'k1'}},React.createElement(mod.ReportCard,{report,defaultOpen:true})));
  const fig=await waitFor(()=>v.getByTestId('media-image'));
  assert.deepEqual(asked,['/home/u/projets/p/work/cap.png']);
  assert.equal(fig.querySelector('img').getAttribute('src'),PNG);
  assert.ok(!/MEDIA:/.test(v.container.textContent),'plus de chemin brut');
  // 0.7.1 : l'aperçu du fil (bulle au survol du lien « ⌒ Titre ») remplace l'ancien report-gist.
  fireEvent.focus(v.getByTestId('thread-link'));
  assert.ok(!/MEDIA:/.test(v.getByTestId('peek-gist').textContent));
  fireEvent.blur(v.getByTestId('thread-link'));
  fireEvent.click(v.getByRole('button',{name:'Agrandir l’image cap.png'}));
  const zoom=await waitFor(()=>v.getByTestId('media-zoom'));
  assert.equal(zoom.querySelector('img').getAttribute('src'),PNG);
  assert.equal(within(zoom).getByText('Télécharger').getAttribute('download'),'cap.png');
  v.unmount();
});

test('image refusée par le backend → nom, raison et chemin ; route absente → rendu MEDIA natif ; jamais un faux data:',async()=>{
  const refuse=async()=>{const e=Error('media.outside');e.status=403;throw e;};
  const a=render(React.createElement(mod.MediaContext.Provider,{value:{read:refuse,key:'k2'}},React.createElement(mod.MediaImage,{path:'/etc/x/secret.png'})));
  const fb=await waitFor(()=>a.getByTestId('media-fallback'));
  assert.match(fb.textContent,/secret\.png/);assert.match(fb.textContent,/hors du projet/);assert.match(fb.textContent,/\/etc\/x\/secret\.png/);
  a.unmount();
  const old=async()=>{const e=Error('404: Not Found');e.status=404;throw e;};
  const b=render(React.createElement(mod.MediaContext.Provider,{value:{read:old,key:'k3'}},React.createElement(mod.MediaImage,{path:'/srv/p/old.png'})));
  const nat=await waitFor(()=>b.getByTestId('media-native'));
  assert.match(nat.textContent,/MEDIA:\/srv\/p\/old\.png/,'le SDK reçoit la directive MEDIA native');
  b.unmount();
  const fake=async()=>({data_url:'data:text/html;base64,PHNjcmlwdD4='});
  const c=render(React.createElement(mod.MediaContext.Provider,{value:{read:fake,key:'k4'}},React.createElement(mod.MediaImage,{path:'/srv/p/fake.png'})));
  await waitFor(()=>c.getByTestId('media-fallback'));assert.equal(c.container.querySelector('img'),null);
  c.unmount();
});

test('chat du coordinateur : une réponse avec MEDIA: affiche l’image via GET /projects/<id>/media',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const base=f.ctx.rest;f.ctx.rest=async(path,o)=>{
    if(path.startsWith('/projects/test/media?')){f.calls.push(['rest','GET',path]);return {name:'capture.png',mime:'image/png',bytes:8,data_url:PNG};}
    return base(path,o);};
  const pc=mod.createProjects(sdk.host,f.ctx,()=>'mediakey-'+Math.random().toString(16).slice(2,10));
  const v=render(React.createElement(mod.ProjectsPage,{ctx:f.ctx,controller:pc}));
  fireEvent.click(await waitFor(()=>v.getByRole('button',{name:'Ouvrir Projet d’origine'})));
  await waitFor(()=>assert.ok(JSON.parse(f.files['project.json'].text).main?.session_id));
  const mainId=JSON.parse(f.files['project.json'].text).main.session_id;
  await until(()=>pc.state.views.main?.runtime);
  const mainRt=pc.state.views.main.runtime;
  const txt='Capture du test :\nMEDIA:/srv/hermes-projects/test/work/capture.png';
  f.sessions[mainId].messages.push({role:'assistant',content:txt});
  f.emit({type:'message.complete',session_id:mainRt,profile:'default',seq:10,payload:{text:txt}});
  const main=v.getByRole('region',{name:'Agent principal'});
  const fig=await waitFor(()=>within(main).getByTestId('media-image'));
  assert.equal(fig.querySelector('img').getAttribute('src'),PNG);
  assert.ok(f.calls.some(c=>c[0]==='rest'&&c[2]==='/projects/test/media?path='+encodeURIComponent('/srv/hermes-projects/test/work/capture.png')));
  v.unmount();pc.dispose();
});

test('deliverables: PRs, files then links from a final answer — same cases as scripts/project-retour.py', () => {
  const cases = JSON.parse(fs.readFileSync(new URL('./deliverables_cases.json', import.meta.url), 'utf8'));
  for (const c of cases) assert.deepEqual(mod.extractDeliverables(c.text), c.want, c.text);
  const many = Array.from({length: 20}, (_, i) => 'https://x.example/' + i).join(' ');
  assert.equal(mod.extractDeliverables(many).length, 12, 'capped');
});

test('a finished thread with no activity for a week shows as resolved; a review or a question never does', () => {
  const now = Date.parse('2026-12-12T00:00:00Z'), at = d => new Date(now - d * 864e5).toISOString();
  assert.equal(mod.threadBucket({status: 'idle', updated_at: at(8)}, now), 'closed');
  assert.equal(mod.threadBucket({status: 'idle', updated_at: at(2)}, now), 'done');
  assert.equal(mod.threadBucket({status: 'idle', review: 'ready_review', updated_at: at(30)}, now), 'review');
  assert.equal(mod.threadBucket({status: 'idle', review: 'awaiting_input', updated_at: at(30)}, now), 'waiting');
  assert.equal(mod.threadBucket({status: 'error', updated_at: at(30)}, now), 'error');
  assert.equal(mod.threadBucket({status: 'active', updated_at: at(30)}, now), 'running');
});

test('thread results: deliverables saved at the end of a turn, listed in Context with « Ouvrir le fil »; mark resolved / reopen; writing reopens', async () => {
  const f = fixture(); Object.assign(sdk.host, f.h);
  let n = 0; const pc = mod.createProjects(sdk.host, f.ctx, () => 'delivkey-' + (++n));
  const v = render(React.createElement(mod.ProjectsPage, {ctx: f.ctx, controller: pc}));
  await waitFor(() => v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  fireEvent.click(v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  await until(() => pc.state.views.main);
  f.emit({type: 'message.complete', session_id: pc.state.views.main.runtime, profile: 'default', seq: 10, payload: {text: '```hermes-delegate\n{"bot":"alice","chantier":"export","title":"Export CSV","task":"Corrige l’export."}\n```'}});
  const key = await until(() => { const t = Object.keys(pc.state.project.threads); return t.length === 1 && pc.record(t[0]).session_id && t[0]; });
  await until(() => pc.state.views[key] && pc.state.views[key].running === false);
  const ts = f.sessions[pc.record(key).session_id];
  f.emit({type: 'message.complete', session_id: ts.rt, profile: 'alice', seq: 1, payload: {text: 'Fait. PR : https://github.com/acme/app/pull/7 — export dans `/srv/out/export.csv`.'}});
  await until(() => JSON.parse(f.files['project.json'].text).threads[key].deliverables?.length === 2);
  assert.deepEqual(JSON.parse(f.files['project.json'].text).threads[key].deliverables,
    [{kind: 'pr', ref: 'https://github.com/acme/app/pull/7'}, {kind: 'file', ref: '/srv/out/export.csv'}]);
  // mark resolved, then reopen, from the thread header
  await waitFor(() => v.getByRole('button', {name: 'Marquer résolu'}));
  fireEvent.click(v.getByRole('button', {name: 'Marquer résolu'}));
  await until(() => JSON.parse(f.files['project.json'].text).threads[key].review === 'resolved');
  await waitFor(() => v.getByText('Résolu. Écrire dans ce fil le rouvre.'));
  fireEvent.click(v.getByRole('button', {name: 'Rouvrir'}));
  await until(() => JSON.parse(f.files['project.json'].text).threads[key].review === '');
  // resolved again, then the person writes in the thread → reopened
  await pc.setReview(key, 'resolved');
  await pc.send(key, 'Ajoute un en-tête');
  assert.equal(JSON.parse(f.files['project.json'].text).threads[key].review, '');
  // Context tab: « Produit par les fils » lists the thread, its PR link and its file
  fireEvent.click(v.getByRole('button', {name: 'Retour aux fils'}));
  fireEvent.click(v.getByRole('tab', {name: /^Context/}));
  const sec = await waitFor(() => v.getByRole('region', {name: 'Produit par les fils'}));
  const card = within(sec).getByTestId('deliverables-' + key);
  assert.match(card.textContent, /Export CSV/);
  assert.equal(within(card).getByRole('link').getAttribute('href'), 'https://github.com/acme/app/pull/7');
  assert.match(card.textContent, /export\.csv/);
  within(card).getByRole('button', {name: 'Copier le chemin'});
  fireEvent.click(within(card).getByRole('button', {name: 'Ouvrir le fil'}));
  await waitFor(() => v.getByRole('button', {name: 'Retour aux fils'}));
  v.unmount(); pc.dispose();
});

test('pause: stops the running turns, pauses only active scheduled tasks, holds new work; resume restores exactly those tasks', async () => {
  const f = cronFixture();
  f.jobs.push({id: 'jobA', name: 'Revue', schedule: '0 8 * * *', prompt: 'x', deliver: 'bot-chat:default', paused: false},
    {id: 'jobB', name: 'Déjà en pause', schedule: '0 9 * * *', prompt: 'y', deliver: 'bot-chat:default', paused: true});
  const base = f.h.requestProfile;
  f.h.requestProfile = async (r, m, p) => { if (m === 'session.interrupt') { f.calls.push([r.targetProfile, m, p]); const s = Object.values(f.sessions).find(x => x.rt === p.session_id); if (s) s.running = false; return {status: 'interrupted'}; } return base(r, m, p); };
  Object.assign(sdk.host, f.h);
  let n = 0; const pc = mod.createProjects(sdk.host, f.ctx, () => 'pausekey-' + (++n));
  const v = render(React.createElement(mod.ProjectsPage, {ctx: f.ctx, controller: pc}));
  await waitFor(() => v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  fireEvent.click(v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  await until(() => pc.state.views.main);
  const mainRt = pc.state.views.main.runtime;
  f.emit({type: 'message.complete', session_id: mainRt, profile: 'default', seq: 10, payload: {text: '```hermes-delegate\n{"bot":"alice","chantier":"export","title":"Export","task":"Corrige l’export."}\n```'}});
  const key = await until(() => { const t = Object.keys(pc.state.project.threads); return t.length === 1 && pc.record(t[0]).session_id && t[0]; });
  await until(() => pc.record(key).status === 'active');
  f.sessions[pc.record(key).session_id].running = true;
  const out = await pc.setPaused(true);
  assert.deepEqual(out, {stopped: 1, jobs: 1});
  const doc = JSON.parse(f.files['project.json'].text);
  assert.equal(doc.paused, true); assert.deepEqual(doc.paused_jobs, ['jobA']);
  assert.ok(f.calls.some(c => c[1] === 'session.interrupt'), 'native interrupt');
  assert.equal(f.jobs[0].paused, true); assert.equal(f.jobs[1].paused, true);
  // held: no send, no new thread from a directive
  await assert.rejects(pc.send('main', 'Encore une tâche'), /en pause/);
  f.emit({type: 'message.complete', session_id: mainRt, profile: 'default', seq: 11, payload: {text: '```hermes-delegate\n{"bot":"alice","chantier":"autre","title":"Autre","task":"Autre chose."}\n```'}});
  await until(() => (pc.state.delegations || []).some(d => /en pause/.test(d.error || '')));
  assert.equal(Object.keys(pc.state.project.threads).length, 1, 'no new thread while paused');
  // UI: banner instead of the coordinator composer, tag in the header; Resume from the banner
  const banner = await waitFor(() => v.getAllByTestId('paused-banner')[0]);
  v.getByTestId('paused-tag');
  assert.equal(v.queryByRole('textbox', {name: /Écrire à/}), null, 'no composer while paused');
  fireEvent.click(within(banner).getByRole('button', {name: 'Reprendre'}));
  await until(() => !JSON.parse(f.files['project.json'].text).paused);
  await until(() => f.jobs[0].paused === false);
  assert.equal(f.jobs[1].paused, true, 'a task paused before stays paused');
  const after = JSON.parse(f.files['project.json'].text);
  assert.equal(after.paused_jobs, undefined);
  await waitFor(() => assert.equal(v.queryByTestId('paused-banner'), null));
  v.unmount(); pc.dispose();
});

test('restart the coordinator: stops its turn, new conversation, old one kept; first turn carries the context and the threads snapshot', async () => {
  const f = fixture();
  const base = f.h.requestProfile;
  f.h.requestProfile = async (r, m, p) => { if (m === 'session.interrupt') { f.calls.push([r.targetProfile, m, p]); return {status: 'interrupted'}; } return base(r, m, p); };
  Object.assign(sdk.host, f.h);
  let n = 0; const pc = mod.createProjects(sdk.host, f.ctx, () => 'restartkey-' + (++n));
  const v = render(React.createElement(mod.ProjectsPage, {ctx: f.ctx, controller: pc}));
  await waitFor(() => v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  fireEvent.click(v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  await until(() => pc.state.views.main);
  f.emit({type: 'message.complete', session_id: pc.state.views.main.runtime, profile: 'default', seq: 10, payload: {text: '```hermes-delegate\n{"bot":"alice","chantier":"export","title":"Export CSV","task":"Corrige l’export."}\n```'}});
  const key = await until(() => { const t = Object.keys(pc.state.project.threads); return t.length === 1 && pc.record(t[0]).session_id && t[0]; });
  await until(() => pc.state.views[key] && pc.state.views[key].running === false);
  f.emit({type: 'message.complete', session_id: pc.state.views[key].runtime, profile: 'alice', seq: 1, payload: {text: 'Export corrigé.'}});
  await until(() => pc.record(key).summary === 'Export corrigé.');
  const oldMain = pc.record('main').session_id;
  f.sessions[oldMain].running = true;
  // Settings → General → Restart (two clicks)
  fireEvent.click(v.getByRole('button', {name: 'Réglages du projet'}));
  fireEvent.click(await waitFor(() => v.getByRole('button', {name: /^Redémarrer /})));
  fireEvent.click(v.getByRole('button', {name: 'Confirmer le redémarrage'}));
  await until(() => pc.record('main').session_id && pc.record('main').session_id !== oldMain);
  assert.ok(f.calls.some(c => c[1] === 'session.interrupt'), 'old turn stopped natively');
  const doc = JSON.parse(f.files['project.json'].text);
  assert.ok(doc.previous_mains.some(x => x.session_id === oldMain), 'old conversation detached, not deleted');
  assert.equal(doc.threads[key].session_id, pc.record(key).session_id, 'threads untouched');
  f.sessions[oldMain].running = false;
  await pc.send('main', 'Où en est l’export ?');
  const first = f.sessions[pc.record('main').session_id].messages[0].content;
  assert.match(first, /Contexte du projet/);
  assert.match(first, /\[Fils du projet[^\]]*\]\n- Export CSV · Alice · chantier export · Inactifs — Export corrigé\./);
  assert.equal(mod.splitPrompt(first).body, 'Où en est l’export ?', 'context and snapshot hidden in the chat');
  // the snapshot is not part of the context hash: a later turn does not resend it
  f.emit({type: 'message.complete', session_id: pc.state.views.main.runtime, profile: 'default', seq: 20, payload: {text: 'ok'}});
  await until(() => !pc.state.views.main.running);
  await pc.send('main', 'Merci');
  assert.doesNotMatch(f.sessions[pc.record('main').session_id].messages.at(-1).content, /Fils du projet/);
  v.unmount(); pc.dispose();
});

test('suggested threads: hermes-suggest blocks are shown, not run; start one, start all, dismiss; hidden from the chat text', async () => {
  const f = fixture(); Object.assign(sdk.host, f.h);
  let n = 0; const pc = mod.createProjects(sdk.host, f.ctx, () => 'suggestkey-' + (++n));
  const v = render(React.createElement(mod.ProjectsPage, {ctx: f.ctx, controller: pc}));
  await waitFor(() => v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  fireEvent.click(v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  await until(() => pc.state.views.main);
  assert.deepEqual(mod.parseSuggestions('```hermes-suggest\n{"bot":"alice","title":"A","task":"Faire A"}\n```'), [{bot: 'alice', task: 'Faire A', title: 'A', chantier: ''}]);
  assert.deepEqual(mod.parseDelegations('```hermes-suggest\n{"bot":"alice","task":"x"}\n```'), [], 'a suggestion is never a delegation');
  const text = 'Je propose trois fils.\n```hermes-suggest\n{"bot":"alice","chantier":"a","title":"Fil A","task":"Faire A"}\n```\n```hermes-suggest\n{"bot":"bob","chantier":"b","title":"Fil B","task":"Faire B"}\n```\n```hermes-suggest\n{"bot":"alice","chantier":"c","title":"Fil C","task":"Faire C"}\n```';
  f.sessions[pc.record('main').session_id].messages.push({role: 'assistant', content: text}); pc.state.views.main.messages.push({role: 'assistant', content: text});
  f.emit({type: 'message.complete', session_id: pc.state.views.main.runtime, profile: 'default', seq: 10, payload: {text}});
  const box = await waitFor(() => v.getByTestId('suggested-threads'));
  assert.equal(within(box).getAllByTestId('suggestion').length, 3);
  assert.equal(Object.keys(pc.state.project.threads).length, 0, 'nothing started on its own');
  assert.doesNotMatch(within(v.getByRole('region', {name: 'Agent principal'})).getByText(/Je propose trois fils/).textContent, /hermes-suggest/);
  // start one
  fireEvent.click(within(box).getByRole('button', {name: 'Lancer — Fil A'}));
  await until(() => Object.values(pc.state.project.threads).some(r => r.title === 'Fil A' && r.session_id));
  await waitFor(() => assert.equal(within(v.getByTestId('suggested-threads')).getAllByTestId('suggestion').length, 2));
  // dismiss one, then the last is started with « Lancer »
  fireEvent.click(within(v.getByTestId('suggested-threads')).getByRole('button', {name: 'Ignorer — Fil C'}));
  await waitFor(() => assert.equal(within(v.getByTestId('suggested-threads')).getAllByTestId('suggestion').length, 1));
  fireEvent.click(within(v.getByTestId('suggested-threads')).getByRole('button', {name: 'Lancer — Fil B'}));
  await until(() => Object.values(pc.state.project.threads).some(r => r.title === 'Fil B' && r.bot === 'bob' && r.session_id));
  await waitFor(() => assert.equal(v.queryByTestId('suggested-threads'), null));
  assert.ok(!Object.values(pc.state.project.threads).some(r => r.title === 'Fil C'), 'dismissed one not started');
  v.unmount(); pc.dispose();
});

test('project memory: same rules as scripts/project-retour.py (shared cases)', () => {
  const cases = JSON.parse(fs.readFileSync(new URL('./memory_cases.json', import.meta.url), 'utf8'));
  for (const c of cases) assert.equal(mod.applyMemoryOps(c.md, mod.parseMemoryOps(c.text)), c.want, c.text);
  assert.equal(mod.stripDelegations('Noté.\n```hermes-memory\n{"remember":"x"}\n```'), 'Noté.', 'block hidden in the chat');
});

test('project memory: the coordinator remembers, new threads start with it, Context lists / adds / forgets notes', async () => {
  const f = fixture(); Object.assign(sdk.host, f.h);
  let n = 0; const pc = mod.createProjects(sdk.host, f.ctx, () => 'memorykey-' + (++n));
  const v = render(React.createElement(mod.ProjectsPage, {ctx: f.ctx, controller: pc}));
  await waitFor(() => v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  fireEvent.click(v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  await until(() => pc.state.views.main);
  f.emit({type: 'message.complete', session_id: pc.state.views.main.runtime, profile: 'default', seq: 10, payload: {text: 'C’est noté.\n```hermes-memory\n{"remember":"Toujours viser la branche main."}\n```'}});
  await until(() => f.files['MEMORY.md']?.text === '# MEMORY.md\n\n- Toujours viser la branche main.\n');
  // a new thread's first message carries the memory inside the project context
  f.emit({type: 'message.complete', session_id: pc.state.views.main.runtime, profile: 'default', seq: 11, payload: {text: '```hermes-delegate\n{"bot":"alice","chantier":"x","title":"X","task":"Fais X."}\n```'}});
  const key = await until(() => { const t = Object.keys(pc.state.project.threads); return t.length === 1 && pc.record(t[0]).session_id && t[0]; });
  const first = f.sessions[pc.record(key).session_id].messages[0].content;
  assert.match(first, /\[Mémoire du projet — MEMORY\.md\]\n- Toujours viser la branche main\.\n\[\/Mémoire\]/);
  assert.equal(mod.splitPrompt(first).body, 'Fais X.', 'memory hidden like the context');
  // a thread can remember too
  await until(() => pc.state.views[key] && pc.state.views[key].running === false);
  f.emit({type: 'message.complete', session_id: pc.state.views[key].runtime, profile: 'alice', seq: 1, payload: {text: 'Fait.\n```hermes-memory\n{"remember":"Le build se lance avec make build."}\n```'}});
  await until(() => /make build/.test(f.files['MEMORY.md']?.text || ''));
  // The delegated thread opens after the project write and the next render.
  fireEvent.click(await v.findByRole('button', {name: 'Retour aux fils'}));
  fireEvent.click(v.getByRole('tab', {name: /^Context/}));
  const sec = await waitFor(() => v.getByRole('region', {name: 'Mémoire du projet · MEMORY.md'}));
  assert.equal(within(sec).getAllByTestId('memory-item').length, 2);
  fireEvent.change(within(sec).getByRole('textbox', {name: 'Nouvelle note de mémoire'}), {target: {value: 'Pas de merge sans accord.'}});
  fireEvent.click(within(sec).getByRole('button', {name: 'Ajouter une note'}));
  await until(() => /Pas de merge sans accord/.test(f.files['MEMORY.md'].text));
  fireEvent.click(within(sec).getByRole('button', {name: 'Oublier : Toujours viser la branche main.'}));
  await until(() => !/branche main/.test(f.files['MEMORY.md'].text));
  await waitFor(() => assert.equal(within(v.getByRole('region', {name: 'Mémoire du projet · MEMORY.md'})).getAllByTestId('memory-item').length, 2));
  v.unmount(); pc.dispose();
});

test('a MEMORY.md conflict rereads project.json too: the next project write keeps the other writer\'s change', async () => {
  const f = fixture(); Object.assign(sdk.host, f.h);
  const pc = mod.createProjects(sdk.host, f.ctx, () => 'memconf-' + Math.random().toString(16).slice(2, 8));
  await pc.load();
  await pc.rememberNote('Première note.');
  // another Desktop changes both files
  const d = JSON.parse(f.files['project.json'].text); d.goal = 'But écrit ailleurs'; f.files['project.json'] = {name: 'project.json', text: JSON.stringify(d), sha256: 'other-pj'};
  f.files['MEMORY.md'] = {name: 'MEMORY.md', text: f.files['MEMORY.md'].text + '- Note écrite ailleurs.\n', sha256: 'other-mem'};
  await pc.rememberNote('Deuxième note.');
  assert.match(f.files['MEMORY.md'].text, /Note écrite ailleurs[\s\S]*Deuxième note|Deuxième note[\s\S]*Note écrite ailleurs/);
  await pc.setNotify('off');
  const saved = JSON.parse(f.files['project.json'].text);
  assert.equal(saved.goal, 'But écrit ailleurs', 'external goal kept');
  assert.equal(saved.notify, 'off');
  pc.dispose();
});

test('usage limit: a stopped turn continues in the same session after the wait, report kept for the real end; can be turned off', async () => {
  assert.ok(mod.isLimitError('Error: usage limit reached, try later')); assert.ok(mod.isLimitError('HTTP 429 Too Many Requests'));
  assert.ok(!mod.isLimitError('tool crashed')); assert.equal(mod.limitDelay(0), 15 * 60e3); assert.equal(mod.limitDelay(9), 2 * 3600e3);
  const f = fixture(); Object.assign(sdk.host, f.h);
  let n = 0; const pc = mod.createProjects(sdk.host, f.ctx, () => 'limitkey-' + (++n));
  await pc.load(); await pc.openMain();
  const mainSess = f.sessions[pc.record('main').session_id];
  f.emit({type: 'message.complete', session_id: pc.state.views.main.runtime, profile: 'default', seq: 10, payload: {text: '```hermes-delegate\n{"bot":"alice","chantier":"x","title":"X","task":"Fais X."}\n```'}});
  const key = await until(() => { const t = Object.keys(pc.state.project.threads); return t.length === 1 && pc.record(t[0]).session_id && t[0]; });
  await until(() => !pc.state.busy[key]);
  const ts = f.sessions[pc.record(key).session_id], rt = pc.state.views[key].runtime, sid = pc.record(key).session_id;
  const before = mainSess.messages.length;
  f.emit({type: 'message.complete', session_id: rt, profile: 'alice', seq: 1, payload: {status: 'error', error: 'usage limit reached'}});
  await until(() => pc.record(key).limit);
  assert.equal(pc.record(key).report_pending, true, 'report kept for the real end');
  await new Promise(z => setTimeout(z, 50)); await pc.drainReports();
  assert.equal(mainSess.messages.length, before, 'no error report for a limit stop');
  // too early: nothing; after the wait: « continue » in the SAME session
  assert.equal(await pc.resumeLimited(Date.now()), 0);
  await until(() => !pc.state.busy[key]);
  assert.equal(await pc.resumeLimited(Date.now() + 16 * 60e3), 1);
  assert.equal(pc.record(key).session_id, sid, 'same session');
  assert.match(ts.messages.at(-1).content, /limite d’usage est levée/);
  assert.equal(pc.record(key).limit.tries, 1);
  // the continued turn ends → limit cleared, report goes to the coordinator
  f.emit({type: 'message.complete', session_id: rt, profile: 'alice', seq: 2, payload: {text: 'X est fait.'}});
  await until(() => !pc.record(key).limit && !pc.record(key).report_pending);
  await until(() => mainSess.messages.some(m => /THREAD REPORT[^\]]*status=done/.test(m.content)));
  f.emit({type: 'message.complete', session_id: pc.state.views.main.runtime, profile: 'default', seq: 11, payload: {text: 'Résumé.'}});
  await until(() => !pc.state.views.main.running && !pc.state.busy.main);
  // turned off: a limit stop is reported as a failure, never continued
  await pc.setAutoResume(false);
  assert.equal(JSON.parse(f.files['project.json'].text).auto_resume, false);
  await until(() => !pc.state.busy[key]);
  await pc.send(key, 'Encore', [], [], {fromCoordinator: true});
  f.emit({type: 'message.complete', session_id: rt, profile: 'alice', seq: 3, payload: {status: 'error', error: 'rate limit'}});
  await until(() => mainSess.messages.some(m => /THREAD REPORT[^\]]*status=error/.test(m.content)));
  assert.equal(pc.record(key).limit, undefined);
  // a thread the person resolved is never continued, even with a pending limit retry
  await pc.setAutoResume(true);
  const ext = fn => { const d = JSON.parse(f.files['project.json'].text); fn(d); f.files['project.json'] = {name: 'project.json', text: JSON.stringify(d), sha256: 'ext' + Math.random()}; };
  ext(p => { const r = p.threads[key]; r.status = 'error'; r.limit = {at: new Date(0).toISOString(), tries: 0}; }); await pc.rereadContext();
  await pc.setReview(key, 'resolved');
  assert.equal(pc.record(key).limit, undefined, 'resolving drops the pending retry');
  ext(p => { p.threads[key].limit = {at: new Date(0).toISOString(), tries: 0}; }); await pc.rereadContext();
  const sent = ts.messages.length;
  assert.equal(await pc.resumeLimited(Date.now() + 3 * 3600e3), 0);
  assert.equal(ts.messages.length, sent, 'nothing submitted');
  assert.equal(pc.record(key).review, 'resolved');
  pc.dispose();
});

test('import a Hermes session: native session.list, transcript to the coordinator as one card, never twice, own sessions hidden', async () => {
  const f = fixture();
  f.sessions['stored-old'] = {rt: 'rt-old', profile: 'default', title: 'Bug X', messages: [{role: 'user', content: 'Corrige le bug X'}, {role: 'assistant', content: 'La cause est dans /srv/app/a.js.'}]};
  const base = f.h.requestProfile;
  f.h.requestProfile = async (r, m, p) => {
    if (m === 'session.list') { f.calls.push([r.targetProfile, m, p]); const main = JSON.parse(f.files['project.json'].text).main?.session_id;
      return {scope: 'stored', sessions: [{session_id: 'stored-old', id: 'stored-old', title: 'Bug X', message_count: 2, started_at: 1765500000, model: 'm1'}, {session_id: main, id: main, title: 'mine', message_count: 0}]}; }
    return base(r, m, p);
  };
  Object.assign(sdk.host, f.h);
  let n = 0; const pc = mod.createProjects(sdk.host, f.ctx, () => 'importkey-' + (++n));
  const v = render(React.createElement(mod.ProjectsPage, {ctx: f.ctx, controller: pc}));
  await waitFor(() => v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  fireEvent.click(v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  await until(() => pc.state.views.main);
  fireEvent.click(await waitFor(() => v.getByRole('button', {name: 'Importer une session'})));
  const list = await waitFor(() => v.getByRole('list', {name: 'Amener une session Hermes existante dans ce projet'}));
  await waitFor(() => within(list).getByText('Bug X'));
  assert.equal(within(list).getAllByRole('listitem').length, 1, 'the project’s own sessions are not offered');
  { const q = f.calls.find(c => c[1] === 'session.list')[2]; assert.deepEqual([q.scope, q.limit, q.picker], ['stored', 50, true]); }
  fireEvent.click(within(list).getByRole('button', {name: 'Importer — Bug X'}));
  const mainSess = () => f.sessions[pc.record('main').session_id];
  await until(() => mainSess().messages.some(m => /\[SESSION IMPORT session=stored-old n=2 title=Bug X\]/.test(m.content)));
  const sent = mainSess().messages.at(-1).content;
  assert.match(sent, /## User\nCorrige le bug X\n\n## Assistant\nLa cause est dans \/srv\/app\/a\.js\./);
  assert.match(sent, /hermes-suggest/, 'asks for setup recommendations as suggested threads');
  assert.equal(mod.splitPrompt(sent).body, 'Session importée : Bug X (2 messages)');
  await waitFor(() => v.getByText('Session importée : Bug X (2 messages)'));
  assert.equal(JSON.parse(f.files['project.json'].text).imports[0].session_id, 'stored-old');
  assert.equal(f.sessions['stored-old'].messages.length, 2, 'the imported session is not changed');
  f.emit({type: 'message.complete', session_id: pc.state.views.main.runtime, profile: 'default', seq: 30, payload: {text: 'Voici où on en est.'}});
  await until(() => !pc.state.views.main.running && !pc.state.busy.main);
  await assert.rejects(pc.importSession({session_id: 'stored-old'}), /déjà été importée/);
  await assert.rejects(pc.importSession({session_id: pc.record('main').session_id}), /appartient déjà/);
  v.unmount(); pc.dispose();
});

test('notifications: ctx.os.notify when the coordinator replies or a thread fails (opt-in for every finished turn, off per project); links open with ctx.os.openExternal', async () => {
  const f = fixture(); const sent = [], opened = [];
  f.ctx.os = {notify: x => sent.push(x), openExternal: async u => { opened.push(u); return true; }, revealPath: async () => false};
  Object.assign(sdk.host, f.h);
  let n = 0; const pc = mod.createProjects(sdk.host, f.ctx, () => 'notifykey-' + (++n));
  const v = render(React.createElement(mod.ProjectsPage, {ctx: f.ctx, controller: pc}));
  await waitFor(() => v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  fireEvent.click(v.getByRole('button', {name: 'Ouvrir Projet d’origine'}));
  await until(() => pc.state.views.main);
  f.emit({type: 'message.complete', session_id: pc.state.views.main.runtime, profile: 'default', seq: 10, payload: {text: 'J’ai confié l’export.\n```hermes-delegate\n{"bot":"alice","chantier":"x","title":"Export","task":"Fais X."}\n```'}});
  await until(() => sent.length === 1);
  assert.match(sent[0].title, /Agent principal/); assert.equal(sent[0].body, 'J’ai confié l’export.'); assert.equal(sent[0].activate, '/projects?project=test');
  const key = await until(() => { const t = Object.keys(pc.state.project.threads); return t.length === 1 && pc.record(t[0]).session_id && t[0]; });
  await until(() => pc.state.views[key] && pc.state.views[key].running === false);
  f.emit({type: 'message.complete', session_id: pc.state.views[key].runtime, profile: 'alice', seq: 1, payload: {text: 'Fini : https://github.com/acme/app/pull/3'}});
  await until(() => pc.record(key).deliverables?.length === 1);
  assert.equal(sent.length, 1, 'a finished thread turn is not notified by default');
  await pc.setNotify('all');
  await until(() => !pc.state.busy[key]);
  await pc.send(key, 'Encore');
  f.emit({type: 'message.complete', session_id: pc.state.views[key].runtime, profile: 'alice', seq: 2, payload: {status: 'error', error: 'provider crashed'}});
  await until(() => sent.some(x => /Export a échoué/.test(x.title)));
  await pc.setNotify('off');
  f.emit({type: 'message.complete', session_id: pc.state.views.main.runtime, profile: 'default', seq: 11, payload: {text: 'Silence.'}});
  await new Promise(z => setTimeout(z, 50));
  assert.ok(!sent.some(x => x.body === 'Silence.'), 'off for this project');
  // deliverable link → ctx.os.openExternal
  fireEvent.click(v.getByRole('button', {name: 'Retour aux fils'}));
  fireEvent.click(v.getByRole('tab', {name: /^Context/}));
  const sec = await waitFor(() => v.getByRole('region', {name: 'Produit par les fils'}));
  fireEvent.click(within(sec).getByRole('link'));
  await until(() => opened[0] === 'https://github.com/acme/app/pull/3');
  v.unmount(); pc.dispose();
});

test('autonomie du coordinateur : politique par projet > installation > défaut, transmise au coordinateur et aux fils, affichée et réglable', async () => {
  const f=fixture();Object.assign(sdk.host,f.h);
  mod.applySettings(null);
  assert.deepEqual(mod.effectiveAutonomy({}),{level:'pr',from:'default'},'défaut documenté : pousser et ouvrir des PR');
  mod.applySettings({autonomy:'ask'});
  assert.deepEqual(mod.effectiveAutonomy({}),{level:'ask',from:'install'});
  assert.deepEqual(mod.effectiveAutonomy({autonomy:'merge'}),{level:'merge',from:'project'});
  assert.deepEqual(mod.effectiveAutonomy({autonomy:'n’importe quoi'}),{level:'ask',from:'install'},'une valeur inconnue ne compte pas');
  mod.applySettings(null);
  let n=0;const p=mod.createProjects(sdk.host,f.ctx,()=>'autonomykey-'+(++n));
  await p.load();await p.openMain();
  await p.send('main','Salut');
  const first=f.sessions[p.record('main').session_id].messages[0].content;
  assert.match(first,/Politique d’autonomie du projet — Pousser et ouvrir/);
  assert.match(first,/ne contourne jamais une protection du moteur, de Hermes ou de GitHub/);
  assert.match(first,/suis la politique d’autonomie du projet/);
  assert.ok(!/ne demande à la personne qu’avant une action irréversible/.test(first),'la règle fixe est remplacée par la politique');
  // Réglée pour le projet : la consigne change, donc le contexte repart au prochain tour.
  await p.setAutonomy('merge');
  assert.equal(p.state.project.autonomy,'merge');
  await p.send('main','Et maintenant ?');
  const msgs=f.sessions[p.record('main').session_id].messages.filter(m=>m.role==='user');
  assert.match(msgs.at(-1).content,/Pousser, ouvrir et fusionner : .*les fusionner une fois la CI verte/);
  await assert.rejects(()=>p.setAutonomy('prod'),/autonomy/);
  // Les fils reçoivent la même politique (contexte des fils).
  f.emit({type:'message.complete',session_id:p.state.views.main.runtime,profile:'default',seq:20,payload:{text:'```hermes-delegate\n{"bot":"alice","chantier":"pr","title":"PR","task":"Ouvre la PR."}\n```'}});
  const key=await until(()=>{const t=Object.keys(p.state.project.threads);return t.length===1&&p.record(t[0]).session_id&&t[0];});
  assert.ok(f.sessions[p.record(key).session_id].messages.some(m=>/Politique d’autonomie du projet — Pousser, ouvrir et fusionner/.test(m.content)));
  // Rendu : fiche du projet + réglage du projet.
  const v=render(React.createElement(mod.ProjectsPage,{ctx:f.ctx,controller:p}));
  fireEvent.click(await waitFor(()=>v.getAllByRole('button').find(b=>/Ouvrir/.test(b.getAttribute('aria-label')||''))||assert.fail('cartes pas encore chargées')));
  await waitFor(()=>assert.match(v.getByTestId('overview-autonomy').textContent,/Autonomie : Pousser, ouvrir et fusionner · réglée pour ce projet/));
  fireEvent.click(v.getByRole('button',{name:'Réglages du projet'}));
  const dlg=await waitFor(()=>v.getByRole('dialog'));
  const sec=await waitFor(()=>within(dlg).getByTestId('project-autonomy'));
  assert.match(sec.textContent,/Toujours demandé, quel que soit le niveau : déploiement, production/);
  fireEvent.click(within(sec).getByRole('button',{name:/Défaut de l’installation \(Pousser et ouvrir des PR\)/}));
  await waitFor(()=>assert.ok(!('autonomy' in p.state.project),'retour au défaut = clé retirée'));
  v.unmount();p.dispose();
});

test('garde de rendu : un composant qui plante (MenuItem hors Menu) affiche un encart, pas une page blanche ; les listes ne passent jamais par le Select du kit', async () => {
  const strict = await import(new URL('./sdk-mock-native.mjs', import.meta.url).href);
  // La doublure stricte reproduit l'erreur réelle de Hermes Desktop 1.0.x.
  assert.throws(() => render(React.createElement(strict.SelectItem, {value: 'a'}, 'a')), /MenuItem` must be used within `Menu`/);
  cleanup();
  const err = console.error; console.error = () => {};
  try {
    const Boom = () => React.createElement(strict.Select, null, React.createElement(strict.SelectContent, null, React.createElement(strict.SelectItem, {value: 'x'}, 'x')));
    const ok = {current: false};
    const Maybe = () => ok.current ? React.createElement('p', null, 'revenu') : React.createElement(Boom);
    const v = render(React.createElement('div', null, React.createElement('span', null, 'en-tête'), React.createElement(mod.RenderGuard, null, React.createElement(Maybe))));
    const box = v.getByTestId('render-guard');
    assert.match(box.textContent, /pas pu s’afficher/);
    assert.match(box.textContent, /MenuItem/);
    assert.ok(v.getByText('en-tête'), 'le reste de la page reste affiché');
    ok.current = true;
    fireEvent.click(within(box).getByRole('button', {name: 'Réessayer'}));
    assert.ok(v.getByText('revenu'));
  } finally { console.error = err; }
});

test('chat du coordinateur : une délégation = une seule carte (pas de « ⌒ Titre » en plus), pas de bandeau si elle a réussi', () => {
  const text='J’ouvre le fil « Test de retour » sur Claude Code.\n```hermes-delegate\n{"chantier":"retour","title":"Test de retour","task":"Liste le dossier."}\n```';
  const project={defaults:{harness:'claude-code'},threads:{'thread-r1':{title:'Test de retour',status:'creating',harness:'claude-code',bot:'default',ref:mod.delegationRef({bot:'',chantier:'retour',task:'Liste le dossier.'})}},chantiers:{}};
  const view={messages:[{role:'assistant',content:text}],live:''};
  const v=render(React.createElement(mod.Transcript,{view,name:'Coordinateur',project,onOpenThread(){}}));
  assert.equal(v.getAllByTestId('delegation-card').length,1);
  assert.equal(v.getAllByTestId('thread-link').length,1,'the card\'s own link only');
  assert.equal(v.getByTestId('delegation-card').getAttribute('data-thread'),'thread-r1','found by its ref before the chantier is known');
  v.unmount();
});

test('ACP thread: expand without losing the draft, reopen the project and forget the selection on Back', async () => {
  const f=fixture(); Object.assign(sdk.host,f.h);
  const store=new Map();
  f.ctx.storage={get:(k,d)=>store.has(k)?store.get(k):d,set:(k,v)=>store.set(k,v)};
  const project=JSON.parse(f.files['project.json'].text);
  const key='thread-0123456789ab';
  project.threads={[key]:{harness:'codex',transport:'acp',bot:'default',title:'Fil du soir',status:'idle',updated_at:new Date().toISOString()}};
  f.files['project.json'].text=JSON.stringify(project);
  const rest=f.ctx.rest;
  f.ctx.rest=async(path,opts)=>path.endsWith('/threads/'+key+'/events')?{runs:[],queue:[]}:rest(path,opts);
  const {v,field}=await openPilot(f);
  fireEvent.change(field,{target:{value:'Message principal'}});
  fireEvent.click((await v.findAllByText('Fil du soir'))[0]);
  const input=within(await v.findByTestId('live-input')).getByRole('textbox');
  fireEvent.change(input,{target:{value:'Réponse privée'}});
  fireEvent.click(v.getByRole('button',{name:'Agrandir le fil'}));
  assert.equal(input.closest('aside').style.width,'100%');
  assert.equal(field.closest('section[aria-label]').style.display,'none');
  fireEvent.click(v.getByRole('button',{name:'Afficher le chat du projet'}));
  assert.equal(field.value,'Message principal');
  assert.equal(within(v.getByTestId('live-input')).getByRole('textbox').value,'Réponse privée');
  await waitFor(()=>assert.ok([...store.values()].includes(key)));
  assert.ok(!JSON.stringify([...store]).includes('Réponse privée'));
  v.unmount();
  const next=await openPilot(f);
  assert.ok(await next.v.findByTestId('live-thread'));
  fireEvent.click(next.v.getByRole('button',{name:'Retour aux fils'}));
  assert.equal(next.v.queryByTestId('live-thread'),null);
  assert.ok(![...store.values()].includes(key));
  assert.ok(!f.calls.some(call=>call[1]==='prompt.submit'));
  cleanup();
});

// Délégation immédiate : quitter la vue du projet (galerie, autre page, autre projet) juste après la
// réponse de Jarvis ne doit pas annuler le réveil du superviseur, sinon la consigne attend le cron.
test('quitter la vue juste après une consigne Claude : le réveil du superviseur part quand même, une seule fois, borné', async () => {
  const binding='b'.repeat(64);
  const f=fixture({labels:{},default_bots:['alice'],harnesses:{enabled:['hermes-native','claude-code'],default:'claude-code',agents:{}}});
  Object.assign(sdk.host,f.h);
  const pj=JSON.parse(f.files['project.json'].text);
  Object.assign(pj,{bots:['alice'],defaults:{harness:'claude-code',claude_binding:binding}});
  f.files['project.json']={name:'project.json',text:JSON.stringify(pj),sha256:'cc'};
  const rest=f.ctx.rest;const kicks=[];
  f.ctx.rest=async(path,o)=>{if(path==='/projects/test/supervisor/kick'){kicks.push(Date.now());return {started:true};}return rest(path,o);};
  const p=mod.createProjects(sdk.host,f.ctx);
  await p.load();await p.openMain();await p.send('main','Lance le fil');
  const d={chantier:'export',title:'Export',task:'Corrige.'};
  f.emit({type:'message.complete',session_id:p.state.views.main.runtime,profile:'default',seq:9,
    payload:{text:'```hermes-delegate\n'+JSON.stringify(d)+'\n```'}});
  await until(()=>p.state.delegations?.some(x=>x.verifying));
  assert.equal(kicks.length,0,'debounced: not sent yet');
  p.dispose();                                   // the person leaves the project view right away
  await until(()=>kicks.length===1,2500);
  await new Promise(z=>setTimeout(z,300));
  assert.equal(kicks.length,1,'one wake-up, not a loop');
  assert.equal(f.calls.filter(c=>c[1]==='prompt.submit'||c[1]==='session.create').length,2,'nothing sent to a session after leaving');
});

test('quitter la vue après un changement de profil : aucun réveil envoyé avec le mauvais profil', async () => {
  const binding='b'.repeat(64);
  const f=fixture({labels:{},default_bots:['alice'],harnesses:{enabled:['hermes-native','claude-code'],default:'claude-code',agents:{}}});
  Object.assign(sdk.host,f.h);
  const pj=JSON.parse(f.files['project.json'].text);
  Object.assign(pj,{bots:['alice'],defaults:{harness:'claude-code',claude_binding:binding}});
  f.files['project.json']={name:'project.json',text:JSON.stringify(pj),sha256:'cc'};
  const rest=f.ctx.rest;const kicks=[];
  f.ctx.rest=async(path,o)=>{if(path==='/projects/test/supervisor/kick'){kicks.push(Date.now());return {started:true};}return rest(path,o);};
  const p=mod.createProjects(sdk.host,f.ctx);
  await p.load();await p.openMain();await p.send('main','Lance le fil');
  f.emit({type:'message.complete',session_id:p.state.views.main.runtime,profile:'default',seq:9,
    payload:{text:'```hermes-delegate\n{"chantier":"export","title":"Export","task":"Corrige."}\n```'}});
  await until(()=>p.state.delegations?.some(x=>x.verifying));
  sdk.host.state.profile.set('alice');           // the new controller of the new profile catches up by itself
  try{
    p.dispose();
    await new Promise(z=>setTimeout(z,1400));
    assert.equal(kicks.length,0);
  }finally{sdk.host.state.profile.set('default');}
});

test('le départ avant la réponse du coordinateur garde seulement le tour lié, puis libère ses ressources', async () => {
  for (const outcome of ['success','synchronous','failed','cancelled','no-directive','connection']) {
    const f=fixture({labels:{},default_bots:['alice'],harnesses:{enabled:['hermes-native','claude-code'],default:'claude-code',agents:{}}});
    let releases=0, unsubscribed=0, kicks=0;
    Object.assign(sdk.host,f.h,{retainProfile:async()=>()=>{releases++;}});
    const pj=JSON.parse(f.files['project.json'].text);
    Object.assign(pj,{bots:['alice'],defaults:{harness:'claude-code',claude_binding:'b'.repeat(64)}});
    f.files['project.json']={name:'project.json',text:JSON.stringify(pj),sha256:'cc'};
    const {rest,onEvent}=f.ctx;
    f.ctx.onEvent=(t,fn)=>{const off=onEvent(t,fn);return()=>{unsubscribed++;off();};};
    f.ctx.rest=(path,o)=>{if(path.endsWith('/supervisor/kick')){kicks++;return Promise.resolve({started:true});}return rest(path,o);};
    const p=mod.createProjects(sdk.host,f.ctx);
    await p.load();await p.openMain();await p.send('main','Lance le fil');
    const runtime=p.state.views.main.runtime;
    const text=outcome==='no-directive'?'Merci.':'```hermes-delegate\n{"chantier":"export","title":"Export","task":"Corrige."}\n```';
    const event={type:'message.complete',session_id:runtime,profile:'default',payload:{text,outcome}};
    const connection=sdk.host.state.connectionId;
    const old=connection.get();
    try {
      if(outcome==='synchronous')f.emit(event);
      p.dispose();p.dispose();
      f.emit({...event,replayed:true});f.emit({...event,session_id:'different'});f.emit({...event,profile:'bob'});
      assert.equal(kicks,0);assert.equal(unsubscribed,0);
      if(outcome==='connection')connection.set('other');
      f.emit(event);f.emit(event);
      await until(()=>unsubscribed===1);
      const delegated=['success','synchronous'].includes(outcome);
      assert.equal(kicks,delegated?1:0,outcome);
      assert.equal(releases,1);
      assert.equal(f.calls.filter(c=>c[1]==='prompt.submit').length,1);
      if(delegated)assert.equal(JSON.parse(f.files['project.json'].text).main.status,'idle');
    } finally {if(connection.get()!==old)connection.set(old);}
  }
});

test('décision du fil : la question partagée prime sur la salutation, un clic envoie seulement le choix au coordinateur',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const key='thread-aaaa1111', question='Quel nom préfères-tu : Noroît ou Alizé ?';
  const entry={key,bot:'alice',title:'Choix de recette',chantier:'choix-a',status:'done',
    text:'Bonjour.\n```hermes-status\n'+JSON.stringify({state:'waiting',note:question})+'\n```'};
  const raw=mod.wrapThreadReport(entry);
  assert.equal(mod.decisionQuestion(raw),question);
  assert.deepEqual(mod.decisionChoices(question),['Noroît','Alizé']);
  assert.deepEqual(mod.decisionChoices('Choix : /deploy ou /reset ?'),[]);
  const pj=JSON.parse(f.files['project.json'].text);
  pj.threads={[key]:{title:entry.title,bot:'alice',transport:'acp',harness:'claude-code',run:'r-one',
    status:'idle',review:'awaiting_input',summary:'Bonjour.',updated_at:new Date().toISOString()}};
  pj.chantiers={'choix-a':key};
  f.files['project.json'].text=JSON.stringify(pj);
  const p=mod.createProjects(sdk.host,f.ctx);
  const v=render(React.createElement(mod.ProjectsPage,{ctx:f.ctx,controller:p}));
  fireEvent.click(await waitFor(()=>v.getByRole('button',{name:'Ouvrir Projet d’origine'})));
  await waitFor(()=>assert.ok(p.state.views.main?.loaded));
  const main=p.state.views.main;
  main.messages.push({id:23,role:'user',content:raw},{role:'assistant',content:question});
  const r=p.state.project.threads[key];
  assert.equal(mod.pendingDecisions(p).length,1);
  for(const skip of [{summary_private:true},{report_pending:true},{review:'resolved'},{status:'active'}]){
    const save={...r};Object.assign(r,skip);assert.deepEqual(mod.pendingDecisions(p),[]);
    for(const k of Object.keys(skip))r[k]=save[k];
  }
  v.rerender(React.createElement(mod.ProjectsPage,{ctx:f.ctx,controller:p}));
  const card=await waitFor(()=>v.getByTestId('decision-card'));
  assert.ok(within(card).getByText(question));
  assert.match(v.getByTestId('project-digest').textContent,/Besoin de toi 1.*En cours 0.*Terminé 0/);
  const waiting=v.getByRole('region',{name:'Attend ta réponse'});
  assert.ok(within(waiting).getByText(question));
  const item=mod.pendingDecisions(p)[0];
  const box=v.getByRole('textbox',{name:'Écrire à Agent principal…'});
  fireEvent.change(box,{target:{value:'brouillon privé'}});
  const session=f.sessions[main.stored];
  session.messages=[...main.messages];
  const submissions=()=>f.calls.filter(c=>c[1]==='prompt.submit');
  await assert.rejects(mod.sendDecisionChoice(p,item,'Autre'));
  await assert.rejects(mod.sendDecisionChoice(p,{...item,run:'previous'},'Alizé'));
  await assert.rejects(mod.sendDecisionChoice(p,{...item,approval:true},'Alizé'));
  assert.equal(submissions().length,0);
  fireEvent.click(within(card).getByRole('button',{name:'Répondre'}));
  assert.equal(box.value,'brouillon privé');
  assert.equal(submissions().length,0);
  fireEvent.click(v.getByRole('button',{name:'Annuler la réponse'}));
  const pick=within(v.getByTestId('decision-card')).getByRole('button',{name:'Alizé'});
  fireEvent.click(pick);fireEvent.click(pick);
  await waitFor(()=>assert.equal(submissions().length,1));
  await waitFor(()=>assert.ok(!p.state.busy.main));
  const [[profile,,params]]=submissions();
  assert.equal(profile,'default');
  assert.equal(params.session_id,main.runtime);
  assert.equal(mod.splitPrompt(params.text).body,'> Choix de recette (chantier=choix-a) — '+question+'\n\nAlizé');
  assert.ok(!params.text.includes('brouillon privé'));
  assert.equal(params.attachments,undefined);
  assert.equal(box.value,'brouillon privé');
  assert.equal(v.queryByTestId('decision-card'),null);
  const replay={state:{project:p.state.project,views:{main:{messages:session.messages}}}};
  assert.deepEqual(mod.pendingDecisions(replay),[]);
  assert.equal(mod.liveBucket(replay,key,r),'running');
  assert.match(mod.liveReason({...replay,coordinatorLabel:'Julien'},key),/Attend Julien/);
  replay.state.project.main.status='active';
  const replyTo=chantier=>({role:'assistant',content:'```hermes-delegate\n'+JSON.stringify({chantier,task:'Suite'})+'\n```'});
  session.messages.push(replyTo('ailleurs'));
  assert.equal(mod.liveBucket(replay,key,r),'waiting','another handoff cannot hide the unanswered question');
  assert.equal(mod.pendingDecisions(replay)[0]?.key,key);
  session.messages.pop();
  session.messages.push(replyTo('choix-a'));
  assert.equal(mod.liveBucket(replay,key,r),'running');
  assert.deepEqual(mod.pendingDecisions(replay),[]);
  session.messages.push({role:'user',content:'Autre tâche'},{role:'assistant',content:'Merci'});
  assert.deepEqual(mod.pendingDecisions(replay),[],'an unrelated later turn cannot revive a routed choice');
  session.messages.splice(-3);
  replay.state.project.threads[key].title='Renommé';
  assert.deepEqual(mod.pendingDecisions(replay),[],'renaming cannot revive a submitted choice');
  session.messages.push({id:25,role:'user',content:raw});
  assert.equal(mod.pendingDecisions(replay)[0].id,25,'a new report can repeat a question');
  replay.state.project.chantiers={'another':key};
  assert.deepEqual(mod.pendingDecisions(replay),[],'a stale route must not get a choice');
  assert.equal(submissions().length,1);
  v.unmount();p.dispose();
});

test('permission ACP en cours : remonte sans rapport et sans accorder de droit ni partager le contenu privé',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const key='thread-aaaa1111', pj=JSON.parse(f.files['project.json'].text);
  pj.threads={[key]:{title:'Étape',bot:'alice',transport:'acp',harness:'claude-code',run:'r-one',status:'active',report_pending:true}};
  f.files['project.json'].text=JSON.stringify(pj);
  const rest=f.ctx.rest;let pending=true, approvals=0;
  f.ctx.rest=async(path,o)=>{
    if(path.endsWith('/runs/r-one'))return {thread:key,id:'r-one',state:pending?'waiting_approval':'running',events:[{input:'PRIVATE_INPUT'}]};
    if(path.endsWith('/approvals'))approvals++;
    return rest(path,o);
  };
  const p=mod.createProjects(sdk.host,f.ctx);await p.load();
  await p.pollExternal();const r=p.state.project.threads[key];
  await until(()=>mod.liveBucket(p,key,r)==='waiting');
  assert.deepEqual(mod.pendingDecisions(p),[{key,title:'Étape',approval:true}]);
  r.report_pending=false;assert.deepEqual(mod.pendingDecisions(p),[]);
  r.run='r-two';assert.equal(mod.liveBucket(p,key,r),'running');
  r.run='r-one';pending=false;await p.pollExternal();
  await until(()=>mod.liveBucket(p,key,r)==='running');
  assert.equal(approvals,0);assert.equal(f.calls.filter(c=>c[1]==='prompt.submit').length,0);
  p.dispose();
});

test('bilan : les échanges techniques restent consultables, une vraie réponse reste visible',()=>{
  const prompt='Claude Code demande date pour le mandat en cours. Le projet te délègue la décision. AUTORISER UNE FOIS p-0123456789ab';
  const ack='AUTORISER UNE FOIS p-0123456789ab';
  const messages=[{role:'user',content:prompt},{role:'assistant',content:ack},
    {role:'user',content:'Ma décision'},{role:'assistant',content:ack}];
  const v=render(React.createElement(mod.Transcript,{view:{messages},name:'Jarvis'}));
  const details=v.getByText('Décision de diagnostic local').closest('details');
  assert.equal(details.open,false);
  assert.equal(within(details).getByText(ack).textContent,ack);
  assert.equal(v.getAllByText(ack).length,2);
  v.unmount();
});

test('transfer to an exact project session, reject stale routing and double clicks', async () => {
  const w = workdirFixture(); Object.assign(sdk.host,w.h);
  const rest=w.ctx.rest;
  w.ctx.rest=async(path,o)=>{
    if (path==='/status') return {...await rest(path,o),inbox_enabled:true};
    if (path.endsWith('/supervisor/kick')) return {started:true};
    return rest(path,o);
  };
  const make=async id=>{
    await mod.createProject(w.ctx, id, '', '', 'full');
    const p=mod.createProjects(w.h,w.ctx,()=>crypto.randomUUID(),{id});
    await p.load(); await p.openMain();
    return p;
  };
  const p=await make('source'), dest=await make('target');
  const key=await p.newThread('alice','test','',[]);
  const dst=w.projects.target['project.json'], doc=JSON.parse(dst.text);
  doc.workdir='/home/u/Dev/repo'; dst.text=JSON.stringify(doc);
  const plan=await p.transferDestination('target');
  await assert.rejects(p.transferDestination('source'));
  await assert.rejects(p.transferThread(key,{...plan,destination:'elsewhere'},'task'));
  const request=w.h.requestProfile;
  w.h.requestProfile=async(route,method,params)=>{
    if(method==='session.cwd.set'){
      const snap=w.snapshots.get(dest.record('main').session_id);
      assert.equal(params.session_id,snap.session_id);
      snap.info.cwd=params.cwd;return snap.info;
    }
    return request(route,method,params);
  };
  const id=await p.transferThread(key,plan,'task');
  assert.equal(p.record(key).handoff.id,id);
  assert.equal(p.record(key).handoff.session,p.record(key).session_id);
  assert.equal(p.record(key).handoff.destination,dest.record('main').session_id);
  await assert.rejects(p.transferThread(key,plan,'task'));
  assert.equal(p.record('main').handoff,undefined);
  p.dispose();dest.dispose();
});

test('coordinator moved to another folder outside the project: actionable error, brought back on the SAME session', async () => {
  const w = workdirFixture(); Object.assign(sdk.host,w.h);
  await mod.createProject(w.ctx, 'moved', '', '', 'full');
  const doc=JSON.parse(w.projects.moved['project.json'].text); doc.workdir='/home/u/Dev/repo';
  w.projects.moved['project.json'].text=JSON.stringify(doc);
  const p=mod.createProjects(w.h,w.ctx,()=>crypto.randomUUID(),{id:'moved'});
  await p.load(); await p.openMain();
  const id=p.record('main').session_id, snap=w.snapshots.get(id);
  assert.equal(snap.info.cwd,'/home/u/Dev/repo');
  p.dispose();
  // Changed from Chats (GX10, 2026-12-21): the coordinator now works in an unrelated folder.
  snap.info.cwd='/home/u/Dev/other';
  const q=mod.createProjects(w.h,w.ctx,()=>crypto.randomUUID(),{id:'moved'});
  await q.load();
  const err=await q.openMain().then(()=>null,e=>e);
  assert.equal(err?.code,'wrongCwd');
  assert.match(q.state.mainError,/\/home\/u\/Dev\/other/);
  assert.match(q.state.mainError,/\/home\/u\/Dev\/repo/);
  assert.deepEqual(q.state.mainCwd,{cwd:'/home/u/Dev/other',expected:'/home/u/Dev/repo'});
  const request=w.h.requestProfile, moves=[];
  w.h.requestProfile=async(route,method,params)=>{
    if(method==='session.cwd.set'){moves.push(params);const s=[...w.snapshots.values()].find(x=>x.session_id===params.session_id);s.info.cwd=params.cwd;return s.info;}
    return request(route,method,params);
  };
  assert.equal(await q.relocateSession('main'),'/home/u/Dev/repo');
  assert.deepEqual(moves,[{session_id:snap.session_id,cwd:'/home/u/Dev/repo',profile:moves[0].profile}]);
  assert.equal(q.state.mainError,''); assert.equal(q.state.mainCwd,null);
  await q.openMain();
  assert.equal(q.record('main').session_id,id);
  assert.equal(w.calls.filter(c=>c[0]==='session.create').length,1);
  // Never another session: a changed durable id is refused, nothing is moved.
  snap.info.cwd='/home/u/Dev/other'; const real=snap.stored_session_id; snap.stored_session_id='durable-other';
  await assert.rejects(q.relocateSession('main'));
  assert.equal(moves.length,1); snap.stored_session_id=real;
  q.dispose();
});

test('permission popup sends one scoped reply and never a runner permission',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const key='thread-aaaa1111', question='Mathieu autorise-t-il une lecture fictive ?';
  const entry={key,bot:'alice',title:'Choix de recette',chantier:'choix-a',status:'done',
    text:'Bonjour.\n```hermes-status\n'+JSON.stringify({state:'waiting',note:question})+'\n```'};
  const raw=mod.wrapThreadReport(entry);
  assert.equal(mod.decisionQuestion(raw),question);
  const pj=JSON.parse(f.files['project.json'].text);
  pj.threads={[key]:{title:entry.title,bot:'alice',transport:'acp',harness:'claude-code',run:'r-one',
    status:'idle',review:'awaiting_input',summary:'Bonjour.',updated_at:new Date().toISOString()}};
  pj.chantiers={'choix-a':key};
  f.files['project.json'].text=JSON.stringify(pj);
  const p=mod.createProjects(sdk.host,f.ctx);
  const v=render(React.createElement(mod.ProjectsPage,{ctx:f.ctx,controller:p}));
  fireEvent.click(await waitFor(()=>v.getByRole('button',{name:'Ouvrir Projet d’origine'})));
  await waitFor(()=>assert.ok(p.state.views.main?.loaded));
  const main=p.state.views.main;
  main.messages.push({id:23,role:'user',content:raw},{role:'assistant',content:question});
  const r=p.state.project.threads[key];
  assert.equal(mod.pendingDecisions(p).length,1);
  for(const skip of [{summary_private:true},{report_pending:true},{review:'resolved'},{status:'active'}]){
    const save={...r};Object.assign(r,skip);assert.deepEqual(mod.pendingDecisions(p),[]);
    for(const k of Object.keys(skip))r[k]=save[k];
  }
  v.rerender(React.createElement(mod.ProjectsPage,{ctx:f.ctx,controller:p}));
  const card=await waitFor(()=>v.getByTestId('decision-card'));
  assert.ok(within(card).getByText(question));
  assert.match(v.getByTestId('project-digest').textContent,/Besoin de toi 1.*En cours 0.*Terminé 0/);
  const waiting=v.getByRole('region',{name:'Attend ta réponse'});
  assert.ok(within(waiting).getByText(question));
  const item=mod.pendingDecisions(p)[0];
  const box=v.getByRole('textbox',{name:'Écrire à Agent principal…'});
  fireEvent.change(box,{target:{value:'brouillon privé'}});
  const session=f.sessions[main.stored];
  session.messages=[...main.messages];
  const submissions=()=>f.calls.filter(c=>c[1]==='prompt.submit');
  assert.ok(mod.permissionQuestion(item));
  assert.equal(mod.permissionQuestion({...item,approval:true}),false);
  fireEvent.click(within(card).getByRole('button',{name:'Demande d’autorisation'}));
  const dialog=await waitFor(()=>v.getByRole('dialog',{name:'Demande d’autorisation'}));
  assert.ok(within(dialog).getByText(question));
  assert.equal(submissions().length,0);
  const allow=within(dialog).getByRole('button',{name:'Autoriser une fois'});
  fireEvent.click(allow);fireEvent.click(allow);
  await waitFor(()=>assert.equal(submissions().length,1));
  assert.equal(mod.splitPrompt(submissions()[0][2].text).body,'> Choix de recette (chantier=choix-a) — '+question+'\n\nAutoriser une fois');
  assert.equal(box.value,'brouillon privé');
  v.unmount();p.dispose();
});

test('private permission returns to the requesting native thread and expires on a newer turn',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const p=mod.createProjects(sdk.host,f.ctx);
  await p.load();await p.openMain();
  const key=await p.newThread('alice','Private','',[]);
  const rec=p.record(key), v=p.state.views[key];
  const question='Mathieu autorise-t-il une lecture fictive ?';
  const msg={role:'assistant',id:87,content:'Question\n```hermes-status\n'+JSON.stringify({state:'waiting',note:question})+'\n```'};
  const doc=JSON.parse(f.files['project.json'].text);
  for(const r of [rec,doc.threads[key]])Object.assign(r,{summary_private:true,review:'awaiting_input'});
  f.files['project.json'].text=JSON.stringify(doc);
  f.sessions[v.stored].messages=[msg];v.messages=[msg];
  const item=mod.directPermission(p,key);
  assert.equal(item?.question,question);
  await assert.rejects(mod.sendDecisionChoice(p,{...item,session:'elsewhere'},'Autoriser une fois'));
  f.sessions[v.stored].messages.push({role:'user',content:'different'});
  await assert.rejects(mod.sendDecisionChoice(p,item,'Autoriser une fois'));
  assert.equal(f.calls.filter(c=>c[1]==='prompt.submit').length,0);
  f.sessions[v.stored].messages=[msg]; p.state.views[key].messages=[msg];
  await mod.sendDecisionChoice(p,item,'Refuser');
  const calls=f.calls.filter(c=>c[1]==='prompt.submit');
  assert.equal(calls.length,1);
  assert.equal(calls[0][2].session_id,v.runtime);
  assert.equal(mod.splitPrompt(calls[0][2].text).body,'> '+question+'\n\nRefuser');
  p.dispose();
});

test('private permission repaints after a slow project write without reopening the thread',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const p=mod.createProjects(sdk.host,f.ctx);
  await p.load();await p.openMain();
  const key=await p.newThread('alice','Private','',[]);
  const v=p.state.views[key], rest=f.ctx.rest;
  let ready;
  const gate=new Promise(resolve=>{ready=resolve;});
  f.ctx.rest=async(path,o)=>{if(o?.method==='PUT')await gate;return rest(path,o);};
  const text='Question\n```hermes-status\n{"state":"waiting","note":"Mathieu autorise-t-il le test ?"}\n```';
  f.sessions[v.stored].messages=[{role:'assistant',content:text}];
  let seen=false;
  p.subscribe(()=>{if(mod.directPermission(p,key))seen=true;});
  f.emit({type:'message.complete',session_id:v.runtime,profile:'alice',seq:1,payload:{text}});
  await until(()=>p.state.views[key].messages.some(m=>m.content===text));
  assert.equal(seen,false);
  ready();await until(()=>seen);
  p.dispose();
});

test('two Desktop windows racing the same private permission submit one answer',async()=>{
  const f=fixture(); Object.assign(sdk.host,f.h);
  const a=mod.createProjects(sdk.host,f.ctx);
  await a.load();await a.openMain();
  const key=await a.newThread('alice','Review','',[]), sid=a.record(key).session_id;
  const doc=JSON.parse(f.files['project.json'].text);
  Object.assign(doc.threads[key],{review:'awaiting_input',summary_private:true});
  f.files['project.json'].text=JSON.stringify(doc);
  f.sessions[sid].messages=[{id:87,role:'assistant',content:'```hermes-status\n{"state":"waiting","note":"Mathieu autorise-t-il le test ?"}\n```'}];
  a.dispose();
  const windows=await Promise.all([1,2].map(async()=>{
    const p=mod.createProjects(sdk.host,f.ctx);await p.load();await p.openThread(key,{restore:true});return p;
  }));
  const decisions=windows.map(p=>mod.directPermission(p,key));
  assert.ok(decisions.every(Boolean));
  const results=await Promise.allSettled(windows.map((p,i)=>mod.sendDecisionChoice(p,decisions[i],i?'Autoriser une fois':'Refuser')));
  assert.equal(results.filter(x=>x.status==='fulfilled').length,1);
  assert.equal(f.calls.filter(c=>c[1]==='prompt.submit').length,1);
  windows.forEach(p=>p.dispose());
});

test('active coordinator: type, queue without redirect, start an independent thread, stop only the coordinator',async()=>{
  const f=fixture(); Object.assign(sdk.host,f.h);
  const base=f.h.requestProfile;
  sdk.host.requestProfile=async (r,m,params)=>{
    if(m==='session.interrupt'){
      assert.deepEqual(Object.keys(params).sort(),['execution_generation','profile','session_id']);
      assert.equal(params.execution_generation,1);
      f.calls.push([r.targetProfile,m,params]);
      const s=Object.values(f.sessions).find(s=>s.rt===params.session_id);
      s.running=false;
      return {status:'interrupted'};
    }
    const out=await base(r,m,params);
    if(m==='prompt.submit' && params.queued) return {status:'queued'};
    return out;
  };
  let n=0; const p=mod.createProjects(sdk.host,f.ctx,()=> 'parallel-'+(++n));
  const v=render(React.createElement(mod.ProjectsPage,{ctx:f.ctx,controller:p}));
  fireEvent.click(await v.findByRole('button',{name:'Ouvrir Projet d’origine'}));
  await until(()=>p.state.views.main && !p.state.busy.main);
  const s=f.sessions[p.record('main').session_id]; s.running=true;
  f.emit({type:'message.start',session_id:s.rt,profile:'default',seq:1,payload:{}});
  f.emit({type:'message.delta',session_id:s.rt,profile:'default',seq:2,payload:{text:'en direct'}});
  const pane=within(v.getByRole('region',{name:'Agent principal'}));
  await waitFor(()=>pane.getByText('en direct'));
  const input=pane.getByRole('textbox');
  assert.equal(input.disabled,false);
  fireEvent.change(input,{target:{value:'suite pour le coordinateur'}});
  fireEvent.keyDown(input,{key:'Enter'});
  await waitFor(()=>assert.equal(input.value,''));
  assert.equal(p.state.views.main.live,'en direct');
  const submits=()=>f.calls.filter(c=>c[1]==='prompt.submit');
  assert.equal(submits().length,1);
  assert.equal(submits()[0][2].queued,true);
  assert.equal(submits()[0][2].session_id,s.rt);
  fireEvent.change(input,{target:{value:'mission parallèle'}});
  fireEvent.click(pane.getByRole('button',{name:/Nouveau fil/}));
  await waitFor(()=>assert.equal(submits().length,2));
  assert.notEqual(submits()[1][2].session_id,s.rt);
  assert.match(submits()[1][2].text,/mission parallèle/);
  assert.ok(s.running);
  await waitFor(()=>assert.equal(input.value,''));
  fireEvent.change(input,{target:{value:'brouillon à garder'}});
  fireEvent.click(pane.getByRole('button',{name:/Arrêter la réponse/}));

  await waitFor(()=>assert.equal(s.running,false));
  assert.deepEqual(f.calls.filter(c=>c[1]==='session.interrupt').map(c=>c[2].session_id),[s.rt]);
  assert.equal(input.value,'brouillon à garder');
  assert.equal(submits().length,2);
  v.unmount();p.dispose();
});

test('canonical Stop holds queued messages for explicit resume and refuses a replacement turn', async () => {
  const f=fixture(), base=f.h.requestProfile;
  let generation=5, held=false, stopped=0, resumed=0;
  f.h.requestProfile=async(r,m,params)=>{
    if(m==='session.resume')return {...await base(r,m,params),execution_generation:generation,
      queue_held:held,pending:resumed?[]:[{status:'queued',admission_id:'next'}]};
    if(m==='session.interrupt'){
      assert.equal(params.execution_generation,generation);
      assert.equal(params.hold_queue,true);
      stopped++;held=true;
      return {execution_generation:generation,execution_state:'running'};
    }
    if(m==='prompt.resume_queue'){resumed++;held=false;return {};}
    return base(r,m,params);
  };
  Object.assign(sdk.host,f.h);
  const p=mod.createProjects(sdk.host,f.ctx);
  await p.load();await p.openMain();
  const s=f.sessions[p.record('main').session_id];s.running=true;
  const first=await p.openMain();
  generation++;
  await assert.rejects(p.interrupt('main',first),/tour a changé/);
  assert.equal(stopped,0);
  await p.interrupt('main',p.state.views.main);
  assert.equal(stopped,1);
  s.running=false;
  f.emit({type:'message.complete',session_id:s.rt,profile:'default',seq:12,payload:{status:'interrupted',outcome:'cancelled'}});
  await until(()=>p.state.views.main.held);
  assert.equal(await p.drainReports(),0);
  await p.resumeMainQueue();
  assert.equal(resumed,1);
  assert.equal(p.state.views.main.held,false);
  p.dispose();
});

test('parallel request: external engine never falls back to a native chat or unbound Claude',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const p=mod.createProjects(sdk.host,f.ctx,()=> 'parallel-123');
  await p.load();await p.openMain();
  p.state.project.defaults={harness:'claude-code'};
  await assert.rejects(p.parallelThread('texte'),/Claude/);
  assert.deepEqual(p.state.project.threads,{});
  p.state.project.defaults={harness:'codex'};
  const k=await p.parallelThread('texte');
  assert.equal(p.record(k).harness,'codex');
  assert.equal(p.record(k).desktop_request.session,p.record('main').session_id);
  assert.equal(p.record(k).ref,mod.delegationRef({chantier:k,task:'texte'}));
  assert.equal(f.calls.filter(c=>c[1]==='session.create').length,1);
  assert.equal(f.calls.filter(c=>c[1]==='prompt.submit').length,0);
  p.dispose();
});

test('steerState: Steer offered only during a turn, ready only when the engine announced steering', () => {
  assert.equal(mod.steerState({state: 'running', steering: true}, false), null);
  assert.deepEqual(mod.steerState({state: 'running', steering: true}, true), {ok: true});
  assert.deepEqual(mod.steerState({state: 'waiting_approval', steering: true}, true), {ok: true});
  assert.deepEqual(mod.steerState({state: 'running', steering: false}, true), {ok: false, why: 'unsupported'});
  assert.deepEqual(mod.steerState({state: 'queued'}, true), {ok: false, why: 'starting'});
  assert.deepEqual(mod.steerState({state: 'running', steering: true, cancel_requested: 'x'}, true), {ok: false, why: 'stopping'});
});

test('live thread during a turn: Steer joins the running turn, Queue and Interrupt-and-send stay, Stop stays; an engine without steering says so', async () => {
  const f=fixture(); Object.assign(sdk.host,f.h);
  const project=JSON.parse(f.files['project.json'].text);
  const key='thread-0123456789ac';
  project.threads={[key]:{harness:'codex',transport:'acp',bot:'default',title:'Fil orientable',status:'active',run:'r-000000000001',runs:['r-000000000001'],updated_at:new Date().toISOString()}};
  f.files['project.json'].text=JSON.stringify(project);
  let steering=true;
  const posts=[];
  const rest=f.ctx.rest;
  f.ctx.rest=async(path,opts)=>{
    if(path.endsWith('/threads/'+key+'/events')) return {runs:[{run:{id:'r-000000000001',state:'running',transport:'acp',steering,cancelable:true,started_at:new Date().toISOString()},
      events:[{seq:1,kind:'user.message',data:{text:'Fais la tâche.',from:'person'}},{seq:2,kind:'user.message',data:{text:'Plus court.',from:'person',steer:true}}]}],queue:[]};
    if(path.endsWith('/threads/'+key+'/steer')){posts.push(['steer',opts.body]);return {steered:true,run:'r-000000000001'};}
    if(path.endsWith('/threads/'+key+'/messages')){posts.push(['messages',opts.body]);return {queued:true,position:1};}
    return rest(path,opts);
  };
  const {v}=await openPilot(f);
  fireEvent.click((await v.findAllByText('Fil orientable'))[0]);
  const box=await v.findByTestId('live-input');
  const steer=await waitFor(()=>within(box).getByTestId('live-steer'));
  assert.equal(steer.textContent,'Orienter');
  assert.ok(within(box).getByRole('button',{name:'Interrompre et envoyer'}));
  assert.ok(within(box).getAllByRole('button',{name:'Mettre en file'}).length);
  assert.ok(v.getByRole('button',{name:'Arrêter ce fil'}),'Stop stays');
  // the steered message is tagged in the chat
  await waitFor(()=>assert.ok(v.getByTestId('live-steered')));
  const input=within(box).getByRole('textbox');
  fireEvent.change(input,{target:{value:'Concentre-toi sur les tests.'}});
  fireEvent.click(steer);
  await waitFor(()=>assert.deepEqual(posts.map(x=>x[0]),['steer']));
  assert.equal(posts[0][1].text,'Concentre-toi sur les tests.');
  await waitFor(()=>assert.equal(input.value,''));
  // Queue: a separate choice, still the /messages route without interrupt
  fireEvent.change(input,{target:{value:'Ensuite, relis.'}});
  fireEvent.click(within(box).getAllByRole('button',{name:'Mettre en file'}).at(-1));
  await waitFor(()=>assert.equal(posts.length,2));
  assert.deepEqual([posts[1][0],posts[1][1].text,posts[1][1].interrupt],['messages','Ensuite, relis.',false]);
  // an engine that did not announce steering: the button says why, nothing is sent through it
  steering=false;
  await waitFor(()=>assert.ok(v.getByTestId('live-steer-limit')),{timeout:6000});
  assert.match(v.getByTestId('live-steer-limit').textContent,/Orienter n’est pas disponible/);
  fireEvent.change(input,{target:{value:'Change de cap.'}});
  assert.equal(within(box).getByTestId('live-steer').disabled,true);
  fireEvent.click(within(box).getByTestId('live-steer'));
  await new Promise(r=>setTimeout(r,50));
  assert.equal(posts.length,2,'nothing steered, nothing queued behind the person\'s back');
  v.unmount();
});

test('cartes Kanban du projet : toutes celles du projet (coordinateur + fils), section repliable, état gardé par projet', async () => {
  const prefs={};
  // th1 porte t_11111111 (dans son propre fil), le coordinateur cite t_22222222 et t_33333333 ;
  // t_33333333 est déléguée à th2 dans un bloc hermes-delegate. Rien n'est filtré par bot.
  const project={threads:{
      th1:{title:'Fil A',bot:'luc',status:'idle',updated_at:'2026-12-29T10:00:00Z'},
      th2:{title:'Fil B',bot:'julien',status:'idle',updated_at:'2026-12-29T09:00:00Z'}},
    chantiers:{'audit':'th2'}};
  const views={
    main:{messages:[{role:'assistant',content:'Carte t_22222222 suivie.\n```hermes-delegate\n{"bot":"julien","chantier":"audit","task":"Audit t_33333333"}\n```'}]},
    th1:{messages:[{role:'user',content:'Corrige la carte t_11111111.'}]},
    th2:{messages:[]}};
  const known={t_11111111:{id:'t_11111111',title:'Fix login',status:'done'},t_22222222:{id:'t_22222222',title:'Doc',status:'blocked'},
    t_33333333:{id:'t_33333333',title:'Audit',status:'running'},t_44444444:{id:'t_44444444',title:'Ailleurs',status:'todo'}};
  let reads=0;
  const p={state:{project,views,kanban:known},kanbanCards:async()=>{reads++;return {available:true,tasks:[]};},openKanban:()=>true,
    uiPref:(k,d)=>k in prefs?prefs[k]:d,setUiPref:(k,v)=>{prefs[k]=v;}};
  const w=mod.projectCardLinks(p);
  assert.deepEqual([...w.cards].sort(),['t_11111111','t_22222222','t_33333333'],'cartes de tous les fils et du coordinateur, pas celles d\'un autre projet');
  assert.equal(w.links.t_11111111,'th1'); assert.equal(w.links.t_33333333,'th2');
  const props={p,view:views.main,project,ids:w.cards,known,links:w.links,title:'Cartes Kanban du projet',testid:'project-kanban',collapsible:'projectKanbanFolded'};
  const v=render(React.createElement(mod.ThreadKanban,props));
  const box=await v.findByTestId('project-kanban');
  assert.equal(reads,0,'les cartes déjà lues pour le projet ne sont pas relues');
  assert.deepEqual([...box.querySelectorAll('[data-card]')].map(e=>e.dataset.card),['t_22222222','t_33333333','t_11111111'],'bloqué, puis en cours, terminé en dernier');
  assert.ok(box.querySelector('[data-card="t_11111111"] [data-card-thread="th1"]'),'carte d\'un fil → lien vers ce fil');
  const toggle=within(box).getByTestId('project-kanban-toggle');
  assert.equal(toggle.getAttribute('aria-expanded'),'true');
  assert.match(toggle.textContent,/Cartes Kanban du projet · 3/);
  fireEvent.click(toggle);
  assert.equal(toggle.getAttribute('aria-expanded'),'false');
  assert.equal(box.querySelectorAll('[data-card]').length,0,'replié : les cartes sont masquées');
  assert.ok(within(box).getByText('Ouvrir le Kanban'),'le lien vers le Kanban reste là');
  assert.equal(prefs.projectKanbanFolded,true);
  assert.equal(Object.keys(known).length,4,'aucune carte supprimée');
  v.unmount();
  // Rouvert plus tard (changement de projet, rechargement) : reste replié, puis se rouvre d'un clic.
  const again=render(React.createElement(mod.ThreadKanban,props));
  const box2=await again.findByTestId('project-kanban');
  const t2=within(box2).getByTestId('project-kanban-toggle');
  assert.equal(t2.getAttribute('aria-expanded'),'false');
  fireEvent.click(t2);
  assert.equal(box2.querySelectorAll('[data-card]').length,3);
  assert.equal(prefs.projectKanbanFolded,false);
  again.unmount();
  // Vue d'un fil (sans `collapsible`) : inchangée, pas de bouton de repli.
  const tasks=[known.t_11111111];
  const plain=render(React.createElement(mod.ThreadKanban,{p:{kanbanCards:async()=>({available:true,tasks})},view:{messages:[]},project:{},ids:['t_11111111'],testid:'thread-kanban'}));
  const box3=await plain.findByTestId('thread-kanban');
  assert.equal(within(box3).queryByTestId('thread-kanban-toggle'),null);
  assert.equal(box3.querySelectorAll('[data-card]').length,1);
  plain.unmount();
});

test('suggestion « Tab » : règle du gateway (prompt.suggestion ancrée sur le tour terminé)', () => {
  let tr = mod.trackSuggestion(null, {type: 'message.start', payload: {turn_id: 't1'}});
  assert.equal(mod.trackSuggestion(tr, {type: 'prompt.suggestion', payload: {text: 'Trop tôt', turn_id: 't1'}}), tr, 'avant message.complete : ignorée');
  tr = mod.trackSuggestion(tr, {type: 'message.complete', payload: {}});
  assert.equal(mod.trackSuggestion(tr, {type: 'prompt.suggestion', payload: {text: 'Ancien tour', turn_id: 't0'}}), tr, 'autre tour : ignorée');
  tr = mod.trackSuggestion(tr, {type: 'prompt.suggestion', payload: {text: '  Ok, relance après 5 jours. ', turn_id: 't1'}});
  assert.equal(mod.offeredSuggestion(tr, {}), 'Ok, relance après 5 jours.');
  assert.equal(mod.offeredSuggestion(tr, {hasDraft: true}), null, 'brouillon : rien');
  assert.equal(mod.offeredSuggestion(tr, {busy: true}), null, 'tour en cours : rien');
  assert.equal(mod.offeredSuggestion({...tr, dismissed: true}, {}), null, 'Échap : rien');
  assert.equal(mod.trackSuggestion(tr, {type: 'message.start', payload: {turn_id: 't2'}}).text, null, 'le tour suivant efface');
});

test('coordinator composer: native next-prompt suggestion painted as ghost text, Tab fills (never sends), Esc hides', async () => {
  const f = fixture(); Object.assign(sdk.host, chatHost(f));
  const {v, field, composer} = await openPilot(f);
  fireEvent.change(field, {target: {value: 'Premier message'}});
  await React.act(async () => { fireEvent.click(within(composer).getByRole('button', {name: 'Envoyer'})); });
  const sid = Object.keys(f.sessions)[0], rt = f.sessions[sid].rt;
  await React.act(async () => {
    f.emit({type: 'message.start', session_id: rt, payload: {turn_id: 'turn-9'}});
    f.sessions[sid].messages.push({role: 'assistant', content: 'Demande prête pour Tamara.'});
    f.emit({type: 'message.complete', session_id: rt, payload: {text: 'Demande prête pour Tamara.'}});
  });
  await waitFor(() => assert.ok(!field.disabled));
  assert.equal(within(composer).queryByTestId('composer-suggestion-tab'), null, 'pas de suggestion sans événement du gateway');
  const sugg = 'Ok envoie la demande à Tamara, relance après 5 jours par courriel.';
  await React.act(async () => { f.emit({type: 'prompt.suggestion', session_id: rt, payload: {text: sugg, turn_id: 'turn-9'}}); });
  await waitFor(() => assert.equal(field.getAttribute('placeholder'), sugg));
  assert.ok(within(composer).getByTestId('composer-suggestion-tab'), 'badge Tab après le texte fantôme');
  assert.equal(field.value, '', 'le texte fantôme n’est pas dans le champ');
  const submits = f.calls.filter(c => c[1] === 'prompt.submit').length;
  await React.act(async () => { fireEvent.keyDown(field, {key: 'Tab'}); });
  await waitFor(() => assert.equal(field.value, sugg));
  assert.equal(f.calls.filter(c => c[1] === 'prompt.submit').length, submits, 'Tab remplit seulement, rien envoyé');
  assert.equal(within(composer).queryByTestId('composer-suggestion-tab'), null, 'brouillon : le fantôme disparaît');
  // Champ vidé : la suggestion revient ; Échap la cache jusqu'au prochain tour.
  fireEvent.change(field, {target: {value: ''}});
  await waitFor(() => assert.ok(within(composer).getByTestId('composer-suggestion-tab')));
  await React.act(async () => { fireEvent.keyDown(field, {key: 'Escape'}); });
  await waitFor(() => assert.equal(within(composer).queryByTestId('composer-suggestion-tab'), null));
  assert.equal(field.getAttribute('placeholder'), 'Écrire à Agent principal…');
  // Clic sur le badge = Tab (suggestion du tour suivant).
  await React.act(async () => {
    f.emit({type: 'message.start', session_id: rt, payload: {turn_id: 'turn-10'}});
    f.emit({type: 'message.complete', session_id: rt, payload: {text: 'Fait.'}});
    f.emit({type: 'prompt.suggestion', session_id: rt, payload: {text: 'Merci !', turn_id: 'turn-10'}});
  });
  const tab = await waitFor(() => within(composer).getByTestId('composer-suggestion-tab'));
  await React.act(async () => { fireEvent.click(tab); });
  await waitFor(() => assert.equal(field.value, 'Merci !'));
  assert.ok(within(composer).getByTestId('composer-edge'), 'liseré dégradé du composer natif');
  v.unmount();
});

test('integration policy: legacy and explicit off/full prompts stay byte-identical',async()=>{
  const send=async settings=>{
    const f=fixture();Object.assign(sdk.host,f.h);
    const doc=JSON.parse(f.files['project.json'].text);
    if(settings!==undefined)doc.settings=settings;
    f.files['project.json'].text=JSON.stringify(doc);
    const p=mod.createProjects(sdk.host,f.ctx);await p.load();await p.openMain();await p.send('main','Salut');
    const texts=f.calls.filter(c=>c[1]==='prompt.submit').map(c=>c[2].text);
    assert.equal(texts.length,1);
    p.dispose();return texts[0];
  };
  const legacy=await send();
  // Captured from 0.10.14 (after #93 split rule): strict text compatibility.
  const {createHash}=await import('node:crypto');
  assert.equal(createHash('sha256').update(legacy).digest('hex'),'de79f559842326d4c9a8349082f19d9b13fd02cfea0bdd96ca622aa27f0bcbf5');
  assert.equal(await send({kanban_integration:'off',bot_mode:'full'}),legacy);
  assert.equal(await send({kanban_integration:[],bot_mode:'invalid'}),legacy);

});


test('R1 direct chat uses external queue, never a Hermes session, keeps history; thin uses the native coordinator',async()=>{
  for(const kanban of ['off','tracking']){
    const f=fixture();Object.assign(sdk.host,f.h);
    const doc=JSON.parse(f.files['project.json'].text);
    doc.settings={kanban_integration:kanban,bot_mode:'off'};
    doc.defaults={harness:'codex'};doc.main={session_id:'historic-main',bot:'default',status:'idle'};
    f.files['project.json'].text=JSON.stringify(doc);
    let n=0;const p=mod.createProjects(sdk.host,f.ctx,()=>`direct000${++n}`);await p.load();await p.openMain();
    await p.send('main','Premier mandat');await p.send('main','Suite');
    const saved=JSON.parse(f.files['project.json'].text), rec=saved.threads[saved.direct_thread];
    assert.equal(rec.harness,'codex');assert.equal(rec.session_id,null);assert.equal(rec.report_pending,false);
    assert.deepEqual(rec.pending_followups.map(x=>x.task),['Premier mandat','Suite']);
    assert.equal(saved.main.session_id,'historic-main');
    assert.equal(f.calls.filter(c=>/^(session\.|prompt\.)/.test(c[1])).length,0);
    await assert.rejects(p.send('main','image',[],[{kind:'image'}]),/texte seulement/);
    await p.drainReports();await p.drainInbox();await p.catchUpDelegations();
    assert.equal(f.calls.filter(c=>/^(session\.|prompt\.)/.test(c[1])).length,0);
    await p.restartMain();await p.send('main','Nouvelle conversation');
    const restarted=JSON.parse(f.files['project.json'].text);
    assert.equal(Object.keys(restarted.threads).length,2);
    assert.ok(restarted.threads[saved.direct_thread]);
    assert.equal(restarted.main.session_id,'historic-main');
    p.dispose();
  }
  const f=fixture();Object.assign(sdk.host,f.h);
  const doc=JSON.parse(f.files['project.json'].text);doc.settings={kanban_integration:'full',bot_mode:'thin'};
  f.files['project.json'].text=JSON.stringify(doc);
  const p=mod.createProjects(sdk.host,f.ctx);await p.load();
  const rest=f.ctx.rest;
  f.ctx.rest=async(path,o)=>path.endsWith('/integration/main/prepare') ? {allowed:true,kanban:{id:'t_12345678'}} : rest(path,o);
  await p.openMain();await p.send('main','intake');
  assert.equal(f.calls.filter(c=>c[1]==='prompt.submit').length,1);
  assert.equal(p.state.mainError,'');p.dispose();
});

test('R2 full/full: native coordinator send waits for backend Kanban authorization',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const doc=JSON.parse(f.files['project.json'].text);doc.settings={kanban_integration:'full',bot_mode:'full'};
  f.files['project.json'].text=JSON.stringify(doc);
  const rest=f.ctx.rest;let allowed=false,checks=0;
  f.ctx.rest=async(path,o)=>{if(path.endsWith('/integration/main/prepare')){checks++;return {allowed,kanban:{id:'t_12345678'}};}return rest(path,o);};
  const p=mod.createProjects(sdk.host,f.ctx);await p.load();await p.openMain();
  await assert.rejects(p.send('main','mandat'),/t_12345678/);
  assert.equal(f.calls.filter(c=>c[1]==='prompt.submit').length,0);
  allowed=true;await p.send('main','mandat');
  assert.equal(checks,2);assert.equal(f.calls.filter(c=>c[1]==='prompt.submit').length,1);p.dispose();
});


test('R1 direct chat without CLI engine refuses instead of falling back to Hermes',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const doc=JSON.parse(f.files['project.json'].text);doc.settings={bot_mode:'off'};
  f.files['project.json'].text=JSON.stringify(doc);
  const p=mod.createProjects(sdk.host,f.ctx);await p.load();await p.openMain();
  await assert.rejects(p.send('main','task'),/exige un moteur externe/);
  assert.equal(f.calls.filter(c=>/^(session\.|prompt\.)/.test(c[1])).length,0);
  assert.equal(Object.keys(p.state.project.threads).length,0);p.dispose();
});

test('R3 full/thin and full/full native delegations wait in the existing supervisor queue', async()=>{
  for(const bot of ['thin','full']){
    const f=fixture();Object.assign(sdk.host,f.h);
    const doc=JSON.parse(f.files['project.json'].text);doc.thread_model='chosen-model';doc.thread_provider='chosen-provider';doc.settings={kanban_integration:'full',bot_mode:bot};
    f.files['project.json'].text=JSON.stringify(doc);
    const rest=f.ctx.rest;let checks=0;
    f.ctx.rest=async(path,o)=>{
      if(/\/integration\/thread-[^/]+\/prepare$/.test(path)){
        checks++;return {allowed:false,kanban:{id:'t_12345678'}};
      }
      return rest(path,o);
    };
    const p=mod.createProjects(sdk.host,f.ctx,()=> 'native00001');await p.load();
    const key=await p.newThread(p.state.project.bots[0],'Task','Implement',[{folder:'project',path:'CONTEXT.md'}],{fromCoordinator:true});
    const saved=JSON.parse(f.files['project.json'].text).threads[key];
    assert.equal(saved.session_id,null);assert.ok(saved.integration_pending.task.endsWith('Implement'));
    assert.ok(saved.integration_pending.task.includes('CONTEXT.md'));
    assert.equal(saved.native_model,'chosen-model');assert.equal(saved.native_provider,'chosen-provider');
    assert.equal(saved.harness,'hermes-native');assert.equal(checks,1);
    assert.equal(f.calls.filter(c=>/^(session\.create|prompt\.submit)$/.test(c[1])).length,0);
    await assert.rejects(p.setReview(key,'resolved'),/carte Kanban/);
    assert.notEqual(p.state.project.threads[key].review,'resolved');
    p.dispose();
  }
});

test('R6 supervisor fence discards late native completion and queued report',async()=>{
  const f=fixture();Object.assign(sdk.host,f.h);
  const pending=[];f.ctx.storage.get=(k,d)=>k==='reports:test'?pending:d;
  const p=mod.createProjects(sdk.host,f.ctx,()=>'fenced00001');await p.load();await p.openMain();
  const key=await p.newThread('alice','Work','Task',[],[],{fromCoordinator:true});
  const old=p.record(key).session_id, rt=p.state.views[key].runtime;
  const doc=JSON.parse(f.files['project.json'].text);
  doc.settings={kanban_integration:'full',bot_mode:'thin'};
  doc.threads[key].integration_stop={state:'pending',session_id:old};
  doc.threads[key].status='blocked';doc.threads[key].review='blocked';
  doc.threads[key].summary='previous';doc.threads[key].report_pending=false;
  f.files['project.json'].text=JSON.stringify(doc);
  // The event arrives before the Desktop's next polling pass.
  p.state.project.settings=doc.settings;
  f.emit({type:'message.complete',session_id:rt,profile:'alice',seq:999,payload:{text:'STALE RESULT'}});
  await until(()=>p.record(key).integration_stop);
  pending.push({key,bot:'alice',title:'Work',text:'STALE RESULT',status:'done',at:'queued'});
  await p.drainReports();
  assert.equal(p.state.reportsPending,0);
  assert.equal(JSON.parse(f.files['project.json'].text).threads[key].summary,'previous');
  assert.equal(p.record(key).status,'blocked');
  assert.equal(p.state.views[key].running,false);
  assert.equal(p.record(key).session_id,old);
  assert.equal(f.calls.filter(c=>c[1]==='prompt.submit'&&c[2].text.includes('STALE RESULT')).length,0);
  p.dispose();
});

test('R8 native pending stop gates sends even after switching integration off',async()=>{
  for(const mode of ['off','tracking']){
    const f=fixture();Object.assign(sdk.host,f.h);
    const p=mod.createProjects(sdk.host,f.ctx,()=>'fenced00002');await p.load();await p.openMain();
    const key=await p.newThread('alice','Work','Task');
    const doc=JSON.parse(f.files['project.json'].text);doc.settings={kanban_integration:mode,bot_mode:'full'};
    doc.threads[key].integration_stop={state:'pending',session_id:doc.threads[key].session_id};
    doc.threads[key].status='blocked';f.files['project.json'].text=JSON.stringify(doc);
    Object.assign(p.state.project,doc);
    const rest=f.ctx.rest;let checks=0;
    f.ctx.rest=async(path,o)=>{
      if(path.endsWith(`/integration/${key}/prepare`)){
        checks++;const current=JSON.parse(f.files['project.json'].text);
        const allowed=current.threads[key].integration_stop.state==='stopped';
        if(allowed){delete current.threads[key].integration_stop;f.files['project.json'].text=JSON.stringify(current);}
        return {allowed};
      }
      return rest(path,o);
    };
    const count=f.calls.filter(c=>c[1]==='prompt.submit').length;
    await assert.rejects(p.send(key,'next'));
    assert.equal(checks,1);assert.equal(f.calls.filter(c=>c[1]==='prompt.submit').length,count);
    f.sessions[p.record(key).session_id].running=true;
    await assert.rejects(p.instruct(key,'steer while stopping'));
    assert.equal(f.calls.filter(c=>c[1]==='session.steer').length,0);
    f.sessions[p.record(key).session_id].running=false;
    const stopped=JSON.parse(f.files['project.json'].text);stopped.threads[key].integration_stop.state='stopped';
    f.files['project.json'].text=JSON.stringify(stopped);f.files['project.json'].sha256='stop-confirmed';
    await p.send(key,'next');
    assert.equal(checks,2);assert.equal(f.calls.filter(c=>c[1]==='prompt.submit').length,count+1);
    assert.equal(p.record(key).integration_stop,undefined);p.dispose();
  }
});

test('R9 persistent fence wins over stale Native cache for steer and submit',async()=>{
  for(const mode of ['off','tracking']) for(const kind of ['steer','submit']){
    const f=fixture();Object.assign(sdk.host,f.h);
    const p=mod.createProjects(sdk.host,f.ctx,()=>'r9thread0001');await p.load();await p.openMain();
    const key=await p.newThread('alice','Work','');
    const doc=JSON.parse(f.files['project.json'].text);doc.settings={kanban_integration:mode,bot_mode:'full'};
    f.files['project.json'].text=JSON.stringify(doc);p.state.project.settings=doc.settings;
    const sid=p.record(key).session_id;f.sessions[sid].running=kind==='steer';
    const pending=()=>{
      const disk=JSON.parse(f.files['project.json'].text);
      disk.threads[key].integration_stop={state:'pending',session_id:sid};
      disk.threads[key].status='blocked';disk.threads[key].review='blocked';
      f.files['project.json']={...f.files['project.json'],text:JSON.stringify(disk),sha256:'r9-fence'};
      assert.equal(p.record(key).integration_stop,undefined,'cache is deliberately stale');
    };
    const rest=f.ctx.rest;
    f.ctx.rest=(path,o)=>path.endsWith('/prepare') ? Promise.resolve({allowed:true}) : rest(path,o);
    if(kind==='steer') pending();
    else {
      // Publish after prepare/refresh/composition, during the last route lookup.
      const routes=sdk.host.profileRoutes;let armed=true;
      sdk.host.profileRoutes=async()=>{
        const out=await routes();
        if(armed&&p.state.views[key]?.running){armed=false;pending();}
        return out;
      };
    }
    const before=f.calls.filter(c=>['session.steer','prompt.submit'].includes(c[1])).length;
    await assert.rejects(kind==='steer'?p.instruct(key,'do more'):p.send(key,'do more'),/arrêt|stop/i);
    assert.equal(f.calls.filter(c=>['session.steer','prompt.submit'].includes(c[1])).length,before);
    assert.equal(JSON.parse(f.files['project.json'].text).threads[key].status,'blocked');
    p.dispose();
  }
});

test('R9 Native steer without fence succeeds; cached pending is visibly refused',async()=>{
  for(const fenced of [false,true]){
    const f=fixture();Object.assign(sdk.host,f.h);
    const p=mod.createProjects(sdk.host,f.ctx,()=>'r9thread0002');await p.load();await p.openMain();
    const key=await p.newThread('alice','Work','');f.sessions[p.record(key).session_id].running=true;
    if(fenced){
      const rec={state:'pending'};p.record(key).integration_stop=rec;
      const doc=JSON.parse(f.files['project.json'].text);doc.threads[key].integration_stop=rec;
      f.files['project.json'].text=JSON.stringify(doc);
      await assert.rejects(p.instruct(key,'do more'));
    }else await p.instruct(key,'do more');
    assert.equal(f.calls.filter(c=>c[1]==='session.steer').length,fenced?0:1);
    p.dispose();
  }
});

test('R9 attachment compatibility retry rereads the coordinator fence',async()=>{
  const f=fixture(),up=uploadHost(f);let refused=0;
  Object.assign(sdk.host,{...up,requestProfile:async(route,method,params)=>{
    if(method==='prompt.submit'&&params.attachments){
      refused++;
      const disk=JSON.parse(f.files['project.json'].text);
      disk.main.integration_stop={state:'pending'};disk.main.status='blocked';
      f.files['project.json']={...f.files['project.json'],text:JSON.stringify(disk),sha256:'r9-retry-fence'};
      throw Error('invalid params for prompt.submit: attachments: Extra inputs are not permitted');
    }
    return up.requestProfile(route,method,params);
  }});
  const p=mod.createProjects(sdk.host,f.ctx);await p.load();await p.openMain();
  await assert.rejects(p.send('main','image',[],[{kind:'image',name:'a.png',dataUrl:'data:image/png;base64,AQ=='}]),/arrêt|stop/i);
  assert.equal(refused,1);
  assert.equal(f.calls.filter(c=>c[1]==='prompt.submit').length,0,'no fallback submission after fence');
  assert.equal(JSON.parse(f.files['project.json'].text).main.status,'blocked');
  assert.equal(p.state.views.main.uncertain,false);
  assert.equal(f.calls.filter(c=>c[1]==='image.detach').length,1);
  p.dispose();
});

test('R11 creation defaults select a ready CLI, reject blocked engines and never fall back to Native',async()=>{
  const settings={harnesses:{enabled:['hermes-native','claude-code','codex'],default:'hermes-native'}};
  const registry={implemented:['claude-code','codex'],engines:{'claude-code':{installed:true,auth:{state:'blocked',reason:'claude_account.unsupported'}},codex:{installed:true,auth:{state:'ok'}}}};
  mod.applySettings(settings);
  const v=render(React.createElement(mod.NewProjectEngine,{value:'',onChange(){},registry:mod.normalizeRegistry(registry),botMode:'off'}));
  assert.equal(v.getByTestId('new-project-engine').value,'codex');
  assert.ok(![...v.getByTestId('new-project-engine').options].some(o=>o.value==='hermes-native'));
  v.unmount();
  const f=fixture(settings);Object.assign(sdk.host,f.h);const rest=f.ctx.rest;let created;
  f.ctx.rest=async(path,o)=>{
    if(path==='/harnesses')return registry;
    if(path==='/projects'&&o?.method==='POST'){created=o.body;const doc=JSON.parse(f.files['project.json'].text);doc.settings={kanban_integration:'off',bot_mode:o.body.bot_mode};doc.defaults={harness:o.body.engine};f.files['project.json'].text=JSON.stringify(doc);return {project:o.body.id};}
    return rest(path,o);
  };
  await mod.createProject(f.ctx,'Ready CLI');assert.equal(created.engine,'codex');assert.equal(created.bot_mode,'off');
  const p=mod.createProjects(sdk.host,f.ctx,()=> 'r11-direct');await p.load();await p.openMain();await p.send('main','First message');
  const doc=JSON.parse(f.files['project.json'].text);assert.equal(doc.threads[doc.direct_thread].harness,'codex');assert.equal(doc.threads[doc.direct_thread].pending_followups[0].task,'First message');
  assert.equal(f.calls.filter(c=>/^(session\.|prompt\.)/.test(c[1])).length,0);p.dispose();
  await assert.rejects(mod.createProject(f.ctx,'Blocked','','claude-code'),/CLI/);
  await assert.rejects(mod.createProject(f.ctx,'Native','','hermes-native'),/CLI/);
});

test('R11 no ready CLI: visible action, no creation or native send until an explicit thin/full choice',async()=>{
  mod.applySettings({});
  const v=render(React.createElement(mod.NewProjectEngine,{value:'',onChange(){},registry:mod.normalizeRegistry(null),botMode:'off'}));
  assert.match(v.getByRole('alert').textContent,/thin.*full|mince.*complet/i);assert.match(v.getByRole('alert').textContent,/CLI/);v.unmount();
  for(const mode of ['off','thin','full']){
    const f=fixture();Object.assign(sdk.host,f.h);const rest=f.ctx.rest;let posts=0;
    f.ctx.rest=async(path,o)=>{if(path==='/harnesses')return {engines:{}};if(path==='/projects'&&o?.method==='POST'){posts++;const doc=JSON.parse(f.files['project.json'].text);doc.settings={kanban_integration:'off',bot_mode:o.body.bot_mode};f.files['project.json'].text=JSON.stringify(doc);return {project:o.body.id};}return rest(path,o);};
    if(mode==='off'){await assert.rejects(mod.createProject(f.ctx,'No CLI'),/CLI/);assert.equal(posts,0);assert.equal(f.calls.filter(c=>/^(session\.|prompt\.)/.test(c[1])).length,0);continue;}
    await mod.createProject(f.ctx,'Native','','hermes-native',mode);const p=mod.createProjects(sdk.host,f.ctx);await p.load();await p.openMain();await p.send('main','Hello');assert.equal(f.calls.filter(c=>c[1]==='prompt.submit').length,1);p.dispose();
  }
});

test('R11 gallery form offers explicit coordinator role and submits the displayed engine',async()=>{
  for(const ready of [true,false]){
    const posts=[];const registry={implemented:['codex'],engines:{codex:{installed:ready,auth:{state:ready?'ok':'missing'}}}};
    const ctx={storage:{get:(k,d)=>d,set(){}},rest:async(path,o)=>{
      if(path==='/status')return {plugin:'hermes-projects',multiproject:true,settings:{harnesses:{enabled:['hermes-native','codex']}}};
      if(path==='/harnesses')return registry;
      if(path==='/projects'&&o?.method==='POST'){posts.push(o.body);throw Error('captured POST');}
      if(path==='/projects')return {projects:[]};throw Error(path);
    }};
    const v=render(React.createElement(mod.ProjectsPage,{ctx}));
    fireEvent.click(await waitFor(()=>v.getByRole('button',{name:'Nouveau projet'})));
    fireEvent.change(v.getByRole('textbox',{name:'Nom du projet'}),{target:{value:'Proposed values'}});
    if(ready){await waitFor(()=>assert.equal(v.getByTestId('new-project-engine').value,'codex'));}
    else {
      assert.equal(v.getByRole('button',{name:'Créer',exact:true}).disabled,true);
      assert.match(v.getByRole('alert').textContent,/CLI/);
      fireEvent.change(v.getByTestId('new-project-bot-mode'),{target:{value:'thin'}});
      assert.equal(v.getByTestId('new-project-engine').value,'hermes-native');
    }
    fireEvent.click(v.getByRole('button',{name:'Créer',exact:true}));
    await waitFor(()=>assert.equal(posts.length,1));
    assert.equal(posts[0].engine,ready?'codex':'hermes-native');assert.equal(posts[0].bot_mode,ready?'off':'thin');
    v.unmount();
  }
});

test('chat natif Hermes : bulle ajustée à droite (coins 6 px, fond du chat natif), réponse libre sans étiquette de nom',()=>{
  const messages=[{role:'user',content:'Corrige le bouton export'},{role:'assistant',content:'Je confie ça à Julien.'}];
  const v=render(React.createElement(mod.Transcript,{view:{messages,live:'En cours de rédaction'},name:'Jarvis'}));
  const scroller=v.container.querySelector('[data-room-transcript]');
  assert.ok(scroller,'le fil porte le crochet de prose du chat natif');
  assert.ok(scroller.querySelector('[data-room-transcript-column]'));
  const bubble=v.getByTestId('user-bubble');
  assert.equal(bubble.textContent,'Corrige le bouton export');
  assert.equal(bubble.style.width,'fit-content');
  assert.match(bubble.style.borderRadius,/portal-radius-surface, 6px/);
  assert.match(bubble.style.background,/--dt-user-bubble/);
  const rows=[...v.container.querySelectorAll('[data-message-row]')];
  assert.deepEqual(rows.map(r=>r.getAttribute('data-room-message')),['user','member']);
  // Comme le chat natif : aucune ligne « Jarvis » au-dessus de la réponse ni du texte en direct.
  assert.ok(!rows[1].textContent.startsWith('Jarvis'));
  assert.equal(v.getByTestId('live-reply').textContent,'En cours de rédaction');
  assert.equal(mod.LIVE_BUBBLE.borderRadius,mod.USER_BUBBLE.borderRadius);
  v.unmount();
});
