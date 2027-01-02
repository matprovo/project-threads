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


ANSI_RE = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]')
AGY_SKIP_IDS = {'id', 'model', 'models', 'name', 'available', 'default', 'slug', 'provider', 'tier', 'status'}


def parse_agy_models(text) -> list:
    """`agy models` parser supporting JSON, ANSI sequences, bullet/default markers and plain-text tables."""
    clean = ANSI_RE.sub('', text or '').strip()
    out = []
    seen = set()

    def add(mid, label='', default=False):
        mid = str(mid or '').strip()
        if not mid or mid in seen or not H.MODEL_RE.match(mid) or mid.lower() in AGY_SKIP_IDS:
            return
        seen.add(mid)
        lbl = (str(label or '').strip() or mid)[:80]
        entry = {'id': mid, 'label': lbl, 'efforts': None, 'orchestrator': 'orchestrator' in (mid + ' ' + lbl).lower()}
        if default:
            entry['default'] = True
        out.append(entry)

    if clean.startswith(('{', '[')):
        try:
            data = json.loads(clean)
            items = data.get('models') if isinstance(data, dict) else data
            if isinstance(items, list):
                for item in items[:300]:
                    if isinstance(item, str):
                        add(item)
                    elif isinstance(item, dict):
                        mid = next((item[k] for k in ('id', 'slug', 'model') if isinstance(item.get(k), str)), '')
                        lbl = next((item[k] for k in ('name', 'display_name', 'displayName', 'label') if isinstance(item.get(k), str)), mid)
                        add(mid, lbl, bool(item.get('default') or item.get('isDefault') or item.get('is_default')))
                return out
        except ValueError:
            pass

    for line in clean.splitlines()[:300]:
        s = line.strip()
        if not s or set(s) <= set('-=_|* '):
            continue
        marker = bool(re.match(r'^[*•▸>✓]\s+', s))
        s = re.sub(r'^[*•▸>✓-]\s+', '', s).strip()
        is_default = marker or bool(re.search(r'\(default\)', s, re.I))
        m_tab = re.match(r'^([A-Za-z0-9][A-Za-z0-9._:/\[\]-]{1,99})(?:\s{2,}|\t+)(\S.*?)\s*$', s)
        m_sep = re.match(r'^([A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,98}[A-Za-z0-9_\]])(?:\s*:\s+|\s+[|—–-]\s+)(\S.*?)\s*$', s)
        m_one = re.match(r'^([A-Za-z0-9][A-Za-z0-9._:/\[\]-]{1,99})\s*$', s)
        m_sp = re.match(r'^([A-Za-z0-9][A-Za-z0-9._:/\[\]-]{1,99})\s+(\S.*?)\s*$', s)
        if m_tab:
            mid, lbl = m_tab.group(1), m_tab.group(2)
        elif m_sep:
            mid, lbl = m_sep.group(1), m_sep.group(2)
        elif m_one:
            mid, lbl = m_one.group(1), m_one.group(1)
        elif m_sp:
            cand, rest = m_sp.group(1), m_sp.group(2)
            # Skip plain prose lines like "Available models for your account:"
            if re.fullmatch(r'[A-Za-z]+', cand) and ' ' in rest:
                continue
            mid, lbl = cand, rest
        else:
            continue
        if mid.startswith(('-', '=')):
            continue
        add(mid, lbl, is_default)
    return out


class Antigravity(H.Adapter):
    id, label = 'antigravity', 'Antigravity'
    BINARY_NAMES = ('agy',)
    INSTALL = ('https://antigravity.google/',)   # official page; never a piped shell installer (Hermes scan)
    LOGIN = 'agy'
    MIN_VERSION = (1, 5, 7)            # `agy -p` in auto-or-pinned mode, stream-json in/out
    MODES = {'read-only': 'plan', 'workspace-write': 'accept-edits', 'full': 'auto'}
    FLAGS = ('--print', '--output-format', '--input-format', '--mode', '--sandbox', '--model', '--effort', '--conversation',
             '--dangerously-skip-permissions')
    AUTH_TEXT = re.compile(r'authentication required|not (?:signed|logged) in|unauthori[sz]ed|\b401\b|'
                           r'please (?:sign|log) ?in|credentials? (?:have )?expired|-32000', re.I)
    # agy 1.6.2 (GX10, 2026-12-22): 'jetski: no output produced — a tool required the "command" permission that
    # headless mode cannot prompt for, so it was auto-denied.' Older builds: '… soft-denied in headless mode'.
    DENIAL_TEXT = re.compile(r'soft[- ]?denied|auto[- ]?denied|permission denied|denied permission|cannot prompt for|'
                             r'requires? (?:approval|permission)|required the "?\w+"? permission|was denied|'
                             r'not (?:allowed|approved)|to allow (?:it|this)', re.I)
    # agy 1.6.4 on a host where AppArmor forbids unprivileged user namespaces (GX10, 2026-12-26):
    # 'warning: --mode auto is not available: AppArmor restricts unprivileged user namespaces (…); continuing in
    # the default mode.' and, in its own log, 'Terminal sandbox unavailable'. The run then goes on in the
    # default (request-review) mode, which soft-denies commands in headless mode.
    DEGRADED_TEXT = re.compile(r'--mode (\S+) is not available[^\n]*|terminal sandbox (?:is )?unavailable[^\n]*', re.I)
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
        has_acp = bool(re.search(r'^\s*acp\b', text, re.M))
        caps = {
            'run.headless': ok, 'events.stream': ok, 'session.preassign_id': False,
            'session.resume': ok and '--conversation' in flags, 'session.fork': False,
            'turn.cancel': 'signal' if ok else 'none',      # SIGINT → INTERRUPTED (documented as an example)
            'turn.steer': False, 'result.schema': False, 'approvals.delegated': False,
            'approvals.denials_reported': ok,               # stderr soft-deny notices, counted by final_state
            'permission.levels': levels,
            'network.restrict': 'unknown', 'model.local': False, 'models.list': False,
            'models.select': '--model' in flags, 'usage.cost': False, 'usage.quota': ok, 'worktree.native': False,
            'guard.project_config': False, 'transport.acp': bool(ok and has_acp),
        }
        if not ok:
            caps['unsupported'] = 'Antigravity %s: needs `agy -p` with --input-format/--output-format stream-json and --mode' % (detect.get('version') or '?')
        m = self.manifest(detect, None, caps)
        m['flags'] = sorted(flags)
        return m

    def list_models(self):
        """`agy models` lists the ids the signed-in account may use (one per line: id, then display name).
        When `agy --help` advertises `--effort` with explicit choices, expose them; otherwise keep no separate effort."""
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
        help_txt = self.help_text()[1]
        if re.search(r'(?<![\w-])--effort(?![\w-])', help_txt):
            levels = H.effort_choices(help_txt, '--effort')
            if levels is not None:
                out['effort_flag'] = True
                out['efforts'] = levels or None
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
        if effort and H.EFFORT_RE.match(effort) and '--effort' in ((manifest or {}).get('flags') or []):
            argv += ['--effort', effort]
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
            sid = '%s' % st.get('step_index')
            if st.get('step_type') == 'tool':
                info = st.get('tool_info') or {}
                terr = info.get('error')
                terr = str((terr.get('message') if isinstance(terr, dict) else terr) or '')
                if st.get('state') == 'ACTIVE':
                    out.append(('tool.started', {'tool': str(st.get('tool_name') or 'tool')[:80], 'id': sid[:80]}))
                elif st.get('state') in ('DONE', 'ERROR'):
                    out.append(('tool.completed', {'id': sid[:80], 'error': st.get('state') == 'ERROR' or bool(terr)}))
                    if terr and Antigravity.DENIAL_TEXT.search(terr):
                        # 'permission check failed for unsandboxed "<cmd>": user denied permission to run command'
                        m = re.search(r'"([^"]{1,200})"', terr)
                        name = str(st.get('tool_name') or 'tool')[:40]
                        cmd = ' '.join(m.group(1).split()) if m else ''
                        out.append(('approval.denied', {'tool': (name + ('(' + H.redact(cmd, 80) + ')' if cmd else ''))[:120]}))
            elif st.get('step_type') == 'agent_response' and isinstance(st.get('text_delta'), str) and st['text_delta']:
                # Documented: the answer may stream as ACTIVE text_delta fragments, then a final DONE.
                out.append(('message', {'text': H.redact(st['text_delta'], H.TEXT_MAX), 'delta': True, 'step': sid[:40]}))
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
            out.append(('turn.completed', {'subtype': status.lower() or 'unknown', 'is_error': status != 'SUCCESS',
                                           'status': status, 'session_id': r.get('conversation_id') or line.get('conversation_id'),
                                           'result': H.redact(str(r.get('response') or err or ''), H.TEXT_MAX),
                                           'denied_actions': [H.redact(str(d.get('display_name') or d.get('action') or '?'), 60)
                                                              for d in (r.get('denied_actions') or []) if isinstance(d, dict)][:10]}))
        return out

    def inline_brain(self, run):
        """agy (1.6.5, --mode plan) writes its plan to ~/.gemini/antigravity-cli/brain/<conversation>/*.md and
        answers only with a file:// link the coordinator cannot open: append those files (this run's own
        conversation folder only, capped) to the result text."""
        done, sid = run.get('result') or {}, str(run.get('session_id') or '')
        text, home = done.get('result') or '', self.base_env.get('HOME') or ''
        if not text or not home or not CONV_ID.match(sid):
            return
        folder = (Path(home) / '.gemini' / 'antigravity-cli' / 'brain' / sid).resolve()
        added = []
        for name in dict.fromkeys(re.findall(r'file://[^\s)]*/brain/' + re.escape(sid) + r'/([\w.-]{1,80}\.md)\b', text)):
            f = folder / name
            try:
                if f.is_symlink() or not f.is_file() or f.resolve().parent != folder:
                    continue
                added.append('\n\n---\n**%s**\n\n%s' % (name, f.read_text(encoding='utf-8', errors='replace')[:H.TEXT_MAX]))
            except OSError:
                continue
        if added:
            done['result'] = H.redact(text + ''.join(added), 3 * H.TEXT_MAX)

    def final_state(self, run):
        self.inline_brain(run)
        done = run.get('result') or {}
        code = run.get('exit_code')
        status = done.get('status')
        tail = run.get('stderr_tail') or ''
        denied = [x for x in (done.get('denied_actions') or []) if isinstance(x, str)]
        denials = max(sum(1 for l in tail.splitlines() if self.DENIAL_TEXT.search(l)), len(denied))
        if denials:
            run['denials'] = max(int(run.get('denials') or 0), denials)
        for name in denied:                              # result.denied_actions: [{"action":"command","display_name":"Bash"}]
            if not any(t == name or t.startswith(name + '(') for t in (run.get('denied_tools') or [])):
                run['denied_tools'] = ((run.get('denied_tools') or []) + [name])[:10]
        m = self.DEGRADED_TEXT.search((run.get('stderr_head') or '') + '\n' + tail)
        if m:
            argv = run.get('argv') or []
            asked = argv[argv.index('--mode') + 1] if '--mode' in argv and argv.index('--mode') + 1 < len(argv) else None
            if '--sandbox' in argv:
                asked = (asked or '?') + ' + --sandbox'
            run['mode_degraded'] = {'requested': m.group(1) or asked or '?', 'detail': H.redact(m.group(0).strip(), 400)}
        if status == 'CANCELED' or (run.get('cancel_requested') and (status == 'INTERRUPTED' or code in (130, 143, -2, -15))):
            return 'canceled', None
        if status == 'SUCCESS' and code in (0, None):
            if run.get('denials') and not (done.get('result') or run.get('last_message')):
                # agy stops the turn on an auto-denied tool and still says SUCCESS/exit 0 with an empty
                # response: that is a blocked turn, never a silent "completed". When agy said it could not
                # apply the requested mode (no sandbox on this host), that is the cause to report.
                return 'failed', 'sandbox' if run.get('mode_degraded') else 'permission_denied'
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
