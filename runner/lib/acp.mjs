// AcpAdapter: one engine process speaking ACP on stdio, one session (= one Project Threads thread).
//
// Flow (protocol v1, @agentclientprotocol/sdk 2.15.0): initialize -> session/new (cwd, mcpServers) or,
// for a thread that already has a session, session/resume (if the agent announces
// sessionCapabilities.resume) else session/load (if agentCapabilities.loadSession; its replayed history is
// dropped: the chat is drawn from our own journal) -> session/set_mode (forced, then watched) ->
// session/prompt (resolves with stopReason at the end of the turn) ; session/update notifications stream
// in between ; session/request_permission is answered by the ApprovalBroker ; session/cancel stops a turn ;
// _session/steering (extension, only when the engine announces it) adds a message to the running turn.
import {spawn} from 'node:child_process';
import {Readable, Writable} from 'node:stream';
import {client, ndJsonStream, PROTOCOL_VERSION} from '@agentclientprotocol/sdk';
import {normalizeUpdate, redact} from './normalize.mjs';

export const CLIENT_INFO = {name: 'project-threads', title: 'Project Threads', version: '0.10.0'};

/** ACP steering extension method (claude-agent-acp `v1/steering.js`). */
export const STEER_METHOD = '_session/steering';

export class AcpError extends Error {
  constructor(category, message) { super(message); this.category = category; }
}

/** Mode the session must stay in, from the thread's permission level (B1: "ask" by default).
 * `approvals === 'policy'` set EXPLICITLY on the project ("Engine policy"), with workspace-write: Claude
 * Code's own acceptEdits rule, i.e. file edits inside the working folder go through without a prompt.
 * Every command (tests, git, python...) still reaches the broker: push/SSH/deploy gated, merge refused. */
export function wantedMode(permission, available, approvals) {
  const ids = new Set((available || []).map(m => m.id));
  if (permission === 'workspace-write' && approvals === 'policy') {
    for (const id of ['acceptEdits', 'accept-edits']) if (ids.has(id)) return id;
  }
  const order = permission === 'read-only' ? ['plan', 'read-only', 'ask', 'default']
    : ['default', 'ask', 'workspace-write', 'agent', 'read-only'];
  for (const id of order) if (ids.has(id)) return id;
  return null;
}
/** Modes that would take the person out of the loop: never accepted, forced back. */
export const UNSAFE_MODES = new Set(['bypassPermissions', 'auto', 'acceptEdits', 'accept-edits', 'full-access', 'agent-full-access', 'yolo']);

export class AcpSession {
  /**
   * @param {object} o
   * @param {string} o.command  adapter binary (e.g. claude-agent-acp)
   * @param {string[]} o.args
   * @param {object} o.env      allow-listed environment for the engine process
   * @param {(kind:string, data:object)=>void} o.emit           normalized events
   * @param {(params:object)=>Promise<object>} o.onPermission  session/request_permission
   * @param {(line:string)=>void} [o.log]
   */
  constructor(o) {
    this.o = o;
    this.child = null;
    this.conn = null;
    this.init = null;
    this.sessionId = null;
    this.mode = null;
    this.wanted = null;
    this.replaying = false;
    this.closed = false;
    this.stderr = '';
  }

  get log() { return this.o.log || (() => {}); }

  async start() {
    const child = spawn(this.o.command, this.o.args || [], {cwd: this.o.cwd, env: this.o.env, stdio: ['pipe', 'pipe', 'pipe']});
    this.child = child;
    child.stderr.on('data', b => { this.stderr = (this.stderr + b.toString('utf8')).slice(-4000); });
    const exited = new Promise(resolve => child.once('exit', (code, sig) => { this.closed = true; this.dead = true; resolve({code, sig}); }));
    this.exited = exited;
    const spawnError = new Promise((_, reject) => child.once('error', e => reject(new AcpError('harness_unavailable', `cannot start ${this.o.command}: ${e.message}`))));
    spawnError.catch(() => {});
    const app = client()
      .onNotification('session/update', ({params}) => this._update(params))
      .onRequest('session/request_permission', ({params}) => this.o.onPermission(params))
      // The thread works in its own folder: no file or terminal access is delegated to the client.
      .onRequest('*', ({method}) => { throw Object.assign(new Error(`method not supported by this client: ${method}`), {code: -32601}); });
    this.conn = app.connect(ndJsonStream(Writable.toWeb(child.stdin), Readable.toWeb(child.stdout)));
    const initP = this.conn.agent.request('initialize', {
      protocolVersion: PROTOCOL_VERSION,
      clientCapabilities: {fs: {readTextFile: false, writeTextFile: false}, terminal: false},
      clientInfo: CLIENT_INFO,
    });
    try {
      this.init = await Promise.race([initP, spawnError,
        exited.then(r => { throw new AcpError('harness_crash', `engine exited during initialize (${r.code ?? r.sig}): ${redact(this.stderr, 600)}`); })]);
    } catch (e) {
      this.close();
      throw e instanceof AcpError ? e : new AcpError('harness_crash', `initialize failed: ${e.message}`);
    }
    if (this.init.protocolVersion !== PROTOCOL_VERSION) {
      this.close();
      throw new AcpError('harness_unavailable', `engine speaks ACP v${this.init.protocolVersion}, this runner v${PROTOCOL_VERSION}`);
    }
    return this.init;
  }

  get agentInfo() { return this.init?.agentInfo || null; }
  get canLoad() { return !!this.init?.agentCapabilities?.loadSession; }
  get canResume() { return !!this.init?.agentCapabilities?.sessionCapabilities?.resume; }
  /** The engine announces the ACP steering extension (`_session/steering`, claude-agent-acp >= 0.11x:
   * InitializeResponse._meta.steering.supported): a message can join the turn that is running. */
  get canSteer() { return this.init?._meta?.steering?.supported === true; }

  _update(params) {
    if (this.closed || !params || (this.sessionId && params.sessionId !== this.sessionId)) return;
    if (this.replaying) return;                         // session/load replays history we already journaled
    const u = params.update;
    if (u?.sessionUpdate === 'current_mode_update') this._modeChanged(u.currentModeId);
    for (const [kind, data] of normalizeUpdate(u)) this.o.emit(kind, data);
  }

  _modeChanged(id) {
    this.mode = id;
    if (this.wanted && id !== this.wanted) {
      // The engine (or a tool) switched mode by itself: force it back and say so.
      this.o.emit('mode', {mode: id, forced: this.wanted});
      this.setMode(this.wanted).catch(e => this.log(`mode reset failed: ${e.message}`));
    }
  }

  /** Opens the thread's session: new, or resumed by id. */
  async open({sessionId, cwd, mcpServers = [], meta, permission, approvals, model, effort}) {
    let res;
    if (sessionId) {
      if (this.canResume) {
        res = await this.conn.agent.request('session/resume', {sessionId, cwd, mcpServers, ...(meta ? {_meta: meta} : {})});
      } else if (this.canLoad) {
        this.sessionId = sessionId;
        this.replaying = true;
        try { res = await this.conn.agent.request('session/load', {sessionId, cwd, mcpServers, ...(meta ? {_meta: meta} : {})}); }
        finally { this.replaying = false; }
      } else {
        throw new AcpError('session_not_resumable', 'this engine cannot resume a session (no session/resume nor session/load)');
      }
      if (res?.sessionId != null && res.sessionId !== sessionId) {
        throw new AcpError('session_not_resumable', 'engine returned a different session id on resume');
      }
      this.sessionId = sessionId;
    } else {
      res = await this.conn.agent.request('session/new', {cwd, mcpServers, ...(meta ? {_meta: meta} : {})});
      this.sessionId = res.sessionId;
    }
    const modes = res?.modes;
    this.mode = modes?.currentModeId || null;
    this.wanted = wantedMode(permission, modes?.availableModes, approvals);
    if (this.wanted && this.mode !== this.wanted) await this.setMode(this.wanted);
    else if (!this.wanted && UNSAFE_MODES.has(this.mode)) {
      throw new AcpError('unsafe_mode', `engine starts in mode "${this.mode}" and offers no asking mode`);
    }
    const opts = Array.isArray(res?.configOptions) ? res.configOptions : [];
    if (model && !meta?.claudeCode) {
      try {
        if (opts.some(o => o?.id === 'model')) {
          await this.conn.agent.request('session/set_config_option', {sessionId: this.sessionId, configId: 'model', value: model});
        } else {
          await this.conn.agent.request('session/set_model', {sessionId: this.sessionId, modelId: model});
        }
      } catch (e) {
        this.log(`model set skipped: ${e.message}`);
      }
    }
    if (effort) {
      const effOpt = opts.find(o => ['thought_level', 'reasoning_effort', 'effort'].includes(o?.id));
      if (effOpt) {
        try {
          await this.conn.agent.request('session/set_config_option', {sessionId: this.sessionId, configId: effOpt.id, value: effort});
        } catch (e) {
          this.log(`effort set skipped: ${e.message}`);
        }
      }
    }
    this.o.emit('mode', {mode: this.mode});
    return {sessionId: this.sessionId, mode: this.mode, modes: modes?.availableModes || []};
  }

  async setMode(modeId) {
    await this.conn.agent.request('session/set_mode', {sessionId: this.sessionId, modeId});
    this.mode = modeId;
  }

  /** One turn. Resolves with the PromptResponse ({stopReason}). */
  async prompt(text) {
    const p = this.conn.agent.request('session/prompt', {sessionId: this.sessionId, prompt: [{type: 'text', text}]});
    return Promise.race([p, this.exited.then(r => {
      throw new AcpError('harness_crash', `engine exited during the turn (${r.code ?? r.sig}): ${redact(this.stderr, 600)}`);
    })]);
  }

  /** Steer the running turn (ACP extension `_session/steering`): the text joins the turn in flight (Claude
   * Code takes it in at its next tool boundary, or after an open approval) instead of waiting as a new
   * prompt. `idleBehavior: promptRequired`: with no turn running, the engine starts nothing and answers
   * {outcome: 'promptRequired'}, so the caller never gets a hidden new turn. Resolves with {outcome}. */
  async steer(text) {
    if (this.closed || !this.sessionId) throw new AcpError('steer_unavailable', 'no open session');
    if (!this.canSteer) throw new AcpError('steer_unsupported', 'this engine does not announce mid-turn steering');
    return this.conn.agent.request(STEER_METHOD, {sessionId: this.sessionId, prompt: [{type: 'text', text}],
      _meta: {steering: {idleBehavior: 'promptRequired'}}});
  }

  async cancel() {
    if (this.closed || !this.sessionId) return;
    await this.conn.agent.notify('session/cancel', {sessionId: this.sessionId});
  }

  close() {
    if (this.child && !this.closed) {
      try { this.conn?.close(); } catch {}
      try { this.child.stdin.end(); } catch {}
      const c = this.child;
      setTimeout(() => { if (!this.dead) try { c.kill('SIGTERM'); } catch {} }, 2000).unref?.();
    }
    this.closed = true;
  }
}
