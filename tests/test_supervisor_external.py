"""Supervisor with an external engine (Claude Code through a fake `claude` CLI): the directive runs on
the service side, the thread keeps its provider session for follow-ups, the result is reported to the
coordinator once, and an unavailable engine is stated, never replaced in silence. Synthetic data only."""
import json
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
import unittest

import test_supervisor as TS

FAKE_CLAUDE = str(Path(__file__).resolve().parent / 'fake_claude.py')
FAKE_CODEX = str(Path(__file__).resolve().parent / 'fake_codex.py')
FAKE_AGY = str(Path(__file__).resolve().parent / 'fake_agy.py')
DIRECTIVE = 'Je confie ça.\n```hermes-delegate\n{"bot":"alice","chantier":"Export CSV","title":"Export","task":"Corrige l’export."}\n```'
FOLLOW = 'Suite.\n```hermes-delegate\n{"bot":"alice","chantier":"Export CSV","title":"Export","task":"Ajoute un test."}\n```'


def plugin_copy_without_account_rule(dest: Path) -> Path:
    """A copy of the plugin's scripts whose account rule (scripts/pt_claude_account.py) lets Claude Code run.
    The supervisor's own behaviour with an external engine is tested on it; the rule itself (every Claude Code
    turn refused while Hermes cannot hand over the chosen account) is tested on the real scripts in
    tests/test_claude_account.py."""
    root = Path(__file__).resolve().parent.parent
    shutil.copytree(root / 'scripts', dest / 'scripts', ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copy(root / 'plugin.yaml', dest / 'plugin.yaml')
    ca = dest / 'scripts' / 'pt_claude_account.py'
    text = ca.read_text(encoding='utf-8')
    assert "ENGINES = ('claude-code',)" in text
    ca.write_text(text.replace("ENGINES = ('claude-code',)", "ENGINES = ()"), encoding='utf-8')
    return dest / 'scripts' / 'project-retour.py'


class External(TS.Supervisor):
    locals().update({n: None for n in dir(TS.Supervisor) if n.startswith('test')})   # only this file's tests run here
    def setUp(self):
        super().setUp()
        self.script = plugin_copy_without_account_rule(self.tmp / 'plugin')
        self.env['HOME'] = str(self.tmp)
        self.settings({'harnesses': {'enabled': ['claude-code'], 'default': 'claude-code',
                                     'engines': {'claude-code': {'binary': FAKE_CLAUDE}}}})
        self.fake({})

    def run_script(self, *args, code=0):
        r = subprocess.run([sys.executable, '-I', str(self.script), *args], env={**self.env, 'FAKE_CODE': str(code)},
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout, '', 'a no-agent cron job delivers stdout: it must stay empty')
        return r.returncode

    def settings(self, extra):
        # These tests drive the one-process-per-turn path, chosen explicitly: with no explicit choice a Claude
        # Code thread is live (runner) and never falls back to this path when the runner is absent.
        eng = ((extra.get('harnesses') or {}).get('engines') or {}).get('claude-code')
        if isinstance(eng, dict):
            eng.setdefault('transport', 'print')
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

    def desktop_request(self, session='main-1'):
        key = 'thread-parallel-123'
        task = 'Prépare une synthèse.'
        h = 0x811c9dc5
        for byte in (key + '\n' + task).encode():
            h = ((h ^ byte) * 0x01000193) & 0xffffffff
        doc = self.proj()
        doc['threads'][key] = dict(chantier=key, bot='default', harness='claude-code', created_by='desktop',
                                   ref='%08x' % h, status='creating', desktop_request=dict(
                                       task=task, session=session, workdir='', binding=''))
        (self.root / 'projects/demo/project.json').write_text(json.dumps(doc))
        return key

    def test_parallel_desktop_thread_without_coordinator_reply(self):
        key = self.desktop_request()
        self.assertEqual(self.run_script(), 0)
        self.wait_run()
        self.assertEqual(self.proj()['chantiers'], {key: key})
        self.assertNotIn('desktop_request', self.proj()['threads'][key])
        self.assertEqual(self.run_script(), 0)
        self.assertEqual(len(self.runs()), 1)
        self.assertEqual(self.creates(), [])
        self.assertEqual(len([s for s in self.sent() if '[THREAD REPORT' in s['text']]), 1)

    def test_parallel_desktop_thread_rejects_changed_coordinator(self):
        key = self.desktop_request('other-session')
        self.assertEqual(self.run_script(), 0)
        self.assertEqual(self.proj()['threads'][key]['status'], 'error')
        self.assertEqual(self.runs(), [])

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
        # Changing the default must not relocate an existing provider session.
        other = self.tmp / 'new-workspace'
        other.mkdir()
        pj = self.root / 'projects' / 'demo' / 'project.json'
        pj.write_text(json.dumps({**self.proj(), 'workdir': str(other)}))
        self.assertEqual(self.runs()[0]['cwd'], rec['cwd'])
        self.directive(text=FOLLOW)
        self.run_script()
        self.wait_run(2)
        argv = self.runs()[-1]['argv']
        self.assertEqual(argv[argv.index('--resume') + 1], sid)
        self.assertEqual(self.runs()[-1]['cwd'], rec['cwd'])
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

    def killed_pass(self, before):
        """One pass whose supervisor gets SIGKILL inside HX.start(), just before the given line."""
        self.directive()
        stage = self.tmp / 'killed'
        shutil.copytree(self.script.parent, stage)
        src = (stage / 'pt_harness.py').read_text(encoding='utf-8')
        self.assertEqual(src.count(before), 1)
        (stage / 'pt_harness.py').write_text(src.replace(before, '    os.kill(os.getpid(), signal.SIGKILL)\n' + before), encoding='utf-8')
        killed = subprocess.run([sys.executable, '-I', str(stage / TS.SCRIPT.name)], env=self.env, capture_output=True, timeout=60)
        self.assertEqual(killed.returncode, -signal.SIGKILL)
        (key, t), = self.proj()['threads'].items()
        self.assertEqual((t['status'], t.get('run')), ('creating', None))
        rec, = (self.root / 'projects' / 'demo' / 'runs').glob('r-*.json')
        return key, rec

    def assert_settled_once(self, key, rec, status, state, launches):
        self.run_script()                                    # one pass is enough
        t = self.proj()['threads'][key]
        self.assertEqual((t['status'], t.get('run_state'), t.get('run'), t.get('runs')), (status, state, rec.stem, [rec.stem]))
        self.run_script()
        self.run_script()
        self.assertEqual(len(self.proj()['threads']), 1)
        self.assertEqual(len(self.runs()), launches, 'never relaunched')
        self.assertEqual(len(list(rec.parent.glob('r-*.json'))), 1)
        self.assertEqual(len([s for s in self.sent() if '[THREAD REPORT' in s['text']]), 1, 'reported once')

    def test_supervisor_killed_before_the_engine_started(self):
        key, rec = self.killed_pass("    pfile = d / ('%s.prompt' % rid)\n")
        # Supervisor back long after: past poll()'s 5 s grace and past INFLIGHT_SECONDS.
        run = {**json.loads(rec.read_text()), 'started_at': '2026-01-01T00:00:00Z'}
        rec.write_text(json.dumps(run))
        pj = self.root / 'projects' / 'demo' / 'project.json'
        p = self.proj()
        p['threads'][key]['created_at'] = run['started_at']
        pj.write_text(json.dumps(p))
        self.assert_settled_once(key, rec, 'error', 'unknown', 0)

    def test_supervisor_killed_after_the_engine_started(self):
        key, rec = self.killed_pass("    run['wrapper_pid'] = p.pid\n")
        self.wait_run()
        self.assert_settled_once(key, rec, 'idle', 'completed', 1)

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

    def test_antigravity_engine_ceiling_applies_to_new_and_existing_threads(self):
        engines = {'antigravity': {'binary': FAKE_AGY}}
        self.settings({'harnesses': {'enabled': ['antigravity'], 'default': 'antigravity', 'engines': engines}})
        self.directive()
        self.run_script()
        self.wait_run()
        self.run_script()
        (key, rec), = self.proj()['threads'].items()
        self.assertEqual(rec['permission'], 'workspace-write')
        agy = [json.loads(l) for l in (self.tmp / 'agy-argv.log').read_text().splitlines() if '"-p"' in l]
        self.assertEqual(agy[-1]['argv'][agy[-1]['argv'].index('--mode') + 1], 'accept-edits')
        self.assertIn('--sandbox', agy[-1]['argv'])
        # The person sets Antigravity to Full: the SAME thread's next turn runs `--mode auto` (no sandbox),
        # never at the level recorded when the thread was created; never --dangerously-skip-permissions.
        self.settings({'harnesses': {'enabled': ['antigravity'], 'default': 'antigravity',
                                     'engines': {'antigravity': {'binary': FAKE_AGY, 'permission': 'full'}}}})
        self.directive(text=FOLLOW)
        self.run_script()
        self.wait_run(2)
        self.run_script()
        agy = [json.loads(l) for l in (self.tmp / 'agy-argv.log').read_text().splitlines() if '"-p"' in l]
        argv = agy[-1]['argv']
        self.assertEqual(argv[argv.index('--mode') + 1], 'auto')
        self.assertNotIn('--sandbox', argv)
        self.assertNotIn('--dangerously-skip-permissions', argv)
        self.assertIn('--conversation', argv, 'same conversation resumed')
        self.assertEqual(self.proj()['threads'][key]['permission'], 'full')
        # A project set lower still wins, for the existing thread too.
        pj = self.root / 'projects' / 'demo' / 'project.json'
        p = json.loads(pj.read_text())
        p['security'] = {'permission': 'read-only'}
        pj.write_text(json.dumps(p))
        self.directive(text=FOLLOW.replace('Ajoute un test.', 'Ajoute un autre test.'))
        self.run_script()
        self.wait_run(3)
        agy = [json.loads(l) for l in (self.tmp / 'agy-argv.log').read_text().splitlines() if '"-p"' in l]
        self.assertEqual(agy[-1]['argv'][agy[-1]['argv'].index('--mode') + 1], 'plan')


    def test_antigravity_person_follow_up_new_model_same_conversation(self):
        """Recette GX10 2026-12-30: the person changes the thread's model and writes to it. The next turn is
        `--model <new> --conversation <same>`, and the thread card shows this turn's outcome."""
        self.settings({'harnesses': {'enabled': ['antigravity'], 'default': 'antigravity',
                                     'engines': {'antigravity': {'binary': FAKE_AGY}}}})
        self.directive()
        self.run_script()
        self.wait_run()
        self.run_script()
        (key, rec), = self.proj()['threads'].items()
        sid = rec['harness_session']['session_id']
        pj = self.root / 'projects' / 'demo' / 'project.json'
        p = json.loads(pj.read_text())
        p['threads'][key].update(harness_model='gemini-4-neon-low', pending_followups=[
            {'ref': 'person-1', 'task': 'Vérifie encore SUITE42', 'from': 'person', 'at': '2026-12-30T00:00:00Z'}])
        pj.write_text(json.dumps(p))
        self.run_script()
        self.wait_run(2)
        self.run_script()
        agy = [json.loads(l) for l in (self.tmp / 'agy-argv.log').read_text().splitlines() if '"-p"' in l]
        argv = agy[-1]['argv']
        self.assertEqual(argv[argv.index('--model') + 1], 'gemini-4-neon-low')
        self.assertEqual(argv[argv.index('--conversation') + 1], sid)
        rec = self.proj()['threads'][key]
        self.assertEqual(rec['harness_session']['session_id'], sid, 'same thread, same conversation')
        self.assertEqual(len(self.proj()['threads']), 1, 'never a new thread')
        self.assertIn('SUITE42', rec['summary'], 'the card shows the latest turn, not the first one')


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


class ExternalParityAndWorktrees(External):
    locals().update({n: None for n in dir(External) if n.startswith('test')})

    def _init_git_workdir(self):
        repo = self.tmp / 'repo'
        repo.mkdir(exist_ok=True)
        g = lambda *a: subprocess.run(['git', '-C', str(repo), *a], check=True, capture_output=True)
        g('init', '-q', '-b', 'main')
        g('-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-q', '--allow-empty', '-m', 'init')
        pj = self.root / 'projects' / 'demo' / 'project.json'
        p = json.loads(pj.read_text())
        p['workdir'] = str(repo)
        pj.write_text(json.dumps(p))
        return repo

    def test_threads_overview_includes_external_threads_without_top_level_session_id(self):
        from importlib import util
        spec = util.spec_from_file_location('retour_ov', TS.SCRIPT)
        m = util.module_from_spec(spec)
        spec.loader.exec_module(m)
        threads = {
            'thread-native': {'session_id': 's1', 'bot': 'alice', 'title': 'Native', 'status': 'active', 'updated_at': '2026-12-01T00:00:02Z'},
            'thread-codex': {'session_id': None, 'harness': 'codex', 'bot': 'alice', 'title': 'Codex WT', 'status': 'active', 'updated_at': '2026-12-01T00:00:03Z'},
            'thread-direct': {'session_id': None, 'harness': 'antigravity', 'bot': '', 'title': 'Direct AGY', 'status': 'idle', 'updated_at': '2026-12-01T00:00:01Z'},
        }
        ov = m.threads_overview('fr', threads, 'thread-native', {'labels': {'alice': 'Alice'}}, now=m.to_epoch('2026-12-01T00:05:00Z'))
        self.assertIn('Codex WT (Alice)', ov)
        self.assertIn('Direct AGY (antigravity)', ov)
        self.assertNotIn('Native', ov)

    def test_codex_and_antigravity_print_threads_get_worktrees_unless_disabled(self):
        repo = self._init_git_workdir()
        for engine, binary, chantier in [('codex', FAKE_CODEX, 'Wt Codex'), ('antigravity', FAKE_AGY, 'Wt Agy')]:
            self.settings({'harnesses': {'enabled': [engine], 'default': engine,
                                         'engines': {engine: {'binary': binary}}}})
            self.directive(text='```hermes-delegate\n{"bot":"alice","chantier":"%s","title":"%s","task":"Fais un test."}\n```' % (chantier, chantier))
            self.run_script()
            self.wait_run()
            self.run_script()
        threads = list(self.proj()['threads'].values())
        self.assertEqual(len(threads), 2)
        for rec in threads:
            self.assertEqual(rec['transport'], 'print')
            self.assertIn('worktree', rec, rec['harness'])
            self.assertTrue(rec['worktree']['branch'].startswith('threads/'))
            self.assertEqual(rec['cwd'], rec['worktree']['cwd'])
            self.assertTrue(Path(rec['worktree']['path']).is_dir())
        # Disabled per project: new thread works directly in workdir without worktree
        pj = self.root / 'projects' / 'demo' / 'project.json'
        p = json.loads(pj.read_text())
        p['security'] = {**(p.get('security') or {}), 'worktrees': 'off'}
        pj.write_text(json.dumps(p))
        self.directive(text='```hermes-delegate\n{"bot":"alice","chantier":"No Wt","title":"No Wt","task":"Sans worktree."}\n```')
        self.run_script()
        self.wait_run()
        nowt = next(r for r in self.proj()['threads'].values() if r.get('chantier') == 'no-wt')
        self.assertNotIn('worktree', nowt)
        self.assertEqual(nowt['cwd'], str(repo))
