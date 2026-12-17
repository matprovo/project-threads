// EventStore: the run record + its normalized events (files the plugin already reads), and the runner's
// own index in SQLite (sessions, runs, approvals, accepted refs). The runner is the ONLY writer of
// runner.db and of the run records it owns (transport "acp"); project.json is never written here.
import fs from 'node:fs';
import path from 'node:path';
import {DatabaseSync} from 'node:sqlite';

export const TERMINAL = new Set(['completed', 'failed', 'canceled', 'interrupted', 'blocked_auth', 'blocked_quota',
  'harness_unavailable', 'unknown']);
export const RUN_ID = /^r-[0-9a-f]{12}$/;
const EVENTS_MAX = 5000;
const FLUSH_MS = 250;

export const nowIso = () => new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');

export function writeJsonAtomic(file, data) {
  const tmp = path.join(path.dirname(file), `.${path.basename(file)}.${process.pid}.tmp`);
  fs.writeFileSync(tmp, JSON.stringify(data, null, 1), {mode: 0o600});
  fs.renameSync(tmp, file);
}

export function readJson(file) {
  try { const d = JSON.parse(fs.readFileSync(file, 'utf8')); return d && typeof d === 'object' ? d : null; } catch { return null; }
}

/** A run record under <project>/runs/<rid>.json and its journal <rid>.events.jsonl. */
export class RunWriter {
  constructor(runPath, run) {
    this.runPath = runPath;
    this.eventsPath = runPath.replace(/\.json$/, '.events.jsonl');
    this.run = run;
    this.buf = null;           // pending coalesced delta: [kind, text]
    this.timer = null;
    this.listeners = new Set();
  }

  static open(runPath) {
    const run = readJson(runPath);
    if (!run || !RUN_ID.test(run.id || '')) throw new Error('run record missing or invalid');
    return new RunWriter(runPath, run);
  }

  save(patch = {}) {
    Object.assign(this.run, patch, {updated_at: nowIso()});
    writeJsonAtomic(this.runPath, this.run);
  }

  _write(kind, data) {
    const seq = (this.run.last_event_seq || 0) + 1;
    const line = {seq, at: nowIso(), kind, data};
    fs.appendFileSync(this.eventsPath, JSON.stringify(line) + '\n', {mode: 0o600});
    this.run.last_event_seq = seq;
    this.run.last_event_at = line.at;
    if (seq % 500 === 0) this._trim();
    for (const fn of this.listeners) { try { fn(line); } catch {} }
  }

  _trim() {
    try {
      const lines = fs.readFileSync(this.eventsPath, 'utf8').split('\n').filter(Boolean);
      if (lines.length > EVENTS_MAX) fs.writeFileSync(this.eventsPath, lines.slice(-EVENTS_MAX).join('\n') + '\n');
    } catch {}
  }

  flush() {
    clearTimeout(this.timer); this.timer = null;
    if (this.buf) { const [k, t] = this.buf; this.buf = null; this._write(k, {text: t}); }
  }

  /** Text deltas are merged (one journal line per ~250 ms of streaming), everything else is written as is. */
  event(kind, data) {
    if (kind === 'message.delta' || kind === 'thought.delta') {
      if (this.buf && this.buf[0] !== kind) this.flush();
      this.buf = this.buf ? [kind, this.buf[1] + data.text] : [kind, data.text];
      if (kind === 'message.delta') this.run.last_message = ((this.run.last_message_open ? this.run.last_message || '' : '') + data.text).slice(-20000);
      this.run.last_message_open = kind === 'message.delta' ? true : this.run.last_message_open;
      if (!this.timer) this.timer = setTimeout(() => { this.flush(); this.save(); }, FLUSH_MS);
      return;
    }
    this.flush();
    if (kind === 'tool') this.run.last_message_open = false;     // the final answer is the text after the last tool
    this._write(kind, data);
  }

  onEvent(fn) { this.listeners.add(fn); return () => this.listeners.delete(fn); }
}

export class Store {
  constructor(dataRoot) {
    this.root = dataRoot;
    fs.mkdirSync(dataRoot, {recursive: true, mode: 0o700});
    this.db = new DatabaseSync(path.join(dataRoot, 'runner.db'));
    this.db.exec(`
      PRAGMA journal_mode = WAL;
      CREATE TABLE IF NOT EXISTS sessions (
        thread TEXT PRIMARY KEY, project_dir TEXT, harness TEXT, session_id TEXT, cwd TEXT, protocol INTEGER,
        mode TEXT, adapter_version TEXT, turns INTEGER DEFAULT 0, cost_usd_est REAL DEFAULT 0, updated_at TEXT);
      CREATE TABLE IF NOT EXISTS runs (
        run_id TEXT PRIMARY KEY, project_dir TEXT, thread TEXT, run_path TEXT, ref TEXT, state TEXT,
        instance TEXT, started_at TEXT, ended_at TEXT);
      CREATE TABLE IF NOT EXISTS approvals (
        id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, thread TEXT, request_id TEXT, tool TEXT, input_json TEXT,
        policy_hit TEXT, decision TEXT DEFAULT 'pending', decided_by TEXT, decided_at TEXT, created_at TEXT);
      CREATE TABLE IF NOT EXISTS allowed (thread TEXT, rule TEXT, created_at TEXT, PRIMARY KEY (thread, rule));
    `);
  }

  threadKey(projectDir, thread) { return `${projectDir}::${thread}`; }

  session(key) { return this.db.prepare('SELECT * FROM sessions WHERE thread = ?').get(key) || null; }

  saveSession(key, fields) {
    const cur = this.session(key) || {thread: key, turns: 0, cost_usd_est: 0};
    const row = {...cur, ...fields, updated_at: nowIso()};
    this.db.prepare(`INSERT OR REPLACE INTO sessions (thread, project_dir, harness, session_id, cwd, protocol, mode, adapter_version, turns, cost_usd_est, updated_at)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`).run(row.thread, row.project_dir ?? null, row.harness ?? null, row.session_id ?? null,
      row.cwd ?? null, row.protocol ?? null, row.mode ?? null, row.adapter_version ?? null, row.turns ?? 0, row.cost_usd_est ?? 0, row.updated_at);
    return row;
  }

  recordRun(r) {
    this.db.prepare(`INSERT OR REPLACE INTO runs (run_id, project_dir, thread, run_path, ref, state, instance, started_at, ended_at)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`).run(r.run_id, r.project_dir, r.thread, r.run_path, r.ref ?? null, r.state, r.instance, r.started_at ?? nowIso(), r.ended_at ?? null);
  }

  setRunState(runId, state) {
    this.db.prepare('UPDATE runs SET state = ?, ended_at = CASE WHEN ? THEN ? ELSE ended_at END WHERE run_id = ?')
      .run(state, TERMINAL.has(state) ? 1 : 0, nowIso(), runId);
  }

  firstRun(projectDir, thread) {
    return this.db.prepare('SELECT run_path FROM runs WHERE project_dir = ? AND thread = ? ORDER BY rowid LIMIT 1')
      .get(projectDir, thread);
  }

  runByRef(projectDir, thread, ref) {
    if (!ref) return null;
    return this.db.prepare('SELECT * FROM runs WHERE project_dir = ? AND thread = ? AND ref = ? ORDER BY started_at DESC LIMIT 1').get(projectDir, thread, ref) || null;
  }

  /** Runs another runner instance left in flight (runner restarted mid-turn). */
  orphanRuns(instance) {
    return this.db.prepare(`SELECT * FROM runs WHERE instance != ? AND state NOT IN ('completed','failed','canceled','interrupted','blocked_auth','blocked_quota','harness_unavailable','unknown')`).all(instance);
  }

  logApproval(a) {
    const r = this.db.prepare(`INSERT INTO approvals (run_id, thread, request_id, tool, input_json, policy_hit, decision, created_at)
      VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)`).run(a.run_id, a.thread, a.request_id, a.tool, a.input_json, a.policy_hit, nowIso());
    return Number(r.lastInsertRowid);
  }

  decideApproval(id, decision, by) {
    this.db.prepare('UPDATE approvals SET decision = ?, decided_by = ?, decided_at = ? WHERE id = ?').run(decision, by, nowIso(), id);
  }

  approvals(thread) {
    return this.db.prepare('SELECT * FROM approvals WHERE thread = ? ORDER BY id DESC LIMIT 200').all(thread);
  }

  isAllowed(thread, rule) { return !!this.db.prepare('SELECT 1 FROM allowed WHERE thread = ? AND rule = ?').get(thread, rule); }
  allow(thread, rule) { this.db.prepare('INSERT OR IGNORE INTO allowed (thread, rule, created_at) VALUES (?, ?, ?)').run(thread, rule, nowIso()); }

  close() { try { this.db.close(); } catch {} }
}
