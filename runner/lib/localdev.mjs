// "Coordinator · local development" (Project settings ▸ Approvals = coordinator_local).
//
// The coordinator may answer, once, a live Claude Code thread's request for:
//   - a file edit whose every path is inside the thread's working folder (never .git/), or
//   - a local shell command.
// Only requests the broker already classed "ask" reach here: push, SSH, SQL mutations, deploys,
// service restarts and releases stay "gate" (always the person) and merge stays "never".
// On top of that, commands that leave the machine, install software, escalate privileges or touch
// paths outside the folder are kept for the person (a denylist only narrows the coordinator's scope,
// it never widens anything). Any doubt, a busy coordinator or no exact reply = the person decides.
import fs from 'node:fs';
import path from 'node:path';
import {execFile} from 'node:child_process';
import {readJson} from './store.mjs';
import {diagnosticScope, hostClaudeBinding} from './diagnostics.mjs';

export const MAX_COMMAND = 2000;
// Kept for the person even when the broker would only "ask".
export const PERSON_ONLY = [
  /\b(curl|wget|nc|ncat|netcat|telnet|ftp|sftp|scp|ssh|rsync|socat)\b/i,
  /\bgit\s+(clone|fetch|pull|push|remote|submodule|ls-remote|config\s+--global)\b/i,
  /\b(npm|pnpm|yarn|bun|pip3?|pipx|uv|poetry|cargo|gem|go|apt|apt-get|dnf|yum|brew|snap)\s+(install|add|i|get|publish|update|upgrade|remove|uninstall)\b/i,
  /\bpython3?\s+-m\s+pip\b/i,
  /\b(sudo|su|doas|pkexec)\b/i,
  /\b(gh|docker|podman|kubectl|systemctl|service|crontab|hermes)\b/i,
  /\b(rm|mv|cp|chmod|chown|ln|tee|truncate|dd)\b[^\n;&|]*\s(\/|~|\$HOME)/i,   // writes outside a relative path
  />\s*(\/|~|\$HOME)/,                                                       // redirect to an absolute path
  /\bcd\s+(\/|~|\$HOME|\.\.)/i,
  /\.\.\//,
  /```/,
  /AUTORISER|ALLOW ONCE|À LA PERSONNE|ASK USER/i,                            // no reply text in the request
];

export function realInside(file, root) {
  let probe = path.resolve(root, file);
  // A new file: check its nearest existing parent (symlinks resolved).
  while (!fs.existsSync(probe)) {
    const up = path.dirname(probe);
    if (up === probe) return false;
    probe = up;
  }
  let real, base;
  try { real = fs.realpathSync(probe); base = fs.realpathSync(root); } catch { return false; }
  const rel = path.relative(base, real);
  return rel === '' || (!rel.startsWith('..') && !path.isAbsolute(rel));
}

/** The request the coordinator may answer, or null (then the person answers). Never infers from labels. */
export function localRequest(tool, options, cwd) {
  if (!tool || !cwd || !path.isAbsolute(cwd)) return null;
  const meta = tool._meta?.claudeCode || {};
  if (meta.mcpServer || meta.parentToolUseId || tool.parentToolUseId) return null;
  const once = (options || []).filter(o => o?.kind === 'allow_once');
  if (once.length !== 1 || !once[0].optionId) return null;
  const raw = tool.rawInput;
  if (!raw || typeof raw !== 'object') return null;
  if (tool.kind === 'edit') {
    const paths = [raw.file_path, raw.notebook_path, ...(tool.locations || []).map(l => l?.path)].filter(p => p != null);
    if (!paths.length || paths.some(p => typeof p !== 'string' || !path.isAbsolute(p) || p.includes('\0'))) return null;
    const uniq = [...new Set(paths.map(p => path.normalize(p)))];
    if (uniq.some(p => !realInside(p, cwd) || path.relative(cwd, p).split(path.sep).includes('.git'))) return null;
    return {kind: 'edit', text: uniq.map(p => path.relative(cwd, p) || '.').join(', ')};
  }
  if (tool.kind === 'execute' && (tool.name == null || tool.name === 'Bash') && (!meta.toolName || meta.toolName === 'Bash')) {
    const cmd = raw.command;
    if (typeof cmd !== 'string' || !cmd.trim() || cmd.length > MAX_COMMAND || cmd.includes('\0')) return null;
    if (PERSON_ONLY.some(re => re.test(cmd))) return null;
    return {kind: 'command', text: cmd};
  }
  return null;
}

/** Same live-turn conditions as the diagnostics delegation, for the coordinator_local choice. */
export function localScope(project, run, sender, host = '') {
  if (project?.security?.approvals !== 'coordinator_local') return false;
  return diagnosticScope({...project, security: {...project.security, approvals: 'coordinator'}}, run, sender, host);
}

export function consultLocal({entry, writer, root, env, script, params, requestId}) {
  const dir = path.dirname(path.dirname(writer.runPath));
  const p = readJson(path.join(dir, 'project.json'));
  const cwd = writer.run?.cwd;
  const req = localRequest(params.toolCall, params.options || [], cwd);
  const current = q => entry.run === writer && entry.acp?.mode === 'default'
    && entry.acp.sessionId === writer.run.session_id && params.sessionId === writer.run.session_id
    && localScope(q, writer.run, entry.sender, hostClaudeBinding(root))
    && q.main.session_id === p.main.session_id && q.main.bot === p.main.bot && q.id === p.id;
  if (!req || !p || !current(p) || dir !== path.join(root, 'projects', path.basename(dir)) || p.id !== path.basename(dir)) return null;
  const question = {kind: req.kind, text: req.text, request: requestId, bot: p.main.bot, session: p.main.session_id};
  return new Promise(resolve => {
    const child = execFile(env.PT_PYTHON || 'python3', ['-I', script, '--review-local'],
      {env, timeout: 75000, maxBuffer: 4096}, (error, stdout) => {
        resolve(!error && stdout.trim() === requestId && current(readJson(path.join(dir, 'project.json'))));
      });
    child.stdin.on('error', () => resolve(false));
    child.stdin.end(JSON.stringify(question));
  });
}
