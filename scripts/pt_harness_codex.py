"""OpenAI Codex CLI engine for Project Threads (harness contract: scripts/pt_harness.py).

Run level: `codex exec --json … -` (prompt on stdin), one process per turn. The provider session is the
Codex thread: its id is read from `thread.started` (Codex does not let us choose it in advance) and a
follow-up runs `codex exec … resume <thread_id> -` in that same thread. Official sign-in only
(`codex login` on the machine, ChatGPT plan by default); the plugin reads `codex login status`, never
auth.json.

Folder guard: Codex loads a project's own configuration and MCP servers only for TRUSTED projects;
this adapter never passes --trust. Sandbox chosen before the run (no human can approve a background
turn): read-only → `--sandbox read-only`, workspace-write → `--sandbox workspace-write` (network off by
default). The 'full' level (`--sandbox danger-full-access`: commands outside the sandbox, network on) is
offered ONLY when the person chose it for this engine (settings.json harnesses.engines.codex.permission =
'full', Settings ▸ Engines): a global or project ceiling alone never opens it. The approval bypass flag is
never used (`codex exec` does not ask anyway: what the sandbox refuses fails, nobody is prompted).
"""
from __future__ import annotations

import json
import re
import shutil
import sys

H = sys.modules.get('pt_harness')
if H is None:
    import importlib.util as _ilu
    from pathlib import Path as _P
    _spec = _ilu.spec_from_file_location('pt_harness', _P(__file__).resolve().parent / 'pt_harness.py')
    H = _ilu.module_from_spec(_spec)
    sys.modules['pt_harness'] = H
    _spec.loader.exec_module(H)

THREAD_ID = re.compile(r'^[0-9A-Za-z][0-9A-Za-z-]{7,63}$')


def parse_codex_catalog(data) -> list:
    """Models from Codex's JSON catalog, whatever the exact envelope ({models:[…]} or […]) and key case."""
    items = data.get('models') if isinstance(data, dict) else data
    out = []
    for m in (items if isinstance(items, list) else [])[:200]:
        if not isinstance(m, dict) or m.get('hidden') is True or m.get('visibility') in ('hide', 'hidden'):
            continue
        mid = next((m[k] for k in ('slug', 'id', 'model') if isinstance(m.get(k), str) and H.MODEL_RE.match(m[k])), None)
        if not mid:
            continue
        levels = []
        for k in ('supported_reasoning_levels', 'supportedReasoningEfforts', 'supported_reasoning_efforts'):
            for e in (m.get(k) or []) if isinstance(m.get(k), list) else []:
                v = e if isinstance(e, str) else (e.get('effort') or e.get('reasoningEffort')) if isinstance(e, dict) else None
                if isinstance(v, str) and H.EFFORT_RE.match(v) and v not in levels:
                    levels.append(v)
        dflt = next((m[k] for k in ('default_reasoning_level', 'defaultReasoningEffort', 'default_reasoning_effort')
                     if isinstance(m.get(k), str) and H.EFFORT_RE.match(m[k])), None)
        label = next((m[k] for k in ('display_name', 'displayName') if isinstance(m.get(k), str)), mid)
        out.append({'id': mid, 'label': label[:80], 'efforts': levels or None, 'default_effort': dflt,
                    'default': bool(m.get('isDefault') or m.get('is_default'))})
    return out


class Codex(H.Adapter):
    id, label = 'codex', 'Codex'
    BINARY_NAMES = ('codex',)
    INSTALL = ('npm install -g @openai/codex', 'https://github.com/openai/codex')
    LOGIN = 'codex login'
    MIN_VERSION = (0, 30, 0)
    SANDBOX = {'read-only': 'read-only', 'workspace-write': 'workspace-write', 'full': 'danger-full-access'}

    def full_allowed(self) -> bool:
        """'full' only when chosen for THIS engine (Settings ▸ Engines ▸ Codex ▸ Complet)."""
        return self.options.get('permission') == 'full'
    FLAGS = ('--json', '--sandbox', '--skip-git-repo-check', '--model', '--output-schema', '--cd', '--ignore-rules', '--config')
    AUTH_TEXT = re.compile(r'not logged in|unauthori[sz]ed|\b401\b|please (?:run )?.?codex login|login required|token (?:has )?expired', re.I)

    @property
    def auth_mode(self):
        return self.options.get('auth_mode', 'subscription')

    def env(self):
        extra = list(self.options.get('env_pass') or []) + ['CODEX_HOME']   # where Codex keeps its own sign-in
        if self.auth_mode == 'api':
            extra.append('CODEX_API_KEY')
        env = self.with_bin_path(H.child_env(extra, self.base_env))
        if self.auth_mode == 'subscription':
            for k in ('OPENAI_API_KEY', 'CODEX_API_KEY'):
                env.pop(k, None)
        return env

    def detect(self):
        b = self.binary()
        if not b:
            return self.not_found()
        code, out, err = H._run([b, '--version'], self.env(), 15)
        m = H.VERSION_RE.search(out + err)
        if code != 0 or not m:
            return {'installed': False, 'binary': b, 'version': None, 'error': H.redact(err or out, 300)}
        return {'installed': True, 'binary': b, 'version': m.group(1)}

    def auth_status(self):
        b = self.binary()
        if not b:
            return {'state': 'unknown', 'method': None, 'detail': 'not installed'}
        code, out, err = H._run([b, 'login', 'status'], self.env(), 20)
        text = (out + '\n' + err).strip()
        res = {'mode': self.auth_mode, 'login': 'codex login'}
        if code is None:
            return {**res, 'state': 'unknown', 'method': None, 'detail': H.redact(err, 300)}
        low = text.lower()
        if code != 0 or 'not logged in' in low:
            return {**res, 'state': 'missing', 'method': 'none', 'detail': 'run `codex login` on this machine'}
        method = 'chatgpt' if 'chatgpt' in low else 'api_key' if 'api key' in low or 'api_key' in low else 'unknown'
        res['method'] = method
        if self.auth_mode == 'subscription' and method != 'chatgpt':
            return {**res, 'state': 'blocked', 'reason': 'not_subscription',
                    'detail': 'Codex would bill the API (%s): sign in with `codex login` (ChatGPT) or set auth_mode "api"' % method}
        if self.auth_mode == 'api' and method != 'api_key':
            return {**res, 'state': 'blocked', 'reason': 'not_api', 'detail': 'auth_mode "api" needs an API key sign-in'}
        return {**res, 'state': 'ok'}

    def help_flags(self):
        b = self.binary()
        if not b:
            return set(), False
        code, out, err = H._run([b, 'exec', '--help'], self.env(), 15)
        text = out + err
        flags = {f for f in self.FLAGS if re.search(r'(?<![\w-])' + re.escape(f) + r'(?![\w-])', text)}
        if re.search(r'(?<![\w-])-C(?![\w-])', text):
            flags.add('--cd')
        return flags, bool(re.search(r'^\s*resume\b', text, re.M))

    def probe(self, detect=None):
        detect = detect or self.detect()
        flags, resume = self.help_flags() if detect.get('installed') else (set(), False)
        v = H.version_tuple(detect.get('version'))
        ok = bool(v and v >= self.MIN_VERSION and {'--json', '--sandbox'} <= flags)
        caps = {
            'run.headless': ok, 'events.stream': ok, 'session.preassign_id': False, 'session.resume': ok and resume,
            'session.fork': False, 'turn.cancel': 'signal' if ok else 'none',   # SIGINT in exec: behaviour not documented
            'turn.steer': False, 'result.schema': '--output-schema' in flags, 'approvals.delegated': False,
            'approvals.denials_reported': False,
            'permission.levels': (['read-only', 'workspace-write'] + (['full'] if self.full_allowed() else [])) if ok else [],
            # workspace-write sandbox: network off by default ; with 'full' chosen for Codex the sandbox is off,
            # so a project that requires "no network" is told this engine cannot enforce it.
            'network.restrict': ('none' if self.full_allowed() else 'full') if ok else 'unknown',
            'model.local': False, 'models.list': False, 'models.select': '--model' in flags,
            'usage.cost': False, 'usage.quota': False, 'worktree.native': False,
            'guard.project_config': ok,                       # project config only for trusted projects; never --trust
        }
        if not ok:
            caps['unsupported'] = 'Codex %s: needs >= %s with `exec --json --sandbox`' % (detect.get('version'), '.'.join(map(str, self.MIN_VERSION)))
        m = self.manifest(detect, None, caps)
        m['flags'] = sorted(flags) + (['resume'] if resume else [])
        return m

    def list_models(self):
        """Codex's own catalog: `codex debug models` prints it as JSON (id, display name, the reasoning
        levels each model supports and its default). Read as given, nothing kept in the plugin."""
        out = {'source': 'none', 'command': 'codex debug models', 'models': [], 'efforts': None, 'effort_flag': True}
        b = self.binary()
        if not b:
            return out
        code, txt, err = H._run([b, 'debug', 'models'], self.env(), 20)
        if code != 0:
            out['error'] = H.redact((err or txt or 'exit %s' % code).strip(), 200)
            return out
        try:
            data = json.loads(txt)
        except ValueError:
            out['error'] = 'unreadable catalog'
            return out
        out['models'] = parse_codex_catalog(data)
        out['source'] = 'cli' if out['models'] else 'none'
        return out

    def command(self, manifest, *, session_id, resume, permission, model=None, effort=None, **_):
        caps = (manifest or {}).get('capabilities') or {}
        b = ((manifest or {}).get('detected') or {}).get('binary') or self.binary()
        if not caps.get('run.headless'):
            raise H.HarnessError('harness_unavailable', caps.get('unsupported') or 'Codex cannot run headless here')
        if permission not in self.SANDBOX or (permission == 'full' and not self.full_allowed()):
            raise H.HarnessError('invalid_request', 'Codex runs at full only when Full is chosen for Codex in Settings ▸ Engines')
        argv = [b, 'exec', '--json', '--sandbox', self.SANDBOX[permission], '--skip-git-repo-check']
        m = model or self.options.get('model')
        if m and H.MODEL_RE.match(m):
            argv += ['--model', m]
        if effort and H.EFFORT_RE.match(effort):
            argv += ['--config', 'model_reasoning_effort="%s"' % effort]    # TOML string, documented config key
        if resume:
            if not caps.get('session.resume') or not THREAD_ID.match(str(session_id or '')):
                raise H.HarnessError('invalid_request', 'cannot resume this Codex thread')
            argv += ['resume', session_id]
        argv.append('-')                                      # prompt on stdin
        return argv

    @staticmethod
    def normalize(line: dict):
        t = line.get('type')
        out = []
        if t == 'thread.started':
            out.append(('session.started', {'session_id': line.get('thread_id'), 'model': None}))
        elif t in ('item.started', 'item.completed'):
            item = line.get('item') or {}
            it = item.get('type')
            if t == 'item.completed' and it == 'agent_message':
                out.append(('message', {'text': H.redact(item.get('text') or '', H.TEXT_MAX)}))
            elif it in ('command_execution', 'file_change', 'mcp_tool_call', 'web_search'):
                tool = it if it != 'command_execution' else 'command'
                if t == 'item.started':
                    out.append(('tool.started', {'tool': tool, 'id': str(item.get('id') or '')[:80]}))
                else:
                    out.append(('tool.completed', {'id': str(item.get('id') or '')[:80], 'error': item.get('status') == 'failed'}))
            elif t == 'item.completed' and it == 'error':
                out.append(('error', {'message': H.redact(item.get('message') or '', 600)}))
        elif t == 'turn.completed':
            u = line.get('usage') or {}
            out.append(('usage', {'input_tokens': u.get('input_tokens'), 'output_tokens': u.get('output_tokens')}))
            out.append(('turn.completed', {'subtype': 'success', 'is_error': False, 'result': ''}))
        elif t == 'turn.failed':
            err = line.get('error') or {}
            out.append(('turn.completed', {'subtype': 'error', 'is_error': True, 'result': H.redact(err.get('message') or '', H.TEXT_MAX)}))
        elif t == 'error':
            out.append(('error', {'message': H.redact(line.get('message') or '', 600)}))
        return out

    def final_state(self, run):
        done = run.get('result')
        code = run.get('exit_code')
        if run.get('cancel_requested') and (code in (130, 143, -2, -15) or not done or done.get('is_error')):
            return 'canceled', None
        if done and not done.get('is_error') and code in (0, None):
            return 'completed', None
        text = ' '.join(filter(None, [(done or {}).get('result'), run.get('last_error'), run.get('stderr_tail')]))
        # Codex can authenticate successfully and still reject a configured
        # model. Keep that distinct from an expired login or a CLI crash.
        if re.search(r'"(?:code|subreason)"\s*:\s*"(?:model_not_found|model_not_in_accessible_catalog)"', text):
            return 'failed', 'model_not_found'
        if self.AUTH_TEXT.search(text):
            return 'blocked_auth', 'auth'
        if H.LIMIT_TEXT.search(text):
            return 'blocked_quota', 'quota'
        if code in (130, 143, -2, -15):
            return 'interrupted', None
        if done:
            return 'failed', 'unknown'
        return 'failed', 'harness_crash'


H.register(Codex)
