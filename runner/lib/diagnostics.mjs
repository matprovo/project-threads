// A request is eligible only from the bound Claude adapter. Never parse a shell
// language or infer the command from a display label, summary or model reply.
import {developmentAction, escalationBot} from './development.mjs';
import path from 'node:path';
import {execFile} from 'node:child_process';
import {readJson} from './store.mjs';

const diagnostics = new Set(['/usr/bin/getconf LONG_BIT', '/usr/bin/getconf PAGESIZE', '/usr/bin/uname -m', '/usr/bin/date -u']);

export function diagnosticCommand(tool, options) {
  const raw = tool?.rawInput;
  if (tool?.kind !== 'execute' || (tool.name != null && tool.name !== 'Bash') ||
      tool._meta?.claudeCode?.mcpServer || tool._meta?.claudeCode?.parentToolUseId || tool.parentToolUseId ||
      (tool._meta?.claudeCode?.toolName && tool._meta.claudeCode.toolName !== 'Bash') || !raw || !diagnostics.has(raw.command) || tool.title !== raw.command ||
      Object.keys(raw).some(k => k !== 'command' && k !== 'description') ||
      ('description' in raw && typeof raw.description !== 'string')) return null;
  const once = options.filter(o => o?.kind === 'allow_once');
  if (once.length !== 1 || !once[0].optionId || options.some(o => o !== once[0] && o?.optionId === once[0].optionId)) return null;
  return raw.command;
}

// The project's own Claude Code binding, else the one approved for the whole host (settings.json
// harnesses.claude_binding, same rule as scripts/pt_harness.py project_claude_binding).
export function hostClaudeBinding(root) {
  const v = root ? readJson(path.join(root, 'settings.json'))?.harnesses?.claude_binding : '';
  return typeof v === 'string' && /^[0-9a-f]{64}$/.test(v) ? v : '';
}

export function diagnosticScope(project, run, sender, host = '') {
  const t = project?.threads?.[run.thread], main = project?.main;
  return sender === 'coordinator' && !project?.paused && ['coordinator','development','autonomous'].includes(project?.security?.approvals)
    && project.defaults?.harness === 'claude-code' && main?.status === 'idle' && !!main.session_id && !!main.bot
    && main.bot === project.coordinator_bot && t?.run === run.id && t.status === 'active'
    && t.report_pending === true && !t.summary_private && t.report_mode !== 'summary' && !t.pending_followups?.length
    && t.harness === 'claude-code' && run.harness === t.harness && t.transport === 'acp' && run.transport === t.transport
    && !!run.claude_binding && t.claude_binding === run.claude_binding && (project.defaults.claude_binding || host) === run.claude_binding
    && run.permission === 'workspace-write' && run.mode === 'default' && !run.cancel_requested && !!run.session_id && run.state === 'waiting_approval';
}

// Only the runner holds the live request. The plugin supervisor can advise it
// but cannot address the approval socket on behalf of the coordinator.
export function consultDiagnostic({entry, writer, root, env, script, params, requestId, pending = () => true}) {
  const command = diagnosticCommand(params.toolCall, params.options || []);
  const dir = path.dirname(path.dirname(writer.runPath));
  const project = () => readJson(path.join(dir, 'project.json'));
  const p = project();
  const mode = p?.security?.approvals;
  const dev = mode === 'development' || mode === 'autonomous';
  const action = q => command || (dev && developmentAction(params.toolCall, params.options || [], q, writer.run, root));
  const operation = action(p);
  const current = q => pending() && entry.run === writer && entry.acp?.mode === 'default'
    && entry.acp.sessionId === writer.run.session_id && params.sessionId === writer.run.session_id
    && diagnosticScope(q, writer.run, entry.sender, hostClaudeBinding(root))
    && q.security.approvals === mode && q.security.escalation_bot === p.security.escalation_bot
    && action(q) === operation && q.main.session_id === p.main.session_id && q.main.bot === p.main.bot && q.id === p.id;
  if (!operation || params._meta?.claudeCode?.mcpServer || params._meta?.claudeCode?.parentToolUseId || !current(p) || dir !== path.join(root, 'projects', path.basename(dir)) ||
      p.id !== path.basename(dir)) return null;
  if (dev) {
    const family = operation.startsWith('Check ') ? 'checks' : /^(Edit|Write) /.test(operation) ? 'edits' : null;
    const rule = family && JSON.stringify(['dev-v1',writer.run.session_id,writer.run.claude_binding,writer.run.cwd,mode,family]);
    if (rule) {
      const remembered = pending.rule?.(rule, family, () => current(project()));
      if (remembered) return Promise.resolve().then(() => current(project()) && 'policy');
    }
    const bot = escalationBot(p);
    const auto = mode === 'autonomous' || operation.startsWith('Read ') || operation.startsWith('Inspect ');
    if (auto) return Promise.resolve().then(() => current(project()) && 'policy');
    const ask = (target, session) => new Promise(resolve => {
      const child = execFile(env.PT_PYTHON || 'python3', ['-I', script, '--review-development'],
        {env, timeout: session ? 75000 : 665000, maxBuffer: 4096}, (error, stdout) => {
          clearInterval(watch);
          if (!current(project())) return resolve(false);
          const reply = error ? '' : stdout.trim();
          if (!session && reply === 'mobile ' + requestId) return resolve('mobile');
          if (!session && reply === 'deny ' + requestId) return resolve('mobile_deny');
          if (reply === requestId) return resolve(session ? 'coordinator' : 'escalation');
          resolve(reply === 'escalate ' + requestId ? 'retry' : false);
        });
      const watch = setInterval(() => { if (!pending()) child.kill(); }, 1000);
      watch.unref();
      child.stdin.on('error', () => { clearInterval(watch); resolve(false); });
      child.stdin.end(JSON.stringify({operation, project: p.id, thread: writer.run.thread,
        request: requestId, bot: target, session}));
    });
    return ask(p.main.bot, p.main.session_id).then(result => {
      if (result !== 'retry') return result;
      if (!bot || !current(project())) return false;
      writer.event('permission.escalated', {request_id: requestId, bot});
      return ask(bot, null).then(answer => ['escalation','mobile','mobile_deny'].includes(answer) && current(project()) && answer);
    });
  }
  const question = {command, request: requestId, bot: p.main.bot, session: p.main.session_id};
  return new Promise(resolve => {
    const child = execFile(env.PT_PYTHON || 'python3', ['-I', script, '--review-diagnostic'],
      {env, timeout: 75000, maxBuffer: 4096}, (error, stdout) => {
        resolve(!error && stdout.trim() === requestId && current(project()));
      });
    child.stdin.on('error', () => resolve(false));
    child.stdin.end(JSON.stringify(question));
  });
}
