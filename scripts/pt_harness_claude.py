"""Claude Code CLI engine for Project Threads (harness contract: scripts/pt_harness.py).

Run level: `claude -p --output-format stream-json --verbose`, one process per turn, session id chosen
in advance (`--session-id`, documented), follow-ups with `--resume <id>` (same session). Official
sign-in only (`claude auth login` on the machine; `claude auth status` is read, never a token).
"""
from __future__ import annotations

import json
import re
import shutil
import sys
import time

H = sys.modules.get('pt_harness')
if H is None:   # imported directly (tests, tools): load the contract next to this file
    import importlib.util as _ilu
    from pathlib import Path as _P
    _spec = _ilu.spec_from_file_location('pt_harness', _P(__file__).resolve().parent / 'pt_harness.py')
    H = _ilu.module_from_spec(_spec)
    sys.modules['pt_harness'] = H
    _spec.loader.exec_module(H)
Adapter, HarnessError, PERMISSION_LEVELS, MODEL_RE, UUID_RE = H.Adapter, H.HarnessError, H.PERMISSION_LEVELS, H.MODEL_RE, H.UUID_RE
effort_choices = H.effort_choices
VERSION_RE, LIMIT_TEXT, TEXT_MAX = H.VERSION_RE, H.LIMIT_TEXT, H.TEXT_MAX
child_env, redact, version_tuple, _run = H.child_env, H.redact, H.version_tuple, H._run


class ClaudeCode(Adapter):
    """Claude Code CLI (`claude -p`), official auth only.

    Billing: auth_mode 'subscription' (default) runs on the person's claude.ai login (`claude auth
    login`, stored by Claude Code itself) and refuses to start if `claude auth status` reports an API
    key method: no API fee by accident. ANTHROPIC_API_KEY / CLAUDE_CODE_OAUTH_TOKEN are not passed to
    the child (allow-listed environment). auth_mode 'api' uses `--bare` (the documented scripted mode,
    API key from the environment of the service only).

    Folder guard: without --bare, `claude -p` would run the hooks of the folder's .claude/settings.json
    and the servers of its .mcp.json without a trust dialog. In subscription mode (where --bare cannot
    be used: it ignores the claude.ai login) the adapter loads only the person's USER settings
    (`--setting-sources user`) and only the MCP servers given in Project Threads' settings
    (`--strict-mcp-config --mcp-config …`). Permissions: mode from the effective level, never
    bypassPermissions, prompts denied (`--permission-prompts none`) since nobody answers a background run."""
    id, label = 'claude-code', 'Claude Code'
    BINARY_NAMES = ('claude',)
    INSTALL = ('npm install -g @anthropic-ai/claude-code@latest', 'https://docs.anthropic.com/en/docs/claude-code/setup')
    LOGIN = 'claude auth login'
    MIN_VERSION = (2, 0, 0)
    GIT_AWARE = True
    PERMISSION_MODE = {'read-only': 'plan', 'workspace-write': 'acceptEdits', 'full': 'auto'}
    SUBSCRIPTION_METHODS = ('claude.ai', 'oauth_token')
    API_METHODS = ('api_key', 'api_key_helper', 'third_party')
    AUTH_ERRORS = ('authentication_failed', 'oauth_org_not_allowed', 'account_on_hold', 'cloud_credential_error')
    FLAGS = ('--session-id', '--resume', '--fork-session', '--output-format', '--permission-mode', '--permission-prompts',
             '--setting-sources', '--strict-mcp-config', '--mcp-config', '--bare', '--json-schema', '--max-turns',
             '--disable-slash-commands', '--model', '--verbose', '--input-format', '--effort',
             '--allowedTools', '--disallowedTools')

    @property
    def auth_mode(self):
        return self.options.get('auth_mode', 'subscription')

    def env(self):
        extra = list(self.options.get('env_pass') or [])
        if self.auth_mode == 'api':
            extra.append('ANTHROPIC_API_KEY')     # only in API mode, from the service's own environment
        env = self.with_bin_path(child_env(extra, self.base_env))
        if self.auth_mode == 'subscription':
            for k in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_CODE_SIMPLE'):
                env.pop(k, None)
        return env

    def detect(self):
        b = self.binary()
        if not b:
            return self.not_found()
        code, out, err = _run([b, '--version'], self.env(), 15)
        m = VERSION_RE.search(out)
        if code != 0 or not m:
            return {'installed': False, 'binary': b, 'version': None, 'error': redact(err or out, 300)}
        return {'installed': True, 'binary': b, 'version': m.group(1)}

    def auth_status(self):
        b = self.binary()
        if not b:
            return {'state': 'unknown', 'method': None, 'detail': 'not installed'}
        code, out, err = _run([b, 'auth', 'status'], self.env(), 20)
        try:
            data = json.loads(out) if out.strip() else {}
        except ValueError:
            data = {}
        method = data.get('authMethod') if isinstance(data.get('authMethod'), str) else None
        expires = data.get('loginExpiresAt') if isinstance(data.get('loginExpiresAt'), str) else None
        res = {'method': method, 'expires_at': expires, 'mode': self.auth_mode,
               'login': 'claude auth login'}
        if code is None:
            return {**res, 'state': 'unknown', 'detail': redact(err, 300)}
        if code != 0 or method in (None, 'none'):
            return {**res, 'state': 'missing', 'detail': 'run `claude auth login` on this machine'}
        if expires:
            try:
                import calendar
                t = calendar.timegm(time.strptime(expires[:19], '%Y-%m-%dT%H:%M:%S'))
                if t < time.time():
                    return {**res, 'state': 'expired', 'detail': 'run `claude auth login` again'}
            except ValueError:
                pass
        if self.auth_mode == 'subscription' and method not in self.SUBSCRIPTION_METHODS:
            return {**res, 'state': 'blocked', 'reason': 'not_subscription',
                    'detail': 'Claude Code would bill the API (%s): sign in with `claude auth login` or set auth_mode "api"' % method}
        if self.auth_mode == 'api' and method not in self.API_METHODS:
            return {**res, 'state': 'blocked', 'reason': 'not_api', 'detail': 'auth_mode "api" needs ANTHROPIC_API_KEY in the service environment'}
        return {**res, 'state': 'ok'}

    def help_text(self):
        b = self.binary()
        code, out, err = _run([b, '--help'], self.env(), 15) if b else (None, '', '')
        return out + err

    def help_flags(self):
        text = self.help_text()
        return {f for f in self.FLAGS if re.search(r'(?<![\w-])' + re.escape(f) + r'(?![\w-])', text)}

    def list_models(self):
        """Claude Code has no CLI command that lists models (aliases or full names go to --model): the
        CLI's own default, or an id typed by the person. The effort levels are read from `claude --help`
        when it lists them for --effort; they depend on the model, and the CLI refuses one it does not take."""
        text = self.help_text() if self.binary() else ''
        out = {'source': 'none', 'command': None, 'models': [], 'efforts': None, 'effort_flag': False}
        levels = effort_choices(text, '--effort')
        if levels is not None:
            out['effort_flag'] = True
            out['efforts'] = levels or None
        return out

    def probe(self, detect=None):
        detect = detect or self.detect()
        flags = self.help_flags() if detect.get('installed') else set()
        v = version_tuple(detect.get('version'))
        ok = bool(v and v >= self.MIN_VERSION and {'--output-format', '--permission-mode'} <= flags)
        guard = ('--bare' in flags) if self.auth_mode == 'api' else {'--setting-sources', '--strict-mcp-config', '--mcp-config'} <= flags
        caps = {
            'run.headless': ok and guard, 'events.stream': ok, 'session.preassign_id': '--session-id' in flags,
            'session.resume': '--resume' in flags, 'session.fork': '--fork-session' in flags,
            'turn.cancel': 'graceful' if ok else 'none',      # SIGINT ends the turn cleanly (documented)
            'turn.steer': False,                              # run level: one process per turn
            'result.schema': '--json-schema' in flags,
            'approvals.delegated': False,                     # needs the session level (--permission-prompt-tool / SDK)
            'approvals.denials_reported': ok,                 # permission_denied events + result.permission_denials
            'permission.levels': [lv for lv in PERMISSION_LEVELS if ok],
            'network.restrict': 'partial', 'model.local': False, 'models.list': False, 'models.select': '--model' in flags, 'effort.select': '--effort' in flags,
            'usage.cost': ok, 'usage.quota': False, 'worktree.native': False, 'guard.project_config': guard,
            'permission.prompts_none': '--permission-prompts' in flags,
        }
        if not ok:
            caps['unsupported'] = 'Claude Code %s: needs >= %s with --output-format and --permission-mode' % (
                detect.get('version'), '.'.join(map(str, self.MIN_VERSION)))
        elif not guard:
            caps['unsupported'] = 'this Claude Code cannot keep the folder hooks/MCP out (%s)' % (
                '--bare' if self.auth_mode == 'api' else '--setting-sources/--strict-mcp-config')
        m = self.manifest(detect, None, caps)
        m['flags'] = sorted(flags)
        return m

    # -- run ----------------------------------------------------------------------------------
    def command(self, manifest, *, session_id, resume, permission, model=None, effort=None, git='none'):
        """argv for one turn. The prompt goes on stdin (from a 0600 file), never on the command line."""
        caps = (manifest or {}).get('capabilities') or {}
        b = ((manifest or {}).get('detected') or {}).get('binary') or self.binary()
        if not caps.get('run.headless'):
            raise HarnessError('harness_unavailable', caps.get('unsupported') or 'Claude Code cannot run headless here')
        if not UUID_RE.match(str(session_id or '')):
            raise HarnessError('invalid_request', 'invalid session id')
        argv = [b, '-p', '--output-format', 'stream-json', '--verbose']
        if resume:
            argv += ['--resume', session_id]
        elif caps.get('session.preassign_id'):
            argv += ['--session-id', session_id]
        mode = self.PERMISSION_MODE[permission]
        argv += ['--permission-mode', mode]
        if caps.get('permission.prompts_none'):
            argv += ['--permission-prompts', 'none']
        flags = (manifest or {}).get('flags') or []
        # Local git in the working folder, pre-approved by rule (the documented allow-list, not a bypass):
        # only from workspace-write, only when the project allows it. Push/remote/merge always refused.
        # Plus the harmless shell utilities (date, uname, …) at every level, so a thread does not stop
        # « blocked » on `date`. One --allowedTools list, one rule per argument (documented form).
        if '--allowedTools' in flags:
            allow = list(H.SAFE_SHELL_RULES)
            if git == 'local' and permission != 'read-only':
                allow += H.GIT_LOCAL_RULES
            argv += ['--allowedTools', *allow]
        if '--disallowedTools' in flags:
            argv += ['--disallowedTools', *H.GIT_NEVER_RULES, *(H.SAFE_SHELL_NEVER if '--allowedTools' in flags else ())]
        mcp = json.dumps({'mcpServers': self.options.get('mcp_servers') or {}}, separators=(',', ':'))
        if self.auth_mode == 'api':
            argv += ['--bare', '--mcp-config', mcp]
        else:
            argv += ['--setting-sources', 'user', '--strict-mcp-config', '--mcp-config', mcp]
        if self.options.get('disable_skills') and '--disable-slash-commands' in ((manifest or {}).get('flags') or []):
            argv += ['--disable-slash-commands']
        m = model or self.options.get('model')
        if m and MODEL_RE.match(m):
            argv += ['--model', m]
        if effort and H.EFFORT_RE.match(effort):
            if '--effort' not in ((manifest or {}).get('flags') or []):
                raise HarnessError('invalid_request', 'this Claude Code has no --effort: choose no reasoning level for the project')
            argv += ['--effort', effort]
        if self.options.get('max_turns'):
            argv += ['--max-turns', str(self.options['max_turns'])]
        return argv

    @staticmethod
    def normalize(line: dict):
        """One stream-json line → list of normalized events (kind, data)."""
        t, st = line.get('type'), line.get('subtype')
        out = []
        if t == 'system' and st == 'init':
            out.append(('session.started', {'session_id': line.get('session_id'), 'model': line.get('model'),
                                            'capabilities': [c for c in (line.get('capabilities') or []) if isinstance(c, str)][:32],
                                            'mcp_servers': len(line.get('mcp_servers') or [])}))
        elif t == 'system' and st == 'api_retry':
            out.append(('retry', {'category': str(line.get('error') or 'unknown'), 'attempt': line.get('attempt'),
                                  'status': line.get('error_status')}))
        elif t == 'system' and st == 'permission_denied':
            # tool_input.command (Bash) says WHICH action was refused (git commit, git push…): the report
            # needs it to name the setting; redacted and cut like every other event text.
            name = str(line.get('tool_name') or line.get('tool') or '')[:40]
            inp = line.get('tool_input') if isinstance(line.get('tool_input'), dict) else {}
            cmd = inp.get('command') if isinstance(inp.get('command'), str) else ''
            out.append(('approval.denied', {'tool': (name + ('(' + redact(' '.join(cmd.split())[:80], 80) + ')' if cmd else ''))[:120]}))
        elif t == 'assistant':
            msg = line.get('message') or {}
            text = ''.join(b.get('text', '') for b in (msg.get('content') or []) if isinstance(b, dict) and b.get('type') == 'text')
            if text and not line.get('parent_tool_use_id'):
                out.append(('message', {'text': redact(text, 2000)}))
            for b in msg.get('content') or []:
                if isinstance(b, dict) and b.get('type') == 'tool_use':
                    out.append(('tool.started', {'tool': str(b.get('name') or '')[:80], 'id': str(b.get('id') or '')[:80]}))
        elif t == 'user':
            for b in (line.get('message') or {}).get('content') or []:
                if isinstance(b, dict) and b.get('type') == 'tool_result':
                    out.append(('tool.completed', {'id': str(b.get('tool_use_id') or '')[:80], 'error': bool(b.get('is_error'))}))
        elif t == 'result':
            out.append(('usage', {'cost_usd': line.get('total_cost_usd'), 'turns': line.get('num_turns'),
                                  'duration_ms': line.get('duration_ms')}))
            out.append(('turn.completed', {'subtype': st, 'is_error': bool(line.get('is_error')),
                                           'result': redact(line.get('result') or '', TEXT_MAX),
                                           'session_id': line.get('session_id'),
                                           'denials': len(line.get('permission_denials') or [])}))
        return out

    def final_state(self, run):
        """State once the process ended, from the tool's own events (never guessed)."""
        done = run.get('result')
        retry = run.get('last_retry') or ''
        code = run.get('exit_code')
        if run.get('cancel_requested') and (code in (130, 143, -2, -15) or not done):
            return 'canceled', None
        if done and done.get('subtype') == 'success' and not done.get('is_error'):
            return 'completed', None
        text = (done or {}).get('result') or run.get('stderr_tail') or ''
        if retry in self.AUTH_ERRORS or re.search(r'not logged in|please run /login|invalid api key|authentication', text, re.I):
            return 'blocked_auth', 'auth'
        if retry == 'billing_error':
            return 'blocked_quota', 'billing'
        if retry == 'rate_limit' or LIMIT_TEXT.search(text):
            return 'blocked_quota', 'quota'
        if retry == 'model_not_found':
            return 'failed', 'model_not_found'
        if done and done.get('subtype') == 'error_max_turns':
            return 'failed', 'max_turns'
        if code in (130, 143, -2, -15):
            return 'interrupted', None
        if done:
            return 'failed', 'unknown'
        return 'failed', 'harness_crash'



H.register(ClaudeCode)
