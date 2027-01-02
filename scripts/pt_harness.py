"""Project Threads harness contract: one coordination core, thin execution adapters ("harnesses").

Stdlib only, shared by the supervisor (scripts/project-retour.py) and the plugin backend
(dashboard/plugin_api.py, read-only diagnostics). The Desktop mirrors the pure preference part in
plugin.js (preferredHarness) and both are checked against the same vectors (tests/harness_cases.json).

The contract (contract version CONTRACT):

  * Every adapter DECLARES what it can do after PROBING the installed tool (version, --help), never
    from its vendor name. A capability that is not proven is False / 'none' / 'unknown', and the UI
    offers no action for it (no Cancel button if turn.cancel == 'none').
  * detect()       binary + version, no implicit install.
  * auth_status()  official status command of the tool; state ok | missing | expired | blocked | unknown,
                   the method name only. A secret is never read, copied or written by the plugin.
  * probe()        capability manifest (cached per version in <data root>/harnesses.status.json).
  * start()/resume() one detached process per turn ("run" level), session id pre-assigned when the
                   tool allows it; the run record is written BEFORE the process starts (state
                   'starting'), so a crash never leads to a second launch.
  * poll()         normalized events (runs/<rid>.events.jsonl) and the run state.
  * cancel()       only when turn.cancel != 'none'; the answer is 'requested' until the tool confirms.
  * Errors and quotas are categories (ERROR_CATEGORIES), detected on the tool's own events, never
    guessed; a usage limit puts the run in blocked_quota and nothing is relaunched automatically.

Resolution (resolve()): first what is ALLOWED (global ∩ project ∩ agent ∩ detected+authenticated+
meets the project's security requirements: security always wins), then what is PREFERRED (thread >
agent > project > global > hermes-native). An explicit thread choice outside the allowed set is
refused with its reason, never silently replaced. The harness is fixed when a thread (segment) is
created; switching engine opens a NEW, explicitly identified thread linked with `continues_from`:
each provider keeps its own sessions.

Hermes Native is the reference adapter and the default. Its threads keep running through the
existing native paths (Desktop session.create / prompt.submit, `hermes chat` in the supervisor):
this module only describes it (manifest, detection) and never reroutes it.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

CONTRACT = 1
NATIVE = 'hermes-native'
KNOWN = ('hermes-native', 'claude-code', 'codex', 'antigravity')   # ids reserved; only implemented ones run
HARNESS_ID = re.compile(r'^[a-z0-9][a-z0-9-]{0,39}$')
BOT = re.compile(r'^[a-z0-9][a-z0-9_-]{0,62}$')
RUN_ID = re.compile(r'^r-[0-9a-f]{12}$')
UUID_RE = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
MODEL_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,99}$')
EFFORT_RE = re.compile(r'^[a-z][a-z0-9-]{1,23}$')     # a reasoning level as the engine names it

# Normalized run states (feed the Threads buckets) and error categories.
STATES = ('queued', 'starting', 'running', 'waiting_approval', 'waiting_input', 'completed', 'failed',
          'canceled', 'interrupted', 'blocked_auth', 'blocked_quota', 'harness_unavailable', 'unknown')
TERMINAL = frozenset(('completed', 'failed', 'canceled', 'interrupted', 'blocked_auth', 'blocked_quota',
                      'harness_unavailable', 'unknown'))
ERROR_CATEGORIES = ('auth', 'quota', 'rate_limit', 'billing', 'model_not_found', 'permission_denied', 'sandbox',
                    'timeout', 'max_turns', 'harness_crash', 'invalid_request', 'not_subscription', 'unknown')
EVENT_KINDS = ('session.started', 'message', 'tool.started', 'tool.completed', 'approval.denied', 'retry',
               'usage', 'turn.completed', 'error', 'canceled')

# Permission levels, weakest first. The effective level is the MINIMUM of every ceiling and the
# thread's request; a preference can never raise it.
PERMISSION_LEVELS = ('read-only', 'workspace-write', 'full')
DEFAULT_PERMISSION = 'workspace-write'
ON_UNAVAILABLE = ('ask', 'next', 'fail')

# Every capability key of the manifest and its "not proven" value.
CAPABILITY_DEFAULTS = {
    'run.headless': False, 'events.stream': False, 'session.preassign_id': False, 'session.resume': False,
    'session.fork': False, 'turn.cancel': 'none', 'turn.steer': False, 'result.schema': False,
    'approvals.delegated': False, 'approvals.denials_reported': False, 'permission.levels': [],
    'network.restrict': 'unknown', 'model.local': 'unknown', 'models.list': False, 'models.select': False,
    'usage.cost': False, 'usage.quota': False, 'worktree.native': False, 'guard.project_config': False,
}

LIMIT_TEXT = re.compile(r'usage[ _-]?limit|rate[ _-]?limit|quota|too many requests|\b429\b|limit (?:was )?reached|'
                        r'insufficient[ _-]?(?:credit|balance)', re.I)
SECRET_PATTERNS = [re.compile(p) for p in (
    r'sk-ant-[A-Za-z0-9_-]{8,}', r'sk-[A-Za-z0-9_-]{20,}', r'gh[pousr]_[A-Za-z0-9]{20,}', r'github_pat_[A-Za-z0-9_]{20,}',
    r'AIza[0-9A-Za-z_-]{20,}', r'xox[abposr]-[A-Za-z0-9-]{10,}', r'(?i)bearer\s+[A-Za-z0-9._~+/=-]{16,}',
    r'eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}')]

TRANSPORTS = ('print', 'acp')     # print: one headless process per turn ; acp: the runner's live session
ACP_ENGINES = ('claude-code',)    # engines on ACP by default
ACP_OPTIN_ENGINES = ('antigravity', 'codex')  # engines that opt into ACP via harnesses.engines.<id>.transport = 'acp'

STATUS_FILE = 'harnesses.status.json'
STATUS_MAX_AGE = 600.0
RUNS_DIR = 'runs'
TEXT_MAX = 4000
EVENTS_MAX = 2000          # lines kept per run journal
OUT_MAX = 8 * 1024 * 1024  # raw stdout read per poll


def now_iso(t: float | None = None) -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() if t is None else t))


def redact(text, limit: int = TEXT_MAX) -> str:
    s = str(text or '')
    for p in SECRET_PATTERNS:
        s = p.sub('[redacted]', s)
    return s if len(s) <= limit else s[:limit] + '…'


# ---------------------------------------------------------------------------------------------------
# Settings (global settings.json, project.json) — sanitized, unknown keys ignored, nothing secret.
# ---------------------------------------------------------------------------------------------------

def _ids(v) -> list[str]:
    return list(dict.fromkeys(x.strip() for x in v if isinstance(x, str) and HARNESS_ID.match(x.strip()))) if isinstance(v, list) else []


def _level(v) -> str:
    return v if v in PERMISSION_LEVELS else ''


def harness_settings(conf) -> dict:
    """Global harness settings (settings.json → `harnesses`). Hermes Native is always enabled."""
    raw = conf.get('harnesses') if isinstance(conf, dict) and isinstance(conf.get('harnesses'), dict) else {}
    enabled = _ids(raw.get('enabled'))
    if NATIVE not in enabled:
        enabled.insert(0, NATIVE)
    default = raw.get('default') if isinstance(raw.get('default'), str) and HARNESS_ID.match(raw['default']) else NATIVE
    out = {'enabled': enabled, 'default': default,
           'on_unavailable': raw.get('on_unavailable') if raw.get('on_unavailable') in ON_UNAVAILABLE else 'ask',
           'permission': _level(raw.get('permission')) or DEFAULT_PERMISSION, 'engines': {},
           # Not a secret: a digest of the runner's Claude identity, approved once for every project.
           'claude_binding': raw['claude_binding'] if isinstance(raw.get('claude_binding'), str)
           and re.fullmatch('[0-9a-f]{64}', raw['claude_binding']) else ''}
    engines = raw.get('engines') if isinstance(raw.get('engines'), dict) else {}
    for hid, opts in list(engines.items())[:16]:
        if HARNESS_ID.match(str(hid)) and isinstance(opts, dict):
            out['engines'][hid] = engine_options(hid, opts)
    agents = conf.get('agents') if isinstance(conf, dict) and isinstance(conf.get('agents'), dict) else {}
    out['agents'] = {}
    for bot, a in list(agents.items())[:64]:
        if BOT.match(str(bot)) and isinstance(a, dict):
            out['agents'][bot] = {'harness': a['harness'] if isinstance(a.get('harness'), str) and HARNESS_ID.match(a['harness']) else '',
                                  'harnesses': _ids(a.get('harnesses')) if isinstance(a.get('harnesses'), list) else None,
                                  'permission': _level(a.get('permission'))}
    return out


def engine_options(hid, opts) -> dict:
    """Per-engine options. Never a token: only the binary path, the billing mode, limits."""
    o = {}
    b = opts.get('binary')
    if isinstance(b, str) and b.strip().startswith('/') and '..' not in Path(b.strip()).parts and len(b) < 512:
        o['binary'] = b.strip()
    if opts.get('auth_mode') in ('subscription', 'api'):
        o['auth_mode'] = opts['auth_mode']
    if isinstance(opts.get('model'), str) and MODEL_RE.match(opts['model']):
        o['model'] = opts['model']
    if isinstance(opts.get('max_turns'), int) and not isinstance(opts['max_turns'], bool) and 0 < opts['max_turns'] <= 500:
        o['max_turns'] = opts['max_turns']
    if isinstance(opts.get('mcp_servers'), dict) and len(json.dumps(opts['mcp_servers'])) < 16384:
        o['mcp_servers'] = opts['mcp_servers']          # passed explicitly; the folder's own .mcp.json never loads
    if opts.get('permission') in PERMISSION_LEVELS:
        # This engine's own ceiling, in place of the global one (project and agent ceilings still apply).
        o['permission'] = opts['permission']
    if isinstance(opts.get('disable_skills'), bool):
        o['disable_skills'] = opts['disable_skills']
    if opts.get('transport') in TRANSPORTS:            # 'print' pins the one-process-per-turn path
        o['transport'] = opts['transport']
    if isinstance(opts.get('env_pass'), list):          # names only (e.g. a proxy variable), never values
        o['env_pass'] = [n for n in opts['env_pass'][:16] if isinstance(n, str) and re.fullmatch(r'[A-Z][A-Z0-9_]{0,63}', n)]
    return o


def project_harness(project) -> dict:
    p = project if isinstance(project, dict) else {}
    access = p.get('access') if isinstance(p.get('access'), dict) else {}
    defaults = p.get('defaults') if isinstance(p.get('defaults'), dict) else {}
    security = p.get('security') if isinstance(p.get('security'), dict) else {}
    prefs = p.get('agent_prefs') if isinstance(p.get('agent_prefs'), dict) else {}
    return {
        'allowed': _ids(access.get('harnesses')) if isinstance(access.get('harnesses'), list) else None,
        'default': defaults['harness'] if isinstance(defaults.get('harness'), str) and HARNESS_ID.match(defaults['harness']) else '',
        'permission': _level(security.get('permission')),
        'network': security.get('network') if security.get('network') in ('none', 'any') else 'any',
        'data': security.get('data') if security.get('data') in ('local-only', 'any') else 'any',
        'approvals': security.get('approvals') if security.get('approvals') in ('human', 'policy', 'coordinator', 'coordinator_local', 'development', 'autonomous') else 'policy',
        'on_unavailable': security.get('on_unavailable') if security.get('on_unavailable') in ON_UNAVAILABLE else '',
        'agent_prefs': {b: v['harness'] for b, v in prefs.items()
                        if BOT.match(str(b)) and isinstance(v, dict) and isinstance(v.get('harness'), str) and HARNESS_ID.match(v['harness'])},
    }


# ---------------------------------------------------------------------------------------------------
# Resolution: allowed (security first), then preferred (most specific first).
# ---------------------------------------------------------------------------------------------------

def project_engine(project):
    """(harness, level) of the ONE engine of a project: project.json defaults.harness, else Hermes Native.
    Every new thread of the project runs on it; an existing thread keeps the engine it was born with.
    The install default only seeds NEW projects (see seed_engine); it is never read here."""
    p = project_harness(project)
    return (p['default'], 'project') if p['default'] else (NATIVE, 'default')


# Local git for external engines at workspace-write (project.json security.git: 'local' default | 'none').
# 'local' = the engine may inspect and record its work in the project's working folder: status, diff, log,
# branch, switch/checkout, add, commit, stash, restore, worktree. Never push, never a remote, never a merge
# of the main branch by itself: those go back to the person (or the coordinator) as a permission block.
GIT_LOCAL_RULES = tuple('Bash(git %s *)' % c for c in (
    'status', 'diff', 'log', 'show', 'rev-parse', 'branch', 'switch', 'checkout', 'add', 'commit',
    'stash', 'restore', 'worktree', 'ls-files', 'blame'))
GIT_NEVER_RULES = ('Bash(git push *)', 'Bash(git remote *)', 'Bash(gh pr merge *)')


def project_git(project) -> str:
    p = project if isinstance(project, dict) else {}
    sec = p.get('security') if isinstance(p.get('security'), dict) else {}
    return 'none' if sec.get('git') == 'none' else 'local'


def project_engine_options(project, harness) -> dict:
    """Model and reasoning level chosen in the project for `harness` (project.json
    defaults.harness_options.<harness> = {model, effort}); each engine keeps its own choice, so going
    back to an engine finds it again. {} = the engine's own defaults. Independent of the model of the
    coordinator's Hermes profile, which this never reads nor changes."""
    p = project if isinstance(project, dict) else {}
    d = p.get('defaults') if isinstance(p.get('defaults'), dict) else {}
    o = (d.get('harness_options') or {}).get(harness) if isinstance(d.get('harness_options'), dict) else None
    out = {}
    if isinstance(o, dict):
        if isinstance(o.get('model'), str) and MODEL_RE.match(o['model']):
            out['model'] = o['model']
        if isinstance(o.get('effort'), str) and EFFORT_RE.match(o['effort']):
            out['effort'] = o['effort']
    return out


def seed_engine(conf) -> str:
    """Engine written into a new project's defaults.harness: the install default (settings), else native."""
    return harness_settings(conf)['default']


def preferred(conf, project, bot=None, requested=None):
    """(harness, level) for a NEW thread of this project. One engine per project: neither the thread,
    the message, the agent nor the coordinator chooses it (`bot`/`requested` are ignored, kept for
    callers). Mirrored by preferredHarness() in plugin.js."""
    return project_engine(project)


def allowed(conf, project=None, bot=None) -> list[str]:
    """Engines enabled on this install (Hermes Native always). The project then picks ONE of them;
    the old per-project and per-agent allow-lists (access.harnesses, agents.<bot>.harnesses) are kept
    in the files for rollback but no longer read."""
    return list(harness_settings(conf)['enabled'])


def effective_permission(conf, project, bot, requested=None, harness=None) -> str:
    """Minimum of the ceilings: global (or the engine's own, settings.json harnesses.engines.<id>.permission,
    when set), project, agent and request."""
    g, p = harness_settings(conf), project_harness(project)
    top = ((g['engines'].get(harness) or {}).get('permission') if harness else None) or g['permission']
    levels = [top, p['permission'], (g['agents'].get(bot) or {}).get('permission'), _level(requested)]
    return PERMISSION_LEVELS[min(PERMISSION_LEVELS.index(lv) for lv in levels if lv in PERMISSION_LEVELS)]


def engine_permission(perm, manifest, native=False):
    """The effective level is a CEILING: the engine runs at the highest level it supports under it
    (None when it supports none of them)."""
    if native:
        return perm
    levels = ((manifest or {}).get('capabilities') or {}).get('permission.levels') or []
    ok = [lv for lv in PERMISSION_LEVELS[:PERMISSION_LEVELS.index(perm) + 1] if lv in levels]
    return ok[-1] if ok else None


def security_gaps(project, manifest) -> list[str]:
    """Project security requirements this engine cannot enforce (an engine that cannot apply a
    restriction is not eligible: we never rely on it to respect it). Native is governed by Hermes."""
    p, caps = project_harness(project), (manifest or {}).get('capabilities') or {}
    gaps = []
    if p['network'] == 'none' and caps.get('network.restrict') != 'full':
        gaps.append('network')
    if p['data'] == 'local-only' and caps.get('model.local') is not True:
        gaps.append('data')
    if p['approvals'] in ('human', 'coordinator', 'coordinator_local', 'development', 'autonomous') and caps.get('approvals.delegated') is not True:
        gaps.append('approvals')
    return gaps


def resolve(conf, project, bot, requested=None, availability=None) -> dict:
    """Which harness runs a NEW thread of this project: always the project's engine. `availability` maps
    harness id → status entry (detect/auth/manifest), as returned by availability(); an engine missing
    from it is 'not_probed'.

    Returns {harness, resolved_by, permission, skipped:[], refused: {harness, reason}|None,
    decision: 'run'|'ask'|'fail'}. No fallback to another engine, ever: when the project's engine is not
    ready the thread waits for the person ('ask', or 'fail' when the project says so) with the reason."""
    _load_engines()
    availability = availability or {}
    g, p = harness_settings(conf), project_harness(project)
    configured = allowed(conf, project, bot)
    policy = 'fail' if (p['on_unavailable'] or g['on_unavailable']) == 'fail' else 'ask'
    want, by = project_engine(project)
    perm = effective_permission(conf, project, bot, harness=want)

    def engine_level(h):
        return engine_permission(perm, (availability.get(h) or {}).get('manifest'), native=h == NATIVE)

    def unavailable(h):
        if h == NATIVE:
            return None
        if h not in configured:
            return 'not_allowed'
        if h not in ADAPTERS:
            return 'not_implemented'
        st = availability.get(h)
        if not st:
            return 'not_probed'
        if not (st.get('detect') or {}).get('installed'):
            return 'not_installed'
        auth = (st.get('auth') or {}).get('state')
        if auth != 'ok':
            return 'auth_' + (auth or 'unknown')
        gaps = security_gaps(project, st.get('manifest'))
        if gaps:
            return 'security:' + ','.join(gaps)
        if engine_level(h) is None:
            return 'permission_level'
        return None

    # Terminal authentication is never evidence of a Hermes-bound identity.
    reason = ((availability.get(want) or {}).get('auth') or {}).get('reason')
    if reason == 'claude_account.unsupported' and want == 'claude-code':
        return {'harness': None, 'resolved_by': by, 'permission': perm, 'skipped': [],
                'refused': {'harness': want, 'reason': reason}, 'decision': 'fail'}
    why = unavailable(want)
    if why is None:
        return {'harness': want, 'resolved_by': by, 'permission': engine_level(want), 'skipped': [], 'refused': None, 'decision': 'run'}
    return {'harness': None, 'resolved_by': by, 'permission': perm, 'skipped': [],
            'refused': {'harness': want, 'reason': why}, 'decision': policy}


# ---------------------------------------------------------------------------------------------------
# Child process environment: an allow-list, never Hermes' own environment (provider keys, tokens).
# ---------------------------------------------------------------------------------------------------
ENV_ALLOW = ('PATH', 'HOME', 'USER', 'LOGNAME', 'SHELL', 'LANG', 'LANGUAGE', 'LC_ALL', 'LC_CTYPE', 'TERM', 'TMPDIR', 'TZ',
             'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME', 'XDG_RUNTIME_DIR',
             'SSL_CERT_FILE', 'NODE_EXTRA_CA_CERTS', 'HTTPS_PROXY', 'HTTP_PROXY', 'NO_PROXY', 'https_proxy', 'http_proxy', 'no_proxy',
             'SYSTEMROOT', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA')


def child_env(extra=(), base=None) -> dict:
    base = os.environ if base is None else base
    names = list(ENV_ALLOW) + [n for n in extra if isinstance(n, str)]
    return {n: base[n] for n in names if n in base}


def _run(argv, env, timeout=20.0, cwd=None):
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           env=env, timeout=timeout, text=True, cwd=cwd)
        return r.returncode, r.stdout or '', r.stderr or ''
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        return None, '', str(e)


VERSION_RE = re.compile(r'(\d+\.\d+\.\d+)')


# ---------------------------------------------------------------------------------------------------
# Finding an installed CLI. The dashboard runs as a service whose PATH rarely holds the person's
# ~/.local/bin, npm prefix or nvm: an engine installed by its official installer was then « not
# detected ». Order: the path saved in the settings (must exist and be executable), the service PATH,
# then the usual install locations. Nothing is installed or run here: only os.stat / os.access.
# ---------------------------------------------------------------------------------------------------

def _nvm_bins(home: Path) -> list:
    root = home / '.nvm' / 'versions' / 'node'
    try:
        vers = sorted((d for d in root.iterdir() if d.is_dir()), key=lambda d: version_tuple(d.name) or (0,), reverse=True)
    except OSError:
        return []
    return [str(d / 'bin') for d in vers[:8]]


def search_dirs(env=None) -> list:
    """Usual install locations of the official installers (native script, npm -g, brew, nvm…)."""
    env = os.environ if env is None else env
    home = Path(env.get('HOME') or os.path.expanduser('~'))
    dirs = [home / '.local' / 'bin', home / 'bin', home / '.claude' / 'local', home / '.codex' / 'bin',
            home / '.npm-global' / 'bin', home / '.local' / 'share' / 'npm' / 'bin', home / '.volta' / 'bin',
            home / '.bun' / 'bin', home / '.local' / 'share' / 'pnpm', home / '.yarn' / 'bin']
    prefix = env.get('NPM_CONFIG_PREFIX') or env.get('npm_config_prefix')
    if prefix and prefix.startswith('/'):
        dirs.insert(1, Path(prefix) / 'bin')
    out = [str(d) for d in dirs] + _nvm_bins(home) + ['/usr/local/bin', '/opt/homebrew/bin', '/usr/bin', '/snap/bin', '/opt/bin']
    seen, uniq = set(), []
    for d in out:
        if d not in seen:
            seen.add(d)
            uniq.append(d)
    return uniq


def is_executable(path) -> bool:
    try:
        return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)
    except (OSError, ValueError):
        return False


def find_binary(names, explicit=None, env=None):
    """(path or None, searched, reason). `searched` lists where we looked (shown to the person)."""
    env = os.environ if env is None else env
    if explicit:
        if is_executable(explicit):
            return explicit, [explicit], ''
        return None, [explicit], 'configured_not_executable' if os.path.exists(explicit) else 'configured_missing'
    path = env.get('PATH') or ''
    searched = []
    for n in names:
        hit = shutil.which(n, path=path)
        if hit:
            return hit, ['PATH'], ''
    searched.append('PATH (' + path + ')' if path else 'PATH (vide)')
    for d in search_dirs(env):
        for n in names:
            cand = os.path.join(d, n)
            if is_executable(cand):
                return cand, searched + [d], ''
        searched.append(d)
    return None, searched, 'not_found'


def with_binary_dir(env: dict, binary) -> dict:
    """Child PATH gets the binary's own folder first (an npm/nvm launcher needs its node next to it)."""
    if not binary:
        return env
    d = os.path.dirname(binary)
    parts = [p for p in (env.get('PATH') or '').split(os.pathsep) if p]
    if d and d not in parts:
        env = dict(env)
        env['PATH'] = os.pathsep.join([d] + parts)
    return env


def check_binary(path, env=None, timeout=10.0) -> dict:
    """A path the person typed: absolute, exists, executable, then ONLY `<path> --version`."""
    p = str(path or '').strip()
    if not p.startswith('/') or '..' in Path(p).parts or len(p) > 511:
        return {'ok': False, 'reason': 'not_absolute'}
    if not os.path.exists(p):
        return {'ok': False, 'reason': 'missing'}
    if not is_executable(p):
        return {'ok': False, 'reason': 'not_executable'}
    code, out, err = _run([p, '--version'], with_binary_dir(child_env((), env), p), timeout)
    m = VERSION_RE.search(out + err)
    if code != 0 or not m:
        return {'ok': False, 'reason': 'no_version', 'output': redact(err or out, 200)}
    return {'ok': True, 'version': m.group(1), 'binary': p}


def version_tuple(v):
    m = VERSION_RE.search(str(v or ''))
    return tuple(int(x) for x in m.group(1).split('.')) if m else None


# ---------------------------------------------------------------------------------------------------
# Adapters
# ---------------------------------------------------------------------------------------------------

def effort_choices(help_text: str, flag: str):
    """The levels a CLI's --help lists for `flag` (None when the flag is absent, [] when it lists none):
    quoted choices (`(choices: "low", "high")`) or a short comma/pipe-separated run of words."""
    m = re.search(r'(?<![\w-])' + re.escape(flag) + r'(?![\w-])', help_text or '')
    if not m:
        return None
    rest = help_text[m.end():]
    nxt = re.search(r'\n\s*-{1,2}[A-Za-z]', rest)
    seg = rest[:nxt.start()] if nxt else rest[:400]
    quoted = re.findall(r'"([a-z][a-z0-9-]{1,23})"', seg)
    if len(quoted) >= 2:
        return list(dict.fromkeys(quoted))
    run = re.search(r'\b([a-z][a-z0-9-]{1,23}(?:\s*[,|]\s*(?:or\s+)?[a-z][a-z0-9-]{1,23}){1,11})\b', seg)
    if run:
        return [w for w in dict.fromkeys(re.findall(r'[a-z][a-z0-9-]{1,23}', run.group(1))) if w != 'or']
    return []


class Adapter:
    id = ''
    label = ''
    kind = 'external'          # 'native' | 'external'
    BINARY_NAMES = ()          # executable names to look for
    INSTALL = ()               # official install commands or pages, shown to copy (never run here, never piped to a shell)
    LOGIN = ''                 # official sign-in command, shown to copy

    def __init__(self, options=None, env=None):
        self.options = options or {}
        self.base_env = os.environ if env is None else env
        self._found = None

    def locate(self):
        if self._found is None:
            self._found = find_binary(self.BINARY_NAMES, self.options.get('binary'), self.base_env)
        return self._found

    def binary(self):
        return self.locate()[0]

    def with_bin_path(self, env):
        return with_binary_dir(env, self.binary())

    def not_found(self) -> dict:
        _, searched, reason = self.locate()
        return {'installed': False, 'binary': None, 'version': None, 'reason': reason, 'searched': searched,
                'install': list(self.INSTALL), 'login': self.LOGIN, 'configured': self.options.get('binary') or None}

    def manifest(self, detect, auth, caps):
        full = dict(CAPABILITY_DEFAULTS)
        full.update(caps or {})
        return {'adapter': self.id, 'label': self.label, 'kind': self.kind, 'contract': CONTRACT,
                'detected': detect, 'auth': auth, 'capabilities': full,
                'unknowns': sorted(k for k, v in full.items() if v == 'unknown')}

    # -- What every adapter implements -----------------------------------------------------------
    def detect(self) -> dict:                       # {installed, binary, version}
        raise NotImplementedError

    def auth_status(self) -> dict:                  # {state, method, expires_at?, detail?, login?}
        raise NotImplementedError

    def probe(self, detect=None) -> dict:           # manifest() built from the probed tool
        raise NotImplementedError

    # -- What an EXTERNAL adapter implements (run level: one process per turn) --------------------
    def env(self) -> dict:                          # allow-listed child environment
        return child_env(base=self.base_env)

    def command(self, manifest, *, session_id, resume, permission, model=None, effort=None) -> list:
        raise NotImplementedError

    def list_models(self) -> dict:
        """The engine's OWN catalog, read from its CLI when it offers one (never a list kept in the plugin):
        {source: 'cli'|'none', command, models: [{id, label, efforts?, default_effort?, default?, orchestrator?}],
        efforts: [..]|None (levels valid for any model), effort_flag: bool, error?}. 'none' = the CLI has no
        catalog: its default model, or an id typed by the person (checked against MODEL_RE; the engine
        itself refuses an unknown id at the first turn, and nothing falls back)."""
        return {'source': 'none', 'command': None, 'models': [], 'efforts': None, 'effort_flag': False}

    def stdin_payload(self, prompt: str) -> str:    # what the tool reads on stdin (default: the prompt itself)
        return prompt

    @staticmethod
    def normalize(line: dict) -> list:              # one JSON line of the tool → [(kind, data)]
        return []

    def final_state(self, run: dict):               # (state, error category|None) once the process ended
        return ('completed', None) if run.get('exit_code') == 0 else ('failed', 'harness_crash')

    def status(self):
        d = self.detect()
        a = self.auth_status() if d.get('installed') else {'state': 'unknown', 'method': None, 'detail': 'not installed'}
        m = self.probe(d) if d.get('installed') else self.manifest(d, a, {})
        m['auth'] = a
        return {'detect': d, 'auth': a, 'manifest': m, 'probed_at': now_iso()}


class HermesNative(Adapter):
    """Reference adapter. Describes Hermes' own path; execution stays in the existing native code
    (Desktop: session.create/prompt.submit; supervisor: `hermes chat`). Never rerouted here."""
    id, label, kind = NATIVE, 'Hermes Native', 'native'

    def hermes_cmd(self):
        env = self.base_env.get('HERMES_CLI', '').strip()
        if env:
            import shlex
            return shlex.split(env)
        exe = shutil.which('hermes', path=self.base_env.get('PATH'))
        return [exe] if exe else None

    def detect(self):
        cmd = self.hermes_cmd()
        if not cmd:
            return {'installed': True, 'binary': None, 'version': None, 'note': 'gateway path (CLI not on PATH)'}
        code, out, err = _run(cmd + ['--version'], child_env(base=self.base_env), 10)
        m = VERSION_RE.search(out + err)
        return {'installed': True, 'binary': cmd[0], 'version': m.group(1) if m else None}

    def auth_status(self):
        return {'state': 'ok', 'method': 'hermes', 'detail': "Hermes' own providers and profiles"}

    def probe(self, detect=None):
        detect = detect or self.detect()
        return self.manifest(detect, self.auth_status(), {
            'run.headless': True, 'events.stream': True, 'session.resume': True, 'turn.cancel': 'graceful',
            'turn.steer': True, 'approvals.delegated': True, 'approvals.denials_reported': True,
            'permission.levels': list(PERMISSION_LEVELS), 'network.restrict': 'inherit', 'model.local': 'inherit',
            'models.list': True, 'models.select': True, 'usage.cost': False, 'usage.quota': False,
            'execution': 'native-path'})


class HarnessError(Exception):
    def __init__(self, category, message):
        super().__init__(message)
        self.category = category if category in ERROR_CATEGORIES or category in STATES else 'unknown'


ADAPTERS = {NATIVE: HermesNative}


def register(cls) -> None:
    """An engine = one module pt_harness_<name>.py next to this one, calling register(); the
    coordination never changes."""
    ADAPTERS[cls.id] = cls


def _load_engines() -> None:
    here = Path(__file__).resolve().parent
    for path in sorted(here.glob('pt_harness_*.py')):
        name = path.stem
        if name in sys.modules:
            continue
        try:
            import importlib.util as ilu
            spec = ilu.spec_from_file_location(name, path)
            mod = ilu.module_from_spec(spec)
            sys.modules[name] = mod
            spec.loader.exec_module(mod)
        except Exception as e:   # a broken engine module never breaks the native path
            sys.modules.pop(name, None)
            LOAD_ERRORS[name] = redact(str(e), 300)


LOAD_ERRORS: dict = {}


def adapter(hid, conf=None, env=None) -> Adapter:
    _load_engines()
    if hid not in ADAPTERS:
        raise HarnessError('harness_unavailable', 'harness %r is not implemented' % hid)
    opts = harness_settings(conf or {})['engines'].get(hid) or {}
    return ADAPTERS[hid](opts, env)


# ---------------------------------------------------------------------------------------------------
# Availability (cached probe), written by the supervisor, read by the backend.
# ---------------------------------------------------------------------------------------------------

def _atomic_write(path: Path, data) -> None:
    tmp = path.with_name('.%s.%s.tmp' % (path.name, uuid.uuid4().hex[:8]))
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def read_status(root: Path) -> dict:
    try:
        d = json.loads((Path(root) / STATUS_FILE).read_text(encoding='utf-8'))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def availability(conf, root: Path, max_age=STATUS_MAX_AGE, force=False, env=None, every=False) -> dict:
    """Status of every ENABLED engine (probing those whose cache is stale or whose options changed).
    every=True (the « Re-detect » button) also probes the implemented engines not enabled yet, so the
    person sees what is installed before turning it on. Detection only: no task, no quota."""
    _load_engines()
    g = harness_settings(conf)
    cached = read_status(root).get('engines') or {}
    out, changed = {}, False
    ids = list(g['enabled']) + ([h for h in sorted(ADAPTERS) if h not in g['enabled']] if every else [])
    for hid in ids:
        if hid not in ADAPTERS:
            out[hid] = {'detect': {'installed': False}, 'auth': {'state': 'unknown'}, 'manifest': None,
                        'error': 'not_implemented', 'probed_at': now_iso()}
            continue
        opts = g['engines'].get(hid) or {}
        sig = json.dumps(opts, sort_keys=True)
        c = cached.get(hid)
        # Check before probing, including on re-detect. A legacy cache can still claim
        # that the terminal is signed in, even with auth_mode=api. Only stat the CLI.
        try:
            check_account(hid)
        except AccountRefused as exc:
            ad = adapter(hid, conf, env)
            binary = ad.binary()
            detected = {'installed': True, 'binary': binary, 'version': None} if binary else ad.not_found()
            detected.pop('login', None)
            auth = {'state': 'blocked', 'reason': exc.code, 'method': None}
            if (not force and c and c.get('detect') == detected and c.get('auth') == auth
                    and c.get('options_sig') == sig):
                out[hid] = c
                continue
            out[hid] = {'detect': detected, 'auth': auth, 'manifest': ad.manifest(detected, auth, {}),
                        'probed_at': now_iso(), 'options_sig': sig}
            changed = True
            continue
        try:
            fresh = c and c.get('options_sig') == sig and time.time() - _epoch(c.get('probed_at')) < max_age
        except (TypeError, ValueError):
            fresh = False
        if fresh and not force:
            out[hid] = c
            continue
        st = adapter(hid, conf, env).status()
        st['options_sig'] = sig
        out[hid] = st
        changed = True
    if changed:
        try:
            _atomic_write(Path(root) / STATUS_FILE, {'contract': CONTRACT, 'updated_at': now_iso(), 'engines': {**cached, **out}})
        except OSError:
            pass
    return out


def _epoch(iso):
    import calendar
    return float(calendar.timegm(time.strptime(str(iso), '%Y-%m-%dT%H:%M:%SZ')))


def public_status(root: Path) -> dict:
    """What the backend exposes: detection, auth state/method, capabilities. Never a secret (none is read)."""
    st = read_status(root)
    engines = {}
    for hid, e in (st.get('engines') or {}).items():
        if not isinstance(e, dict):
            continue
        a = e.get('auth') or {}
        # Never present a cached terminal login as the connected Hermes account.
        if hid == 'claude-code' and a.get('reason') != 'claude_account.unsupported':
            continue
        m = e.get('manifest') or {}
        d = e.get('detect') or {}
        engines[hid] = {'installed': bool(d.get('installed')), 'version': d.get('version'),
                        'binary': d.get('binary'), 'searched': d.get('searched') or [], 'reason': d.get('reason'),
                        'install': d.get('install') or [], 'login': d.get('login') or a.get('login'),
                        'configured': d.get('configured'), 'detect_error': d.get('error'),
                        'auth': {k: a.get(k) for k in ('state', 'method', 'expires_at', 'mode', 'reason', 'detail', 'login') if a.get(k) is not None},
                        'capabilities': m.get('capabilities') or {}, 'unknowns': m.get('unknowns') or [],
                        'probed_at': e.get('probed_at'), 'error': e.get('error')}
    _load_engines()
    return {'contract': CONTRACT, 'updated_at': st.get('updated_at'), 'engines': engines, 'implemented': sorted(ADAPTERS),
            'load_errors': dict(LOAD_ERRORS)}


# ---------------------------------------------------------------------------------------------------
# Runs: projects/<id>/runs/<rid>.json (+ .events.jsonl, .out, .err, .prompt, .exit)
# ---------------------------------------------------------------------------------------------------

def runs_dir(pdir: Path) -> Path:
    d = Path(pdir) / RUNS_DIR
    d.mkdir(mode=0o700, exist_ok=True)
    return d


def run_path(pdir: Path, rid: str) -> Path:
    if not RUN_ID.match(str(rid)):
        raise HarnessError('invalid_request', 'invalid run id')
    return runs_dir(pdir) / ('%s.json' % rid)


def load_run(pdir: Path, rid: str) -> dict | None:
    try:
        d = json.loads(run_path(pdir, rid).read_text(encoding='utf-8'))
        return d if isinstance(d, dict) else None
    except (OSError, ValueError, HarnessError):
        return None


def save_run(pdir: Path, run: dict) -> None:
    run['updated_at'] = now_iso()
    _atomic_write(run_path(pdir, run['id']), run)


def _append_events(pdir: Path, run: dict, events) -> None:
    if not events:
        return
    path = runs_dir(pdir) / ('%s.events.jsonl' % run['id'])
    seq = int(run.get('last_event_seq') or 0)
    with open(path, 'a', encoding='utf-8') as f:
        for kind, data in events:
            seq += 1
            f.write(json.dumps({'seq': seq, 'at': now_iso(), 'kind': kind, 'data': data}, ensure_ascii=False) + '\n')
    run['last_event_seq'], run['last_event_at'] = seq, now_iso()
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
        if len(lines) > EVENTS_MAX:
            path.write_text('\n'.join(lines[-EVENTS_MAX:]) + '\n', encoding='utf-8')
    except OSError:
        pass


def runner_client():
    """scripts/pt_runner_client.py, loaded once (the runner's Unix-socket client)."""
    mod = sys.modules.get('pt_runner_client')
    if mod is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location('pt_runner_client', Path(__file__).with_name('pt_runner_client.py'))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sys.modules['pt_runner_client'] = mod
    return mod


def account_module():
    """scripts/pt_claude_account.py, loaded once (which Claude account a thread may run on)."""
    mod = sys.modules.get('pt_claude_account')
    if mod is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location('pt_claude_account', Path(__file__).with_name('pt_claude_account.py'))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sys.modules['pt_claude_account'] = mod
    return mod


class AccountRefused(HarnessError):
    """A turn refused before anything is written: no Hermes-chosen account can be given to the engine."""

    def __init__(self, err):
        super().__init__('auth', err.message)
        self.code = err.code


def runner_identity(root):
    """Return only non-secret metadata from the runner for this installation."""
    rc = runner_client()
    try:
        if rc.serves('claude-code', root):
            row = rc.request('GET', '/claude-account', root=root, timeout=11)
            if isinstance(row, dict):
                if row.get('error') == 'claude_account.unavailable':
                    return {'error': row['error']}
                if (all(isinstance(row.get(k), str) and 0 < len(row[k]) <= 128 for k in ('profile', 'id'))
                        and re.fullmatch('[0-9a-f]{64}', str(row.get('binding') or ''))):
                    identity = {k: row[k] for k in ('profile', 'id', 'binding')}
                    if row.get('primary') is True and row['profile'] == 'default' and row['id'] == 'primary':
                        identity['primary'] = True
                    return identity
    except rc.RunnerError:
        pass
    return None


def host_claude_binding(root) -> str:
    """The Claude Code account approved once for every project of this installation (settings.json
    harnesses.claude_binding, set from Settings ▸ Plugins). One sign-in per host: a project without its
    own binding uses it. Only a 64-hex binding counts; the runner still has to report the same one."""
    try:
        conf = json.loads((Path(root) / 'settings.json').read_text(encoding='utf-8'))
        v = (conf.get('harnesses') or {}).get('claude_binding')
    except (OSError, ValueError, AttributeError, TypeError):
        return ''
    return v if isinstance(v, str) and re.fullmatch('[0-9a-f]{64}', v) else ''


def project_claude_binding(project, root) -> str:
    """A project's own binding, else the installation's (Desktop: projectClaudeBinding)."""
    own = ((project or {}).get('defaults') or {}).get('claude_binding')
    return own if isinstance(own, str) and own else host_claude_binding(root)


def check_account(harness: str, pdir=None, thread=None):
    """A new thread uses project defaults. An existing thread NEVER inherits a new default."""
    CA = account_module()
    if not CA.needs_account(harness):
        return None
    expected = None
    if pdir is not None:
        try:
            project = json.loads((Path(pdir) / 'project.json').read_text(encoding='utf-8'))
            if thread is None:
                expected = project_claude_binding(project, Path(pdir).resolve().parent.parent)
            else:
                rec = (project.get('threads') or {}).get(thread) or {}
                if rec.get('harness') == harness and rec.get('transport') == 'acp':
                    expected = rec.get('claude_binding')
        except (OSError, ValueError, AttributeError):
            pass
    try:
        return CA.check(harness, expected, runner_identity(Path(pdir).resolve().parent.parent) if expected else None)
    except CA.AccountError as e:
        raise AccountRefused(e) from None


def resolve_project(conf, project, bot, pdir):
    # A machine-level cache cannot grant an account. Recheck per project at delegation time.
    av = availability(conf, Path(pdir).resolve().parent.parent)
    engine = project_engine(project)[0]
    if not account_module().needs_account(engine):
        return resolve(conf, project, bot, None, av)
    opts = harness_settings(conf)['engines'].get(engine) or {}
    try:
        binding = check_account(engine, pdir)
        if opts.get('auth_mode') == 'api' or transport_for(engine, conf) != 'acp':
            raise AccountRefused(account_module().AccountError('claude_account.unsupported'))
    except AccountRefused as exc:
        return dict(resolve(conf, project, bot, None, av), decision='fail', harness=None,
                    refused={'harness': engine, 'reason': exc.code})
    status = av.get(engine) or {}
    caps = {'permission.levels': list(PERMISSION_LEVELS), 'approvals.delegated': True,
            'network.restrict': 'partial', 'model.local': False}
    av[engine] = dict(status, auth={'state': 'ok'}, manifest={'capabilities': caps})
    return dict(resolve(conf, project, bot, None, av), claude_binding=binding)


def transport_for(harness: str, conf=None, root: Path | None = None) -> str:
    """Transport of a NEW thread on this engine: 'acp' for ACP_ENGINES unless pinned to 'print';
    'print' for ACP_OPTIN_ENGINES (antigravity, codex) unless explicitly opted into 'acp'.
    Fixed for the thread's whole life. Whether the runner is up never changes it."""
    eng = ((harness_settings(conf).get('engines') or {}).get(harness) or {}) if conf is not None else {}
    if harness in ACP_ENGINES:
        return 'print' if eng.get('transport') == 'print' else 'acp'
    if harness in ACP_OPTIN_ENGINES:
        return 'acp' if eng.get('transport') == 'acp' else 'print'
    return 'print'


def _start_acp(pdir: Path, ad: Adapter, manifest: dict, run: dict, prompt: str, *, user_text=None, sender=None, ref=None) -> dict:
    """Hands the turn to the runner (live ACP session). The record exists before; the runner owns it from
    then on. A runner that is not running = the turn fails honestly, it is never retried in another way."""
    rc = runner_client()
    run.update(transport='acp', argv=None)
    save_run(pdir, run)
    body = {'run_path': str(run_path(pdir, run['id'])), 'project_dir': str(Path(pdir).resolve()), 'thread': run['thread'],
            'harness': ad.id, 'cwd': run['cwd'], 'session_id': run.get('session_id') if run.get('resumed') else None,
            'prompt': prompt, 'permission': run['permission'], 'model': run.get('model'), 'effort': run.get('effort'),
            'env': None if run.get('claude_binding') else ad.env(),
            'engine_binary': ad.binary() if hasattr(ad, 'binary') else None, 'ref': ref, 'from': sender or 'coordinator'}
    if run.get('claude_binding'):
        body.pop('env')
        body.pop('engine_binary')
    if user_text:
        body['user_text'] = user_text
    try:
        out = rc.request('POST', '/turns', body, root=Path(pdir).resolve().parent.parent)
    except rc.RunnerError as e:
        if e.status == 409 and e.error == 'thread_busy':
            run.update(state='canceled', ended_at=now_iso(), error={'category': 'invalid_request', 'message': 'thread busy'})
            save_run(pdir, run)
            raise HarnessError('busy', 'this thread already has a turn in progress') from None
        if str(e.error).startswith('claude_account.'):
            CA = account_module()
            run.update(state='blocked_auth', ended_at=now_iso(), error=CA.blocked_error(CA.AccountError(e.error)))
            save_run(pdir, run)
            return run
        run.update(state='harness_unavailable', ended_at=now_iso(),
                   error={'category': 'harness_unavailable', 'message': 'runner: %s' % e.error})
        save_run(pdir, run)
        return run
    if out.get('duplicate'):
        run.update(state='canceled', ended_at=now_iso(), error={'category': 'invalid_request', 'message': 'duplicate of ' + str(out.get('run_id'))})
        save_run(pdir, run)
        return load_run(pdir, out['run_id']) or run
    return load_run(pdir, run['id']) or run


def start(pdir: Path, ad: Adapter, manifest: dict, *, thread: str, bot: str, prompt: str, cwd: str, permission: str,
          session_id: str | None = None, model: str | None = None, mandate: str | None = None, wrapper=None,
          effort: str | None = None, git: str = 'none', transport: str = 'print', user_text: str | None = None,
          sender: str | None = None, ref: str | None = None, on_exit=None) -> dict:
    """Start one turn, detached. The run record (state 'starting', session id when the tool lets us
    choose it) is written BEFORE the process exists: a crash between the two is reconciled as
    'unknown' by poll() and never relaunched. Returns the run record.
    transport 'acp': the turn goes to the runner's live session for this thread (scripts/pt_runner_client.py)."""
    if ad.kind != 'external':
        raise HarnessError('invalid_request', 'Hermes Native runs through its own native path')
    if permission not in PERMISSION_LEVELS:
        raise HarnessError('invalid_request', 'invalid permission level')
    if not cwd or not Path(cwd).is_dir():
        raise HarnessError('invalid_request', 'working folder missing')
    # Before anything is written (no run record, no process, no session): an engine that may run only on
    # the account chosen in Hermes is refused when that account cannot be given to it. Print or acp, new or
    # resumed: the same rule.
    binding = check_account(ad.id, pdir, thread)
    if binding and (transport != 'acp' or ad.options.get('auth_mode') == 'api'):
        raise AccountRefused(account_module().AccountError('claude_account.unsupported'))
    resume = bool(session_id)
    if transport == 'acp':
        rid = 'r-' + uuid.uuid4().hex[:12]
        run = {'id': rid, 'contract': CONTRACT, 'thread': thread, 'bot': bot, 'harness': ad.id, 'transport': 'acp',
               'harness_version': ((manifest or {}).get('detected') or {}).get('version'),
               'session_id': session_id if resume else None, 'resumed': resume, 'cwd': str(cwd), 'permission': permission,
               'mandate': mandate, 'ref': ref, 'git': git, 'model': model if model and MODEL_RE.match(model) else None,
               'effort': effort if effort and EFFORT_RE.match(effort) else None,
               'state': 'starting', 'started_at': now_iso(), 'pid': None, 'last_event_seq': 0, 'result': None, 'error': None}
        if binding:
            run['claude_binding'] = binding
        save_run(pdir, run)
        return _start_acp(pdir, ad, manifest, run, prompt, user_text=user_text, sender=sender, ref=ref)
    sid = session_id or str(uuid.uuid4())
    kw = {'effort': effort} if effort and EFFORT_RE.match(effort) else {}
    if git == 'local' and getattr(ad, 'GIT_AWARE', False):
        kw['git'] = 'local'
    argv = ad.command(manifest, session_id=sid, resume=resume, permission=permission, model=model, **kw)
    rid = 'r-' + uuid.uuid4().hex[:12]
    d = runs_dir(pdir)
    run = {'id': rid, 'contract': CONTRACT, 'thread': thread, 'bot': bot, 'harness': ad.id,
           'harness_version': ((manifest or {}).get('detected') or {}).get('version'),
           'session_id': sid if (resume or (manifest.get('capabilities') or {}).get('session.preassign_id')) else None,
           'resumed': resume, 'cwd': str(cwd), 'permission': permission, 'mandate': mandate, 'ref': ref, 'git': kw.get('git', 'none'),
           'model': model if model and MODEL_RE.match(model) else None, 'effort': kw.get('effort'),
           'state': 'starting', 'started_at': now_iso(), 'pid': None, 'last_event_seq': 0, 'out_offset': 0,
           'result': None, 'error': None, 'argv': argv}
    if isinstance(on_exit, list) and on_exit and all(isinstance(x, str) for x in on_exit):
        run['on_exit'] = on_exit                         # the supervisor's own pass for this project (never shown)
    if isinstance(user_text, str) and user_text.strip():
        run['user_text'] = redact(user_text, TEXT_MAX)
    if isinstance(sender, str) and sender.strip():
        run['sender'] = sender.strip()[:32]
    save_run(pdir, run)
    pfile = d / ('%s.prompt' % rid)
    fd = os.open(str(pfile), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        f.write(ad.stdin_payload(prompt))
    wrapper = wrapper or [sys.executable, str(Path(__file__).resolve()), 'exec']
    try:
        p = subprocess.Popen(wrapper + [str(run_path(pdir, rid))], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, env=ad.env(), cwd=str(cwd), start_new_session=True)
    except OSError as e:
        run.update(state='failed', error={'category': 'harness_crash', 'message': redact(str(e), 300)}, ended_at=now_iso())
        save_run(pdir, run)
        return run
    run['wrapper_pid'] = p.pid
    save_run(pdir, run)
    return run


def exec_run(path: str) -> int:
    """Detached wrapper: runs the stored argv with the prompt on stdin, records pid and exit code."""
    rpath = Path(path)
    run = json.loads(rpath.read_text(encoding='utf-8'))
    d = rpath.parent
    rid = run['id']
    with open(d / ('%s.prompt' % rid), 'rb') as stdin, open(d / ('%s.out' % rid), 'ab') as out, open(d / ('%s.err' % rid), 'ab') as err:
        try:
            p = subprocess.Popen(run['argv'], stdin=stdin, stdout=out, stderr=err, cwd=run['cwd'])
        except OSError as e:
            (d / ('%s.exit' % rid)).write_text(json.dumps({'code': 127, 'error': str(e)[:300]}))
            return 127
        (d / ('%s.pid' % rid)).write_text(str(p.pid))   # own file: never races with poll() rewriting the record

        def forward(signum, _frame):
            try:
                p.send_signal(signum)
            except OSError:
                pass
        for s in (signal.SIGINT, signal.SIGTERM):
            signal.signal(s, forward)
        code = p.wait()
    (d / ('%s.exit' % rid)).write_text(json.dumps({'code': code, 'at': now_iso()}))
    try:
        os.unlink(d / ('%s.prompt' % rid))
    except OSError:
        pass
    _fire_on_exit(run)
    return code


def _fire_on_exit(run: dict) -> None:
    """The turn is over: start the supervisor's pass for this project NOW (settle the run, report to the
    coordinator) instead of leaving it to the next cron pass, minutes later. Detached and best effort:
    the cron pass stays the safety net, and the pass's lease keeps two passes from overlapping."""
    cmd = run.get('on_exit')
    if not (isinstance(cmd, list) and cmd and all(isinstance(x, str) for x in cmd)):
        return
    try:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError:
        pass


def live_state(run: dict, has_pid: bool, has_exit: bool) -> str | None:
    """What a reader may show between two supervisor passes, from the wrapper's own files: the record
    says 'starting' until a pass reads the pid, and an ended process is only settled by the next pass.
    Never written back (the supervisor stays the only writer of the record)."""
    st = run.get('state')
    if st in TERMINAL:
        return st
    if has_exit:
        return 'finishing'
    if st == 'starting' and has_pid:
        return 'running'
    return st


def _alive(pid) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:   # a zombie child of this very process counts as gone
        with open('/proc/%d/stat' % pid) as f:
            return f.read().split(')')[-1].split()[0] != 'Z'
    except OSError:
        return True


def poll(pdir: Path, rid: str, ad: Adapter) -> dict | None:
    """Read new output, append normalized events, settle the state when the process is gone."""
    run = load_run(pdir, rid)
    if not run or run.get('state') in TERMINAL:
        return run
    d = runs_dir(pdir)
    if run.get('transport') == 'acp':
        return _poll_acp(pdir, run)
    if (d / ('%s.cancel' % rid)).exists() and not run.get('cancel_requested'):
        cancel(pdir, rid)                                 # asked from the Desktop (backend wrote the marker)
        run = load_run(pdir, rid) or run
    if not run.get('pid'):
        try:
            run['pid'] = int((d / ('%s.pid' % rid)).read_text().strip())
            if run.get('state') == 'starting':
                run['state'] = 'running'
        except (OSError, ValueError):
            pass
    outp = d / ('%s.out' % rid)
    events = []
    try:
        with open(outp, 'rb') as f:
            f.seek(int(run.get('out_offset') or 0))
            chunk = f.read(OUT_MAX)
        last_nl = chunk.rfind(b'\n')
        if last_nl >= 0:
            run['out_offset'] = int(run.get('out_offset') or 0) + last_nl + 1
            for raw in chunk[:last_nl].splitlines():
                try:
                    line = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(line, dict):
                    events += ad.normalize(line)
    except OSError:
        pass
    for kind, data in events:
        if kind == 'session.started' and data.get('session_id') and not run.get('session_id'):
            run['session_id'] = data['session_id']
        elif kind == 'session.started' and data.get('session_id') and data['session_id'] != run.get('session_id'):
            run['session_note'] = 'tool reported another session id'
        if kind == 'session.started':
            # Codex thread.started supplies an id but no model. Retain the explicit CLI selection.
            run['model'] = data.get('model') or run.get('model')
            if run.get('state') == 'starting':
                run['state'] = 'running'
        elif kind == 'retry':
            run['last_retry'] = data.get('category')
        elif kind == 'usage':
            run['usage'] = data
        elif kind == 'message' and data.get('delta'):
            # Streamed fragments of one answer step: appended; a new step starts a new answer. A final
            # event that repeats the whole text replaces the fragments instead of doubling them.
            text, prev = data.get('text') or '', run.get('last_message') or ''
            if run.get('last_message_step') != data.get('step'):
                prev = ''
            run['last_message'] = text if (prev and text.startswith(prev)) else prev + text
            run['last_message_step'] = data.get('step')
        elif kind == 'message':
            run['last_message'] = data.get('text') or ''
        elif kind == 'error':
            run['last_error'] = data.get('message') or ''
        elif kind == 'turn.completed':
            data = dict(data)
            if not data.get('result') and not data.get('is_error') and run.get('last_message'):
                data['result'] = run['last_message']          # engines whose final text is the last agent message
            run['result'] = data
            if data.get('session_id') and not run.get('session_id'):
                run['session_id'] = data['session_id']
        elif kind == 'approval.denied':
            run['denials'] = int(run.get('denials') or 0) + 1
            tool = str(data.get('tool') or '')[:120]
            if tool and tool not in (run.get('denied_tools') or []):
                run['denied_tools'] = ((run.get('denied_tools') or []) + [tool])[:10]
    _append_events(pdir, run, events)
    exitf = d / ('%s.exit' % rid)
    ended = None
    if exitf.exists():
        try:
            ended = json.loads(exitf.read_text())
        except ValueError:
            ended = {'code': None}
    elif not _alive(run.get('pid')) and not _alive(run.get('wrapper_pid')):
        if run.get('state') in ('starting', 'running') and time.time() - _epoch(run.get('started_at')) > 5:
            run.update(state='unknown', ended_at=now_iso(),
                       error={'category': 'harness_crash', 'message': 'process gone without an exit record (not relaunched)'})
        save_run(pdir, run)
        return run
    if ended is not None:
        run['exit_code'] = ended.get('code')
        try:
            errtext = (d / ('%s.err' % rid)).read_text(encoding='utf-8', errors='replace')
            run['stderr_tail'] = redact(errtext[-1500:], 1500)
            if len(errtext) > 1500:
                run['stderr_head'] = redact(errtext[:800], 800)   # start-up warnings (e.g. a mode the tool could not apply)
        except OSError:
            pass
        state, cat = ad.final_state(run)
        run['state'], run['ended_at'] = state, now_iso()
        if cat:
            msg = (run.get('result') or {}).get('result') or run.get('stderr_tail') or ''
            run['error'] = {'category': cat, 'message': redact(msg, 600)}
    save_run(pdir, run)
    return run


def live_events(pdir: Path, run: dict, ad: Adapter | None = None) -> tuple[list[dict], str | None]:
    """Read-only snapshot of a run's events and derived state, including un-polled lines in `.out`
    for active print-mode turns. Never modifies `run.json` or `.events.jsonl`."""
    d = runs_dir(pdir)
    rid = run['id']
    events = []
    last_seq = int(run.get('last_event_seq') or 0)
    evp = d / ('%s.events.jsonl' % rid)
    if evp.exists():
        try:
            for line in evp.read_text(encoding='utf-8', errors='replace').splitlines():
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict):
                    events.append(e)
                    last_seq = max(last_seq, int(e.get('seq') or 0))
        except OSError:
            pass
    st = live_state(run, (d / ('%s.pid' % rid)).exists(), (d / ('%s.exit' % rid)).exists())
    if run.get('transport') != 'acp' and run.get('state') not in TERMINAL:
        if ad is None:
            try:
                ad = adapter(run.get('harness'), {})
            except HarnessError:
                ad = None
        outp = d / ('%s.out' % rid)
        if ad is not None and outp.exists():
            try:
                with open(outp, 'rb') as f:
                    f.seek(int(run.get('out_offset') or 0))
                    chunk = f.read(OUT_MAX)
                last_nl = chunk.rfind(b'\n')
                if last_nl >= 0:
                    at = run.get('updated_at') or now_iso()
                    for raw in chunk[:last_nl].splitlines():
                        try:
                            line = json.loads(raw)
                        except ValueError:
                            continue
                        if isinstance(line, dict):
                            for kind, data in ad.normalize(line):
                                last_seq += 1
                                events.append({'seq': last_seq, 'at': at, 'kind': kind, 'data': data, 'live': True})
            except OSError:
                pass
    return events[-EVENTS_MAX:], st


ACP_STALE_S = 120.0


def _poll_acp(pdir: Path, run: dict) -> dict:
    """Read-only: the runner writes this record. If the runner is gone and the record has not moved for
    ACP_STALE_S, the turn is settled 'unknown' (never relaunched); a restarted runner does the same."""
    d = runs_dir(pdir)
    if (d / ('%s.cancel' % run['id'])).exists() and not run.get('cancel_requested'):
        cancel(pdir, run['id'])
        run = load_run(pdir, run['id']) or run
    if time.time() - _epoch(run.get('updated_at')) > ACP_STALE_S and runner_client().health(Path(pdir).resolve().parent.parent) is None:
        run.update(state='unknown', ended_at=now_iso(),
                   error={'category': 'harness_crash', 'message': 'the runner stopped during this turn (not relaunched)'})
        save_run(pdir, run)
    return run


def cancel(pdir: Path, rid: str) -> str:
    """SIGINT (Claude Code ends the turn cleanly). 'requested' until the process is gone.
    An ACP turn is cancelled by the runner (session/cancel), which keeps the session."""
    run = load_run(pdir, rid)
    if not run:
        return 'unknown_run'
    if run.get('state') in TERMINAL:
        return 'already_ended'
    if run.get('transport') == 'acp':
        rc = runner_client()
        try:
            rc.request('POST', '/cancel', {'project_dir': str(Path(pdir).resolve()), 'run_id': rid},
                       root=Path(pdir).resolve().parent.parent)
            return 'requested'
        except rc.RunnerError as e:
            return 'not_running' if e.status == 404 else 'runner_unavailable'
    run['cancel_requested'] = now_iso()
    save_run(pdir, run)
    for pid in (run.get('pid'), run.get('wrapper_pid')):
        if _alive(pid):
            try:
                os.kill(pid, signal.SIGINT)
                return 'requested'
            except OSError:
                pass
    return 'requested'


def public_run(run: dict, events: list | None = None) -> dict:
    """What the Desktop may show of a run: state, provider session id, result or error, usage. Never argv/env."""
    keys = ('id', 'thread', 'bot', 'harness', 'harness_version', 'session_id', 'resumed', 'permission', 'state', 'model',
            'started_at', 'ended_at', 'updated_at', 'usage', 'denials', 'denied_tools', 'error', 'cancel_requested', 'exit_code',
            'transport', 'mode', 'steering', 'progress', 'question', 'submitted', 'last_event_seq', 'user_text', 'sender')
    out = {k: run.get(k) for k in keys if run.get(k) is not None}
    res = run.get('result') or {}
    if res.get('result'):
        out['result'] = redact(res['result'], TEXT_MAX)
    out['cancelable'] = run.get('state') in ('queued', 'starting', 'running', 'waiting_approval') and not run.get('cancel_requested')
    if events is not None:
        out['events'] = events[-40:]
    return out


def permission_note(run: dict, fr=True) -> str:
    """What blocked an external turn, and which project setting decides it (never a bypass)."""
    tools = ' '.join(run.get('denied_tools') or [])
    git = 'git' in tools.lower()
    remote = any(w in tools for w in ('git push', 'git remote', 'gh '))
    if remote:
        return ('permission : push/PR/fusion refusés au moteur ; à faire par toi ou le coordinateur après accord'
                if fr else 'permission: push/PR/merge are refused to the engine; done by you or the coordinator after approval')
    if run.get('harness') == 'antigravity' and run.get('permission') != 'full':
        # agy headless: a shell command it cannot run inside its sandbox needs the "command" permission,
        # which nobody can grant during an unattended turn (it is auto-denied, the turn stops).
        return ('permission : Antigravity refuse en mode %s les commandes shell hors de son bac à sable ; il faut soit '
                'Permission « full » pour ce projet, soit des règles d’autorisation pour ces commandes (décision à prendre)'
                if fr else 'permission: in %s mode Antigravity denies shell commands outside its sandbox; this project needs '
                'either Permission "full" or allow rules for those commands (a decision to make)') % (run.get('permission') or '?')
    if git and run.get('permission') == 'read-only':
        return ('permission : le projet est en lecture seule ; passer « Permission » à « workspace-write » dans les réglages du projet'
                if fr else 'permission: the project is read-only; set Permission to workspace-write in the project settings')
    if git and run.get('git') != 'local':
        return ('permission : git local désactivé pour ce projet (Réglages du projet ▸ Git local)'
                if fr else 'permission: local git is off for this project (Project settings ▸ Local git)')
    return ('permission : actions refusées par le moteur (%s) ; vérifier le dossier de travail du projet et sa permission'
            if fr else 'permission: actions denied by the engine (%s); check the project working folder and permission') % (tools or '?')


def empty_reason(run: dict, fr=True) -> str:
    """A completed turn with no answer text: say so, with what the run shows (never a bare 'done')."""
    bits = []
    u = run.get('usage') or {}
    if u.get('output_tokens') is not None:
        bits.append(('%s jetons produits' if fr else '%s tokens produced') % u['output_tokens'])
    tail = ' '.join((run.get('stderr_tail') or '').split())
    if tail:
        bits.append(('sortie d’erreur du moteur : « %s »' if fr else 'engine stderr: "%s"') % redact(tail, 300))
    head = ('Terminé sans texte de résultat : le moteur n’a renvoyé aucune réponse' if fr
            else 'Finished without a result text: the engine returned no answer')
    return head + (' (' + ' ; '.join(bits) + ')' if bits else '') + '.'


def result_text(run: dict, lang='fr') -> str:
    """Text of the report for the coordinator: the tool's own result, or an honest failure line."""
    fr = lang == 'fr'
    st = run.get('state')
    res = (run.get('result') or {}).get('result') or ''
    sub = run.get('submitted') if isinstance(run.get('submitted'), dict) else None
    if sub and sub.get('summary'):
        # Structured deliverable handed in through the project-threads MCP tool submit_result.
        lines = [sub['summary']]
        for key, fr_l, en_l in (('files_changed', 'Fichiers modifiés', 'Files changed'), ('tests_run', 'Tests lancés', 'Tests run'),
                                ('risks', 'Risques', 'Risks'), ('open_questions', 'Questions ouvertes', 'Open questions')):
            items = [x for x in (sub.get(key) or []) if isinstance(x, str)]
            if items:
                lines.append('%s : %s' % (fr_l, ', '.join(items[:30])) if fr else '%s: %s' % (en_l, ', '.join(items[:30])))
        res = '\n'.join(lines)
    if st == 'completed' and run.get('question') and '```hermes-status' not in res:
        # ask_coordinator: the thread waits for the coordinator's answer (it arrives as its next message).
        res = (res + '\n\n' if res else '') + '```hermes-status\n' + json.dumps({'state': 'waiting', 'note': run['question']}, ensure_ascii=False) + '\n```'
    if st == 'completed':
        tail = ''
        if run.get('denials'):
            tools = ', '.join(run.get('denied_tools') or [])
            tail = ('\n\n(%d action(s) refusée(s) par les permissions du moteur%s.)' if fr else '\n\n(%d action(s) denied by the engine permissions%s.)') % (
                run['denials'], (' : ' + tools) if (tools and fr) else (': ' + tools) if tools else '')
            note = permission_note(run, fr)
            vcs = any(re.search(r'\b(git|gh)\b', x) for x in (run.get('denied_tools') or []))
            if vcs and '```hermes-status' not in res:
                # Never a silent refusal: a refused git/PR action is reported as blocked, with the setting.
                tail += '\n\n```hermes-status\n' + json.dumps({'state': 'blocked', 'note': note}, ensure_ascii=False) + '\n```'
            elif not vcs:
                tail += '\n' + note
        deg = run.get('mode_degraded') if isinstance(run.get('mode_degraded'), dict) else None
        if deg:
            tail += ('\n\n(Mode demandé « %s » non appliqué par le moteur sur cette machine : « %s »)' if fr
                     else '\n\n(Requested mode "%s" not applied by the engine on this machine: "%s")') % (deg.get('requested') or '?', deg.get('detail') or '')
        return (res or empty_reason(run, fr)) + tail
    err = run.get('error') or {}
    deg = run.get('mode_degraded') if isinstance(run.get('mode_degraded'), dict) else None
    if err.get('category') == 'sandbox' and deg:
        tools = ', '.join(run.get('denied_tools') or []) or '?'
        if fr:
            note = ('le moteur n’a pas pu appliquer le mode demandé (%s) sur cette machine et est retombé dans son mode par défaut, '
                    'qui refuse les commandes en tour sans surveillance. Changer le modèle ou le plafond n’y fait rien : '
                    'il faut que la machine autorise le bac à sable du moteur (décision de la personne). Message du moteur : « %s »') % (deg.get('requested') or '?', deg.get('detail') or '')
            line = '%s (bloqué, sandbox) : %d action(s) refusée(s) (%s), arrêt sans réponse ; rien d’autre n’a été fait. ' % (
                run.get('harness') or '', int(run.get('denials') or 0) or 1, tools)
        else:
            note = ('the engine could not apply the requested mode (%s) on this machine and fell back to its default mode, which '
                    'denies commands in an unattended turn. Changing the model or the ceiling does not help: the machine must allow '
                    'the engine sandbox (the person decides). Engine message: "%s"') % (deg.get('requested') or '?', deg.get('detail') or '')
            line = '%s (blocked, sandbox): %d action(s) denied (%s), stopped without an answer; nothing else was done. ' % (
                run.get('harness') or '', int(run.get('denials') or 0) or 1, tools)
        return line + note + '\n\n```hermes-status\n' + json.dumps({'state': 'blocked', 'note': note[:400]}, ensure_ascii=False) + '\n```'
    if err.get('category') == 'permission_denied':
        tools = ', '.join(run.get('denied_tools') or []) or '?'
        n = int(run.get('denials') or 0) or 1
        if fr:
            line = ('%s (bloqué, permission_denied) : le moteur a refusé %d action(s) qu’un tour sans surveillance ne peut pas '
                    'approuver (%s) et s’est arrêté sans réponse ; rien d’autre n’a été fait. ') % (run.get('harness') or '', n, tools)
        else:
            line = ('%s (blocked, permission_denied): the engine denied %d action(s) that an unattended turn cannot approve '
                    '(%s) and stopped without an answer; nothing else was done. ') % (run.get('harness') or '', n, tools)
        return line + permission_note(run, fr) + '\n\n```hermes-status\n' + json.dumps(
            {'state': 'blocked', 'note': permission_note(run, fr)}, ensure_ascii=False) + '\n```'
    label = {'blocked_auth': 'connexion requise' if fr else 'sign-in required',
             'blocked_quota': "limite d'usage atteinte" if fr else 'usage limit reached',
             'canceled': 'arrêté' if fr else 'stopped', 'interrupted': 'interrompu' if fr else 'interrupted',
             'unknown': 'état inconnu' if fr else 'unknown state', 'harness_unavailable': 'moteur indisponible' if fr else 'engine unavailable'
             }.get(st, 'échec' if fr else 'failed')
    msg = err.get('message') or res
    return '%s (%s%s)%s' % (run.get('harness') or '', label, ', ' + err['category'] if err.get('category') else '', (' : ' if fr else ': ') + msg if msg else '')


# ---------------------------------------------------------------------------------------------------
# CLI: probe / resolve / exec (wrapper) / cancel
# ---------------------------------------------------------------------------------------------------

def _data_root() -> Path:
    env = os.environ.get('HERMES_PROJECTS_HOME', '').strip()
    return Path(env) if env and Path(env).is_absolute() else Path.home() / 'hermes-projects'


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog='pt_harness', description='Project Threads harnesses (probe, resolve, cancel).')
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('probe', help='detect, check sign-in and capabilities of the enabled engines (writes harnesses.status.json)')
    r = sub.add_parser('resolve', help='which engine would run a thread')
    r.add_argument('--project', required=True)
    r.add_argument('--bot', required=True)
    r.add_argument('--harness')
    e = sub.add_parser('exec')
    e.add_argument('run')
    c = sub.add_parser('cancel')
    c.add_argument('--project', required=True)
    c.add_argument('run')
    a = ap.parse_args(argv)
    if a.cmd == 'exec':
        return exec_run(a.run)
    root = _data_root()
    try:
        conf = json.loads((root / 'settings.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        conf = {}
    if a.cmd == 'probe':
        availability(conf, root, force=True)
        print(json.dumps(public_status(root), indent=1, ensure_ascii=False))
        return 0
    pdir = root / 'projects' / a.project
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', a.project) or not pdir.is_dir():
        print('unknown project', file=sys.stderr)
        return 2
    if a.cmd == 'resolve':
        proj = json.loads((pdir / 'project.json').read_text(encoding='utf-8'))
        print(json.dumps(resolve(conf, proj, a.bot, a.harness, availability(conf, root)), indent=1))
        return 0
    if a.cmd == 'cancel':
        print(cancel(pdir, a.run))
        return 0
    return 2


if __name__ == '__main__':
    sys.exit(main())
