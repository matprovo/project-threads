"""Supervisor (scripts/project-retour.py, Desktop closed): one pass at a time, new threads created
through the canonical gateway path, never twice, never a delegation an open Desktop reserved.

Temporary Hermes databases and a fake `hermes` CLI; synthetic profiles only."""
import json
import os
from pathlib import Path
import re
import sys
import time
import unittest

from test_retour import Base, SCRIPT

FAKE_CREATE = r'''
import json, os, sys
args = sys.argv[1:]
q = args[args.index('--query-file') + 1]
text = open(q, encoding='utf-8').read()
with open(os.environ['FAKE_LOG'], 'a', encoding='utf-8') as f:
    f.write(json.dumps({'argv': args, 'text': text}) + '\n')
if '--create-if-missing' in args and os.environ.get('FAKE_NO_SESSION') != '1':
    print('Session: stored-new-1', file=sys.stderr, flush=True)
sys.exit(int(os.environ.get('FAKE_CODE', '0')))
'''

DIRECTIVE = 'Je confie ça.\n```hermes-delegate\n{"bot":"alice","chantier":"Export CSV","title":"Export","task":"Corrige l’export."}\n```'


class Supervisor(Base):
    def setUp(self):
        super().setUp()
        (self.tmp / 'fake_hermes.py').write_text(FAKE_CREATE)
        (self.root / 'projects' / 'demo' / 'CONTEXT.md').write_text('# Démo\nObjectif synthétique.\n')
        (self.root / 'projects' / 'demo' / 'MEMORY.md').write_text('- Toujours écrire un test.\n')
        self.write({}, refs=[])

    def write(self, threads, refs=None, inflight=None, chantiers=None):
        main = {'session_id': 'main-1', 'bot': 'default'}
        if refs is not None:
            main['delegated_refs'] = refs
        if inflight:
            main['delegations_inflight'] = inflight
        (self.root / 'projects' / 'demo' / 'project.json').write_text(json.dumps({
            'id': 'demo', 'name': 'Démo', 'bots': ['alice'], 'main': main, 'coordinator_bot': 'default',
            'threads': threads, 'chantiers': chantiers or {}}))

    def proj(self):
        return json.loads((self.root / 'projects' / 'demo' / 'project.json').read_text())

    def directive(self, age=600, text=DIRECTIVE):
        self.coord.execute('INSERT INTO messages (session_id, role, content, finish_reason, timestamp) VALUES (?,?,?,?,?)',
                           ('main-1', 'assistant', text, 'stop', time.time() - age))
        self.coord.commit()

    def creates(self):
        return [s for s in self.sent() if '--create-if-missing' in s['argv']]

    def test_new_thread_created_once_with_context_through_the_gateway_cli(self):
        self.directive()
        self.assertEqual(self.run_script(), 0)
        c = self.creates()
        self.assertEqual(len(c), 1)
        argv = c[0]['argv']
        self.assertEqual(argv[:2], ['-p', 'alice'])
        self.assertEqual(argv[argv.index('-c') + 1], 'Démo · Export')
        self.assertEqual(argv[argv.index('--source') + 1], 'desktop')
        self.assertIn('--in', argv)
        self.assertTrue(c[0]['text'].startswith('[Contexte du projet Démo — CONTEXT.md]\n'))
        self.assertIn('Objectif synthétique.', c[0]['text'])
        self.assertIn('- Toujours écrire un test.', c[0]['text'])
        self.assertTrue(c[0]['text'].endswith('Corrige l’export.'))
        p = self.proj()
        (key, rec), = p['threads'].items()
        self.assertEqual((rec['session_id'], rec['status'], rec['bot'], rec['created_by']), ('stored-new-1', 'active', 'alice', 'supervisor'))
        self.assertTrue(rec['report_pending'], 'its end is reported to the coordinator like a Desktop thread')
        self.assertEqual(p['chantiers'], {'export-csv': key})
        self.assertEqual(len(p['main']['delegated_refs']), 1)
        self.assertNotIn('delegations_inflight', p['main'])
        self.run_script()
        self.assertEqual(len(self.creates()), 1, 'never created twice')
        st = json.loads((self.root / 'supervisor.status.json').read_text())
        self.assertEqual(st['threads_started'], 0, 'second pass started nothing')

    def test_recent_directive_is_left_to_an_open_desktop(self):
        self.directive(age=20)
        self.run_script()
        self.assertEqual(self.creates(), [])

    def test_a_delegation_reserved_by_a_desktop_is_skipped(self):
        self.directive()
        from importlib import util
        spec = util.spec_from_file_location('retour_s', SCRIPT)
        m = util.module_from_spec(spec)
        spec.loader.exec_module(m)
        ref = m.delegation_ref(m.parse_delegations(DIRECTIVE)[0])
        until = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() + 300))
        self.write({}, refs=[], inflight={ref: {'by': 'desktop:abc', 'until': until}})
        self.run_script()
        self.assertEqual(self.creates(), [])
        self.assertIn('desktop:abc', (self.root / 'retour.log').read_text())

    def test_unconfirmed_creation_is_reconciled_then_marked_uncertain_not_retried(self):
        self.directive()
        self.env['FAKE_NO_SESSION'] = '1'
        r = __import__('subprocess').run([sys.executable, '-I', str(SCRIPT), '--new-thread-settle', '60'],
                                         env={**self.env, 'FAKE_CODE': '0'}, capture_output=True, text=True, timeout=90)
        self.assertEqual(r.stdout, '')
        (key, rec), = self.proj()['threads'].items()
        self.assertEqual(rec['status'], 'creating')
        # the session line shows up later in the launch log: next pass adopts it
        (self.root / '.retour-queue' / (key + '.err')).write_text('Session: stored-late-7\n')
        self.env.pop('FAKE_NO_SESSION')
        self.run_script()
        rec = self.proj()['threads'][key]
        self.assertEqual((rec['session_id'], rec['status']), ('stored-late-7', 'active'))
        self.assertEqual(len(self.creates()), 1)

    def test_creation_refused_by_hermes_ends_the_thread_in_error_not_creating(self):
        self.directive()
        self.env['FAKE_NO_SESSION'] = '1'
        __import__('subprocess').run([sys.executable, '-I', str(SCRIPT), '--new-thread-settle', '1'],
                                     env={**self.env, 'FAKE_CODE': '0'}, capture_output=True, text=True, timeout=90)
        (key, rec), = self.proj()['threads'].items()
        self.assertEqual(rec['status'], 'creating')
        (self.root / '.retour-queue' / (key + '.err')).write_text(
            "No session found matching 'demo · X' and a new titled session could not be created.\n")
        self.run_script()
        rec = self.proj()['threads'][key]
        self.assertEqual((rec['session_id'], rec['status']), (None, 'error'))
        self.assertNotIn('report_pending', rec, 'no session: nothing will ever be reported from it')
        self.assertIn('could not be created', rec['summary'])
        self.assertEqual(len(self.creates()), 1, 'never launched twice')

    def test_old_uncertain_thread_proven_not_created_no_longer_blocks_a_new_delegation(self):
        # Real GX10: a thread left uncertain_create (its launch log says nothing was created) blocked every
        # later delegation to the same bot and title ("déjà en cours de création" on each pass).
        stamp = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - 3600))
        self.write({'thread-dead00000001': {'session_id': None, 'bot': 'alice', 'status': 'uncertain_create', 'title': 'Export',
                                            'created_by': 'supervisor', 'ref': 'old-ref', 'created_at': stamp,
                                            'updated_at': stamp, 'report_pending': True}}, refs=['old-ref'])
        q = self.root / '.retour-queue'
        q.mkdir(exist_ok=True)
        (q / 'thread-dead00000001.err').write_text('No session found matching x and a new titled session could not be created.\n')
        self.directive()
        self.run_script()
        p = self.proj()
        self.assertEqual(p['threads']['thread-dead00000001']['status'], 'error')
        self.assertNotIn('report_pending', p['threads']['thread-dead00000001'])
        self.assertEqual(len(self.creates()), 1, 'the new delegation gets its thread')

    def test_dry_run_never_rewrites_a_thread_being_reconciled(self):
        stamp = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - 3600))
        self.write({'thread-dead00000002': {'session_id': None, 'bot': 'alice', 'status': 'uncertain_create', 'title': 'Export',
                                            'created_by': 'supervisor', 'ref': 'old-ref', 'created_at': stamp,
                                            'updated_at': stamp, 'report_pending': True}}, refs=['old-ref'])
        q = self.root / '.retour-queue'
        q.mkdir(exist_ok=True)
        (q / 'thread-dead00000002.err').write_text('a new titled session could not be created.\n')
        before = (self.root / 'projects' / 'demo' / 'project.json').read_bytes()
        self.run_script('--dry-run')
        self.assertEqual((self.root / 'projects' / 'demo' / 'project.json').read_bytes(), before)
        self.assertIn('[dry-run]', (self.root / 'retour.log').read_text())

    def test_session_id_line_printed_at_the_end_of_the_turn_is_recognised(self):
        # Real GX10 (Hermes 1.0.3): `chat -c … --create-if-missing -Q` prints "session_id: <id>" at the END
        # of the turn, never "Session: <id>": every thread the supervisor created stayed `creating`.
        self.directive()
        self.env['FAKE_NO_SESSION'] = '1'
        __import__('subprocess').run([sys.executable, '-I', str(SCRIPT), '--new-thread-settle', '1'],
                                     env={**self.env, 'FAKE_CODE': '0'}, capture_output=True, text=True, timeout=90)
        (key, rec), = self.proj()['threads'].items()
        self.assertTrue(rec['session_title'].startswith('Démo · '))
        (self.root / '.retour-queue' / (key + '.err')).write_text(
            'Session local-44a1 found but has no messages. Starting fresh\n\nsession_id: local-44a1f023\n')
        self.env.pop('FAKE_NO_SESSION')
        self.run_script()
        rec = self.proj()['threads'][key]
        self.assertEqual((rec['session_id'], rec['status']), ('local-44a1f023', 'active'))

    def test_session_found_by_its_title_while_the_first_turn_runs_and_uncertain_threads_are_recovered(self):
        self.alice.execute('CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT)')
        self.alice.execute("INSERT INTO sessions VALUES ('old-same-title', 'Démo · Export')")
        self.alice.execute("INSERT INTO sessions VALUES ('stored-by-title', 'Démo · Export (2)')")
        self.alice.commit()
        stamp = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - 3600))
        self.write({'thread-runs00000001': {'session_id': None, 'bot': 'alice', 'status': 'creating', 'title': 'Export',
                                            'created_by': 'supervisor', 'ref': 'r1', 'created_at': stamp, 'updated_at': stamp,
                                            'report_pending': True, 'session_title': 'Démo · Export (2)'},
                    'thread-lost00000002': {'session_id': None, 'bot': 'alice', 'status': 'uncertain_create', 'title': 'Export',
                                            'created_by': 'supervisor', 'ref': 'r2', 'created_at': stamp, 'updated_at': stamp}},
                   refs=['r1', 'r2'])
        self.run_script('--no-inbox')
        t = self.proj()['threads']
        self.assertEqual((t['thread-runs00000001']['session_id'], t['thread-runs00000001']['status']), ('stored-by-title', 'active'))
        # an older record without session_title: the newest session with that title (or "title (n)")
        self.assertEqual((t['thread-lost00000002']['session_id'], t['thread-lost00000002']['status']), ('stored-by-title', 'active'))
        self.assertTrue(t['thread-lost00000002']['report_pending'], 'a recovered thread reports to the coordinator')

    def test_bot_not_allowed_in_the_project_is_never_launched(self):
        self.directive(text='```hermes-delegate\n{"bot":"mallory","task":"Fais X."}\n```')
        self.run_script()
        self.assertEqual(self.creates(), [])
        self.assertEqual(len(self.proj()['main']['delegated_refs']), 1, 'recorded once, never retried')

    def test_a_second_pass_while_one_runs_does_nothing(self):
        self.directive()
        lease = {'holder': 'supervisor', 'pid': os.getpid(), 'host': os.uname().nodename,
                 'heartbeat_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
        (self.root / 'supervisor.lease').write_text(json.dumps(lease))
        self.run_script()
        self.assertEqual(self.creates(), [])
        self.assertIn('passe précédente encore en cours', (self.root / 'retour.log').read_text())

    def test_a_kick_waits_for_the_running_pass_instead_of_being_dropped(self):
        # A kick (or a finished external turn) that lands during another pass used to be dropped until
        # the next cron pass, minutes later: with --wait-lease it runs right after that pass.
        import subprocess, threading
        self.directive()
        holder = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
        lease = {'holder': 'supervisor', 'pid': holder.pid, 'host': os.uname().nodename,
                 'heartbeat_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
        (self.root / 'supervisor.lease').write_text(json.dumps(lease))
        threading.Timer(1.0, lambda: (holder.kill(), holder.wait())).start()
        t0 = time.monotonic()
        self.run_script('--once-project', 'demo', '--wait-lease', '20')
        self.assertLess(time.monotonic() - t0, 15)
        self.assertEqual(len(self.creates()), 1, 'started once the other pass ended')
        self.assertNotIn('passe précédente encore en cours', (self.root / 'retour.log').read_text())

    def test_prompt_markers_match_the_desktop_catalogue(self):
        from importlib import util
        spec = util.spec_from_file_location('retour_p', SCRIPT)
        m = util.module_from_spec(spec)
        spec.loader.exec_module(m)
        js = (Path(SCRIPT).parent.parent / 'desktop' / 'plugin.js').read_text(encoding='utf-8')
        for lang, start in (('en', js.index("'prompt.ctxOpen': '[Project")), ('fr', js.index("'prompt.ctxOpen': '[Contexte"))):
            block = js[start:start + 6000]
            for k, v in m.PROMPT[lang].items():
                mm = re.search(r"'prompt\.%s': '((?:[^'\\]|\\.)*)'" % k, block)
                self.assertIsNotNone(mm, k)
                self.assertEqual(mm.group(1).replace('\\n', '\n'), v, '%s/%s differs from plugin.js' % (lang, k))


if __name__ == '__main__':
    unittest.main()
