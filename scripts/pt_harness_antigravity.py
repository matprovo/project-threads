"""Google Antigravity CLI engine (`agy`) for Project Threads (harness contract: scripts/pt_harness.py).

Run level: `agy -p … --input-format stream-json --output-format stream-json`, one process per turn. The
prompt goes on stdin as ONE stream-json line (`{"event":"user","message":{"content":…}}`) and stdin is
then closed, which ends the run after that turn: the prompt never appears on the command line. The
provider session is the Antigravity conversation: its id is read from the first event (agy does not let
us choose it) and a follow-up runs `--conversation <id>`.

Sign-in: official only (`agy` login on the machine, kept by agy in the OS keychain). agy documents no
status command, so the adapter reads `agy usage --json`, which needs a sign-in but runs no task. With
auth_mode "subscription" (default) the Gemini API key / Google Cloud paths are refused (they bill an
API project): GEMINI_API_KEY, GOOGLE_API_KEY, AGY_ADC_AUTH and GOOGLE_APPLICATION_CREDENTIALS are never
passed, and a `modelProvider` other than the account's own in agy's settings blocks the engine.

Permissions are fixed before the run (nobody can approve a background turn): read-only → `--mode plan`
+ `--sandbox`, workspace-write → `--mode accept-edits` + `--sandbox`, full → `--mode auto`.
`--dangerously-skip-permissions` is never used. agy SOFT-DENIES what it cannot ask about (the run goes
on and exits 0, with a notice on stderr only): the adapter counts those notices as denials so a
"successful" run never hides work that was not done.
"""
from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

H = sys.modules.get('pt_harness')
if H is None:
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location('pt_harness', Path(__file__).resolve().parent / 'pt_harness.py')
    H = _ilu.module_from_spec(_spec)
    sys.modules['pt_harness'] = H
    _spec.loader.exec_module(H)

CONV_ID = re.compile(r'^[0-9A-Za-z][0-9A-Za-z_-]{7,63}$')
API_PROVIDERS = {'gemini', 'gemini-api-key', 'agent-platform', 'vertex', 'vertex-ai', 'google-cloud'}


def parse_agy_models(text) -> list:
    """`agy models` plain text: `<id>   <display name>` per line (headers and blank lines skipped)."""
    out = []
    for line in (text or '').splitlines()[:300]:
        m = re.match(r'^\s*([A-Za-z0-9][A-Za-z0-9._:/-]{1,99})(?:\s{2,}|\t+)(\S.*?)\s*$', line) or re.match(r'^\s*([a-z0-9][a-z0-9._:/-]{1,99})\s*$', line)
        if not m or not H.MODEL_RE.match(m.group(1)) or m.group(1).lower() in ('id', 'model', 'models', 'name'):
            continue
        mid = m.group(1)
        label = (m.group(2) if m.lastindex and m.lastindex >= 2 else mid)[:80]
        out.append({'id': mid, 'label': label, 'efforts': None, 'orchestrator': 'orchestrator' in (mid + ' ' + label).lower()})
    return out


class Antigravity(H.Adapter):
    id, label = 'antigravity', 'Antigravity'
    BINARY_NAMES = ('agy',)
    INSTALL = ('https://antigravity.google/',)   # official page; never a piped shell installer (Hermes scan)
    LOGIN = 'agy'
    MIN_VERSION = (1, 5, 7)            # `agy -p` in auto-or-pinned mode, stream-json in/out
    MODES = {'read-only': 'plan', 'workspace-write': 'accept-edits', 'full': 'auto'}
    FLAGS = ('--print', '--output-format', '--input-format', '--mode', '--sandbox', '--model', '--conversation',
             '--dangerously-skip-permissions')
    AUTH_TEXT = re.compile(r'authentication required|not (?:signed|logged) in|unauthori[sz]ed|\b401\b|'
                           r'please (?:sign|log) ?in|credentials? (?:have )?expired|-32000', re.I)
    DENIAL_TEXT = re.compile(r'soft[- ]?denied|permission denied|requires? (?:approval|permission)|was denied|'
                             r'not (?:allowed|approved)|to allow (?:it|this)|auto-denied|permission check failed', re.I)
    # agy >= 1.6: a refused tool step ends in state ERROR with this text (never a prompt in headless mode).
    STEP_DENIAL = re.compile(r'permission check failed|user denied permission|auto-denied', re.I)
    STRIP = ('GEMINI_API_KEY', 'GOOGLE_API_KEY', 'AGY_ADC_AUTH', 'GOOGLE_APPLICATION_CREDENTIALS',
             'GOOGLE_CLOUD_PROJECT', 'GOOGLE_GENAI_USE_VERTEXAI')

    @property
    def auth_mode(self):
        return self.options.get('auth_mode', 'subscription')

    def env(self):
        extra = list(self.options.get('env_pass') or [])
        if self.auth_mode == 'api':
            extra += ['GEMINI_API_KEY', 'AGY_ADC_AUTH', 'GOOGLE_APPLICATION_CREDENTIALS', 'GOOGLE_CLOUD_PROJECT']
        env = self.with_bin_path(H.child_env(extra, self.base_env))
        if self.auth_mode == 'subscription':
            for k in self.STRIP:
                env.pop(k, None)
        return env

    def settings_provider(self):
        """`modelProvider` in agy's own settings (not a secret; the credentials stay in the keychain)."""
        home = self.base_env.get('HOME') or ''
        try:
            data = json.loads((Path(home) / '.gemini' / 'antigravity-cli' / 'settings.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None
        v = data.get('modelProvider') if isinstance(data, dict) else None
        return v.strip().lower() if isinstance(v, str) and v.strip() else None

    def help_text(self):
        b = self.binary()
        code, out, err = H._run([b, '--help'], self.env(), 15) if b else (None, '', '')
        return code, out + err

    def detect(self):
        b = self.binary()
        if not b:
            return self.not_found()
        code, out, err = H._run([b, '--version'], self.env(), 15)   # not in the documented reference: best effort
        m = H.VERSION_RE.search(out + err) if code == 0 else None
        if m:
            return {'installed': True, 'binary': b, 'version': m.group(1)}
        hcode, text = self.help_text()
        if hcode == 0 and re.search(r'(?<![\w-])(?:-p|--print)(?![\w-])', text):
            return {'installed': True, 'binary': b, 'version': None}
        return {'installed': False, 'binary': b, 'version': None, 'error': H.redact(err or out or text, 300)}

    def auth_status(self):
        b = self.binary()
        if not b:
            return {'state': 'unknown', 'method': None, 'detail': 'not installed'}
        res = {'mode': self.auth_mode, 'login': 'agy (sign in once on this machine)'}
        provider = self.settings_provider()
        method = 'api_key' if provider in API_PROVIDERS else 'google_account'
        res['method'] = method
        if self.auth_mode == 'subscription' and method != 'google_account':
            return {**res, 'state': 'blocked', 'reason': 'not_subscription',
                    'detail': 'agy is set to modelProvider "%s" (API billing): use the Google account sign-in or set auth_mode "api"' % provider}
        if self.auth_mode == 'api' and method != 'api_key':
            return {**res, 'state': 'blocked', 'reason': 'not_api', 'detail': 'auth_mode "api" needs modelProvider "gemini" in agy settings'}
        code, out, err = H._run([b, 'usage', '--json'], self.env(), 30)   # needs a sign-in, runs no task
        text = (out + '\n' + err).strip()
        if code is None:
            return {**res, 'state': 'unknown', 'detail': H.redact(err, 300)}
        if self.AUTH_TEXT.search(text):
            return {**res, 'state': 'missing', 'method': 'none', 'detail': 'sign in with `agy` on this machine'}
        if code != 0:
            return {**res, 'state': 'unknown', 'detail': H.redact(text or 'agy usage failed (needs agy >= 1.5.22)', 300)}
        return {**res, 'state': 'ok'}

    def probe(self, detect=None):
        detect = detect or self.detect()
        text = self.help_text()[1] if detect.get('installed') else ''
        flags = {f for f in self.FLAGS if re.search(r'(?<![\w-])' + re.escape(f) + r'(?![\w-])', text)}
        if re.search(r'(?<![\w-])-p(?![\w-])', text):
            flags.add('--print')
        v = H.version_tuple(detect.get('version'))
        recent = v is None or v >= self.MIN_VERSION          # no documented --version: the flags decide
        ok = bool(detect.get('installed') and recent and {'--print', '--output-format', '--input-format', '--mode'} <= flags)
        levels = ['read-only', 'workspace-write', 'full'] if ok and '--sandbox' in flags else (['full'] if ok else [])
        caps = {
            'run.headless': ok, 'events.stream': ok, 'session.preassign_id': False,
            'session.resume': ok and '--conversation' in flags, 'session.fork': False,
            'turn.cancel': 'signal' if ok else 'none',      # SIGINT → INTERRUPTED (documented as an example)
            'turn.steer': False, 'result.schema': False, 'approvals.delegated': False,
            'approvals.denials_reported': ok,               # stderr soft-deny notices, counted by final_state
            'permission.levels': levels,
            'network.restrict': 'unknown', 'model.local': False, 'models.list': False,
            'models.select': '--model' in flags, 'usage.cost': False, 'usage.quota': ok, 'worktree.native': False,
            'guard.project_config': False,
        }
        if not ok:
            caps['unsupported'] = 'Antigravity %s: needs `agy -p` with --input-format/--output-format stream-json and --mode' % (detect.get('version') or '?')
        m = self.manifest(detect, None, caps)
        m['flags'] = sorted(flags)
        return m

    def list_models(self):
        """`agy models` lists the ids the signed-in account may use (one per line: id, then display name).
        A reasoning level is part of the id (separate variants), and an Orchestrator model plans and
        delegates by itself and exposes no level to the CLI: no separate effort setting here."""
        out = {'source': 'none', 'command': 'agy models', 'models': [], 'efforts': None, 'effort_flag': False}
        b = self.binary()
        if not b:
            return out
        code, txt, err = H._run([b, 'models'], self.env(), 20)
        if code != 0:
            out['error'] = H.redact((err or txt or 'exit %s' % code).strip(), 200)
            return out
        out['models'] = parse_agy_models(txt)
        out['source'] = 'cli' if out['models'] else 'none'
        return out

    def command(self, manifest, *, session_id, resume, permission, model=None, effort=None, **_):
        caps = (manifest or {}).get('capabilities') or {}
        b = ((manifest or {}).get('detected') or {}).get('binary') or self.binary()
        if not caps.get('run.headless'):
            raise H.HarnessError('harness_unavailable', caps.get('unsupported') or 'Antigravity cannot run headless here')
        if permission not in (caps.get('permission.levels') or []):
            raise H.HarnessError('invalid_request', 'Antigravity cannot enforce %s here' % permission)
        # `-p` selects headless mode; in stream-json input mode its own value is dropped (the prompt is on stdin).
        argv = [b, '-p', '', '--input-format', 'stream-json', '--output-format', 'stream-json',
                '--mode', self.MODES[permission]]
        if permission != 'full':
            argv.append('--sandbox')
        m = model or self.options.get('model')
        if m and H.MODEL_RE.match(m):
            argv += ['--model', m]
        if resume:
            if not caps.get('session.resume') or not CONV_ID.match(str(session_id or '')):
                raise H.HarnessError('invalid_request', 'cannot resume this Antigravity conversation')
            argv += ['--conversation', session_id]
        return argv

    def stdin_payload(self, prompt):
        return json.dumps({'event': 'user', 'message': {'content': prompt}}, ensure_ascii=False) + '\n'

    @staticmethod
    def normalize(line: dict):
        ev = line.get('event')
        out = []
        if ev == 'init':
            init = line.get('init') or {}
            out.append(('session.started', {'session_id': line.get('conversation_id') or init.get('conversation_id'),
                                            'model': init.get('model')}))
        elif ev == 'step_update':
            st = line.get('step_update') or {}
            if st.get('step_type') == 'tool':
                sid = '%s' % st.get('step_index')
                if st.get('state') == 'ACTIVE':
                    out.append(('tool.started', {'tool': str(st.get('tool_name') or 'tool')[:80], 'id': sid[:80]}))
                elif st.get('state') in ('DONE', 'ERROR'):
                    info = st.get('tool_info') if isinstance(st.get('tool_info'), dict) else {}
                    err = info.get('error') if isinstance(info.get('error'), dict) else {}
                    out.append(('tool.completed', {'id': sid[:80], 'error': bool(info.get('error')) or st.get('state') == 'ERROR'}))
                    if Antigravity.STEP_DENIAL.search(str(err.get('message') or '')):
                        # Which action was refused (git, curl...): the report names it and the setting.
                        params = info.get('parameters') if isinstance(info.get('parameters'), dict) else {}
                        cmd = params.get('CommandLine') if isinstance(params.get('CommandLine'), str) else ''
                        name = str(st.get('tool_name') or info.get('name') or 'tool')[:40]
                        out.append(('approval.denied', {'tool': (name + ('(' + H.redact(' '.join(cmd.split())[:80], 80) + ')' if cmd else ''))[:120]}))
        elif ev == 'result':
            r = line.get('result') or {}
            u = r.get('usage') or {}
            status = str(r.get('status') or '').upper()
            err = r.get('error')
            err = (err.get('message') if isinstance(err, dict) else err) or ''
            if u:
                out.append(('usage', {'input_tokens': u.get('input_tokens'), 'output_tokens': u.get('output_tokens')}))
            if err:
                out.append(('error', {'message': H.redact(str(err), 600)}))
            denied = [d for d in (r.get('denied_actions') or []) if isinstance(d, dict)][:20]
            out.append(('turn.completed', {'subtype': status.lower() or 'unknown', 'is_error': status != 'SUCCESS',
                                           'denials': len(denied),
                                           'denied': [str(d.get('display_name') or d.get('action') or '?')[:40] for d in denied][:10],
                                           'status': status, 'session_id': r.get('conversation_id') or line.get('conversation_id'),
                                           'result': H.redact(str(r.get('response') or err or ''), H.TEXT_MAX)}))
        return out

    def final_state(self, run):
        done = run.get('result') or {}
        code = run.get('exit_code')
        status = done.get('status')
        tail = run.get('stderr_tail') or ''
        denials = sum(1 for l in tail.splitlines() if self.DENIAL_TEXT.search(l))
        # agy reports the refused actions in result.denied_actions (1.6+) and on stderr; steps may name them.
        denials = max(denials, int(done.get('denials') or 0))
        if denials:
            run['denials'] = max(int(run.get('denials') or 0), denials)
            if not run.get('denied_tools') and done.get('denied'):
                run['denied_tools'] = list(done['denied'])[:10]
        if status == 'CANCELED' or (run.get('cancel_requested') and (status == 'INTERRUPTED' or code in (130, 143, -2, -15))):
            return 'canceled', None
        if status == 'SUCCESS' and code in (0, None):
            return 'completed', None                     # denials (if any) stay visible on the run
        text = ' '.join(filter(None, [done.get('result'), run.get('last_error'), tail]))
        if self.AUTH_TEXT.search(text):
            return 'blocked_auth', 'auth'
        if H.LIMIT_TEXT.search(text):
            return 'blocked_quota', 'quota'
        if status == 'INTERRUPTED' or code in (130, 143, -2, -15):
            return 'interrupted', None
        if re.search(r'unknown model|model .*not (?:found|available)', text, re.I):
            return 'failed', 'model_not_found'
        if status in ('ERROR', 'INVALID', 'WAITING'):
            return 'failed', 'invalid_request' if status == 'INVALID' else 'unknown'
        return 'failed', 'harness_crash'


H.register(Antigravity)
