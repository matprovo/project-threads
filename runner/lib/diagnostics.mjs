// A request is eligible only from the bound Claude adapter. Never parse a shell
// language or infer the command from a display label, summary or model reply.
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

export function diagnosticScope(project, run, sender) {
  const t = project?.threads?.[run.thread], main = project?.main;
  return sender === 'coordinator' && !project?.paused && project?.security?.approvals === 'coordinator'
    && project.defaults?.harness === 'claude-code' && main?.status === 'idle' && !!main.session_id && !!main.bot
    && main.bot === project.coordinator_bot && t?.run === run.id && t.status === 'active'
    && t.report_pending === true && !t.summary_private && t.report_mode !== 'summary' && !t.pending_followups?.length
    && t.harness === 'claude-code' && run.harness === t.harness && t.transport === 'acp' && run.transport === t.transport
    && !!run.claude_binding && t.claude_binding === run.claude_binding && project.defaults.claude_binding === run.claude_binding
    && run.permission === 'workspace-write' && run.mode === 'default' && !run.cancel_requested && !!run.session_id && run.state === 'waiting_approval';
}

// Only the runner holds the live request. The plugin supervisor can advise it
// but cannot address the approval socket on behalf of the coordinator.
export function consultDiagnostic({entry, writer, root, env, script, params, requestId}) {
  const command = diagnosticCommand(params.toolCall, params.options || []);
  const dir = path.dirname(path.dirname(writer.runPath));
  const project = () => readJson(path.join(dir, 'project.json'));
  const p = project();
  const current = q => entry.run === writer && entry.acp?.mode === 'default'
    && entry.acp.sessionId === writer.run.session_id && params.sessionId === writer.run.session_id
    && diagnosticScope(q, writer.run, entry.sender)
    && q.main.session_id === p.main.session_id && q.main.bot === p.main.bot && q.id === p.id;
  if (!command || params._meta?.claudeCode?.mcpServer || params._meta?.claudeCode?.parentToolUseId || !current(p) || dir !== path.join(root, 'projects', path.basename(dir)) ||
      p.id !== path.basename(dir)) return null;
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
