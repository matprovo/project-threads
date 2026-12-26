// "Complet" (permission full) for a live Claude Code thread: ordinary requests are allowed at once by
// policy, nobody waits 15 minutes; push/SSH/deploys still go to the person, merge stays refused.
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {ApprovalBroker} from '../lib/broker.mjs';

const OPTIONS = [{optionId: 'a1', kind: 'allow_once', name: 'Allow'}, {optionId: 'aa', kind: 'allow_always', name: 'Always'},
  {optionId: 'r1', kind: 'reject_once', name: 'Deny'}];

function broker(log) {
  return new ApprovalBroker({timeoutMs: 50, store: {logApproval: () => 1,
    decideApproval: (_, decision, by) => log.push({decision, by}), allow() {}, isAllowed: () => false}});
}
function ctx(permission, events) {
  return {runId: 'r', thread: 't', permission, emit: (k, d) => events.push([k, d]), setState() {}};
}
const edit = {kind: 'edit', title: 'Write app.js', rawInput: {file_path: '/w/app.js', content: 'x'}};
const cmd = c => ({kind: 'execute', title: c, rawInput: {command: c}});

test('full: Write, Edit and local commands are allowed at once, several at a time', async () => {
  const log = [], ev = [], b = broker(log);
  const out = await Promise.all([b.request({toolCall: edit, options: OPTIONS}, ctx('full', ev)),
    b.request({toolCall: cmd('python3 -c "import json"'), options: OPTIONS}, ctx('full', ev)),
    b.request({toolCall: cmd('npm install'), options: OPTIONS}, ctx('full', ev))]);
  for (const o of out) assert.deepEqual(o, {outcome: {outcome: 'selected', optionId: 'a1'}});
  assert.deepEqual(log.map(x => x.by), ['policy', 'policy', 'policy']);
  assert.ok(!ev.some(([k]) => k === 'permission.request'), 'never shown as a question');
});

test('full: push, SSH and deploys still ask the person; merge stays refused', async () => {
  const log = [], ev = [], b = broker(log);
  const pushP = b.request({toolCall: cmd('git push origin main'), options: OPTIONS}, ctx('full', ev));
  const asked = ev.find(([k]) => k === 'permission.request')?.[1];
  assert.ok(asked, 'went to the person');
  b.decide(asked.request_id, 'deny');
  const push = await pushP;
  assert.deepEqual(log.at(-1), {decision: 'deny', by: 'person'});
  assert.ok(ev.some(([k, d]) => k === 'permission.request' && d.policy === 'gate'));
  assert.equal(push.outcome.optionId, 'r1');
  const merge = await b.request({toolCall: cmd('gh pr merge 3'), options: OPTIONS}, ctx('full', ev));
  assert.equal(merge.outcome.optionId, 'r1');
  assert.equal(log.at(-1).by, 'policy');
});

test('workspace-write is unchanged: the request waits for an answer', async () => {
  const log = [], ev = [], b = broker(log);
  const p = b.request({toolCall: edit, options: OPTIONS}, ctx('workspace-write', ev));
  const asked = ev.find(([k]) => k === 'permission.request')?.[1];
  assert.ok(asked, 'shown as a question');
  assert.equal(log.length, 0, 'not decided by itself');
  b.decide(asked.request_id, 'allow_once');
  assert.equal((await p).outcome.optionId, 'a1');
});
