// Runner end-to-end against the fake ACP agent (official SDK on both sides): streaming, approvals,
// policies, MCP tools, mode forcing, queue/busy, cancel, resume after a runner restart.
import {test, before, after} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import http from 'node:http';
import crypto from 'node:crypto';
import {fileURLToPath} from 'node:url';
import {Runner} from '../pt-runner.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const FAKE = path.join(HERE, 'fake-acp-agent.mjs');
let root, state, runner, pdir, cwd;

function call(sock, method, p, body) {
  return new Promise((resolve, reject) => {
    const data = body ? JSON.stringify(body) : '';
    const req = http.request({socketPath: sock, path: p, method, headers: {'content-type': 'application/json', 'content-length': Buffer.byteLength(data)}}, res => {
      let s = ''; res.on('data', c => { s += c; }); res.on('end', () => resolve({status: res.statusCode, body: JSON.parse(s || '{}')}));
    });
    req.on('error', reject); req.end(data);
  });
}

function newRun(thread) {
  const id = 'r-' + crypto.randomBytes(6).toString('hex');
  const runPath = path.join(pdir, 'runs', id + '.json');
  fs.writeFileSync(runPath, JSON.stringify({id, contract: 1, thread, harness: 'acp-test', state: 'starting', transport: 'acp', last_event_seq: 0}));
  return {id, runPath};
}

const readRun = rp => JSON.parse(fs.readFileSync(rp, 'utf8'));
const events = rp => { try { return fs.readFileSync(rp.replace(/\.json$/, '.events.jsonl'), 'utf8').split('\n').filter(Boolean).map(JSON.parse); } catch { return []; } };
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function until(fn, ms = 8000) {
  const t0 = Date.now();
  for (;;) { const v = fn(); if (v) return v; if (Date.now() - t0 > ms) throw new Error('timeout'); await sleep(40); }
}

function makeRunner() {
  return new Runner({root, drainCmd: null, env: {
    PT_RUNNER_ADAPTERS: JSON.stringify({'acp-test': {command: process.execPath, args: [FAKE], env: {FAKE_ACP_STATE: state}}}),
    PT_APPROVAL_TIMEOUT_S: '3', PT_MAX_PER_ENGINE: '2'}});
}

async function turn(thread, prompt, extra = {}) {
  const {id, runPath} = newRun(thread);
  const r = await call(runner.sock, 'POST', '/turns', {run_path: runPath, project_dir: pdir, thread, harness: 'acp-test', cwd, prompt,
    permission: 'workspace-write', env: {HOME: os.homedir()}, ...extra});
  return {id, runPath, r};
}
const done = rp => until(() => { const x = readRun(rp); return ['completed', 'failed', 'canceled', 'interrupted', 'harness_unavailable', 'blocked_auth'].includes(x.state) && x; });

before(async () => {
  root = fs.mkdtempSync(path.join(os.tmpdir(), 'ptr-'));
  state = path.join(root, 'fake-state.json');
  pdir = path.join(root, 'projects', 'demo');
  cwd = fs.mkdtempSync(path.join(os.tmpdir(), 'ptr-wd-'));
  fs.mkdirSync(path.join(pdir, 'runs'), {recursive: true});
  runner = makeRunner();
  runner.reconcile();
  await runner.listen();
});
after(async () => { await runner.close(); });

test('socket is private and health answers', async () => {
  assert.equal(fs.statSync(runner.sock).mode & 0o777, 0o600);
  const h = await call(runner.sock, 'GET', '/health');
  assert.equal(h.body.ok, true);
  assert.equal(h.body.protocol, 1);
});

test('a turn streams the answer, keeps the session id from the first event, forces the asking mode', async () => {
  const {runPath, r} = await turn('t-chat', 'hello there');
  assert.equal(r.status, 202);
  const run = await done(runPath);
  assert.equal(run.state, 'completed');
  assert.match(run.session_id, /^sess-/);
  assert.equal(run.result.result, 'Echo: hello there');
  assert.equal(run.result.stop_reason, 'end_turn');
  const ev = events(runPath);
  const kinds = ev.map(e => e.kind);
  assert.equal(kinds[0], 'user.message');
  for (const k of ['status', 'mode', 'plan', 'tool', 'usage', 'message.delta', 'turn.completed']) assert.ok(kinds.includes(k), k);
  const edit = ev.find(e => e.kind === 'tool');
  assert.equal(edit.data.diffs[0].added, 3);
  // The fake agent starts in acceptEdits; the runner put it back in "default" (ask).
  assert.equal(ev.find(e => e.kind === 'mode').data.mode, 'default');
  const fake = JSON.parse(fs.readFileSync(state, 'utf8'));
  assert.equal(fake.sessions[run.session_id].mode, 'default');
});

test('approval: the request appears in the journal, the person allows once', async () => {
  const {id, runPath} = await turn('t-perm', 'permission please');
  const req = await until(() => events(runPath).find(e => e.kind === 'permission.request'));
  assert.equal(readRun(runPath).state, 'waiting_approval');
  assert.deepEqual(req.data.choices, ['allow_once', 'allow_always', 'deny']);
  assert.equal(req.data.policy, 'ask');
  const external = await call(runner.sock, 'POST', '/approvals', {project_dir:pdir, run_id:id,
    request_id:req.data.request_id, decision:'allow_once', by:'coordinator'});
  assert.equal(external.status,403);
  const a = await call(runner.sock, 'POST', '/approvals', {project_dir: pdir, run_id: id, request_id: req.data.request_id, decision: 'allow_once'});
  assert.equal(a.status, 200);
  const run = await done(runPath);
  assert.equal(run.result.result, 'allowed (yes)');
  assert.equal(events(runPath).find(e => e.kind === 'permission.resolved').data.by, 'person');
  const log = runner.store.approvals(runner.store.threadKey(pdir, 't-perm'));
  assert.equal(log[0].decision, 'allow_once');
});

test('approval: deny, and a gate (git push) never offers "always"', async () => {
  const {id, runPath} = await turn('t-push', 'push it');
  const req = await until(() => events(runPath).find(e => e.kind === 'permission.request'));
  assert.equal(req.data.policy, 'gate');
  assert.deepEqual(req.data.choices, ['allow_once', 'deny']);
  const bad = await call(runner.sock, 'POST', '/approvals', {project_dir: pdir, run_id: id, request_id: req.data.request_id, decision: 'allow_always'});
  assert.equal(bad.status, 409);
  await call(runner.sock, 'POST', '/approvals', {project_dir: pdir, run_id: id, request_id: req.data.request_id, decision: 'deny'});
  assert.equal((await done(runPath)).result.result, 'denied (no)');
});

test('approval: gh pr merge is refused by policy, without asking', async () => {
  const {runPath} = await turn('t-merge', 'merge now');
  const run = await done(runPath);
  assert.equal(run.result.result, 'denied (no)');
  assert.ok(!events(runPath).some(e => e.kind === 'permission.request'));
  assert.equal(events(runPath).find(e => e.kind === 'permission.resolved').data.by, 'policy');
});

test('approval: no answer before the timeout = deny', async () => {
  const {runPath} = await turn('t-timeout', 'permission again');
  const run = await done(runPath);
  assert.equal(run.result.result, 'denied (no)');
  assert.equal(events(runPath).find(e => e.kind === 'permission.resolved').data.decision, 'timeout');
});

test('a thread with a turn in progress refuses a second turn (409); a ref is idempotent', async () => {
  const first = await turn('t-busy', 'slow please', {ref: 'ref-1'});
  await until(() => readRun(first.runPath).state === 'running');
  const second = await turn('t-busy', 'hello');
  assert.equal(second.r.status, 409);
  assert.equal(second.r.body.error, 'thread_busy');
  const again = await turn('t-busy', 'slow please', {ref: 'ref-1'});
  assert.equal(again.r.body.duplicate, true);
  assert.equal(again.r.body.run_id, first.id);
  await call(runner.sock, 'POST', '/cancel', {project_dir: pdir, run_id: first.id});
  const run = await done(first.runPath);
  assert.equal(run.state, 'canceled');
  assert.equal(run.result.stop_reason, 'cancelled');
});

test('the engine switching itself to bypass is forced back to the asking mode', async () => {
  const {runPath} = await turn('t-mode', 'mode');
  const run = await done(runPath);
  const ev = events(runPath).filter(e => e.kind === 'mode');
  assert.ok(ev.some(e => e.data.mode === 'bypassPermissions' && e.data.forced === 'default'));
  assert.equal(run.result.result, 'mode now default');
});

test('MCP project-threads: progress, question, structured result reach the run', async () => {
  const a = await turn('t-mcp', 'progress: reading the code');
  assert.equal((await done(a.runPath)).progress.summary, 'reading the code');
  const b = await turn('t-mcp', 'ask: which branch?');
  const rb = await done(b.runPath);
  assert.equal(rb.question, 'which branch?');
  assert.match(rb.result.result, /^mcp ask_coordinator: Question sent/);
  const c = await turn('t-mcp', 'submit: ' + JSON.stringify({summary: 'done', files_changed: ['a.py'], tests_run: ['pytest'], risks: [], open_questions: []}));
  const rc = await done(c.runPath);
  assert.deepEqual(rc.submitted.files_changed, ['a.py']);
  assert.ok(events(c.runPath).some(e => e.kind === 'result.submitted'));
});

test('MCP: an unknown token is refused', async () => {
  const r = await call(runner.sock, 'POST', '/mcp', {token: 'nope', tool: 'report_progress', args: {summary: 'x'}});
  assert.equal(r.status, 403);
});

test('runner killed mid-turn: the turn is interrupted (not relaunched), the next turn resumes the SAME session', async () => {
  // A separate data root and a real runner PROCESS, killed with SIGKILL (nothing settles the run).
  const root2 = fs.mkdtempSync(path.join(os.tmpdir(), 'ptr2-'));
  const p2 = path.join(root2, 'projects', 'demo'); fs.mkdirSync(path.join(p2, 'runs'), {recursive: true});
  const state2 = path.join(root2, 'fake-state.json');
  const env = {...process.env, HERMES_PROJECTS_HOME: root2, PT_PYTHON: 'true',
    PT_RUNNER_ADAPTERS: JSON.stringify({'acp-test': {command: process.execPath, args: [FAKE], env: {FAKE_ACP_STATE: state2}}})};
  const {spawn} = await import('node:child_process');
  const child = spawn(process.execPath, [path.join(HERE, '..', 'pt-runner.mjs')], {env, stdio: 'ignore'});
  const sock2 = path.join(root2, 'runner.sock');
  await until(() => fs.existsSync(sock2));
  const mk = () => { const id = 'r-' + crypto.randomBytes(6).toString('hex'); const rp = path.join(p2, 'runs', id + '.json');
    fs.writeFileSync(rp, JSON.stringify({id, thread: 't-resume', harness: 'acp-test', state: 'starting', last_event_seq: 0})); return {id, rp}; };
  const body = (rp, prompt, extra = {}) => ({run_path: rp, project_dir: p2, thread: 't-resume', harness: 'acp-test', cwd, prompt, permission: 'workspace-write', ...extra});
  const a = mk();
  await call(sock2, 'POST', '/turns', body(a.rp, 'history?'));
  const ra = await done(a.rp);
  assert.equal(ra.result.result, 'prompts in this session: 1');
  const live = mk();
  await call(sock2, 'POST', '/turns', body(live.rp, 'slow please'));
  await until(() => events(live.rp).some(e => e.kind === 'message.delta'));
  child.kill('SIGKILL');
  await new Promise(r => child.once('exit', r));
  const r2 = new Runner({root: root2, drainCmd: null, env: {PT_RUNNER_ADAPTERS: env.PT_RUNNER_ADAPTERS}});
  r2.reconcile();
  await r2.listen();
  try {
    const rl = readRun(live.rp);
    assert.equal(rl.state, 'interrupted');
    assert.equal(rl.error.category, 'harness_crash');
    // The session id is kept by the plugin (thread record); the new engine process loads it (session/load).
    const b = mk();
    await call(sock2, 'POST', '/turns', body(b.rp, 'history?', {session_id: ra.session_id}));
    const rb = await done(b.rp);
    assert.equal(rb.session_id, ra.session_id);
    assert.equal(rb.result.result, 'prompts in this session: 3');
    // The replayed history (session/load) never lands in our journal: the chat comes from our events.
    assert.ok(!events(b.rp).some(e => /REPLAYED/.test(JSON.stringify(e.data))));
  } finally { await r2.close(); }
});

test('validation: a run outside the data root or an unknown engine is refused', async () => {
  const {runPath} = newRun('t-x');
  const r1 = await call(runner.sock, 'POST', '/turns', {run_path: runPath, project_dir: '/etc', thread: 't-x', harness: 'acp-test', cwd, prompt: 'x'});
  assert.equal(r1.status, 403);
  const r2 = await call(runner.sock, 'POST', '/turns', {run_path: runPath, project_dir: pdir, thread: 't-x', harness: 'unknown-engine', cwd, prompt: 'x'});
  assert.equal(r2.status, 422);
});

test('claude-code: refused at the socket before anything, whatever the request carries (no account, folder or token accepted)', async () => {
  const r0 = new Runner({root, drainCmd: null, env: {
    PT_RUNNER_ADAPTERS: JSON.stringify({'claude-code': {command: process.execPath, args: [FAKE], env: {FAKE_ACP_STATE: state}}})}});
  await r0.listen();
  try {
    const {runPath} = newRun('t-claude');
    const before = fs.readFileSync(runPath, 'utf8');
    for (const extra of [{}, {account: {id: 'x', login_dir: cwd}}, {env: {CLAUDE_CONFIG_DIR: cwd, CLAUDE_CODE_OAUTH_TOKEN: 'sk-ant-oat-fake'}}, {session_id: '11111111-2222-4333-8444-555555555555'}]) {
      const r = await call(r0.sock, 'POST', '/turns', {run_path: runPath, project_dir: pdir, thread: 't-claude', harness: 'claude-code', cwd,
        prompt: 'hello', permission: 'workspace-write', ...extra});
      assert.equal(r.status, 409);
      assert.equal(r.body.error, 'claude_account.unsupported');
    }
    const malformed = await call(r0.sock, 'POST', '/turns', {run_path: runPath, project_dir: pdir,
      thread: 't-claude', harness: ['claude-code'], cwd, prompt: 'hello'});
    assert.equal(malformed.status, 422);
    assert.equal(fs.readFileSync(runPath, 'utf8'), before, 'run record untouched');
    assert.equal(r0.store.session(r0.store.threadKey(path.resolve(pdir), 't-claude')), null, 'no session');
    assert.equal(r0.threads.size, 0, 'no engine started');
  } finally { await r0.close(); }
});

test('primary Claude account is verified against the adapter, without passing host authentication', async () => {
  const {samePrimary, publicIdentity, adapterEnvironment} = await import('../lib/claude-identity.mjs');
  const email = 'primary@example.invalid';
  const row = {primary: true, id: 'primary', profile: 'default', binding: 'b'.repeat(64), binary: '/bin/claude',
    subject: crypto.createHash('sha256').update(email).digest('hex')};
  const account = {active: true, email, _meta: {claudeCode: {kind: 'account', plan: 'max'}}};
  let status = {state: 'authenticated', accounts: [account]};
  const acp = {conn: {agent: {request: async (name) => { assert.equal(name, 'auth/status'); return status; }}}};
  assert.equal(await samePrimary(acp, row), true);
  for (const override of [{email: 'other@example.invalid'}, {email: ''}, {active: false},
                          {_meta: {claudeCode: {kind: 'api_key', plan: 'max'}}}]) {
    status.accounts = [{...account, ...override}];
    assert.equal(await samePrimary(acp, row), false);
  }
  status.accounts = [account, account];
  assert.equal(await samePrimary(acp, row), false);
  status = {state: 'unknown'};
  assert.equal(await samePrimary(acp, row), false);
  assert.deepEqual(publicIdentity(row), {primary: true, id: 'primary', profile: 'default', binding: row.binding});
  const env = adapterEnvironment({HOME: '/home/test', CLAUDE_CONFIG_DIR: '/other', ANTHROPIC_API_KEY: 'invalid',
    CLAUDE_CODE_OAUTH_TOKEN: 'invalid'}, row);
  assert.deepEqual(env, {HOME: '/home/test', CLAUDE_CODE_EXECUTABLE: '/bin/claude', CLAUDE_AGENT_ACP_PROTOCOL: 'v1'});
});

test('all slots taken: the waiting turn names who holds them, then starts once one is free', async () => {
  const a = await turn('t-slot-a', 'permission please');
  const b = await turn('t-slot-b', 'permission please');
  const ra = await until(() => events(a.runPath).find(e => e.kind === 'permission.request'));
  const rb = await until(() => events(b.runPath).find(e => e.kind === 'permission.request'));
  const c = await turn('t-slot-c', 'hello slot');
  const w = await until(() => events(c.runPath).find(e => e.kind === 'slot.wait'));
  assert.equal(w.data.max, 2);
  assert.deepEqual(w.data.holders.map(h => [h.project, h.thread, h.state]).sort(),
    [['demo', 't-slot-a', 'waiting_approval'], ['demo', 't-slot-b', 'waiting_approval']]);
  assert.equal(readRun(c.runPath).state, 'queued');
  assert.equal(readRun(c.runPath).waiting_slot.holders.length, 2);
  await call(runner.sock, 'POST', '/approvals', {project_dir: pdir, run_id: a.id, request_id: ra.data.request_id, decision: 'allow_once'});
  const run = await done(c.runPath);
  assert.equal(run.state, 'completed');
  assert.equal(run.waiting_slot, null, 'cleared once a slot was taken');
  await call(runner.sock, 'POST', '/approvals', {project_dir: pdir, run_id: b.id, request_id: rb.data.request_id, decision: 'deny'});
  await done(a.runPath); await done(b.runPath);
});

test('steer: a message joins the running turn of an engine that announces steering (same turn, no new run)', async () => {
  const r2root = fs.mkdtempSync(path.join(os.tmpdir(), 'ptr-steer-'));
  const p2 = path.join(r2root, 'projects', 'demo');
  fs.mkdirSync(path.join(p2, 'runs'), {recursive: true});
  const r2 = new Runner({root: r2root, drainCmd: null, env: {
    PT_RUNNER_ADAPTERS: JSON.stringify({'acp-test': {command: process.execPath, args: [FAKE], env: {FAKE_ACP_STATE: path.join(r2root, 's.json'), FAKE_ACP_STEER: '1'}}}),
    PT_APPROVAL_TIMEOUT_S: '3', PT_MAX_PER_ENGINE: '2'}});
  await r2.listen();
  try {
    const id = 'r-' + crypto.randomBytes(6).toString('hex'), rp = path.join(p2, 'runs', id + '.json');
    fs.writeFileSync(rp, JSON.stringify({id, contract: 1, thread: 't-steer', harness: 'acp-test', state: 'starting', transport: 'acp', last_event_seq: 0}));
    await call(r2.sock, 'POST', '/turns', {run_path: rp, project_dir: p2, thread: 't-steer', harness: 'acp-test', cwd, prompt: 'slow please',
      permission: 'workspace-write', env: {HOME: os.homedir()}});
    await until(() => readRun(rp).state === 'running');
    await sleep(250);
    assert.equal(readRun(rp).steering, true);
    const s = await call(r2.sock, 'POST', '/steer', {project_dir: p2, run_id: id, text: 'focus on the tests', ref: 'person-1'});
    assert.equal(s.status, 200);
    assert.equal(s.body.outcome, 'injected');
    const run = await until(() => { const x = readRun(rp); return x.state === 'completed' && x; }, 10000);
    assert.match(run.result.result, /steered: focus on the tests/);
    const um = events(rp).filter(e => e.kind === 'user.message');
    assert.equal(um.length, 2);
    assert.equal(um[1].data.steer, true);
    assert.equal(um[1].data.from, 'person');
    // Turn over: steering refuses (never starts a hidden new turn).
    const late = await call(r2.sock, 'POST', '/steer', {project_dir: p2, run_id: id, text: 'too late'});
    assert.equal(late.status, 404);
  } finally { await r2.close(); }
});

test('steer: an engine that does not announce steering is refused with the exact reason, the turn goes on', async () => {
  const first = await turn('t-nosteer', 'slow please');
  await until(() => readRun(first.runPath).state === 'running');
  assert.equal(readRun(first.runPath).steering, false);
  const s = await call(runner.sock, 'POST', '/steer', {project_dir: pdir, run_id: first.id, text: 'change course'});
  assert.equal(s.status, 409);
  assert.equal(s.body.error, 'steer.unsupported');
  assert.ok(!events(first.runPath).some(e => e.kind === 'user.message' && e.data.steer));
  await call(runner.sock, 'POST', '/cancel', {project_dir: pdir, run_id: first.id});
  assert.equal((await done(first.runPath)).state, 'canceled');
});

test('antigravity and codex opt-in ACP adapters configure args/env and forward model/effort', async () => {
  const {adapterTable} = await import('../pt-runner.mjs');
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'ptr-acp-optin-'));
  const wrapper = path.join(tmp, 'fake-acp.sh');
  const state3 = path.join(tmp, 'state.json');
  fs.writeFileSync(wrapper, `#!/bin/sh\nexec "${process.execPath}" "${FAKE}" "$@"\n`, {mode: 0o755});
  const table = adapterTable({PT_AGY_BIN: wrapper, PT_CODEX_ACP_BIN: wrapper});
  assert.equal(table.antigravity.allowEngineBinary, true);
  assert.deepEqual(table.antigravity.args({permission: 'workspace-write'}), ['acp', '--process-per-session', '--sandbox']);
  assert.deepEqual(table.antigravity.args({permission: 'full'}), ['acp', '--process-per-session']);
  assert.deepEqual(table.codex.env({engineBinary: wrapper, permission: 'read-only'}), {
    NO_BROWSER: '1', CODEX_PATH: wrapper, INITIAL_AGENT_MODE: 'read-only',
  });
  const p3 = path.join(tmp, 'projects', 'demo');
  fs.mkdirSync(path.join(p3, 'runs'), {recursive: true});
  const r3 = new Runner({root: tmp, drainCmd: null, env: {
    PT_AGY_BIN: wrapper, PT_CODEX_ACP_BIN: wrapper, PT_MAX_PER_ENGINE: '2', PT_APPROVAL_TIMEOUT_S: '3',
  }});
  await r3.listen();
  try {
    const h = await call(r3.sock, 'GET', '/health');
    assert.equal(h.body.adapters.antigravity.installed, true);
    assert.equal(h.body.adapters.codex.installed, true);
    for (const [harness, model, effort] of [['antigravity', 'gemini-3-pro', 'high'], ['codex', 'gpt-5-codex', 'medium']]) {
      const id = 'r-' + crypto.randomBytes(6).toString('hex');
      const rp = path.join(p3, 'runs', id + '.json');
      fs.writeFileSync(rp, JSON.stringify({id, contract: 1, thread: 't-' + harness, harness, state: 'starting', transport: 'acp', last_event_seq: 0}));
      const res = await call(r3.sock, 'POST', '/turns', {
        run_path: rp, project_dir: p3, thread: 't-' + harness, harness, cwd, prompt: 'hello ' + harness,
        permission: 'workspace-write', model, effort,
        env: {HOME: os.homedir(), FAKE_ACP_STATE: state3, FAKE_ACP_CONFIG: '1'},
      });
      assert.equal(res.status, 202);
      const run = await done(rp);
      assert.equal(run.state, 'completed');
      const fake = JSON.parse(fs.readFileSync(state3, 'utf8'));
      assert.equal(fake.sessions[run.session_id].model, model);
      assert.equal(fake.sessions[run.session_id].effort, effort);
    }
  } finally { await r3.close(); }
});
