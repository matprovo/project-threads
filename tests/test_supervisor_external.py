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
        # One engine per project: these tests choose it in the project's settings (the install default
        # only seeds new projects). Changing it here = the person changing the project's engine.
        default = (extra.get('harnesses') or {}).get('default')
        if default:
            self.engine(default)

    def engine(self, harness):
        pj = self.root / 'projects' / 'demo' / 'project.json'
        p = json.loads(pj.read_text())
        p['defaults'] = {**(p.get('defaults') or {}), 'harness': harness}
        pj.write_text(json.dumps(p))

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
        self.assertEqual((rec['harness'], rec['bot'], rec['delegated_bot'], rec['resolved_by'], rec['permission']), ('claude-code', 'default', 'alice', 'project', 'workspace-write'))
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

    def test_follow_up_clears_blocked_and_reports_carry_the_current_engine(self):
        """GX10 recette 0.9.5: after a successful instruction the thread stayed « blocked » (the answer had
        no hermes-status block), and the coordinator still believed the engine of before. A new turn clears
        the waiting / blocked mark; every report states the project's engine as it is now."""
        self.directive()
        self.run_script()
        self.wait_run()
        self.run_script()
        (key, rec), = self.proj()['threads'].items()
        first = [x for x in self.sent() if '[THREAD REPORT' in x['text']][-1]['text']
        self.assertIn('Moteur du projet en ce moment : Claude Code.', first)
        self.coord.execute('INSERT INTO messages (session_id, role, content) VALUES (?,?,?)', ('main-1', 'user', first))
        self.coord.commit()
        # the previous turn ended blocked (e.g. a refused command)
        pj = self.root / 'projects' / 'demo' / 'project.json'
        p = json.loads(pj.read_text())
        p['threads'][key]['review'] = 'blocked'
        # meanwhile the person moved the project to Codex, with a model of their choice
        p['defaults'] = {**p['defaults'], 'harness': 'codex', 'harness_options': {'codex': {'model': 'gpt-6-astra'}}}
        pj.write_text(json.dumps(p))
        self.directive(text=FOLLOW)
        self.run_script()
        rec = self.proj()['threads'][key]
        self.assertEqual(rec['harness'], 'claude-code', 'an open thread keeps its engine')
        self.assertNotIn('review', rec, 'the new turn clears the blocked mark at once')
        self.wait_run(2)
        self.run_script()
        rec = self.proj()['threads'][key]
        self.assertEqual(rec['status'], 'idle')
        self.assertNotIn('review', rec, 'an answer without a status block leaves no stale « blocked »')
        import test_coordinator as TC
        self.assertEqual(TC.load().thread_bucket(rec), 'done')
        last = [x for x in self.sent() if '[THREAD REPORT' in x['text']][-1]['text']
        self.assertIn('Moteur du projet en ce moment : Codex (modèle gpt-6-astra).', last)
        self.assertIn('status=done', last)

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

    def _stuck(self, ref, minutes, done=True):
        self._placeholder(ref)
        pj = self.root / 'projects' / 'demo' / 'project.json'
        p = json.loads(pj.read_text())
        at = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - minutes * 60))
        p['threads']['thread-desk0001'].update(created_at=at, updated_at=at)
        if done:   # counted as handed off although nothing started (the 0.9.5 ledger case on hermes-dev)
            p['main']['delegated_refs'] = list(p['main'].get('delegated_refs') or []) + [ref]
        pj.write_text(json.dumps(p))

    def test_thread_that_never_starts_is_reported_not_left_in_progress(self):
        """hermes-dev: « Starting on Claude Code… » for an hour. A thread shown as starting whose directive
        nobody will start any more ends as an error, with a plain reason, reported to the coordinator."""
        self.directive(age=3600)
        ref = self._ref()
        self._stuck(ref, 60)
        self.run_script()
        rec = self.proj()['threads']['thread-desk0001']
        self.assertEqual((rec['status'], rec['harness_block']['state']), ('error', 'not_started'))
        self.assertIn('n’a jamais démarré sur Claude Code', rec['summary'])
        self.assertFalse(rec.get('run'), 'nothing launched behind the coordinator\'s back')
        self.assertEqual(self.runs(), [])
        self.run_script()
        reports = [x for x in self.sent() if '[THREAD REPORT thread=thread-desk0001' in x['text']]
        self.assertEqual(len(reports), 1)
        self.assertIn('status=error', reports[0]['text'])
        self.assertIn('jamais démarré', reports[0]['text'])
        self.assertNotIn('report_pending', self.proj()['threads']['thread-desk0001'])
        self.coord.execute('INSERT INTO messages (session_id, role, content) VALUES (?,?,?)', ('main-1', 'user', reports[0]['text']))
        self.coord.commit()
        self.run_script()
        self.assertEqual(len([x for x in self.sent() if '[THREAD REPORT thread=thread-desk0001' in x['text']]), 1, 'reported once')

    def test_queued_or_young_starting_thread_is_left_alone(self):
        # Young: the Desktop just showed it; nothing to say yet.
        self._stuck('deadbeef', 3)
        self.run_script()
        self.assertEqual(self.proj()['threads']['thread-desk0001']['status'], 'creating')
        # Old but its directive is still read by the passes: it is started, not failed.
        self.directive(age=3600)
        ref = self._ref()
        self._stuck(ref, 60, done=False)
        self.run_script()
        rec = self.proj()['threads']['thread-desk0001']
        self.assertEqual(rec['status'], 'active')
        self.assertTrue(rec.get('run'))
        self.wait_run()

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

    def _no_ledger(self):
        """A NEW coordinator conversation (Desktop restarted): main has no delegated_refs yet."""
        pj = self.root / 'projects' / 'demo' / 'project.json'
        p = json.loads(pj.read_text())
        p['main'].pop('delegated_refs', None)
        pj.write_text(json.dumps(p))

    def test_fresh_delegation_during_ledger_rebuild_still_starts(self):
        # Restart case: the ledger is rebuilt in the same second the coordinator delegates. The fresh
        # directive must not be recorded as done, else its thread stays « creating » forever.
        self._no_ledger()
        self.directive(age=1)
        ref = self._ref()
        self._placeholder(ref)
        self.run_script()
        p = self.proj()
        self.assertEqual(p['main']['delegated_refs'], [], 'a fresh directive is not history')
        self.assertIn('registre des consignes initialisé (0)', (self.root / 'retour.log').read_text())
        self.assertEqual(p['threads']['thread-desk0001']['status'], 'creating')
        self.run_script()                                   # next pass: the directive runs
        rec = self.proj()['threads']['thread-desk0001']
        self.assertEqual((rec['created_by'], rec['status']), ('supervisor', 'active'))
        self.assertTrue(rec.get('run'))
        self.assertIn(ref, self.proj()['main']['delegated_refs'])
        self.wait_run()
        self.assertEqual(len(self.runs()), 1)

    def test_directive_shown_by_the_desktop_is_never_seeded_even_when_older(self):
        # The pass came later than `settle`: the placeholder alone says the directive is not done.
        self._no_ledger()
        self.directive(age=600)
        self.directive(age=900, text='Ancien.\n```hermes-delegate\n{"bot":"alice","chantier":"Vieux","title":"Vieux","task":"Déjà fait."}\n```')
        ref = self._ref()
        self._placeholder(ref)
        self.run_script()
        refs = self.proj()['main']['delegated_refs']
        self.assertNotIn(ref, refs)
        self.assertEqual(len(refs), 1, 'the old directive, with no thread waiting, is history')
        self.run_script()
        self.assertTrue(self.proj()['threads']['thread-desk0001'].get('run'))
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

    def test_no_fallback_even_with_the_old_next_policy(self):
        # One engine per project: an engine that is not there makes the thread wait, it never moves on.
        self.settings({'harnesses': {'enabled': ['claude-code'], 'default': 'claude-code', 'on_unavailable': 'next',
                                     'engines': {'claude-code': {'binary': str(self.tmp / 'absent')}}}})
        self.directive()
        self._placeholder(self._ref())
        self.run_script()
        self.assertNotIn('harness_routes', self.proj()['main'])
        (key, rec), = self.proj()['threads'].items()
        self.assertEqual((key, rec['harness'], rec['review']), ('thread-desk0001', 'claude-code', 'awaiting_input'))
        self.run_script()
        self.assertEqual(self.creates(), [], 'never handed to Hermes Native')

    def test_placeholder_adopted_after_the_project_engine_changed(self):
        # The Desktop showed the thread on Claude Code, then the person moved the project to Hermes Native
        # before the supervisor's pass: the thread stays on the engine it was shown with.
        self.directive()
        self._placeholder(self._ref())
        self.engine('hermes-native')
        self.run_script()
        (key, rec), = self.proj()['threads'].items()
        self.assertEqual((key, rec['harness'], rec['created_by']), ('thread-desk0001', 'claude-code', 'supervisor'))
        self.assertEqual(self.creates(), [])
        self.wait_run()

    def test_second_directive_before_the_pass_folds_into_one_thread(self):
        self.directive()
        self._placeholder(self._ref())
        self.run_script()
        self.wait_run()
        self.run_script()
        from importlib import util
        spec = util.spec_from_file_location('retour_y', TS.SCRIPT)
        m = util.module_from_spec(spec)
        spec.loader.exec_module(m)
        ref2 = m.delegation_ref(m.parse_delegations(FOLLOW)[0])
        pj = self.root / 'projects' / 'demo' / 'project.json'
        p = json.loads(pj.read_text())
        p['threads']['thread-desk0002'] = {'session_id': None, 'bot': 'alice', 'harness': 'claude-code', 'status': 'creating',
                                           'title': 'Export', 'summary': '', 'created_by': 'desktop', 'ref': ref2, 'chantier': 'export-csv'}
        pj.write_text(json.dumps(p))
        self.directive(text=FOLLOW)
        self.run_script()
        self.assertEqual(list(self.proj()['threads']), ['thread-desk0001'], 'one chantier, one thread')
        self.wait_run(2)

    def test_api_billing_is_refused_in_subscription_mode(self):
        self.fake({'auth': {'authMethod': 'api_key'}})
        self.directive(text='```hermes-delegate\n{"bot":"alice","harness":"claude-code","task":"Fais X."}\n```')
        self.run_script()
        (key, rec), = self.proj()['threads'].items()
        self.assertEqual((rec['status'], rec['review'], rec['harness_block']['category']), ('idle', 'awaiting_input', 'auth_blocked'))
        self.assertEqual(self.runs(), [])


class Interchangeable(External):
    """Same contract, three engines: changing the project's engine touches no existing thread, each
    provider keeps its session, and neither the coordinator nor a message can pick another engine."""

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
        # a "harness" field written by the coordinator is ignored: the open Claude thread goes on, same session
        self.run_script()
        self.directive(text='```hermes-delegate\n{"bot":"alice","chantier":"Export CSV","harness":"codex","task":"Termine avec Codex."}\n```')
        self.run_script()
        threads = self.proj()['threads']
        self.assertEqual(set(threads), {k1, k2}, 'no new thread, no engine switch on an open thread')
        self.assertEqual(self.proj()['chantiers']['export-csv'], k1)
        self.wait_run(3)
        argv = self.runs()[-1]['argv']
        self.assertEqual(argv[argv.index('--resume') + 1], claude_sid)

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


class SeveralAtOnce(External):
    locals().update({n: None for n in dir(External) if n.startswith('test')})

    def test_threads_delegated_together_start_in_the_same_pass(self):
        blocks = ''.join('```hermes-delegate\n{"chantier":"Tache %d","title":"Tâche %d","task":"Lis le dossier %d."}\n```\n' % (i, i, i) for i in range(3))
        self.directive(text='J’ouvre trois fils.\n' + blocks)
        self.assertEqual(self.run_script(), 0)
        threads = self.proj()['threads']
        self.assertEqual(len(threads), 3, 'all three started in ONE pass, not one pass each')
        self.assertTrue(all(r.get('run') for r in threads.values()))
        self.wait_run(3)
        self.assertEqual(len(self.runs()), 3, 'each launched exactly once')
        self.run_script()
        self.assertEqual(len(self.runs()), 3, 'never launched twice')
