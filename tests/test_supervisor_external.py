"""Supervisor with an external engine (Claude Code through a fake `claude` CLI): the directive runs on
the service side, the thread keeps its provider session for follow-ups, the result is reported to the
coordinator once, and an unavailable engine is stated, never replaced in silence. Synthetic data only."""
import json
from pathlib import Path
import time
import unittest

import test_supervisor as TS

FAKE_CLAUDE = str(Path(__file__).resolve().parent / 'fake_claude.py')
FAKE_CODEX = str(Path(__file__).resolve().parent / 'fake_codex.py')
FAKE_AGY = str(Path(__file__).resolve().parent / 'fake_agy.py')
DIRECTIVE = 'Je confie ça.\n```hermes-delegate\n{"bot":"alice","chantier":"Export CSV","title":"Export","task":"Corrige l’export."}\n```'
FOLLOW = 'Suite.\n```hermes-delegate\n{"bot":"alice","chantier":"Export CSV","title":"Export","task":"Ajoute un test."}\n```'


class External(TS.Supervisor):
    locals().update({n: None for n in dir(TS.Supervisor) if n.startswith('test')})   # only this file's tests run here
    def setUp(self):
        super().setUp()
        self.env['HOME'] = str(self.tmp)
        self.settings({'harnesses': {'enabled': ['claude-code'], 'default': 'claude-code',
                                     'engines': {'claude-code': {'binary': FAKE_CLAUDE}}}})
        self.fake({})

    def settings(self, extra):
        (self.root / 'settings.json').write_text(json.dumps({'labels': {'alice': 'Alice', 'default': 'Coordo'}, 'language': 'fr', **extra}))

    def fake(self, cfg):
        (self.tmp / 'fake-claude.json').write_text(json.dumps(cfg))

    def claude_calls(self):
        p = self.tmp / 'claude-argv.log'
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    def runs(self):
        return [c for c in self.claude_calls() if '-p' in c['argv']]

    def wait_run(self, n=1):
        t0 = time.time()
        while time.time() - t0 < 15:
            exits = list((self.root / 'projects' / 'demo' / 'runs').glob('*.exit'))
            if len(exits) >= n:
                return
            time.sleep(0.1)
        self.fail('run did not finish')

    def test_directive_runs_on_claude_code_and_is_reported_once(self):
        self.directive()
        self.assertEqual(self.run_script(), 0)
        self.assertEqual(self.creates(), [], 'no Hermes Native thread for an external directive')
        (key, rec), = self.proj()['threads'].items()
        # Credited to the project's coordinator (the CLI answers in its name); the named bot is kept.
        self.assertEqual((rec['harness'], rec['bot'], rec['delegated_bot'], rec['resolved_by'], rec['permission']), ('claude-code', 'default', 'alice', 'global', 'workspace-write'))
        self.assertIsNone(rec['session_id'], 'no fake Hermes session for an external thread')
        sid = rec['harness_session']['session_id']
        self.assertEqual(self.proj()['chantiers'], {'export-csv': key})
        self.wait_run()
        argv = self.runs()[0]['argv']
        self.assertEqual(argv[argv.index('--session-id') + 1], sid)
        self.assertIn('--strict-mcp-config', argv)
        self.assertNotIn('ANTHROPIC_API_KEY', self.runs()[0]['env'])
        # The thread knows whose it is: a persona from the person's own engine config never renames it.
        first = json.loads((self.tmp / 'claude-prompts.log').read_text().splitlines()[0])
        self.assertTrue(first.startswith('Tu es Coordo, l’agent de ce projet'), first[:120])
        self.assertIn('le fil tourne sur Claude Code', first)
        self.run_script()                                   # settles the run, then reports it
        rec = self.proj()['threads'][key]
        self.assertEqual((rec['status'], rec['run_state']), ('idle', 'completed'))
        reports = [s for s in self.sent() if '[THREAD REPORT' in s['text']]
        self.assertEqual(len(reports), 1)
        self.assertIn('thread=%s bot=default status=done' % key, reports[0]['text'])
        self.assertIn('Export corrigé', reports[0]['text'])
        self.assertIn('Coordo · claude-code', reports[0]['text'])
        self.coord.execute('INSERT INTO messages (session_id, role, content) VALUES (?,?,?)', ('main-1', 'user', reports[0]['text']))
        self.coord.commit()
        self.run_script()
        self.assertEqual(len([s for s in self.sent() if '[THREAD REPORT' in s['text']]), 1, 'reported once')
        self.assertEqual(len(self.runs()), 1, 'never launched twice')
        # follow-up on the same chantier: same provider session resumed
        self.directive(text=FOLLOW)
        self.run_script()
        self.wait_run(2)
        argv = self.runs()[-1]['argv']
        self.assertEqual(argv[argv.index('--resume') + 1], sid)
        self.assertEqual(len(self.proj()['threads']), 1)

    def _ref(self):
        from importlib import util
        spec = util.spec_from_file_location('retour_x', TS.SCRIPT)
        m = util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m.delegation_ref(m.parse_delegations(DIRECTIVE)[0])

    def _placeholder(self, ref):
        pj = self.root / 'projects' / 'demo' / 'project.json'
        p = json.loads(pj.read_text())
        p.setdefault('threads', {})['thread-desk0001'] = {'session_id': None, 'bot': 'alice', 'harness': 'claude-code', 'status': 'creating',
                                                         'title': 'Export', 'summary': 'D\u00e9marrage', 'created_by': 'desktop', 'ref': ref, 'chantier': 'export-csv'}
        pj.write_text(json.dumps(p))

    def test_the_thread_the_desktop_already_shows_is_the_one_started(self):
        self.directive()
        self._placeholder(self._ref())
        self.run_script()
        (key, rec), = self.proj()['threads'].items()
        self.assertEqual(key, 'thread-desk0001', 'the placeholder key is kept: no second thread on the right')
        self.assertEqual((rec['harness'], rec['created_by'], rec['status']), ('claude-code', 'supervisor', 'active'))
        self.assertTrue(rec.get('run'))
        self.assertEqual(self.proj()['chantiers'], {'export-csv': 'thread-desk0001'})
        self.wait_run()

    def test_logged_out_engine_is_stated_and_waits_for_the_person(self):
        self.fake({'auth': {'authMethod': 'none'}, 'auth_code': 1})
        self.directive()
        self.run_script()
        (key, rec), = self.proj()['threads'].items()
        self.assertEqual(rec['review'], 'awaiting_input')
        self.assertEqual(rec['harness_block']['category'], 'auth_missing')
        self.assertIn('claude-code', rec['summary'])
        self.assertEqual(self.runs(), [], 'nothing launched')
        self.assertEqual(self.creates(), [], 'never replaced by another engine in silence')

    def test_fallback_next_hands_the_directive_to_hermes_native(self):
        self.settings({'harnesses': {'enabled': ['claude-code'], 'default': 'claude-code', 'on_unavailable': 'next',
                                     'engines': {'claude-code': {'binary': str(self.tmp / 'absent')}}}})
        self.directive()
        self._placeholder(self._ref())
        self.run_script()
        self.assertEqual(self.proj()['main']['harness_routes'].popitem()[1], 'hermes-native')
        self.assertNotIn('thread-desk0001', self.proj().get('threads', {}), 'the placeholder gives way to the native thread')
        self.run_script()
        self.assertEqual(len(self.creates()), 1, 'the native path created the thread')
        (key, rec), = self.proj()['threads'].items()
        self.assertNotIn('harness', rec)

    def test_api_billing_is_refused_in_subscription_mode(self):
        self.fake({'auth': {'authMethod': 'api_key'}})
        self.directive(text='```hermes-delegate\n{"bot":"alice","harness":"claude-code","task":"Fais X."}\n```')
        self.run_script()
        (key, rec), = self.proj()['threads'].items()
        self.assertEqual((rec['status'], rec['harness_block']['category']), ('error', 'auth_blocked'))
        self.assertEqual(self.runs(), [])


class Interchangeable(External):
    """Same contract, three engines: switching the default engine touches no existing thread; an explicit
    switch on a workstream opens a NEW thread linked to the old one, each provider keeps its session."""

    def test_switch_default_engine_and_explicit_switch_on_a_chantier(self):
        self.settings({'harnesses': {'enabled': ['claude-code', 'codex'], 'default': 'claude-code',
                                     'engines': {'claude-code': {'binary': FAKE_CLAUDE}, 'codex': {'binary': FAKE_CODEX}}}})
        self.directive()
        self.run_script()
        self.wait_run()
        self.run_script()
        (k1, r1), = self.proj()['threads'].items()
        claude_sid = r1['harness_session']['session_id']
        self.assertEqual((r1['harness'], r1['status']), ('claude-code', 'idle'))
        # the person changes the default engine in settings: nothing existing moves
        self.settings({'harnesses': {'enabled': ['claude-code', 'codex'], 'default': 'codex',
                                     'engines': {'claude-code': {'binary': FAKE_CLAUDE}, 'codex': {'binary': FAKE_CODEX}}}})
        self.directive(text='```hermes-delegate\n{"bot":"alice","chantier":"Doc","title":"Doc","task":"Écris la doc."}\n```')
        self.run_script()
        self.wait_run(2)
        k2 = next(k for k, r in self.proj()['threads'].items() if k != k1)
        self.assertEqual(self.proj()['threads'][k2]['harness'], 'codex')
        self.assertEqual(self.proj()['threads'][k1]['harness_session']['session_id'], claude_sid, 'old thread untouched')
        # explicit switch on the first workstream: a new codex thread continues it, the Claude one is kept
        self.run_script()
        self.directive(text='```hermes-delegate\n{"bot":"alice","chantier":"Export CSV","harness":"codex","task":"Termine avec Codex."}\n```')
        self.run_script()
        threads = self.proj()['threads']
        k3 = next(k for k in threads if k not in (k1, k2))
        self.assertEqual((threads[k3]['harness'], threads[k3]['continues_from']), ('codex', k1))
        self.assertEqual(self.proj()['chantiers']['export-csv'], k3)
        self.assertEqual(threads[k1]['harness_session']['session_id'], claude_sid)
        self.wait_run(3)
        codex_calls = [json.loads(l) for l in (self.tmp / 'codex-argv.log').read_text().splitlines() if '"exec"' in l and '--json' in l]
        self.assertNotIn('resume', codex_calls[-1]['argv'], 'a new provider session, explicitly a continuation')

    def test_move_to_antigravity_by_changing_only_the_default(self):
        engines = {'claude-code': {'binary': FAKE_CLAUDE}, 'codex': {'binary': FAKE_CODEX}, 'antigravity': {'binary': FAKE_AGY}}
        both = ['claude-code', 'codex', 'antigravity']
        self.settings({'harnesses': {'enabled': both, 'default': 'codex', 'engines': engines}})
        self.directive()
        self.run_script()
        self.wait_run()
        self.run_script()
        (k1, r1), = self.proj()['threads'].items()
        codex_sid = r1['harness_session']['session_id']
        # end of December: one setting changes, nothing else
        self.settings({'harnesses': {'enabled': both, 'default': 'antigravity', 'engines': engines}})
        self.directive(text='```hermes-delegate\n{"bot":"alice","chantier":"Doc","title":"Doc","task":"Écris la doc."}\n```')
        self.run_script()
        self.wait_run(2)
        self.run_script()
        threads = self.proj()['threads']
        k2 = next(k for k in threads if k != k1)
        self.assertEqual((threads[k2]['harness'], threads[k2]['status']), ('antigravity', 'idle'))
        self.assertTrue(threads[k2]['harness_session']['session_id'])
        self.assertEqual(threads[k1]['harness_session']['session_id'], codex_sid, 'the Codex thread keeps its session')
        agy = [json.loads(l) for l in (self.tmp / 'agy-argv.log').read_text().splitlines() if '"-p"' in l]
        self.assertTrue(agy and '--conversation' not in agy[-1]['argv'])
        # the same chantier goes on with Antigravity: same conversation resumed
        self.directive(text='```hermes-delegate\n{"bot":"alice","chantier":"Doc","task":"Ajoute un exemple."}\n```')
        self.run_script()
        self.wait_run(3)
        self.run_script()
        agy = [json.loads(l) for l in (self.tmp / 'agy-argv.log').read_text().splitlines() if '"-p"' in l]
        self.assertEqual(agy[-1]['argv'][agy[-1]['argv'].index('--conversation') + 1],
                         self.proj()['threads'][k2]['harness_session']['session_id'])
        # and back to Hermes Native as default: new work goes the native way, external threads stay
        self.settings({'harnesses': {'enabled': both, 'default': 'hermes-native', 'engines': engines}})
        self.directive(text='```hermes-delegate\n{"bot":"alice","chantier":"Tests","title":"Tests","task":"Ajoute des tests."}\n```')
        self.run_script()
        threads = self.proj()['threads']
        k4 = next(k for k in threads if k not in (k1, k2))
        self.assertNotIn('harness', threads[k4])
        self.assertEqual((threads[k1]['harness'], threads[k2]['harness']), ('codex', 'antigravity'))


class NativeUntouched(TS.Supervisor):
    locals().update({n: None for n in dir(TS.Supervisor) if n.startswith('test')})
    def test_without_harness_settings_nothing_changes(self):
        self.directive()
        self.run_script()
        (key, rec), = self.proj()['threads'].items()
        self.assertEqual(len(self.creates()), 1)
        self.assertNotIn('harness', rec)
        self.assertNotIn('harness_routes', self.proj()['main'])


if __name__ == '__main__':
    unittest.main()
