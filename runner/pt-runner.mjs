#!/usr/bin/env node
// Project Threads runner: a long-lived process (systemd user service) that keeps one ACP session per
// external thread, so the person can talk to a thread directly, see the answer stream, and answer its
// approval requests in the thread chat.
//
// Listens ONLY on a Unix socket (<data root>/runner.sock, mode 0600): never a network port.
// Callers: the plugin backend (dashboard/plugin_api.py) and the supervisor (scripts/project-retour.py),
// both through scripts/pt_runner_client.py; and the MCP server it injects (mcp-project-threads.mjs).
//
// It owns the run records it starts (transport "acp": runs/<rid>.json + .events.jsonl) and runner.db.
// It never writes project.json: at the end of each turn it calls `scripts/pt_threads.py drain`, which
// sends the next queued message (if any) under the project lock.
//
// Environment: HERMES_PROJECTS_HOME (data root, default ~/hermes-projects), PT_RUNNER_SOCK,
// PT_MAX_PER_ENGINE (default 2), PT_IDLE_CLOSE_S (default 1200), PT_WATCHDOG_S (default 1200),
// PT_APPROVAL_TIMEOUT_S (default 900), PT_PYTHON (default python3), PT_RUNNER_ADAPTERS (JSON, tests).
import crypto from 'node:crypto';
import {resolveClaude, publicIdentity, adapterEnvironment, samePrimary} from './lib/claude-identity.mjs';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import {spawn} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {AcpSession, AcpError} from './lib/acp.mjs';
import {consultDiagnostic} from './lib/diagnostics.mjs';
import {consultLocal} from './lib/localdev.mjs';
import {ApprovalBroker} from './lib/broker.mjs';
import {RunWriter, Store, TERMINAL, RUN_ID, nowIso, readJson} from './lib/store.mjs';
import {redact} from './lib/normalize.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
function readPluginVersion() {
  try {
    const raw = fs.readFileSync(path.resolve(HERE, '..', 'plugin.yaml'), 'utf8');
    const m = raw.match(/^version:\s*(.+)$/m);
    if (m) return m[1].trim().replace(/^["']|["']$/g, '');
  } catch {}
  return '0.10.18';
}
export const VERSION = readPluginVersion();
const SCRIPTS = path.resolve(HERE, '..', 'scripts');
const THREAD_RE = /^[A-Za-z0-9][A-Za-z0-9_-]{0,80}$/;
const HARNESS_RE = /^[a-z0-9][a-z0-9-]{0,39}$/;
const MODEL_RE = /^[A-Za-z0-9][A-Za-z0-9._:/[\]-]{0,99}$/;
const BODY_MAX = 512 * 1024;
// Kept outside the request: the caller cannot supply the provider result.
const identityFor = new WeakMap();

const int = (v, d) => { const n = parseInt(v, 10); return Number.isFinite(n) && n > 0 ? n : d; };

function resolveExecutable(cmd, env = process.env) {
  if (!cmd || typeof cmd !== 'string') return null;
  if (cmd.includes('/')) {
    try { fs.accessSync(cmd, fs.constants.X_OK); return cmd; } catch { return null; }
  }
  const search = (env.PATH || process.env.PATH || '').split(path.delimiter).filter(Boolean);
  for (const dir of search) {
    const cand = path.join(dir, cmd);
    try { fs.accessSync(cand, fs.constants.X_OK); return cand; } catch {}
  }
  return null;
}

/** Adapter command per engine. Claude Code uses the pinned package; Antigravity/Codex are opt-in ACP. */
export function adapterTable(env = process.env) {
  const codexLocal = path.join(HERE, 'node_modules', '.bin', 'codex-acp');
  const table = {
    'claude-code': {
      command: path.join(HERE, 'node_modules', '.bin', 'claude-agent-acp'), args: [],
      env: {CLAUDE_AGENT_ACP_PROTOCOL: 'v1'},
      // Claude Code's own settings, read through the adapter: user settings only, so the hooks and MCP
      // servers of the folder (.claude/settings.json, .mcp.json) are NOT loaded (same guard as `claude -p
      // --setting-sources user`); a worker never merges; bypass mode is not offered.
      meta: ({model}) => ({claudeCode: {options: {
        settingSources: ['user'],
        disallowedTools: ['Bash(gh pr merge *)', 'Bash(gh pr merge:*)'],
        allowDangerouslySkipPermissions: false,
        ...(model ? {model} : {}),
      }}}),
    },
    antigravity: {
      command: env.PT_AGY_BIN || resolveExecutable('agy', env) || 'agy',
      args: ({permission}) => ['acp', '--process-per-session', ...(permission && permission !== 'full' ? ['--sandbox'] : [])],
      env: () => ({}),
      meta: () => null,
      allowEngineBinary: true,
    },
    codex: {
      command: env.PT_CODEX_ACP_BIN || (fs.existsSync(codexLocal) ? codexLocal : (resolveExecutable('codex-acp', env) || 'codex-acp')),
      args: () => [],
      env: ({engineBinary, permission}) => ({
        NO_BROWSER: '1',
        ...(engineBinary ? {CODEX_PATH: engineBinary} : {}),
        ...(permission === 'read-only' ? {INITIAL_AGENT_MODE: 'read-only'} : {}),
      }),
      meta: () => null,
    },
  };
  if (env.PT_RUNNER_ADAPTERS) {
    for (const [k, v] of Object.entries(JSON.parse(env.PT_RUNNER_ADAPTERS))) {
      if (k !== 'claude-code') table[k] = {meta: () => null, env: {}, ...v};
    }
  }
  return table;
}

class Semaphore {
  constructor(max) { this.max = max; this.n = 0; this.q = []; }
  acquire() { return this.n < this.max ? (this.n++, Promise.resolve()) : new Promise(r => this.q.push(r)); }
  release() { const next = this.q.shift(); next ? next() : this.n--; }
}

function within(child, parent) {
  const rel = path.relative(parent, child);
  return !!rel && !rel.startsWith('..') && !path.isAbsolute(rel);
}

export class Runner {
  constructor(o = {}) {
    this.env = o.env || process.env;
    this.root = path.resolve(o.root || this.env.HERMES_PROJECTS_HOME || path.join(os.homedir(), 'hermes-projects'));
    this.sock = o.sock || this.env.PT_RUNNER_SOCK || path.join(this.root, 'runner.sock');
    this.instance = crypto.randomBytes(6).toString('hex');
    this.store = new Store(this.root);
    this.adapters = adapterTable(this.env);
    this.maxPerEngine = int(this.env.PT_MAX_PER_ENGINE, 2);
    this.idleCloseMs = int(this.env.PT_IDLE_CLOSE_S, 1200) * 1000;
    this.watchdogMs = int(this.env.PT_WATCHDOG_S, 1200) * 1000;
    this.broker = new ApprovalBroker({store: this.store, timeoutMs: int(this.env.PT_APPROVAL_TIMEOUT_S, 900) * 1000, log: l => this.log(l)});
    this.threads = new Map();     // threadKey -> {acp, run, writer, token, idleTimer, harness}
    this.tokens = new Map();      // MCP token -> threadKey
    this.sems = new Map();
    this.drainCmd = o.drainCmd !== undefined ? o.drainCmd : [this.env.PT_PYTHON || 'python3', path.join(SCRIPTS, 'pt_threads.py'), 'drain'];
    this.logFile = path.join(this.root, 'runner.log');
  }

  log(msg) {
    try { fs.appendFileSync(this.logFile, `${nowIso()} ${redact(msg, 2000)}\n`, {mode: 0o600}); } catch {}
  }

  sem(harness) {
    if (!this.sems.has(harness)) this.sems.set(harness, new Semaphore(this.maxPerEngine));
    return this.sems.get(harness);
  }

  /** Runs another runner instance left in flight: interrupted, never relaunched. */
  reconcile() {
    for (const r of this.store.orphanRuns(this.instance)) {
      const run = readJson(r.run_path);
      if (run && !TERMINAL.has(run.state)) {
        const w = new RunWriter(r.run_path, run);
        w.event('status', {state: 'interrupted', detail: 'runner restarted during the turn'});
        w.save({state: 'interrupted', ended_at: nowIso(),
          error: {category: 'harness_crash', message: 'the runner restarted during this turn; it was not relaunched'}});
      }
      this.store.setRunState(r.run_id, 'interrupted');
      this.log(`reconcile: ${r.run_id} interrupted (runner restarted)`);
    }
  }

  health() {
    const adapters = {};
    for (const [id, a] of Object.entries(this.adapters)) {
      const installed = Boolean(resolveExecutable(a.command, this.env));
      adapters[id] = {command: a.command, installed};
    }
    return {ok: true, version: VERSION, pid: process.pid, instance: this.instance, protocol: 1, node: process.version,
      adapters, active: [...this.threads.entries()].filter(([, t]) => t.run).map(([k, t]) => ({thread: k.split('::').pop(), run: t.run.run.id}))};
  }

  // -- turns -------------------------------------------------------------------------------------

  validate(b) {
    if (typeof b?.harness !== 'string') throw httpError(422, 'invalid engine');

    const projectDir = path.resolve(String(b.project_dir || ''));
    if (!within(projectDir, this.root)) throw httpError(403, 'project_dir outside the data root');
    const runPath = path.resolve(String(b.run_path || ''));
    if (path.dirname(runPath) !== path.join(projectDir, 'runs') || !RUN_ID.test(path.basename(runPath, '.json'))) throw httpError(422, 'invalid run_path');
    if (!THREAD_RE.test(String(b.thread || ''))) throw httpError(422, 'invalid thread');
    if (!HARNESS_RE.test(String(b.harness || '')) || !this.adapters[b.harness]) throw httpError(422, `engine not served by the runner: ${b.harness}`);
    if (!b.cwd || !fs.statSync(b.cwd, {throwIfNoEntry: false})?.isDirectory()) throw httpError(422, 'working folder missing');
    if (typeof b.prompt !== 'string' || !b.prompt.trim()) throw httpError(422, 'empty prompt');
    if (b.model && !MODEL_RE.test(b.model)) throw httpError(422, 'invalid model');
    return {projectDir, runPath, key: this.store.threadKey(projectDir, b.thread)};
  }

  async startTurn(b) {
    const {projectDir, runPath, key} = this.validate(b);
    if (b.harness === 'claude-code') {
      const identity = await resolveClaude(this.env);
      if (identity.error) throw httpError(409, identity.error);
      const rec = readJson(path.join(projectDir, 'project.json'))?.threads?.[b.thread];
      const run = readJson(runPath);
      if (!rec || rec.harness !== 'claude-code' || rec.transport !== 'acp' ||
          !run || run.thread !== b.thread || run.harness !== rec.harness ||
          run.claude_binding !== identity.binding || rec.claude_binding !== identity.binding ||
          b.env || b.engine_binary || b.account || b.cwd !== rec.cwd || run.cwd !== rec.cwd) {
        throw httpError(409, 'claude_account.mismatch');
      }
      const saved = this.store.session(key);
      const previous = this.store.firstRun(projectDir, b.thread);
      const prior = previous && readJson(previous.run_path);
      const current = this.threads.get(key);
      const pinned = rec.harness_session?.session_id;
      if (previous && prior?.claude_binding !== identity.binding ||
          current && current.binding !== identity.binding ||
          saved && (saved.harness !== b.harness || !previous || !saved.session_id || saved.cwd !== b.cwd) ||
          !saved && (previous || rec.run || pinned || b.session_id || run.resumed) ||
          saved && (b.session_id !== saved.session_id || run.session_id !== saved.session_id ||
                    pinned && pinned !== saved.session_id)) {
        throw httpError(409, 'claude_account.session_mismatch');
      }
      identityFor.set(b, identity);
    }
    if (b.ref) {
      const prev = this.store.runByRef(projectDir, b.thread, b.ref);
      if (prev) return {status: 200, body: {run_id: prev.run_id, state: prev.state, duplicate: true}};
    }
    const t = this.threads.get(key);
    if (t?.run) return {status: 409, body: {error: 'thread_busy', run_id: t.run.run.id}};
    const writer = RunWriter.open(runPath);
    if (TERMINAL.has(writer.run.state)) throw httpError(409, 'run already ended');
    this.store.recordRun({run_id: writer.run.id, project_dir: projectDir, thread: b.thread, run_path: runPath, ref: b.ref || null,
      state: 'starting', instance: this.instance});
    const entry = t || {harness: b.harness, acp: null, token: null, idleTimer: null};
    if (b.harness === 'claude-code') entry.binding = identityFor.get(b).binding;
    entry.sender = b.from; // refresh on every turn, including a private follow-up on a warm session
    entry.run = writer;
    clearTimeout(entry.idleTimer);
    this.threads.set(key, entry);
    writer.save({transport: 'acp', runner: this.instance, state: 'queued'});
    this._turn(key, entry, writer, b, projectDir).catch(e => this.log(`turn ${writer.run.id}: ${e.stack || e}`));
    return {status: 202, body: {run_id: writer.run.id, state: 'queued'}};
  }

  async _ensureSession(key, entry, b, writer) {
    if (entry.acp && !entry.acp.closed) return entry.acp;
    const a = this.adapters[b.harness];
    const token = crypto.randomBytes(18).toString('hex');
    if (entry.token) this.tokens.delete(entry.token);
    entry.token = token;
    this.tokens.set(token, key);
    const port = 20000 + (parseInt(crypto.createHash('sha256').update(key).digest('hex').slice(0, 6), 16) % 10000);
    const engineBinary = typeof b.engine_binary === 'string' && path.isAbsolute(b.engine_binary)
      && !b.engine_binary.split(path.sep).includes('..') && resolveExecutable(b.engine_binary, this.env)
      ? b.engine_binary : null;
    const cmd = (a.allowEngineBinary && engineBinary) ? engineBinary : a.command;
    const args = typeof a.args === 'function' ? a.args({permission: b.permission, model: b.model, effort: b.effort}) : (a.args || []);
    const extraEnv = typeof a.env === 'function' ? a.env({engineBinary, permission: b.permission}) : (a.env || {});
    const env = b.harness === 'claude-code' ? adapterEnvironment(this.env, identityFor.get(b))
      : {...(b.env && typeof b.env === 'object' ? b.env : {}), ...extraEnv};
    env.THREAD_PORT = String(port);
    env.PATH = [path.dirname(process.execPath), env.PATH || process.env.PATH || '/usr/bin:/bin'].join(':');
    const acp = new AcpSession({command: cmd, args, env, cwd: b.cwd, log: l => this.log(l),
      emit: (kind, data) => entry.run?.event(kind, data),
      onPermission: params => {
        const w = entry.run;
        if (!w) return Promise.resolve({outcome: {outcome: 'cancelled'}});
        return this.broker.request(params, {runId: w.run.id, thread: key, emit: (k, d) => w.event(k, d), permission: w.run.permission, cwd: b.cwd,
          consult: (requestId, pending) => {
            const a = {pending, entry, writer: w, root: this.root, env: this.env, script: path.join(SCRIPTS, 'project-retour.py'), params, requestId};
            return consultDiagnostic(a) || consultLocal(a);
          },
          setState: s => { if (!TERMINAL.has(w.run.state)) w.save({state: s}); }});
      }});
    entry.acp = acp;  // _turn must close it even if opening the requested session fails.
    const init = await acp.start();
    const identity = identityFor.get(b);
    if (identity?.primary && !await samePrimary(acp, identity)) throw new AcpError('auth', 'claude_account.mismatch');
    const saved = this.store.session(key);
    const sessionId = b.session_id || saved?.session_id || null;
    const mcpServers = [{name: 'project-threads', command: process.execPath, args: [path.join(HERE, 'mcp-project-threads.mjs')],
      env: [{name: 'PT_RUNNER_SOCK', value: this.sock}, {name: 'PT_MCP_TOKEN', value: token}]}];
    // The project's own approvals choice (never an inherited default): only "policy" changes the mode.
    const approvals = readJson(path.join(path.dirname(path.dirname(writer.runPath)), 'project.json'))?.security?.approvals;
    const opened = await acp.open({sessionId, cwd: b.cwd, mcpServers, meta: a.meta({model: b.model}), permission: b.permission,
      approvals: ['claude-code', 'antigravity'].includes(b.harness) && approvals === 'policy' ? 'policy' : undefined,
      model: b.model, effort: b.effort});
    this.store.saveSession(key, {project_dir: path.dirname(path.dirname(writer.runPath)), harness: b.harness, session_id: opened.sessionId,
      cwd: b.cwd, protocol: init.protocolVersion, mode: opened.mode, adapter_version: init.agentInfo?.version || null});
    writer.event('status', {state: sessionId ? 'session.resumed' : 'session.started', session_id: opened.sessionId,
      engine: init.agentInfo?.name || b.harness, engine_version: init.agentInfo?.version || null, mode: opened.mode,
      steering: acp.canSteer});
    return acp;
  }

  async _turn(key, entry, writer, b, projectDir) {
    const sem = this.sem(b.harness);
    let held = false, watchdog = null, last = Date.now();
    const off = writer.onEvent(() => { last = Date.now(); });
    try {
      writer.event('user.message', {text: redact(b.user_text || b.prompt, 20000), from: b.from || 'coordinator'});
      writer.save();
      // All slots of this engine taken: say by whom (project, thread, state), so the window shows
      // "queued behind X and Y" instead of a turn that seems to work forever.
      if (sem.n >= sem.max) {
        const holders = [...this.threads.values()].filter(e => e !== entry && e.harness === b.harness && e.run?.run
          && ['starting', 'running', 'waiting_approval'].includes(e.run.run.state)).slice(0, 8).map(e => ({
            project: path.basename(path.dirname(path.dirname(e.run.runPath))), thread: e.run.run.thread || '',
            state: e.run.run.state, since: e.run.run.started_at || null}));
        const waiting = {engine: b.harness, max: sem.max, holders, ahead: sem.q.length, at: nowIso()};
        writer.event('slot.wait', waiting);
        writer.save({waiting_slot: waiting});
      }
      await sem.acquire();
      held = true;
      if (writer.run.waiting_slot) writer.save({waiting_slot: null});
      if (writer.run.cancel_requested) throw new AcpError('canceled', 'stopped before it started');
      writer.save({state: 'starting', started_at: nowIso()});
      this.store.setRunState(writer.run.id, 'starting');
      // A different login could have become active while this turn waited for a slot.
      if (b.harness === 'claude-code') {
        const fresh = await resolveClaude(this.env);
        if (fresh.error || fresh.binding !== entry.binding) throw new AcpError('auth', fresh.error || 'claude_account.mismatch');
        identityFor.set(b, fresh);
      }
      const acp = await this._ensureSession(key, entry, b, writer);
      const identity = identityFor.get(b);
      if (identity?.primary && !await samePrimary(acp, identity)) throw new AcpError('auth', 'claude_account.mismatch');
      // Session id saved from the first event on (never --continue / --last).
      writer.save({state: 'running', session_id: acp.sessionId, harness_version: acp.agentInfo?.version || writer.run.harness_version,
        mode: acp.mode, steering: acp.canSteer});
      this.store.setRunState(writer.run.id, 'running');
      watchdog = setInterval(() => {
        if (Date.now() - last > this.watchdogMs && !this.broker.pendingFor(writer.run.id).length) {
          writer.event('error', {message: 'no event for too long: the turn was interrupted', category: 'timeout', retryable: false});
          writer.run.watchdog = true;
          acp.cancel().catch(() => {});
        }
      }, Math.min(this.watchdogMs, 30000));
      if (writer.run.cancel_requested) await acp.cancel();
      const project = readJson(path.join(projectDir,'project.json'));
      const guided = b.harness === 'claude-code' && entry.sender === 'coordinator' &&
        ['development','autonomous'].includes(project?.security?.approvals) &&
        project.threads?.[b.thread]?.worktree?.path === b.cwd && /^\/[a-zA-Z0-9_./-]+$/.test(b.cwd);
      const hint = guided ? 'Project permissions: work only in your assigned worktree. Use Read, Edit and Write with absolute paths. ' +
        'For each local test, lint, build or git check, use a single command prefixed with cd ' + b.cwd +
        ' && (for example: cd ' + b.cwd + ' && python3 -m unittest discover -s tests). ' +
        'Avoid shell scripts, temporary files outside the worktree, pipelines and inline interpreters. ' +
        'If you need an exceptional action ask the coordinator.\n\n' : '';
      const res = await acp.prompt(hint + b.prompt);
      writer.flush();
      const stop = res?.stopReason;
      const final = (writer.run.last_message_open ? writer.run.last_message : '') || writer.run.last_message || '';
      const state = stop === 'cancelled' ? (writer.run.watchdog ? 'interrupted' : 'canceled') : stop === 'refusal' ? 'failed' : 'completed';
      writer.event('turn.completed', {stop_reason: stop});
      const sess = this.store.session(key);
      this.store.saveSession(key, {turns: (sess?.turns || 0) + 1,
        cost_usd_est: (sess?.cost_usd_est || 0)});
      writer.save({state, ended_at: nowIso(), result: {result: redact(final, 20000), stop_reason: stop},
        ...(state === 'failed' ? {error: {category: 'refusal', message: 'the engine refused this request'}} : {}),
        ...(writer.run.watchdog ? {error: {category: 'timeout', message: 'no event for too long'}} : {})});
    } catch (e) {
      writer.flush();
      const category = e.category || (e.code === -32002 ? 'session_not_resumable' : 'harness_crash');
      const state = category === 'canceled' ? 'canceled' : category === 'harness_unavailable' ? 'harness_unavailable'
        : category === 'auth' || /auth|login|sign in|unauthori[sz]ed/i.test(e.message) ? 'blocked_auth' : /usage limit|rate limit|quota/i.test(e.message) ? 'blocked_quota' : 'failed';
      writer.event('error', {message: redact(e.message, 1000), category, retryable: false});
      writer.save({state, ended_at: nowIso(), error: {category, message: redact(e.message, 1000)}});
      if (entry.acp && (entry.acp.closed || state !== 'canceled')) { entry.acp.close(); entry.acp = null; }
      this.log(`turn ${writer.run.id} ${state}: ${e.message}`);
    } finally {
      clearInterval(watchdog);
      off();
      this.broker.dropRun(writer.run.id);
      if (held) sem.release();
      this.store.setRunState(writer.run.id, writer.run.state);
      entry.run = null;
      entry.idleTimer = setTimeout(() => { if (!entry.run && entry.acp) { entry.acp.close(); entry.acp = null; } }, this.idleCloseMs);
      entry.idleTimer.unref?.();
      this.drain(projectDir, b.thread);
    }
  }

  /** After a turn: the next queued message of this thread, if any (scripts/pt_threads.py, project lock). */
  drain(projectDir, thread) {
    if (!this.drainCmd) return;
    try {
      const p = spawn(this.drainCmd[0], [...this.drainCmd.slice(1), '--pdir', projectDir, '--thread', thread],
        {stdio: 'ignore', detached: true, env: {...process.env, HERMES_PROJECTS_HOME: this.root, PT_RUNNER_SOCK: this.sock}});
      p.on('error', e => this.log(`drain ${thread}: ${e.message}`));
      p.unref();
    } catch (e) { this.log(`drain ${thread}: ${e.message}`); }
  }

  findRun(b) {
    const projectDir = path.resolve(String(b.project_dir || ''));
    if (!within(projectDir, this.root)) throw httpError(403, 'project_dir outside the data root');
    for (const t of this.threads.values()) if (t.run && t.run.run.id === b.run_id && t.run.runPath.startsWith(projectDir + path.sep)) return t;
    return null;
  }

  cancel(b) {
    if (!RUN_ID.test(String(b.run_id || ''))) throw httpError(422, 'invalid run id');
    const t = this.findRun(b);
    if (!t) return {status: 404, body: {error: 'not_running'}};
    t.run.save({cancel_requested: nowIso()});
    t.run.event('status', {state: 'cancel_requested', by: b.by || 'person'});
    this.broker.dropRun(t.run.run.id);
    t.acp?.cancel().catch(() => {});
    return {status: 200, body: {run_id: t.run.run.id, cancel: 'requested'}};
  }

  /** Steer: the person's message joins the turn that is running (ACP `_session/steering`), never a new
   * turn and never a silent fallback. Refused (409) when the engine does not announce steering, when the
   * session is not open yet, or when the turn already ended; the caller then offers queue or interrupt. */
  async steer(b) {
    if (!RUN_ID.test(String(b.run_id || ''))) throw httpError(422, 'invalid run id');
    const text = String(b.text || '').trim();
    if (!text) throw httpError(422, 'empty text');
    if (text.length > 20000) throw httpError(413, 'text too long');
    const t = this.findRun(b);
    if (!t) return {status: 404, body: {error: 'not_running'}};
    const w = t.run;
    if (w.run.cancel_requested) return {status: 409, body: {error: 'steer.stopping'}};
    if (!['running', 'waiting_approval'].includes(w.run.state) || !t.acp || t.acp.closed) return {status: 409, body: {error: 'steer.notStarted'}};
    if (!t.acp.canSteer) return {status: 409, body: {error: 'steer.unsupported'}};
    let res;
    try { res = await t.acp.steer(text); }
    catch (e) { return {status: 502, body: {error: 'steer.failed', detail: redact(e.message, 300)}}; }
    if (res?.outcome !== 'injected') return {status: 409, body: {error: 'steer.noTurn', outcome: res?.outcome || null}};
    // An open approval: Claude Code keeps the message until that cycle ends (priority "later").
    const deferred = this.broker.pendingFor(w.run.id).length > 0;
    w.event('user.message', {text: redact(text, 20000), from: b.from === 'coordinator' ? 'coordinator' : 'person', steer: true,
      ...(b.ref ? {ref: String(b.ref).slice(0, 64)} : {}), ...(deferred ? {after_approval: true} : {})});
    w.save();
    return {status: 200, body: {run_id: w.run.id, outcome: 'injected', deferred}};
  }

  approve(b) {
    if (!RUN_ID.test(String(b.run_id || ''))) throw httpError(422, 'invalid run id');
    const t = this.findRun(b);
    if (!t) return {status: 404, body: {error: 'not_running'}};
    if (!this.broker.pendingFor(t.run.run.id).includes(b.request_id)) return {status: 404, body: {error: 'unknown_or_answered'}};
    if (b.by != null && b.by !== 'person') return {status: 403, body: {error: 'person_only'}};
    const r = this.broker.decide(String(b.request_id), String(b.decision));
    return {status: r.ok ? 200 : 409, body: r};
  }

  mcp(b) {
    const key = this.tokens.get(String(b.token || ''));
    if (!key) return {status: 403, body: {error: 'unknown token'}};
    const t = this.threads.get(key);
    const w = t?.run;
    if (!w) return {status: 409, body: {error: 'no turn in progress for this thread'}};
    const a = b.args && typeof b.args === 'object' ? b.args : {};
    const list = v => (Array.isArray(v) ? v : []).filter(x => typeof x === 'string').slice(0, 200).map(x => redact(x, 500));
    if (b.tool === 'report_progress') {
      const d = {summary: redact(String(a.summary || ''), 500)};
      if (typeof a.percent === 'number' && a.percent >= 0 && a.percent <= 100) d.percent = Math.round(a.percent);
      w.event('progress', d); w.save({progress: d});
      return {status: 200, body: {message: 'Progress recorded.'}};
    }
    if (b.tool === 'ask_coordinator') {
      const q = redact(String(a.question || ''), 2000);
      if (!q.trim()) return {status: 422, body: {error: 'empty question'}};
      w.event('question', {question: q}); w.save({question: q});
      return {status: 200, body: {message: 'Question sent to the coordinator. End your turn now: the answer will arrive as your next message.'}};
    }
    if (b.tool === 'submit_result') {
      const r = {summary: redact(String(a.summary || ''), 4000), files_changed: list(a.files_changed), tests_run: list(a.tests_run),
        risks: list(a.risks), open_questions: list(a.open_questions)};
      if (!r.summary.trim()) return {status: 422, body: {error: 'empty summary'}};
      w.event('result.submitted', {result: r}); w.save({submitted: r});
      return {status: 200, body: {message: 'Result recorded. You can end your turn.'}};
    }
    return {status: 404, body: {error: 'unknown tool'}};
  }

  // -- HTTP over the Unix socket -----------------------------------------------------------------

  async handle(req) {
    const url = new URL(req.url, 'http://runner');
    if (req.method === 'GET' && url.pathname === '/claude-account') {
      return {status: 200, body: publicIdentity(await resolveClaude(this.env))};
    }
    if (req.method === 'GET' && url.pathname === '/health') return {status: 200, body: this.health()};
    if (req.method !== 'POST') return {status: 404, body: {error: 'not found'}};
    const b = await readBody(req);
    switch (url.pathname) {
      case '/turns': return this.startTurn(b);
      case '/cancel': return this.cancel(b);
      case '/steer': return this.steer(b);
      case '/approvals': return this.approve(b);
      case '/mcp': return this.mcp(b);
      default: return {status: 404, body: {error: 'not found'}};
    }
  }

  listen() {
    try { fs.unlinkSync(this.sock); } catch {}
    const old = process.umask(0o177);
    this.server = http.createServer((req, res) => {
      this.handle(req).then(r => send(res, r.status, r.body), e => send(res, e.status || 500, {error: redact(e.message, 500)}));
    });
    return new Promise(resolve => this.server.listen(this.sock, () => {
      process.umask(old);
      try { fs.chmodSync(this.sock, 0o600); } catch {}
      resolve();
    }));
  }

  async close() {
    for (const t of this.threads.values()) { clearTimeout(t.idleTimer); t.acp?.close(); }
    await new Promise(r => this.server ? this.server.close(() => r()) : r());
    try { fs.unlinkSync(this.sock); } catch {}
    this.store.close();
  }
}

function httpError(status, message) { return Object.assign(new Error(message), {status}); }

function send(res, status, body) {
  const data = JSON.stringify(body);
  res.writeHead(status, {'content-type': 'application/json', 'content-length': Buffer.byteLength(data)});
  res.end(data);
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    let n = 0; const chunks = [];
    req.on('data', c => { n += c.length; if (n > BODY_MAX) { reject(httpError(413, 'body too large')); req.destroy(); } else chunks.push(c); });
    req.on('end', () => { try { resolve(JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}')); } catch { reject(httpError(400, 'JSON required')); } });
    req.on('error', reject);
  });
}

async function main() {
  const r = new Runner();
  r.reconcile();
  await r.listen();
  r.log(`runner ${VERSION} listening on ${r.sock} (instance ${r.instance}, node ${process.version})`);
  const stop = () => r.close().then(() => process.exit(0));
  process.on('SIGTERM', stop);
  process.on('SIGINT', stop);
}

const self = fileURLToPath(import.meta.url);
let entry = '';
try { entry = process.argv[1] ? fs.realpathSync(process.argv[1]) : ''; } catch {}
if (entry === self) main().catch(e => { console.error(e); process.exit(1); });
