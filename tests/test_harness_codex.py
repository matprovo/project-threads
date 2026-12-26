"""Codex engine (scripts/pt_harness_codex.py) against a fake `codex` CLI: detection, official sign-in
status (ChatGPT plan vs API key), sandbox mapping (never full access), thread id read from the events,
resume in the same thread, errors and quotas. Never the real tool, never the network."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parent.parent
if 'pt_harness' not in sys.modules:
    spec = importlib.util.spec_from_file_location('pt_harness', ROOT / 'scripts' / 'pt_harness.py')
    mod = importlib.util.module_from_spec(spec)
    sys.modules['pt_harness'] = mod
    spec.loader.exec_module(mod)
H = sys.modules['pt_harness']
H._load_engines()
FAKE = str(Path(__file__).parent / 'fake_codex.py')


class CodexBase(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.pdir = self.home / 'projects' / 'demo-b'
        self.pdir.mkdir(parents=True)
        self.work = self.home / 'work'
        self.work.mkdir()
        self.cfg({})

    def cfg(self, d):
        (self.home / 'fake-codex.json').write_text(json.dumps(d))

    def ad(self, **opts):
        conf = {'harnesses': {'enabled': ['codex'], 'engines': {'codex': {'binary': FAKE, **opts}}}}
        env = {'PATH': os.environ.get('PATH', ''), 'HOME': str(self.home), 'OPENAI_API_KEY': 'sk-x', 'CODEX_API_KEY': 'y',
               'CODEX_HOME': str(self.home / '.codex'), 'HERMES_SECRET': 'z'}
        return H.adapter('codex', conf, env)

    def log(self):
        return [json.loads(l) for l in (self.home / 'codex-argv.log').read_text().splitlines()]

    def run_once(self, scenario, **kw):
        self.cfg({'scenario': scenario})
        ad = self.ad()
        run = H.start(self.pdir, ad, ad.probe(), thread='thread-abcdef012345', bot='bravo', prompt='Corrige l’export',
                      cwd=str(self.work), permission=kw.pop('permission', 'workspace-write'), **kw)
        t0 = time.time()
        while time.time() - t0 < 15:
            r = H.poll(self.pdir, run['id'], ad)
            if r['state'] in H.TERMINAL:
                return run, r
            time.sleep(0.1)
        return run, H.poll(self.pdir, run['id'], ad)


class Detection(CodexBase):
    def test_detect_auth_capabilities(self):
        st = self.ad().status()
        self.assertEqual(st['detect']['version'], '0.98.0')
        self.assertEqual((st['auth']['state'], st['auth']['method']), ('ok', 'chatgpt'))
        caps = st['manifest']['capabilities']
        self.assertTrue(caps['run.headless'] and caps['session.resume'] and caps['guard.project_config'])
        self.assertFalse(caps['session.preassign_id'])
        self.assertEqual(caps['permission.levels'], ['read-only', 'workspace-write'], 'never full access')
        self.assertEqual(caps['network.restrict'], 'full')
        self.assertEqual(caps['turn.cancel'], 'signal')

    def test_login_states(self):
        self.cfg({'login': 'none'})
        self.assertEqual(self.ad().auth_status()['state'], 'missing')
        self.cfg({'login': 'apikey'})
        a = self.ad().auth_status()
        self.assertEqual((a['state'], a['reason']), ('blocked', 'not_subscription'))
        self.assertEqual(self.ad(auth_mode='api').auth_status()['state'], 'ok')

    def test_child_env_keeps_codex_home_drops_keys(self):
        self.ad().auth_status()
        env = self.log()[-1]['env']
        self.assertIn('CODEX_HOME', env)
        for k in ('OPENAI_API_KEY', 'CODEX_API_KEY', 'HERMES_SECRET'):
            self.assertNotIn(k, env)

    def test_without_resume_no_resume_capability(self):
        self.cfg({'no_resume': True})
        self.assertFalse(self.ad().status()['manifest']['capabilities']['session.resume'])


class Command(CodexBase):
    def test_sandbox_mapping_and_no_bypass(self):
        ad = self.ad(model='gpt-5-codex')
        m = ad.probe()
        argv = ad.command(m, session_id='x' * 8, resume=False, permission='read-only')
        self.assertEqual(argv[1:6], ['exec', '--json', '--sandbox', 'read-only', '--skip-git-repo-check'])
        self.assertEqual(argv[-1], '-')
        self.assertEqual(argv[argv.index('--model') + 1], 'gpt-5-codex')
        s = ' '.join(argv)
        for bad in ('--trust', 'danger', 'bypass', '--yolo'):
            self.assertNotIn(bad, s)
        with self.assertRaises(H.HarnessError):
            ad.command(m, session_id='x' * 8, resume=False, permission='full')   # not chosen for Codex
        r = ad.command(m, session_id='0199a0b1-2c3d-7e4f-8a9b-0c1d2e3f4a5b', resume=True, permission='workspace-write')
        self.assertEqual(r[-3:], ['resume', '0199a0b1-2c3d-7e4f-8a9b-0c1d2e3f4a5b', '-'])
        with self.assertRaises(H.HarnessError):
            ad.command(m, session_id='; rm -rf /', resume=True, permission='workspace-write')


class Runs(CodexBase):
    def test_completed_thread_id_from_events_and_resume(self):
        run, end = self.run_once('ok', model='example-model')
        self.assertEqual(end['model'], 'example-model')
        self.assertIsNone(run['session_id'], 'Codex does not take a pre-assigned id')
        self.assertEqual(end['state'], 'completed')
        self.assertTrue(H.UUID_RE.match(end['session_id']))
        self.assertIn('Export corrigé (codex)', H.result_text(end))
        self.assertEqual(end['usage']['output_tokens'], 5)
        _, end2 = self.run_once('ok', session_id=end['session_id'])
        self.assertEqual(end2['session_id'], end['session_id'])
        self.assertIn('resume', self.log()[-1]['argv'])
        self.assertEqual(self.log()[-1]['cwd'], str(self.work))

    def test_authenticated_cli_can_reject_the_model(self):
        error = '{"error":{"type":"invalid_request_error","code":"model_not_found","subreason":"model_not_in_accessible_catalog"}}'
        state = self.ad().final_state({'exit_code': 1, 'result': {'is_error': True, 'result': error}})
        self.assertEqual(state, ('failed', 'model_not_found'))

    def test_limit_auth_crash(self):
        _, end = self.run_once('limit')
        self.assertEqual((end['state'], end['error']['category']), ('blocked_quota', 'quota'))
        _, end = self.run_once('auth')
        self.assertEqual((end['state'], end['error']['category']), ('blocked_auth', 'auth'))
        _, end = self.run_once('crash')
        self.assertEqual((end['state'], end['error']['category'], end['exit_code']), ('failed', 'harness_crash', 101))

    def test_cancel(self):
        self.cfg({'scenario': 'slow'})
        ad = self.ad()
        run = H.start(self.pdir, ad, ad.probe(), thread='thread-abcdef012345', bot='bravo', prompt='x', cwd=str(self.work), permission='read-only')
        t0 = time.time()
        while time.time() - t0 < 10 and H.poll(self.pdir, run['id'], ad)['state'] != 'running':
            time.sleep(0.1)
        time.sleep(0.3)
        (self.pdir / 'runs' / (run['id'] + '.cancel')).write_text('now')     # what the backend route writes
        t0 = time.time()
        while time.time() - t0 < 10:
            end = H.poll(self.pdir, run['id'], ad)
            if end['state'] in H.TERMINAL:
                break
            time.sleep(0.1)
        self.assertEqual(end['state'], 'canceled')


class Interchangeable(CodexBase):
    def test_same_contract_resolution_and_permission_ceiling(self):
        conf = {'harnesses': {'enabled': ['codex', 'claude-code'], 'engines': {'codex': {'binary': FAKE}}}}
        av = {'codex': self.ad().status()}
        r = H.resolve(conf, {'defaults': {'harness': 'codex'}}, 'bravo', None, av)
        self.assertEqual((r['harness'], r['permission']), ('codex', 'workspace-write'))
        r = H.resolve({**conf, 'harnesses': {**conf['harnesses'], 'permission': 'full'}}, {'defaults': {'harness': 'codex'}}, 'bravo', None, av)
        self.assertEqual((r['harness'], r['permission']), ('codex', 'workspace-write'), 'a ceiling: Codex runs at its highest level under it')
        r = H.resolve(conf, {'defaults': {'harness': 'codex'}, 'security': {'permission': 'read-only'}}, 'bravo', None, av)
        self.assertEqual(r['permission'], 'read-only')

    def test_full_only_when_chosen_for_codex(self):
        """Settings ▸ Engines ▸ Codex ▸ Complet: danger-full-access sandbox, never the approval bypass; a
        global ceiling alone never opens it, and a 'no network' project is told Codex cannot enforce it."""
        base = {'harnesses': {'enabled': ['codex'], 'permission': 'full', 'engines': {'codex': {'binary': FAKE}}}}
        av = {'codex': self.ad().status()}
        r = H.resolve(base, {'defaults': {'harness': 'codex'}}, 'bravo', None, av)
        self.assertEqual(r['permission'], 'workspace-write', 'global full alone: still the sandbox')
        conf = {'harnesses': {'enabled': ['codex'], 'engines': {'codex': {'binary': FAKE, 'permission': 'full'}}}}
        ad = H.adapter('codex', conf)
        st = ad.status()
        self.assertIn('full', st['manifest']['capabilities']['permission.levels'])
        self.assertEqual(st['manifest']['capabilities']['network.restrict'], 'none')
        r = H.resolve(conf, {'defaults': {'harness': 'codex'}}, 'bravo', None, {'codex': st})
        self.assertEqual((r['harness'], r['permission']), ('codex', 'full'))
        r = H.resolve(conf, {'defaults': {'harness': 'codex'}, 'security': {'permission': 'workspace-write'}}, 'bravo', None, {'codex': st})
        self.assertEqual(r['permission'], 'workspace-write', 'a project set lower still wins')
        argv = ad.command(st['manifest'], session_id='x' * 8, resume=False, permission='full')
        self.assertEqual(argv[argv.index('--sandbox') + 1], 'danger-full-access')
        for bad in ('bypass', '--yolo', '--dangerously'):
            self.assertNotIn(bad, ' '.join(argv))
        r = H.resolve(conf, {'defaults': {'harness': 'codex'}, 'security': {'network': 'none'}}, 'bravo', None, {'codex': st})
        self.assertEqual(r['decision'] != 'run', True, 'no-network project: Codex at full is not eligible')


if __name__ == '__main__':
    unittest.main()
