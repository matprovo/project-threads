// Admission is based on the ACP payload, never the engine's description or a chat message.
import fs from 'node:fs';
import path from 'node:path';
import {execFileSync} from 'node:child_process';

const local = new Set(['git status --short', 'git diff --stat', 'git diff --check', 'git diff',
  'git diff --cached --stat', 'git rev-parse HEAD', 'git branch --show-current']);
const checks = new Set(['npm test', 'npm run build', 'npm run lint', 'npm test --prefix runner',
  'python3 -m unittest discover -s tests', 'python3 -m unittest discover -s tests -v',
  'python3 -m pytest', 'python3 -m pytest -q', 'node --test', 'node --test tests/*.test.mjs',
  'node --test --test-timeout=60000 tests/*.test.mjs', 'ruff check .']);
const source = /^(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*\/)*[a-zA-Z0-9_][a-zA-Z0-9_.-]*\.(?:py|js|mjs|cjs|tsx?|jsx|css|html|vue|rs|go|java|md)$/;
const profile = /^[a-z0-9][a-z0-9_-]{0,62}$/;
export function escalationBot(project) {
  const bot = project.security?.escalation_bot;
  return typeof bot === 'string' && profile.test(bot) && bot !== project.main.bot ? bot : null;
}

function fileAction(tool, raw, cwd, name) {
  const allowed = {Read: ['file_path', 'offset', 'limit'], Write: ['file_path', 'content'],
    Edit: ['file_path', 'old_string', 'new_string', 'replace_all']}[name];
  if (!Array.isArray(allowed) || tool.kind !== (name === 'Read' ? 'read' : 'edit') ||
      Object.keys(raw).some(k => !allowed.includes(k)) || typeof raw.file_path !== 'string') return null;
  const rel = path.relative(cwd, raw.file_path);
  if (rel.length > 180 || !source.test(rel) || raw.file_path !== path.join(cwd, rel) ||
      /(^|\/)(node_modules|vendor|AGENTS\.md|CLAUDE\.md|SOUL\.md)(\/|$)/i.test(rel)) return null;
  if (name === 'Write' && (typeof raw.content !== 'string' || !raw.content.trim())) return null;
  if (name === 'Edit' && (typeof raw.old_string !== 'string' || !raw.old_string ||
      typeof raw.new_string !== 'string' || !raw.new_string.trim())) return null;
  if (fs.realpathSync(path.dirname(raw.file_path)) !== path.dirname(raw.file_path)) return null;
  const stat = fs.lstatSync(raw.file_path, {throwIfNoEntry:false});
  if (stat ? !stat.isFile() || stat.nlink !== 1 : name !== 'Write') return null;
  return name + ' ' + rel;
}

// Only explicit worktree paths. A shell can have changed directories on a preceding turn.
function shellAction(raw, cwd, wt, run) {
  if (Object.keys(raw).some(k => !['command','description','timeout'].includes(k)) ||
      typeof raw.command !== 'string' || /[\r\n]/.test(raw.command) || !/^\/[a-zA-Z0-9_./-]+$/.test(cwd)) return null;
  const prefix = 'cd ' + cwd + ' && ';
  if (!raw.command.startsWith(prefix)) return null;
  const cmd = raw.command.slice(prefix.length);
  if (local.has(cmd) && run.git === 'local') return 'Inspect ' + cmd;
  // Permit only display filters, with no filenames, shell substitutions or extra commands.
  const test = cmd.replace(/(?: 2>&1)?(?: \| (?:head|tail)(?: -[0-9]{1,3})?)*$/, '');
  if (/^python3 -m unittest discover -s tests -p (?:test_[\w-]+\.py|'test_[\w-]+\.py')(?: -k [\w-]+)?$/.test(test)) return 'Check ' + test;
  if (checks.has(cmd) ||
      /^node --test (?:--test-timeout=60000 )?tests\/[\w.-]+\.test\.mjs$/.test(cmd)) return 'Check ' + cmd;
  if (run.git === 'local' && /^git commit -m "[a-zA-Z0-9 .,:_/-]{1,120}"$/.test(cmd) &&
      wt.branch?.startsWith('threads/' + run.thread + '-') &&
      execFileSync('git',['-C',cwd,'symbolic-ref','--short','HEAD'],{encoding:'utf8',timeout:1500,stdio:['ignore','pipe','ignore']}).trim() === wt.branch)
    return 'Commit ' + wt.branch;
  return null;
}

export function developmentAction(tool, options, project, run, root) {
  try {
    const rec = project.threads[run.thread], wt = rec.worktree;
    const cwd = path.join(root, 'worktrees', project.id, run.thread);
    if (cwd !== run.cwd || cwd !== rec.cwd || wt?.path !== cwd || fs.realpathSync(cwd) !== cwd ||
        !fs.lstatSync(path.join(cwd,'.git')).isFile() || rec.permission !== 'workspace-write') return null;
    const meta = tool._meta?.claudeCode, name = meta?.toolName || tool.name;
    const raw = tool.rawInput;
    if (!raw || typeof raw !== 'object' || Array.isArray(raw) || meta?.mcpServer || meta?.parentToolUseId ||
        tool.parentToolUseId || (tool.name && tool.name !== name) ||
        options.filter(o => o.kind === 'allow_once').length !== 1 ||
        options.some(o => !o.optionId) || new Set(options.map(o => o.optionId)).size !== options.length) return null;
    if (name === 'Bash' && tool.kind === 'execute') return shellAction(raw, cwd, wt, run);
    return fileAction(tool, raw, cwd, name);
  } catch { return null; }
}
