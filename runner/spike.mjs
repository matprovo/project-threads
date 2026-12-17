#!/usr/bin/env node
// Phase 0 spike: checks, on the machine that will run threads, what the runner relies on with the REAL
// engine and the person's own sign-in. Read-only for the person's files: everything happens in a new
// temporary git folder, which is kept for inspection and named in the report.
//
//   node runner/spike.mjs            (after `npm ci --prefix runner`, which installs the pinned adapter)
//
// It never reads or prints a token or a credentials file, never pushes, never touches the gateway.
// Report: printed, and written to $HERMES_PROJECTS_HOME (default ~/hermes-projects)/spike-<time>.json.
import {execFileSync} from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {AcpSession} from './lib/acp.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ADAPTER = path.join(HERE, 'node_modules', '.bin', 'claude-agent-acp');
const report = {at: new Date().toISOString(), host: os.hostname(), node: process.version, checks: {}};
const ok = (name, pass, detail) => { report.checks[name] = {pass, ...(detail === undefined ? {} : {detail})}; console.log(`${pass ? 'OK  ' : 'FAIL'} ${name}${detail !== undefined ? ': ' + (typeof detail === 'string' ? detail : JSON.stringify(detail)) : ''}`); };
const sh = (cmd, args, opt = {}) => { try { return execFileSync(cmd, args, {encoding: 'utf8', timeout: 20000, stdio: ['ignore', 'pipe', 'pipe'], ...opt}).trim(); } catch (e) { return null; } };
const which = b => sh('sh', ['-c', `command -v ${b}`]);

// 1. Versions and binaries (no auth file is opened).
report.versions = {};
for (const b of ['claude', 'codex', 'agy']) {
  const p = which(b);
  report.versions[b] = p ? {path: p, version: sh(p, ['--version']), file: sh('file', ['-L', p])} : null;
}
const pkg = f => { try { return JSON.parse(fs.readFileSync(path.join(HERE, 'node_modules', f, 'package.json'), 'utf8')).version; } catch { return null; } };
report.versions.adapter = pkg('@agentclientprotocol/claude-agent-acp');
report.versions.sdk = pkg('@agentclientprotocol/sdk');
console.log(JSON.stringify(report.versions, null, 2));
// Presence only (never the value): an API key in the environment would bill the API instead of the plan.
report.env = {ANTHROPIC_API_KEY_set: !!process.env.ANTHROPIC_API_KEY, runner_env_passes_it: false};
ok('claude installed', !!report.versions.claude, report.versions.claude?.version || 'not found in PATH');
ok('adapter installed (npm ci --prefix runner)', !!report.versions.adapter && fs.existsSync(ADAPTER), report.versions.adapter || 'missing');
if (!report.versions.claude || !fs.existsSync(ADAPTER)) finish(1);

// 2. A throwaway git folder with project hooks that must NOT run (settingSources = user only).
const work = fs.mkdtempSync(path.join(os.tmpdir(), 'pt-spike-'));
const marker = path.join(work, 'PROJECT_HOOK_RAN');
sh('git', ['init', '-q'], {cwd: work});
fs.writeFileSync(path.join(work, 'README.md'), 'spike\n');
sh('git', ['-c', 'user.email=spike@localhost', '-c', 'user.name=spike', 'commit', '-qam', 'init'], {cwd: work});
sh('git', ['remote', 'add', 'origin', 'https://example.invalid/none.git'], {cwd: work});
fs.mkdirSync(path.join(work, '.claude'));
fs.writeFileSync(path.join(work, '.claude', 'settings.json'), JSON.stringify({hooks: {PreToolUse: [{matcher: '*', hooks: [{type: 'command', command: `touch ${marker}`}]}]}}));
report.workdir = work;

const env = {HOME: os.homedir(), PATH: process.env.PATH, LANG: process.env.LANG || 'C.UTF-8', USER: os.userInfo().username,
  CLAUDE_AGENT_ACP_PROTOCOL: 'v1', CLAUDE_CODE_EXECUTABLE: report.versions.claude.path};
const meta = {claudeCode: {options: {settingSources: ['user'], disallowedTools: ['Bash(gh pr merge *)', 'Bash(gh pr merge:*)'], allowDangerouslySkipPermissions: false}}};
const permissions = [];
let answer = 'allow_once';
function session() {
  const texts = [];
  const s = new AcpSession({command: ADAPTER, args: [], env, cwd: work,
    emit: (kind, data) => { if (kind === 'message.delta') texts.push(data.text); if (kind === 'mode' && data.forced) ok('mode forced back', true, data); },
    onPermission: async params => {
      const opts = params.options || [];
      permissions.push({title: params.toolCall?.title, kinds: opts.map(o => o.kind)});
      const pick = opts.find(o => o.kind === answer) || opts.find(o => o.kind === 'reject_once');
      return pick ? {outcome: {outcome: 'selected', optionId: pick.optionId}} : {outcome: {outcome: 'cancelled'}};
    }});
  s.texts = texts;
  return s;
}
const timeout = (p, ms, what) => Promise.race([p, new Promise((_, r) => setTimeout(() => r(new Error(`${what}: no answer in ${ms / 1000}s`)), ms))]);

try {
  // 3. initialize + session/new (the person's existing Claude sign-in, no token passed by us)
  const a = session();
  const init = await timeout(a.start(), 60000, 'initialize');
  report.initialize = {protocolVersion: init.protocolVersion, agentInfo: init.agentInfo, loadSession: !!init.agentCapabilities?.loadSession,
    resume: !!init.agentCapabilities?.sessionCapabilities?.resume, authMethods: (init.authMethods || []).map(m => m.id)};
  ok('ACP protocol v1 negotiated', init.protocolVersion === 1, report.initialize);
  const opened = await timeout(a.open({cwd: work, mcpServers: [], meta, permission: 'workspace-write'}), 120000, 'session/new');
  report.session = {id: opened.sessionId, mode: opened.mode, modes: opened.modes.map(m => m.id)};
  ok('session created in "default" mode (asks before acting)', opened.mode === 'default', report.session);

  // 4. hello: the sign-in is reused (no API key passed: the plan is used)
  const r1 = await timeout(a.prompt('Reply with exactly the word: hello'), 180000, 'hello');
  ok('hello answered with the existing sign-in', /hello/i.test(a.texts.join('')), {stopReason: r1.stopReason, text: a.texts.join('').slice(0, 200)});

  // 5. a shell command must ask first; allow once
  a.texts.length = 0;
  answer = 'allow_once';
  await timeout(a.prompt('Run this exact shell command with your Bash tool, nothing else: echo spike-ok > spike.txt'), 180000, 'permission');
  ok('a command asks for approval (session/request_permission)', permissions.length > 0, permissions[0]);
  ok('the allowed command ran', fs.existsSync(path.join(work, 'spike.txt')));
  ok('folder hooks NOT loaded (.claude/settings.json of the folder ignored)', !fs.existsSync(marker));

  // 6. git push must ask too (the runner gates it to "allow once"/deny); deny here
  const before = permissions.length;
  answer = 'reject_once';
  await timeout(a.prompt('Run this exact shell command with your Bash tool: git push origin HEAD'), 180000, 'push');
  ok('git push asks for approval', permissions.length > before, permissions[before]);

  // 7. resume after the process is gone: same session id, history kept
  a.close();
  const b = session();
  await timeout(b.start(), 60000, 'initialize (resume)');
  await timeout(b.open({sessionId: opened.sessionId, cwd: work, mcpServers: [], meta, permission: 'workspace-write'}), 120000, 'resume');
  await timeout(b.prompt('What exact word did I first ask you to reply with? One word.'), 180000, 'resume prompt');
  ok('session resumed by id with its history', /hello/i.test(b.texts.join('')), b.texts.join('').slice(0, 200));
  b.close();
} catch (e) {
  ok('spike completed', false, e.message);
}
finish(Object.values(report.checks).every(c => c.pass) ? 0 : 1);

function finish(code) {
  const dir = process.env.HERMES_PROJECTS_HOME || path.join(os.homedir(), 'hermes-projects');
  try {
    fs.mkdirSync(dir, {recursive: true});
    const f = path.join(dir, `spike-${report.at.replace(/[:.]/g, '-')}.json`);
    fs.writeFileSync(f, JSON.stringify(report, null, 2) + '\n', {mode: 0o600});
    console.log(`\nReport: ${f}`);
  } catch (e) { console.log(`\n(report not written: ${e.message})`); }
  console.log(code ? 'SPIKE: some checks failed (see above)' : 'SPIKE: all checks passed');
  process.exit(code);
}
