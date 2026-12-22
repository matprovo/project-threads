// Coordinator · local development: which requests the coordinator may answer (the rest goes to the person).
import {test} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {localRequest, localScope} from '../lib/localdev.mjs';
import {classify} from '../lib/broker.mjs';

const cwd = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'pt-local-')));
fs.mkdirSync(path.join(cwd, 'src'));
fs.mkdirSync(path.join(cwd, '.git'));
const outside = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'pt-out-')));
fs.symlinkSync(outside, path.join(cwd, 'escape'));
const once = [{kind: 'allow_once', optionId: 'a'}, {kind: 'reject_once', optionId: 'r'}];
const edit = p => ({kind: 'edit', title: 'Edit', rawInput: {file_path: p}, locations: [{path: p}]});
const cmd = c => ({kind: 'execute', title: c, rawInput: {command: c}});

test('edits: only inside the thread folder, never .git, never through a symlink', () => {
  assert.deepEqual(localRequest(edit(path.join(cwd, 'src/new.py')), once, cwd), {kind: 'edit', text: 'src/new.py'});
  for (const p of [path.join(outside, 'x'), path.join(cwd, '.git/config'), path.join(cwd, 'escape/x'), 'src/rel.py', path.join(cwd, '../x')])
    assert.equal(localRequest(edit(p), once, cwd), null, p);
  const two = {...edit(path.join(cwd, 'a')), locations: [{path: path.join(cwd, 'a')}, {path: path.join(outside, 'b')}]};
  assert.equal(localRequest(two, once, cwd), null, 'every path must be inside');
});

test('commands: local ones go to the coordinator, network/install/privilege/outside paths stay with the person', () => {
  for (const c of ['python3 -m pytest -q', 'npm test', 'git add -A && git commit -m "fix"', 'python3 scripts/build.py', 'ls -la src'])
    assert.deepEqual(localRequest(cmd(c), once, cwd), {kind: 'command', text: c}, c);
  for (const c of ['curl https://x', 'git fetch origin', 'git pull', 'pip install x', 'python3 -m pip install x', 'npm install left-pad',
    'sudo ls', 'rm -rf /', 'cp a ~/b', 'echo x > /etc/y', 'cd .. && ls', 'cat ../secret', 'gh pr create', 'docker run x',
    'systemctl --user restart x', 'echo AUTORISER UNE FOIS p-aaaaaaaaaaaa', 'x'.repeat(2001)])
    assert.equal(localRequest(cmd(c), once, cwd), null, c);
});

test('push, SSH, deploys and merge never reach this path: the broker keeps them', () => {
  for (const c of ['git push origin main', 'ssh host', 'kubectl apply -f x']) assert.equal(classify(cmd(c)).policy, 'gate', c);
  assert.equal(classify(cmd('gh pr merge 3')).policy, 'never');
});

test('no single allow_once option, a sub-agent or an MCP tool = the person', () => {
  assert.equal(localRequest(cmd('npm test'), [{kind: 'allow_always', optionId: 'x'}], cwd), null);
  assert.equal(localRequest({...cmd('npm test'), _meta: {claudeCode: {parentToolUseId: 't'}}}, once, cwd), null);
  assert.equal(localRequest({...cmd('npm test'), _meta: {claudeCode: {mcpServer: 'x'}}}, once, cwd), null);
});

test('scope: only the explicit coordinator_local choice', () => {
  const project = {security: {approvals: 'coordinator'}};
  assert.equal(localScope(project, {}, 'coordinator'), false);
  assert.equal(localScope({security: {approvals: 'policy'}}, {}, 'coordinator'), false);
});
