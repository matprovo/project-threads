"""Harness contract (scripts/pt_harness.py): resolution (shared vectors with plugin.js), settings
sanitizing, child environment, run lifecycle with a scripted fake engine. Synthetic data only."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parent.parent
if 'pt_harness' not in sys.modules:          # one module instance for every harness test (engines register on it)
    spec = importlib.util.spec_from_file_location('pt_harness', ROOT / 'scripts' / 'pt_harness.py')
    _m = importlib.util.module_from_spec(spec)
    sys.modules['pt_harness'] = _m
    spec.loader.exec_module(_m)
H = sys.modules['pt_harness']
CASES = json.loads((Path(__file__).parent / 'harness_cases.json').read_text(encoding='utf-8'))
FAKE = str(Path(__file__).parent / 'fake_engine.py')


class FakeEngine(H.Adapter):
    """Contract test double: scenario chosen by the model name (fake-ok, fake-quota, …)."""
    id, label = 'fake-harness', 'Fake'

    def detect(self):
        return {'installed': True, 'binary': FAKE, 'version': '1.0.0'}

    def auth_status(self):
        return {'state': self.options.get('auth', 'ok'), 'method': 'fake'}

    def probe(self, detect=None):
        return self.manifest(detect or self.detect(), None, {'run.headless': True, 'events.stream': True,
                                                             'session.preassign_id': True, 'session.resume': True,
                                                             'turn.cancel': 'graceful', 'permission.levels': list(H.PERMISSION_LEVELS)})

    def command(self, manifest, *, session_id, resume, permission, model=None):
        return [sys.executable, FAKE, (model or 'fake-ok').split('-', 1)[1], session_id]

    @staticmethod
    def normalize(line):
        if line.get('type') == 'init':
            return [('session.started', {'session_id': line['session'], 'model': line['model']})]
        if line.get('type') == 'msg':
            return [('message', {'text': line['text']})]
        if line.get('type') == 'done':
            return [('turn.completed', {'subtype': 'success' if line['ok'] else 'error', 'is_error': not line['ok'], 'result': line['text']})]
        return []

    def final_state(self, run):
        done = run.get('result') or {}
        if run.get('cancel_requested'):
            return 'canceled', None
        if done.get('subtype') == 'success':
            return 'completed', None
        if H.LIMIT_TEXT.search(done.get('result') or ''):
            return 'blocked_quota', 'quota'
        return 'failed', 'harness_crash' if not done else 'unknown'


H.register(FakeEngine)


def wait_end(pdir, rid, ad, timeout=15):
    t0 = time.time()
    while time.time() - t0 < timeout:
        run = H.poll(pdir, rid, ad)
        if run['state'] in H.TERMINAL:
            return run
        time.sleep(0.1)
    return H.poll(pdir, rid, ad)


class Vectors(unittest.TestCase):
    def test_preferred(self):
        for c in CASES['preferred']:
            with self.subTest(c['name']):
                self.assertEqual(list(H.preferred(c['conf'], c['project'], c['bot'], c['requested'])), c['expect'])

    def test_resolve(self):
        for c in CASES['resolve']:
            with self.subTest(c['name']):
                av = CASES['availability'][c['availability']] if isinstance(c['availability'], str) else c['availability']
                # vectors use claude-code as a registered engine id; the contract only needs it to be implemented
                had = H.ADAPTERS.get('claude-code')
                H.ADAPTERS['claude-code'] = had or FakeEngine
                try:
                    r = H.resolve(c['conf'], c['project'], c['bot'], c['requested'], av)
                finally:
                    if had is None:
                        H.ADAPTERS.pop('claude-code', None)
                e = c['expect']
                self.assertEqual(r['harness'], e['harness'])
                self.assertEqual(r['decision'], e['decision'])
                for k in ('resolved_by', 'permission'):
                    if k in e:
                        self.assertEqual(r[k], e[k])
                if 'skipped' in e:
                    self.assertEqual([[s['harness'], s['reason']] for s in r['skipped']], e['skipped'])
                if 'refused' in e:
                    self.assertEqual([r['refused']['harness'], r['refused']['reason']], e['refused'])


class Settings(unittest.TestCase):
    def test_native_always_enabled_and_no_secret_kept(self):
        g = H.harness_settings({'harnesses': {'enabled': ['claude-code', 'BAD ID'], 'engines': {'claude-code': {
            'binary': '/usr/bin/claude', 'token': 'sk-ant-xxxxxxxxxxxx', 'auth_mode': 'subscription', 'env_pass': ['HTTPS_PROXY', 'bad name']}}}})
        self.assertEqual(g['enabled'], ['hermes-native', 'claude-code'])
        self.assertNotIn('token', json.dumps(g))
        self.assertEqual(g['engines']['claude-code']['env_pass'], ['HTTPS_PROXY'])
        self.assertEqual(g['default'], 'hermes-native')

    def test_relative_binary_refused(self):
        g = H.harness_settings({'harnesses': {'engines': {'claude-code': {'binary': '../claude'}}}})
        self.assertNotIn('binary', g['engines']['claude-code'])

    def test_child_env_is_an_allow_list(self):
        env = H.child_env(base={'PATH': '/bin', 'HOME': '/h', 'HERMES_TOKEN': 'x', 'ANTHROPIC_API_KEY': 'y', 'OPENAI_API_KEY': 'z'})
        self.assertEqual(sorted(env), ['HOME', 'PATH'])

    def test_redact(self):
        s = H.redact('key sk-ant-abcdefghijklmnop and ghp_' + 'a' * 30 + ' Bearer abcdefghijklmnopqrstu')
        self.assertNotIn('sk-ant-abc', s)
        self.assertNotIn('ghp_aaa', s)
        self.assertEqual(s.count('[redacted]'), 3)

    def test_native_manifest_is_reference(self):
        st = H.adapter('hermes-native', {}, env={'PATH': ''}).status()
        self.assertTrue(st['detect']['installed'])
        self.assertEqual(st['auth']['state'], 'ok')
        caps = st['manifest']['capabilities']
        self.assertEqual(caps['execution'], 'native-path')
        self.assertTrue(caps['session.resume'])
        self.assertEqual(set(caps) - {'execution'}, set(H.CAPABILITY_DEFAULTS))


class Runs(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.pdir = self.tmp / 'projects' / 'demo-a'
        self.pdir.mkdir(parents=True)
        self.work = self.tmp / 'work'
        self.work.mkdir()
        self.ad = FakeEngine({}, env={'PATH': os.environ.get('PATH', ''), 'HOME': str(self.tmp),
                                     'HERMES_SECRET': 'x', 'ANTHROPIC_API_KEY': 'y'})
        self.manifest = self.ad.probe()

    def start(self, scenario='ok', **kw):
        return H.start(self.pdir, self.ad, self.manifest, thread='thread-abcdef012345', bot='alpha', prompt='Fix the export',
                       cwd=str(self.work), permission='workspace-write', model='fake-' + scenario, **kw)

    def test_record_written_before_launch_with_preassigned_session(self):
        run = self.start('ok')
        self.assertTrue(H.RUN_ID.match(run['id']))
        self.assertTrue(H.UUID_RE.match(run['session_id']))
        on_disk = H.load_run(self.pdir, run['id'])
        self.assertIn(on_disk['state'], ('starting', 'running'))
        end = wait_end(self.pdir, run['id'], self.ad)
        self.assertEqual(end['state'], 'completed')
        self.assertIn('pull/7', end['result']['result'])
        self.assertEqual(end['session_id'], run['session_id'])
        kinds = [json.loads(l)['kind'] for l in (self.pdir / 'runs' / (run['id'] + '.events.jsonl')).read_text().splitlines()]
        self.assertEqual(kinds, ['session.started', 'message', 'turn.completed'])
        self.assertFalse((self.pdir / 'runs' / (run['id'] + '.prompt')).exists(), 'prompt file removed after the run')
        self.assertIn('pull/7', H.result_text(end))

    def test_resume_keeps_the_session(self):
        first = wait_end(self.pdir, self.start('ok')['id'], self.ad)
        second = wait_end(self.pdir, self.start('ok', session_id=first['session_id'])['id'], self.ad)
        self.assertTrue(second['resumed'])
        self.assertEqual(second['session_id'], first['session_id'])

    def test_quota_is_blocked_not_retried(self):
        end = wait_end(self.pdir, self.start('quota')['id'], self.ad)
        self.assertEqual(end['state'], 'blocked_quota')
        self.assertEqual(end['error']['category'], 'quota')
        self.assertIn('limite', H.result_text(end, 'fr'))

    def test_crash_is_failed(self):
        end = wait_end(self.pdir, self.start('crash')['id'], self.ad)
        self.assertEqual((end['state'], end['exit_code']), ('failed', 3))

    def test_cancel(self):
        run = self.start('slow')
        time.sleep(0.8)
        H.poll(self.pdir, run['id'], self.ad)
        self.assertEqual(H.cancel(self.pdir, run['id']), 'requested')
        end = wait_end(self.pdir, run['id'], self.ad)
        self.assertEqual(end['state'], 'canceled')
        self.assertEqual(H.cancel(self.pdir, run['id']), 'already_ended')

    def test_finished_turn_starts_the_supervisor_pass_at_once(self):
        # Measured on the GX10 (0.9.4): a Claude Code turn ended in 2-12 s, then waited ~3 min, finished,
        # for the next cron pass. The wrapper now starts the pass itself as soon as the engine exits.
        marker = self.tmp / 'on-exit.txt'
        hook = [sys.executable, '-c', 'import sys,time; open(sys.argv[1], "w").write(str(time.time()))', str(marker)]
        run = self.start('ok', on_exit=hook)
        self.assertNotIn('on_exit', H.public_run(H.load_run(self.pdir, run['id'])), 'never shown to the Desktop')
        exitf = self.pdir / 'runs' / (run['id'] + '.exit')
        deadline = time.time() + 15
        while time.time() < deadline and not marker.exists():
            time.sleep(0.05)
        self.assertTrue(marker.exists(), 'the hook ran without any supervisor pass')
        self.assertTrue(exitf.exists())
        self.assertLess(float(marker.read_text()) - exitf.stat().st_mtime, 3.0, 'right after the exit record')

    def test_bad_on_exit_is_ignored(self):
        run = self.start('ok', on_exit='rm -rf /')
        self.assertNotIn('on_exit', H.load_run(self.pdir, run['id']))
        self.assertEqual(wait_end(self.pdir, run['id'], self.ad)['state'], 'completed')

    def test_live_state_between_two_passes(self):
        self.assertEqual(H.live_state({'state': 'starting'}, False, False), 'starting')
        self.assertEqual(H.live_state({'state': 'starting'}, True, False), 'running')
        self.assertEqual(H.live_state({'state': 'running'}, True, True), 'finishing')
        self.assertEqual(H.live_state({'state': 'completed'}, True, True), 'completed')
        self.assertFalse(H.public_run({'id': 'r-1', 'state': 'finishing'})['cancelable'])

    def test_lost_process_is_unknown_and_never_relaunched(self):
        rid = 'r-' + '0' * 12
        H.save_run(self.pdir, {'id': rid, 'state': 'running', 'pid': 999999, 'wrapper_pid': 999998,
                               'started_at': H.now_iso(time.time() - 60), 'last_event_seq': 0})
        end = H.poll(self.pdir, rid, self.ad)
        self.assertEqual(end['state'], 'unknown')
        self.assertEqual(len(list((self.pdir / 'runs').glob('*.json'))), 1)

    def test_child_gets_no_hermes_or_provider_secret(self):
        end = wait_end(self.pdir, self.start('env')['id'], self.ad)
        self.assertEqual(end['result']['result'], '')

    def test_native_never_runs_here(self):
        with self.assertRaises(H.HarnessError):
            H.start(self.pdir, H.adapter('hermes-native'), {}, thread='t', bot='alpha', prompt='x', cwd=str(self.work), permission='read-only')


class Availability(unittest.TestCase):
    def test_cache_and_public_status(self):
        root = Path(tempfile.mkdtemp())
        conf = {'harnesses': {'enabled': ['fake-harness', 'future-engine']}}
        av = H.availability(conf, root, env={'PATH': ''})
        self.assertEqual(av['fake-harness']['auth']['state'], 'ok')
        self.assertEqual(av['future-engine']['error'], 'not_implemented')
        pub = H.public_status(root)
        self.assertEqual(pub['contract'], H.CONTRACT)
        self.assertIn('fake-harness', pub['engines'])
        self.assertTrue(pub['engines']['fake-harness']['installed'])
        # second call within max_age reads the cache (same probed_at)
        again = H.availability(conf, root, env={'PATH': ''})
        self.assertEqual(again['fake-harness']['probed_at'], av['fake-harness']['probed_at'])


if __name__ == '__main__':
    unittest.main()
