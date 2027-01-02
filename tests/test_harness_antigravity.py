"""Antigravity engine (scripts/pt_harness_antigravity.py) against a fake `agy` CLI: detection without a
documented --version, sign-in read from `agy usage --json`, API-billing providers refused in
subscription mode, mode/sandbox mapping (never --dangerously-skip-permissions), prompt as one
stream-json line on stdin, conversation id read from the events, resume, soft-deny notices counted,
errors and quotas. Never the real tool, never the network."""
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
FAKE = str(Path(__file__).parent / 'fake_agy.py')


class AgyBase(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.pdir = self.home / 'projects' / 'demo-c'
        self.pdir.mkdir(parents=True)
        self.work = self.home / 'work'
        self.work.mkdir()
        self.cfg({})

    def cfg(self, d):
        (self.home / 'fake-agy.json').write_text(json.dumps(d))

    def provider(self, name):
        d = self.home / '.gemini' / 'antigravity-cli'
        d.mkdir(parents=True, exist_ok=True)
        (d / 'settings.json').write_text(json.dumps({'modelProvider': name}))

    def ad(self, **opts):
        conf = {'harnesses': {'enabled': ['antigravity'], 'engines': {'antigravity': {'binary': FAKE, **opts}}}}
        env = {'PATH': os.environ.get('PATH', ''), 'HOME': str(self.home), 'GEMINI_API_KEY': 'AIzaXXXXXXXXXXXXXXXXXXXXXXXX',
               'AGY_ADC_AUTH': 'true', 'GOOGLE_APPLICATION_CREDENTIALS': '/x.json', 'HERMES_SECRET': 'z'}
        return H.adapter('antigravity', conf, env)

    def log(self):
        return [json.loads(l) for l in (self.home / 'agy-argv.log').read_text().splitlines()]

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


class Detection(AgyBase):
    def test_detect_auth_capabilities(self):
        st = self.ad().status()
        self.assertEqual(st['detect']['version'], '1.6.2')
        self.assertEqual((st['auth']['state'], st['auth']['method']), ('ok', 'google_account'))
        caps = st['manifest']['capabilities']
        self.assertTrue(caps['run.headless'] and caps['session.resume'] and caps['approvals.denials_reported'] and caps['usage.quota'])
        self.assertFalse(caps['session.preassign_id'])
        self.assertEqual(caps['permission.levels'], ['read-only', 'workspace-write', 'full'])
        self.assertEqual(caps['network.restrict'], 'unknown', 'a project that requires no network never picks it')

    def test_no_version_flag_still_detected_from_help(self):
        self.cfg({'version': None})
        st = self.ad().status()
        self.assertTrue(st['detect']['installed'])
        self.assertIsNone(st['detect']['version'])
        self.assertTrue(st['manifest']['capabilities']['run.headless'])

    def test_without_sandbox_only_full(self):
        self.cfg({'no_sandbox': True})
        self.assertEqual(self.ad().probe()['capabilities']['permission.levels'], ['full'])

    def test_sign_in_states_and_api_providers(self):
        self.cfg({'signed_in': False})
        self.assertEqual(self.ad().auth_status()['state'], 'missing')
        self.cfg({})
        self.provider('gemini')
        a = self.ad().auth_status()
        self.assertEqual((a['state'], a['reason']), ('blocked', 'not_subscription'))
        self.assertEqual(self.ad(auth_mode='api').auth_status()['state'], 'ok')

    def test_child_env_drops_api_credentials(self):
        self.ad().auth_status()
        env = self.log()[-1]['env']
        for k in ('GEMINI_API_KEY', 'AGY_ADC_AUTH', 'GOOGLE_APPLICATION_CREDENTIALS', 'HERMES_SECRET'):
            self.assertNotIn(k, env)


class Command(AgyBase):
    def test_mode_mapping_and_no_bypass(self):
        ad = self.ad(model='gemini-4-pro')
        m = ad.probe()
        ro = ad.command(m, session_id='x' * 8, resume=False, permission='read-only')
        self.assertEqual(ro[ro.index('--mode') + 1], 'plan')
        self.assertIn('--sandbox', ro)
        self.assertEqual(ro[ro.index('--input-format') + 1], 'stream-json')
        self.assertEqual(ro[ro.index('-p') + 1], '', 'the prompt is never on the command line')
        self.assertEqual(ro[ro.index('--model') + 1], 'gemini-4-pro')
        ww = ad.command(m, session_id='x' * 8, resume=False, permission='workspace-write')
        self.assertEqual(ww[ww.index('--mode') + 1], 'accept-edits')
        full = ad.command(m, session_id='x' * 8, resume=False, permission='full')
        self.assertEqual(full[full.index('--mode') + 1], 'auto')
        for argv in (ro, ww, full):
            self.assertNotIn('--dangerously-skip-permissions', argv)
        r = ad.command(m, session_id='c3b66b04-872b-4fbe-a3a4-058a026ef20a', resume=True, permission='workspace-write')
        self.assertEqual(r[-2:], ['--conversation', 'c3b66b04-872b-4fbe-a3a4-058a026ef20a'])
        with self.assertRaises(H.HarnessError):
            ad.command(m, session_id='; rm -rf /', resume=True, permission='workspace-write')

    def test_stdin_is_one_stream_json_line(self):
        line = self.ad().stdin_payload('Bonjour "à" toi')
        self.assertTrue(line.endswith('\n') and line.count('\n') == 1)
        self.assertEqual(json.loads(line), {'event': 'user', 'message': {'content': 'Bonjour "à" toi'}})


class Runs(AgyBase):
    def test_completed_conversation_from_events_and_resume(self):
        run, end = self.run_once('ok')
        self.assertIsNone(run['session_id'], 'agy does not take a pre-assigned id')
        self.assertEqual(end['state'], 'completed')
        self.assertTrue(H.UUID_RE.match(end['session_id']))
        self.assertIn('Export corrigé (antigravity)', H.result_text(end))
        self.assertEqual(end['usage']['output_tokens'], 7)
        self.assertEqual(json.loads(self.log()[-1]['stdin'])['message']['content'], 'Corrige l’export')
        self.assertNotIn('Corrige', ' '.join(self.log()[-1]['argv']))
        _, end2 = self.run_once('ok', session_id=end['session_id'])
        self.assertEqual(end2['session_id'], end['session_id'])
        self.assertIn('--conversation', self.log()[-1]['argv'])
        self.assertEqual(self.log()[-1]['cwd'], str(self.work))
        self.assertFalse(list((self.pdir / 'runs').glob('*.prompt')), 'prompt file removed after the run')

    def test_soft_denied_is_visible(self):
        _, end = self.run_once('denied')
        self.assertEqual(end['state'], 'completed')
        self.assertEqual(end.get('denials'), 1, 'a soft-denied action never hides behind exit 0')

    def test_auto_denied_empty_turn_is_blocked_not_completed(self):
        # agy 1.6.2: SUCCESS / exit 0 / empty response after an auto-denied shell command (FreeFall, GX10).
        _, end = self.run_once('denied_empty')
        self.assertEqual((end['state'], end['error']['category']), ('failed', 'permission_denied'))
        self.assertGreaterEqual(end['denials'], 1)
        self.assertIn('Bash', end['denied_tools'])
        self.assertTrue(any(t.startswith('run_command(git clone') for t in end['denied_tools']), end['denied_tools'])
        text = H.result_text(end)
        self.assertNotIn('Terminé sans texte de résultat', text)
        self.assertIn('permission_denied', text)
        self.assertIn('Permission « full »', text)
        self.assertIn('"state": "blocked"', text)
        self.assertIn('blocked', H.result_text(end, 'en'))

    def test_full_mode_refused_by_apparmor_is_reported_as_sandbox_not_permission(self):
        # GX10 2026-12-26: `--mode auto` asked, agy cannot build its sandbox (AppArmor userns), falls back to the
        # default mode and auto-denies a command. The report names the real cause, never a bypass.
        _, end = self.run_once('no_userns', permission='full')
        self.assertIn('auto', end['argv'])
        self.assertNotIn('--dangerously-skip-permissions', end['argv'])
        self.assertEqual((end['state'], end['error']['category']), ('failed', 'sandbox'))
        self.assertEqual(end['mode_degraded']['requested'], 'auto')
        self.assertIn('AppArmor', end['mode_degraded']['detail'])
        text = H.result_text(end)
        self.assertIn('(bloqué, sandbox)', text)
        self.assertIn('Changer le modèle ou le plafond n’y fait rien', text)
        self.assertIn('"state": "blocked"', text)
        self.assertNotIn('permission_denied', text)

    def test_full_mode_refused_but_no_tool_needed_still_completes_with_a_note(self):
        _, end = self.run_once('no_userns_ok', permission='full')
        self.assertEqual(end['state'], 'completed')
        text = H.result_text(end)
        self.assertTrue(text.startswith('TEST OBSIDIAN OK'), text)
        self.assertIn('Mode demandé « auto » non appliqué', text)

    def test_streamed_answer_is_kept_when_response_is_empty(self):
        _, end = self.run_once('streamed')
        self.assertEqual(end['state'], 'completed')
        self.assertEqual(H.result_text(end), 'Analyse terminée.')

    def test_empty_answer_says_why(self):
        _, end = self.run_once('empty')
        self.assertEqual(end['state'], 'completed')
        text = H.result_text(end)
        self.assertTrue(text.startswith('Terminé sans texte de résultat : le moteur n’a renvoyé aucune réponse'), text)
        self.assertIn('7 jetons produits', text)

    def test_limit_auth_model_crash(self):
        _, end = self.run_once('limit')
        self.assertEqual((end['state'], end['error']['category']), ('blocked_quota', 'quota'))
        _, end = self.run_once('auth')
        self.assertEqual((end['state'], end['error']['category']), ('blocked_auth', 'auth'))
        _, end = self.run_once('unknown_model')
        self.assertEqual((end['state'], end['error']['category']), ('failed', 'model_not_found'))
        _, end = self.run_once('crash')
        self.assertEqual((end['state'], end['error']['category'], end['exit_code']), ('failed', 'harness_crash', 139))

    def test_cancel(self):
        self.cfg({'scenario': 'slow'})
        ad = self.ad()
        run = H.start(self.pdir, ad, ad.probe(), thread='thread-abcdef012345', bot='bravo', prompt='x', cwd=str(self.work), permission='read-only')
        t0 = time.time()
        while time.time() - t0 < 10 and H.poll(self.pdir, run['id'], ad)['state'] != 'running':
            time.sleep(0.1)
        time.sleep(0.3)
        (self.pdir / 'runs' / (run['id'] + '.cancel')).write_text('now')
        t0 = time.time()
        while time.time() - t0 < 10:
            end = H.poll(self.pdir, run['id'], ad)
            if end['state'] in H.TERMINAL:
                break
            time.sleep(0.1)
        self.assertEqual(end['state'], 'canceled')


class PlanFile(AgyBase):
    """agy 1.6.5 --mode plan answers 'Le plan est prêt dans [implementation_plan.md](file://…/brain/<conv>/…)'
    (seen on the GX10, 2026-12-30): the plan reaches the coordinator inline, never another folder."""
    def test_plan_file_inlined_for_this_conversation_only(self):
        sid = 'f0c11963-dc53-47da-9426-d2af0703e50f'
        brain = self.home / '.gemini' / 'antigravity-cli' / 'brain'
        (brain / sid).mkdir(parents=True)
        (brain / sid / 'implementation_plan.md').write_text('# Plan\n1. lire README')
        (brain / 'other').mkdir()
        (brain / 'other' / 'secret.md').write_text('NOPE')
        (brain / sid / 'link.md').symlink_to(brain / 'other' / 'secret.md')
        base = 'file://%s' % brain
        text = ('Le plan est prêt dans [implementation_plan.md](%s/%s/implementation_plan.md), voir aussi '
                '[s](%s/other/secret.md) et [l](%s/%s/link.md).' % (base, sid, base, base, sid))
        run = {'session_id': sid, 'exit_code': 0, 'result': {'status': 'SUCCESS', 'result': text}}
        self.assertEqual(self.ad().final_state(run), ('completed', None))
        out = run['result']['result']
        self.assertTrue(out.startswith(text))
        self.assertIn('**implementation_plan.md**\n\n# Plan\n1. lire README', out)
        self.assertNotIn('NOPE', out, 'another conversation or a symlink is never read')


class Resolution(AgyBase):
    def test_default_switch_and_security(self):
        conf = {'harnesses': {'enabled': ['antigravity'], 'default': 'antigravity', 'engines': {'antigravity': {'binary': FAKE}}}}
        av = {'antigravity': self.ad().status()}
        r = H.resolve(conf, {'defaults': {'harness': 'antigravity'}}, 'bravo', None, av)
        self.assertEqual((r['harness'], r['resolved_by']), ('antigravity', 'project'))
        self.assertEqual(H.seed_engine(conf), 'antigravity', 'the install default seeds new projects')
        r = H.resolve(conf, {'defaults': {'harness': 'antigravity'}, 'security': {'network': 'none'}}, 'bravo', None, av)
        self.assertEqual((r['decision'], r['refused']['harness']), ('ask', 'antigravity'), 'network cannot be enforced: waits, never replaced')


if __name__ == '__main__':
    unittest.main()
