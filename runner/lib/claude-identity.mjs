// The only source of launch parameters is the runner's own Hermes installation.
// The socket client never supplies an executable, login folder or environment.
import path from 'node:path';
import {createHash} from 'node:crypto';
import fs from 'node:fs';
import {execFile} from 'node:child_process';
import {promisify} from 'node:util';
import {fileURLToPath} from 'node:url';

const probe = fileURLToPath(new URL('./claude_identity.py', import.meta.url));
const execute = promisify(execFile);
const unavailable = () => ({error: 'claude_account.unsupported'});

export function cleanEnvironment(env) {
  const keys = ['HOME', 'PATH', 'LANG', 'LC_ALL', 'USER', 'TMPDIR'];
  return Object.fromEntries(keys.filter(k => env[k]).map(k => [k, env[k]]));
}

export async function resolveClaude(env) {
  if (!env.HOME) return unavailable();
  const python = path.join(env.HOME, '.hermes/hermes-agent/.venv/bin/python');
  const interpreter = fs.existsSync(python) ? python : env.PT_PYTHON;
  if (!interpreter || !path.isAbsolute(interpreter)) return unavailable();
  try {
    const child = cleanEnvironment(env);
    if (env.PT_CLAUDE_PRIMARY_PROFILE) child.PT_CLAUDE_PRIMARY_PROFILE = env.PT_CLAUDE_PRIMARY_PROFILE;
    if (env.HERMES_HOME) child.HERMES_HOME = env.HERMES_HOME;
    const {stdout} = await execute(interpreter, ['-I', '-B', probe], {
      cwd: path.dirname(probe), env: child, timeout: 9000, maxBuffer: 16384,
    });
    const row = JSON.parse(stdout);
    if (row?.error === 'claude_account.unavailable') return {error: row.error};
    if (env.PT_CLAUDE_PRIMARY_PROFILE) {
      if (row?.primary !== true || row.id !== 'primary' || row.profile !== env.PT_CLAUDE_PRIMARY_PROFILE ||
          ![row.subject, row.binding].every(x => typeof x === 'string' && /^[0-9a-f]{64}$/.test(x)) ||
          !path.isAbsolute(row.binary) || row.directory) return unavailable();
      return row;
    }
    if (!row || !['profile','id','binding','directory','binary'].every(k => typeof row[k] === 'string' && row[k]) ||
        !/^[0-9a-f]{64}$/.test(row.binding) || !path.isAbsolute(row.binary) || !path.isAbsolute(row.directory)) return unavailable();
    return row;
  } catch { return unavailable(); }
}

export function publicIdentity(row) {
  if (row.error) return {error: row.error};
  // Desktop matches the provider row. Internally keep primary=true for the ACP identity checks.
  if (row.primary && row.managed_id) return {profile: row.profile, id: row.managed_id, binding: row.binding};
  return {profile: row.profile, id: row.id, binding: row.binding, ...(row.primary ? {primary: true} : {})};
}

// Compare the ACP connection's own identity before opening a session and before each prompt.
export async function samePrimary(acp, row) {
  let timer;
  try {
    const result = await Promise.race([acp.conn.agent.request('auth/status', {}),
      new Promise(resolve => { timer = setTimeout(() => resolve(null), 8000); })]);
    const a = result?.accounts?.[0];
    return result?.state === 'authenticated' && result.accounts?.length === 1 && a?.active === true &&
      a._meta?.claudeCode?.kind === 'account' && !!a._meta.claudeCode.plan && !!a.email?.trim() &&
      createHash('sha256').update(a.email.trim().toLowerCase()).digest('hex') === row.subject;
  } catch { return false; }
  finally { clearTimeout(timer); }
}

export function adapterEnvironment(env, row) {
  return {...cleanEnvironment(env), CLAUDE_CODE_EXECUTABLE: row.binary,
    ...(row.primary ? {} : {CLAUDE_CONFIG_DIR: row.directory}), CLAUDE_AGENT_ACP_PROTOCOL: 'v1'};
}
