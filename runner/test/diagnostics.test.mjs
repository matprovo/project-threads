import test from 'node:test';
import assert from 'node:assert/strict';
import {diagnosticCommand, diagnosticScope} from '../lib/diagnostics.mjs';
import {ApprovalBroker} from '../lib/broker.mjs';

const cmd = '/usr/bin/getconf LONG_BIT';
const tool = {kind: 'execute', title: cmd, rawInput: {command: cmd, description: 'Word size'}};
const options = [{kind: 'allow_once', optionId: 'yes'}, {kind: 'reject_once', optionId: 'no'}];

test('only complete literal commands with an unambiguous one-time option', () => {
  assert.equal(diagnosticCommand(tool, options), cmd);
  for (const text of ['getconf LONG_BIT', cmd+' ', cmd+'\n', cmd+'; date', cmd+' | cat', cmd+' > file',cmd+' $(date)',[cmd]]) {
    assert.equal(diagnosticCommand({...tool,title:text, rawInput:{command:text}},options),null);
  }
  for (const patch of [{title:'Terminal'}, {kind:'read'}, {name:'Other'},
    {_meta:{claudeCode:{mcpServer:{name:'external'}}}}, {_meta:{claudeCode:{parentToolUseId:'sub'}}}, {rawInput:{command:cmd, run_in_background:true}}, {rawInput:{command:cmd,script:'x'}}])
    assert.equal(diagnosticCommand({...tool,...patch},options),null);
  assert.equal(diagnosticCommand(tool,[]),null);
  assert.equal(diagnosticCommand(tool,[...options,{kind:'allow_always',optionId:'yes'}]),null);
});

test('explicit project opt-in, shared Claude turn and matching account required', () => {
  const fields = {harness:'claude-code', transport:'acp', claude_binding:'bound'};
  const run = {...fields,thread:'k',id:'r',mode:'default',permission:'workspace-write',session_id:'session',state:'waiting_approval'};
  const t = {...fields,run:'r',status:'active',report_pending:true};
  const p = {defaults:fields,main:{bot:'jarvis',session_id:'main',status:'idle'},coordinator_bot:'jarvis',
    security:{approvals:'coordinator'},threads:{k:t}};
  assert.ok(diagnosticScope(p,run,'coordinator'));
  assert.ok(!diagnosticScope(p,run,'person'));
  for (const patch of [{paused:true},{security:{}},{security:{approvals:'human'}},{security:{approvals:'policy'}},{coordinator_bot:'other'}])
    assert.ok(!diagnosticScope({...p,...patch},run,'coordinator'));
  for (const patch of [{run:'other'}, {report_pending:false}, {summary_private:true}, {pending_followups:[{}]}, {claude_binding:'new'}])
    assert.ok(!diagnosticScope({...p,threads:{k:{...t,...patch}}},run,'coordinator'));
  for (const patch of [{mode:'plan'}, {harness:'codex'}, {cancel_requested:true}, {state:'completed'}])
    assert.ok(!diagnosticScope(p,{...run,...patch},'coordinator'));
});

test('only a fresh affirmative answer wins; missing, stale, gate or negative stays human', async () => {
  for (const scenario of ['yes','no','error','deny','drop','gate']) {
    const log=[];
    const b=new ApprovalBroker({store:{logApproval:()=>1,decideApproval:(_,decision,by)=>log.push({decision,by})}});
    let answer, id;
    const result=b.request({toolCall:scenario==='gate'?{title:'git push'}:tool,options},
      {runId:'r',thread:'t',emit:(kind,data)=>{if(kind==='permission.request')id=data.request_id;},setState:()=>{},
       consult:()=>new Promise((resolve,reject)=>{answer=()=>scenario==='error'?reject(Error()):resolve(scenario!=='no');})});
    if (scenario==='deny') b.decide(id,'deny');
    if (scenario==='drop') b.dropRun('r');
    if (scenario==='gate') assert.equal(answer,undefined);
    answer?.();
    await new Promise(r=>setImmediate(r));
    if (['no','gate','error'].includes(scenario)) {assert.deepEqual(log,[]); b.decide(id,'deny');}
    await result;
    assert.equal(log.length,1);
    assert.equal(log[0].by,scenario==='yes'?'coordinator':scenario==='drop'?'runner':'person');
    assert.equal(log[0].decision,scenario==='yes'?'allow_once':scenario==='drop'?'cancelled':'deny');
  }
});
