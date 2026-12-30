"""scripts/project-retour.py: thread reports to the coordinator while Desktop is closed.
Uses temporary Hermes databases and a fake `hermes` CLI; never touches a real install."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPT = Path(__file__).resolve().parent.parent / 'scripts' / 'project-retour.py'
FAKE = r'''
import json, os, sys
args = sys.argv[1:]
q = args[args.index('--query-file') + 1]
text = open(q, encoding='utf-8').read()
with open(os.environ['FAKE_LOG'], 'a', encoding='utf-8') as f:
    f.write(json.dumps({'argv': args, 'text': text}) + '\n')
if os.environ.get('FAKE_REPLY') is not None and '--resume' in args:
    # The coordinator turn as Hermes stores it: the envelope, then the answer (or Hermes' boundary notice).
    import sqlite3
    db = sqlite3.connect(os.path.join(os.environ['HERMES_HOME'], 'state.db'))
    sid = args[args.index('--resume') + 1]
    db.execute('INSERT INTO messages (session_id, role, content) VALUES (?,?,?)', (sid, 'user', text))
    db.execute('INSERT INTO messages (session_id, role, content, finish_reason) VALUES (?,?,?,?)', (sid, 'assistant', os.environ['FAKE_REPLY'], 'stop'))
    db.commit()
sys.exit(int(os.environ.get('FAKE_CODE', '0')))
'''


def mkdb(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute('CREATE TABLE session_admissions (seq INTEGER PRIMARY KEY, target_session_id TEXT, status TEXT, outcome TEXT, completed_at REAL)')
    db.execute('CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, finish_reason TEXT, timestamp REAL)')
    db.commit()
    return db


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home, self.root = self.tmp / 'hermes', self.tmp / 'projects-home'
        (self.root / 'projects' / 'demo').mkdir(parents=True)
        (self.root / 'settings.json').write_text(json.dumps({'labels': {'alice': 'Alice'}, 'language': 'fr'}))
        self.coord = mkdb(self.home / 'state.db')
        self.alice = mkdb(self.home / 'profiles' / 'alice' / 'state.db')
        fake = self.tmp / 'fake_hermes.py'
        fake.write_text(FAKE)
        self.log = self.tmp / 'sent.jsonl'
        self.env = {**os.environ, 'HERMES_HOME': str(self.home), 'HERMES_PROJECTS_HOME': str(self.root),
                    'HERMES_CLI': '%s %s' % (sys.executable, fake), 'FAKE_LOG': str(self.log)}
        self.project({'thread-aaaa1111': {'session_id': 'th-1', 'bot': 'alice', 'status': 'active', 'report_pending': True, 'title': 'Correctifs'}})

    def project(self, threads, chantiers=None):
        (self.root / 'projects' / 'demo' / 'project.json').write_text(json.dumps({
            'id': 'demo', 'main': {'session_id': 'main-1', 'bot': 'default'}, 'coordinator_bot': 'default',
            'threads': threads, 'chantiers': chantiers or {}}))

    def turn(self, db, sid, status='terminal', outcome='completed', age=600, text=None):
        db.execute('INSERT INTO session_admissions (target_session_id, status, outcome, completed_at) VALUES (?,?,?,?)',
                   (sid, status, outcome, time.time() - age))
        if text is not None:
            db.execute('INSERT INTO messages (session_id, role, content, finish_reason) VALUES (?,?,?,?)', (sid, 'assistant', text, 'stop'))
        db.commit()

    def run_script(self, *args, code=0):
        r = subprocess.run([sys.executable, '-I', str(SCRIPT), *args], env={**self.env, 'FAKE_CODE': str(code)},
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout, '', 'a no-agent cron job delivers stdout: it must stay empty')
        return r.returncode

    def sent(self):
        return [json.loads(l) for l in self.log.read_text().splitlines()] if self.log.exists() else []



class Retour(Base):
    def test_acknowledgement_prompts_one_clarification_and_never_restarts_thread(self):
        self.turn(self.alice, 'th-1', text='37 × 13 = 481.')
        self.turn(self.coord, 'main-1', text='Je délègue.')
        self.env['FAKE_REPLY'] = 'Calcul — résultat vérifié et consigné.'
        self.assertEqual(self.run_script(), 0)
        self.assertEqual(self.run_script(), 0)
        report, clarify = self.sent()
        self.assertTrue(report['text'].startswith('[THREAD REPORT '))
        self.assertTrue(clarify['text'].startswith('Suivi automatique du projet'))
        self.assertEqual(clarify['argv'][1:3], ['--resume', 'main-1'])
        self.assertNotIn('481', clarify['text'])

    def test_plural_receipt_asks_once_for_the_result(self):
        self.turn(self.alice, 'th-1', text='La couleur est le vert.')
        self.turn(self.coord, 'main-1', text='Je délègue.')
        self.env['FAKE_REPLY'] = 'Les deux retours sont vérifiés et consignés.'
        self.assertEqual(self.run_script(), 0)
        self.assertEqual(self.run_script(), 0)
        self.assertEqual(len(self.sent()), 2)
        self.assertTrue(self.sent()[1]['text'].startswith('Suivi automatique du projet'))
        self.assertEqual(self.sent()[1]['argv'][1:3], ['--resume', 'main-1'])

    def test_no_clarification_for_result_answer_or_approval(self):
        self.turn(self.alice, 'th-1', text='37 × 13 = 481.')
        self.turn(self.coord, 'main-1', text='Je délègue.')
        self.env['FAKE_REPLY'] = 'Résultat vérifié, 481.'
        self.assertEqual(self.run_script(), 0)
        self.assertEqual(len(self.sent()), 1)
        self.turn(self.alice, 'th-2', text='Autre valeur.')
        self.project({'thread-bbbb2222': {'session_id': 'th-2', 'bot': 'alice', 'report_pending': True}})
        self.env['FAKE_REPLY'] = 'Reçu.'
        self.assertEqual(self.run_script(code=3), 0)
        self.assertEqual(len(self.sent()), 2)

    def test_private_reply_during_coordinator_turn_does_not_replace_report(self):
        self.turn(self.alice, 'th-1', text='Le résultat est 42.')
        fake = self.tmp / 'fake_hermes.py'
        fake.write_text("""import sqlite3
with sqlite3.connect(%r) as db:
    db.execute("INSERT INTO messages (session_id, role, content) VALUES ('th-1', 'assistant', 'Privé')")
""" % str(self.home / 'profiles' / 'alice' / 'state.db') + FAKE)
        self.assertEqual(self.run_script(), 0)
        self.assertIn('Le résultat est 42.', self.sent()[0]['text'])
        project = json.loads((self.root / 'projects/demo/project.json').read_text())
        self.assertEqual(project['threads']['thread-aaaa1111']['summary'], 'Le résultat est 42.')

    def test_private_turn_on_existing_chantier_is_not_a_delegation(self):
        self.project({'thread-aaaa1111': {'session_id': 'th-1', 'bot': 'alice', 'status': 'active',
                                         'report_pending': False}}, {'calcul': 'thread-aaaa1111'})
        self.turn(self.alice, 'th-1', text='Réponse privée.')
        self.assertEqual(self.run_script(), 0)
        self.assertEqual(self.sent(), [])


    def test_same_answer_to_two_different_turns_is_delivered_twice_not_three_times(self):
        self.env['FAKE_REPLY'] = 'Couleur — BLEU'
        for turn in ('11111111', '22222222', '22222222'):
            self.project({'thread-aaaa1111': {'session_id': 'th-1', 'bot': 'alice', 'status': 'active',
                                              'report_pending': True, 'report_turn': turn}})
            self.turn(self.alice, 'th-1', text='BLEU')
            self.assertEqual(self.run_script(), 0)
        self.assertEqual(len(self.sent()), 2)
        self.assertNotEqual(self.sent()[0]['text'], self.sent()[1]['text'])
        rec = json.loads((self.root / 'projects/demo/project.json').read_text())['threads']['thread-aaaa1111']
        self.assertEqual(rec['status'], 'idle', 'delivery survived even when the final project write was lost')
        self.assertFalse(rec.get('report_pending'))

    def test_relaunch_with_no_final_answer_never_reuses_an_old_answer(self):
        self.turn(self.alice, 'th-1', text='Ancien résultat privé')
        self.alice.execute("INSERT INTO messages (session_id, role, content) VALUES ('th-1','user','Relance')")
        self.turn(self.alice, 'th-1')
        self.assertEqual(self.run_script(), 0)
        self.assertFalse(any('Ancien résultat privé' in s['text'] for s in self.sent()))

    def test_finished_thread_is_reported_once_through_the_gateway_cli(self):
        self.turn(self.alice, 'th-1', text='Les deux correctifs sont faits.')
        self.assertEqual(self.run_script(), 0)
        s = self.sent()
        self.assertEqual(len(s), 1)
        argv = s[0]['argv']
        self.assertEqual(argv[:3], ['chat', '--resume', 'main-1'])
        self.assertIn('--oneshot', argv)
        self.assertNotIn('-p', argv, 'the default coordinator needs no profile flag')
        self.assertRegex(s[0]['text'], r'^\[THREAD REPORT thread=thread-aaaa1111 bot=alice status=done ref=bfaf7692 title=Correctifs\]')
        self.assertIn('Les deux correctifs sont faits.', s[0]['text'])
        self.assertIn('« Correctifs » (Alice)', s[0]['text'])
        # the coordinator session now holds it (the gateway wrote the turn): next pass sends nothing
        self.coord.execute('INSERT INTO messages (session_id, role, content) VALUES (?,?,?)', ('main-1', 'user', s[0]['text']))
        self.coord.commit()
        self.run_script()
        self.assertEqual(len(self.sent()), 1)

    def test_waits_for_running_turns_and_settle_time(self):
        self.turn(self.alice, 'th-1', status='running', outcome=None)
        self.run_script()
        self.turn(self.alice, 'th-1', age=10, text='Fini.')
        self.run_script()
        self.assertEqual(self.sent(), [], 'still running, then too recent (Desktop may be reporting it live)')
        self.turn(self.coord, 'main-1', status='running', outcome=None)
        self.turn(self.alice, 'th-1', age=600, text='Fini.')
        self.run_script()
        self.assertEqual(self.sent(), [], 'the coordinator is mid-turn: report waits for a later pass')

    def test_one_report_per_pass_failed_turn_and_undelegated_threads(self):
        self.project({
            'thread-aaaa1111': {'session_id': 'th-1', 'bot': 'alice', 'status': 'active', 'report_pending': True, 'title': 'Un'},
            'thread-bbbb2222': {'session_id': 'th-2', 'bot': 'alice', 'status': 'active', 'title': 'Deux'},       # via chantier
            'thread-dddd4444': {'session_id': 'th-4', 'bot': 'alice', 'status': 'idle', 'title': 'Tapé à la main'},  # not delegated
        }, chantiers={'deux': 'thread-bbbb2222'})
        self.turn(self.alice, 'th-1', outcome='failed')
        self.turn(self.alice, 'th-2', text='Deux fait.')
        self.turn(self.alice, 'th-4', text='Rien à rapporter.')
        self.run_script()
        self.assertEqual(len(self.sent()), 1, 'one report per pass')
        self.assertIn('status=error', self.sent()[0]['text'])
        self.coord.execute('INSERT INTO messages (session_id, role, content) VALUES (?,?,?)', ('main-1', 'user', self.sent()[0]['text']))
        self.coord.commit()
        self.run_script()
        self.assertEqual(len(self.sent()), 2)
        self.assertIn('thread=thread-bbbb2222', self.sent()[1]['text'])
        self.coord.execute('INSERT INTO messages (session_id, role, content) VALUES (?,?,?)', ('main-1', 'user', self.sent()[1]['text']))
        self.coord.commit()
        self.run_script()
        self.assertEqual(len(self.sent()), 2, 'an undelegated thread is never reported')

    def test_dry_run_and_failed_send_are_logged(self):
        self.turn(self.alice, 'th-1', text='Fini.')
        self.assertEqual(self.run_script('--dry-run'), 0)
        self.assertEqual(self.sent(), [])
        self.assertIn('[dry-run]', (self.root / 'retour.log').read_text())
        self.assertEqual(self.run_script(code=1), 4)
        self.assertIn('échec', (self.root / 'retour.log').read_text())

    def test_interrupted_turn_is_not_reported(self):
        self.turn(self.alice, 'th-1', outcome='interrupted', text='Partiel.')
        self.run_script()
        self.assertEqual(self.sent(), [])


class AllerRetour(Base):
    """Desktop closed: the coordinator's relaunch of a thread it already has is sent to that thread."""
    def setUp(self):
        super().setUp()
        self.project({'thread-aaaa1111': {'session_id': 'th-1', 'bot': 'alice', 'status': 'idle', 'title': 'Export'}}, chantiers={'export': 'thread-aaaa1111'})

    def answer(self, text, age=600):
        self.coord.execute('INSERT INTO messages (session_id, role, content, finish_reason, timestamp) VALUES (?,?,?,?,?)',
                           ('main-1', 'assistant', text, 'stop', time.time() - age))
        self.coord.commit()

    def pj(self):
        return json.loads((self.root / 'projects' / 'demo' / 'project.json').read_text())

    def wait_sent(self, n):
        for _ in range(200):
            if len(self.sent()) >= n:
                return
            time.sleep(0.02)
        self.fail('expected %d sends, got %d' % (n, len(self.sent())))

    def test_first_pass_records_history_then_relaunch_runs_once_and_is_reported_back(self):
        self.answer('```hermes-delegate\n{"bot":"alice","chantier":"export","task":"Ancienne."}\n```')
        self.run_script()
        self.assertEqual(self.sent(), [], 'history is only recorded')
        self.assertEqual(len(self.pj()['main']['delegated_refs']), 1)
        self.answer('Je relance.\n```hermes-delegate\n{"bot":"alice","chantier":"export","task":" Ajoute un test. "}\n```')
        self.run_script()
        self.wait_sent(1)
        s = self.sent()[0]
        self.assertEqual(s['argv'][:5], ['-p', 'alice', 'chat', '--resume', 'th-1'])
        self.assertEqual(s['text'], ' Ajoute un test. ')
        rec = self.pj()['threads']['thread-aaaa1111']
        self.assertEqual((rec['report_pending'], rec['status'], rec['auto_rounds']), (True, 'active', 1))
        self.assertIn('1d541752', self.pj()['main']['delegated_refs'], 'same ref as plugin.js')
        self.run_script()
        time.sleep(0.2)
        self.assertEqual(len(self.sent()), 1, 'never twice')
        # the thread finishes that turn → its report goes back to the coordinator (the loop closes)
        self.turn(self.alice, 'th-1', text='Test ajouté.', age=0)
        self.run_script('--settle', '0')
        self.wait_sent(2)
        self.assertIn('[THREAD REPORT thread=thread-aaaa1111', self.sent()[1]['text'])
        rec = self.pj()['threads']['thread-aaaa1111']
        self.assertEqual(rec['status'], 'idle', 'no longer « active » once reported')
        self.assertNotIn('report_pending', rec)
        self.assertNotIn('relaunched_at', rec)

    def test_relaunch_never_reports_the_previous_answer(self):
        # Recette réelle 2026-12-12: the relaunch and the old « FIL B — prêt » answer were sent in one pass.
        self.turn(self.alice, 'th-1', text='Ancien rapport.')
        self.answer('rien')
        self.run_script()                                                  # ledger seeded
        self.answer('```hermes-delegate\n{"bot":"alice","chantier":"export","task":"Refais."}\n```')
        self.run_script()
        self.wait_sent(1)
        time.sleep(0.2)
        self.assertEqual(len(self.sent()), 1, 'relaunch only, no report in the same pass')
        self.run_script()                                                  # new turn not admitted yet
        time.sleep(0.2)
        self.assertFalse(any('Ancien rapport' in x['text'] for x in self.sent()), 'old answer never relayed')
        self.turn(self.alice, 'th-1', text='Nouveau rapport.', age=0)
        self.run_script('--settle', '0')
        self.wait_sent(2)
        self.assertIn('Nouveau rapport.', self.sent()[1]['text'])

    def test_two_delegations_same_chantier_relaunch_once_then_interrupted_turn_is_reported_and_frees_the_thread(self):
        # Production 2026-12-16: two delegations relaunched the same thread twice in one pass, then the
        # relaunched turn ended « interrupted » (gateway stop) and the thread stayed active forever.
        self.answer('rien')
        self.run_script()                                                  # ledger seeded
        self.answer('```hermes-delegate\n{"bot":"alice","chantier":"export","task":"Première."}\n```\n'
                    '```hermes-delegate\n{"bot":"alice","chantier":"export","task":"Seconde."}\n```')
        self.run_script()
        self.wait_sent(1)
        time.sleep(0.2)
        self.assertEqual([x['text'] for x in self.sent()], ['Première.'], 'one relaunch per thread and pass')
        rec = self.pj()['threads']['thread-aaaa1111']
        self.assertEqual([q['task'] for q in rec['pending_followups']], ['Seconde.'], 'the second one waits')
        self.assertEqual(len(self.pj()['main']['delegated_refs']), 2)
        self.run_script()
        time.sleep(0.2)
        self.assertEqual(len(self.sent()), 1, 'still waiting while the relaunched turn runs')
        self.turn(self.alice, 'th-1', outcome='interrupted', age=0)
        self.run_script('--settle', '0')
        self.wait_sent(2)
        rep = self.sent()[1]
        self.assertEqual(rep['argv'][:3], ['chat', '--resume', 'main-1'], 'reported to the coordinator')
        self.assertIn('status=error', rep['text'])
        self.assertIn('interrompu', rep['text'])
        rec = self.pj()['threads']['thread-aaaa1111']
        self.assertNotIn('report_pending', rec)
        self.assertEqual(rec['status'], 'error')
        self.assertFalse(any(x['text'] == 'Première.' for x in self.sent()[1:]), 'never run again automatically')
        self.run_script('--settle', '0')                                   # thread free: the waiting one goes
        self.wait_sent(3)
        self.assertEqual(self.sent()[2]['text'], 'Seconde.')
        self.assertEqual(self.sent()[2]['argv'][:5], ['-p', 'alice', 'chat', '--resume', 'th-1'])

    def test_interrupted_relaunch_alone_is_reported_once_as_not_run_again(self):
        self.answer('rien')
        self.run_script()
        self.answer('```hermes-delegate\n{"bot":"alice","chantier":"export","task":"Refais."}\n```')
        self.run_script()
        self.wait_sent(1)
        self.turn(self.alice, 'th-1', outcome='interrupted', age=0)
        self.run_script('--settle', '0')
        self.wait_sent(2)
        self.assertRegex(self.sent()[1]['text'], r'^\[THREAD REPORT thread=thread-aaaa1111 bot=alice status=error ')
        self.run_script('--settle', '0')
        time.sleep(0.2)
        self.assertEqual(len(self.sent()), 2, 'reported once, nothing re-run')
        self.assertEqual(self.pj()['threads']['thread-aaaa1111']['status'], 'error')

    def test_a_stopped_turn_without_relaunch_is_not_reported(self):
        self.project({'thread-aaaa1111': {'session_id': 'th-1', 'bot': 'alice', 'status': 'active', 'report_pending': True,
                                          'title': 'Export'}}, chantiers={'export': 'thread-aaaa1111'})
        self.turn(self.alice, 'th-1', outcome='interrupted')
        self.run_script()
        self.assertEqual(self.sent(), [], 'unchanged: only a relaunched turn is reported when interrupted')

    def test_limit_new_threads_running_threads_and_recent_answers(self):
        self.answer('rien')
        self.run_script()                                                  # ledger seeded (empty)
        self.answer('```hermes-delegate\n{"bot":"alice","chantier":"nouveau","task":"Nouveau chantier."}\n```')
        self.answer('```hermes-delegate\n{"bot":"alice","chantier":"export","task":"Trop tôt."}\n```', age=5)
        self.run_script()
        time.sleep(0.2)
        self.assertEqual(self.sent(), [], 'a new chantier is left to Desktop; a 5-second-old answer waits')
        self.assertNotIn('rounds', json.dumps(self.pj()['threads']))
        p = self.pj(); p['threads']['thread-aaaa1111']['auto_rounds'] = 6
        (self.root / 'projects' / 'demo' / 'project.json').write_text(json.dumps(p))
        self.answer('```hermes-delegate\n{"bot":"alice","chantier":"export","task":"Septième."}\n```')
        self.run_script()
        time.sleep(0.2)
        self.assertFalse(any('Septième' in x['text'] for x in self.sent()), 'stopped after 6 relaunches')
        self.assertIn('arrêté', (self.root / 'retour.log').read_text())


    def test_instruction_queued_by_desktop_is_sent_once_the_thread_is_idle(self):
        self.answer('rien')
        self.run_script()                                                  # ledger seeded
        p = self.pj(); p['threads']['thread-aaaa1111']['pending_followups'] = [{'ref': 'abc12345', 'task': 'Ajoute un test.'}]
        (self.root / 'projects' / 'demo' / 'project.json').write_text(json.dumps(p))
        self.turn(self.alice, 'th-1', status='running', outcome=None)
        self.run_script()
        time.sleep(0.2)
        self.assertEqual(self.sent(), [], 'waits while the thread works')
        self.turn(self.alice, 'th-1', text='Fini.')
        self.run_script()
        self.wait_sent(1)
        self.assertEqual(self.sent()[0]['text'], 'Ajoute un test.')
        rec = self.pj()['threads']['thread-aaaa1111']
        self.assertNotIn('pending_followups', rec)
        self.assertEqual((rec['report_pending'], rec['auto_rounds']), (True, 1))
        self.run_script()
        time.sleep(0.2)
        self.assertEqual(len(self.sent()), 1, 'once')



def mkdb_real(path):
    """Same columns as the real Hermes state.db (no time column in session_admissions)."""
    if path.exists():
        path.unlink()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute('CREATE TABLE session_admissions (seq INTEGER PRIMARY KEY, admission_id TEXT, request_id TEXT, principal_id TEXT, '
               'target_session_id TEXT, lineage_json TEXT, payload_json TEXT, payload_digest TEXT, intent TEXT, status TEXT, '
               'outcome TEXT, owner_epoch INTEGER, generation INTEGER)')
    db.execute('CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, finish_reason TEXT, timestamp REAL)')
    db.commit()
    return db


class AllerRetourVraieTable(AllerRetour):
    """The same back-and-forth on the real Hermes schema (real install, 2026-12-13: no time column in
    session_admissions, so a relaunched thread was never reported again)."""
    def setUp(self):
        super().setUp()
        self.coord.close()
        self.alice.close()
        self.coord = mkdb_real(self.home / 'state.db')
        self.alice = mkdb_real(self.home / 'profiles' / 'alice' / 'state.db')

    def turn(self, db, sid, status='terminal', outcome='completed', age=600, text=None):
        db.execute('INSERT INTO session_admissions (target_session_id, status, outcome) VALUES (?,?,?)', (sid, status, outcome))
        if text is not None:
            db.execute('INSERT INTO messages (session_id, role, content, finish_reason) VALUES (?,?,?,?)', (sid, 'assistant', text, 'stop'))
        db.commit()

PERSONAL_NAME_DIGESTS = (
    (6, 'dda820158d142a0b73380cd3efa9ff7d9fa11336e9ba4b3693098964537d61a3'),
    (6, 'e23c3d7ff76f6e6235ce091f2fcd5fd35748677799d1637acf5ba2bca350e258'),
    (5, '41fdd3314341c016d11a8f63bbd66a3bc1f2e3115cfb64824fb875fc79ab41d3'),
    (6, '5e0176c9d2070a5a2a22bf74b4abed303654690d58d64221ccbd022af827abc4'),
)


class SansNomFige(unittest.TestCase):
    def test_coordinator_comes_from_project_then_settings_then_hermes_root_profile(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('retour', SCRIPT)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        self.assertEqual(m.coord_bot({'main': {'bot': 'ana'}, 'coordinator_bot': 'bea'}, {'default_coordinator_bot': 'cy'}), 'ana')
        self.assertEqual(m.coord_bot({'coordinator_bot': 'bea'}, {'default_coordinator_bot': 'cy'}), 'bea')
        self.assertEqual(m.coord_bot({}, {'default_coordinator_bot': 'cy'}), 'cy')
        self.assertEqual(m.coord_bot({}, {}), 'default')
        src = SCRIPT.read_text(encoding='utf-8').lower()
        for name in ('gpt-', 'qwen'):
            self.assertNotIn(name, src)
        # Names of one real installation's agents, kept out of the public repository as SHA-256 digests.
        import hashlib
        for size, digest in PERSONAL_NAME_DIGESTS:
            hits = {src[i:i + size] for i in range(len(src) - size + 1)
                    if hashlib.sha256(src[i:i + size].encode()).hexdigest() == digest}
            self.assertFalse(hits, 'nom figé dans le script')


class LimiteRelances(unittest.TestCase):
    def test_supervisor_uses_the_installation_follow_up_limit(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('retour', SCRIPT)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        self.assertEqual(m.max_rounds({}), m.MAX_AUTO_ROUNDS)
        self.assertEqual(m.max_rounds({'delegation': {'max_auto_rounds': 1}}), 1)
        self.assertEqual(m.max_rounds({'delegation': {'max_auto_rounds': 12}}), 12)
        for bad in (0, 21, True, '3', None):
            self.assertEqual(m.max_rounds({'delegation': {'max_auto_rounds': bad}}), m.MAX_AUTO_ROUNDS)


class EcritureConcurrente(unittest.TestCase):
    def test_write_project_reapplies_on_a_concurrent_write_instead_of_overwriting_it(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('retour', SCRIPT)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        pj = Path(tempfile.mkdtemp()) / 'project.json'
        pj.write_text(json.dumps({'id': 'demo', 'threads': {}}))
        calls = []

        def change(p):
            calls.append(1)
            if len(calls) == 1:   # the Desktop writes while this change is being prepared
                pj.write_text(json.dumps({'id': 'demo', 'threads': {}, 'desktop': True}))
            p['script'] = True
        out = m.write_project(pj, change)
        self.assertEqual(len(calls), 2, 're-read and re-applied once')
        self.assertEqual(json.loads(pj.read_text()), {'id': 'demo', 'threads': {}, 'desktop': True, 'script': True})
        self.assertTrue(out['desktop'])

if __name__ == '__main__':
    unittest.main()


class Deliverables(Base):
    def load(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('project_retour', SCRIPT)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    def test_same_cases_as_the_desktop(self):
        m = self.load()
        cases = json.loads((Path(__file__).resolve().parent / 'deliverables_cases.json').read_text(encoding='utf-8'))
        for c in cases:
            self.assertEqual(m.extract_deliverables(c['text']), c['want'], c['text'])
        self.assertEqual(m.summarize('## Titre **gras**\n\nsuite'), 'Titre gras')

    def test_report_sent_with_desktop_closed_saves_summary_and_deliverables(self):
        self.turn(self.alice, 'th-1', text='Fait : https://github.com/acme/app/pull/9 et `/srv/out/r.md`.')
        self.assertEqual(self.run_script(), 0)
        self.assertEqual(len(self.sent()), 1)
        rec = json.loads((self.root / 'projects' / 'demo' / 'project.json').read_text())['threads']['thread-aaaa1111']
        self.assertEqual(rec['deliverables'], [{'kind': 'pr', 'ref': 'https://github.com/acme/app/pull/9'},
                                               {'kind': 'file', 'ref': '/srv/out/r.md'}])
        self.assertTrue(rec['summary'].startswith('Fait :'))
        self.assertEqual(rec['status'], 'idle')


class Paused(Base):
    def test_paused_project_holds_reports_until_resume(self):
        self.turn(self.alice, 'th-1', text='Fini.')
        pj = self.root / 'projects' / 'demo' / 'project.json'
        doc = json.loads(pj.read_text()); doc['paused'] = True; pj.write_text(json.dumps(doc))
        self.assertEqual(self.run_script(), 0)
        self.assertEqual(self.sent(), [], 'nothing sent while paused')
        self.assertTrue(json.loads(pj.read_text())['threads']['thread-aaaa1111']['report_pending'])
        doc.pop('paused'); pj.write_text(json.dumps(doc))
        self.run_script()
        self.assertEqual(len(self.sent()), 1, 'sent once resumed')


class Memory(Deliverables):
    def test_same_cases_as_the_desktop(self):
        m = self.load()
        cases = json.loads((Path(__file__).resolve().parent / 'memory_cases.json').read_text(encoding='utf-8'))
        for c in cases:
            self.assertEqual(m.apply_memory_ops(c['md'], m.parse_memory_ops(c['text'])), c['want'], c['text'])

    def test_report_sent_with_desktop_closed_applies_the_thread_memory(self):
        self.turn(self.alice, 'th-1', text='Fini.\n```hermes-memory\n{"remember":"Le build se lance avec make build."}\n```')
        self.assertEqual(self.run_script(), 0)
        mem = (self.root / 'projects' / 'demo' / 'MEMORY.md').read_text()
        self.assertEqual(mem, '# MEMORY.md\n\n- Le build se lance avec make build.\n')
        self.assertNotIn('hermes-memory', self.sent()[0]['text'], 'block hidden in the report')


class Limit(Base):
    def test_a_turn_stopped_by_a_usage_limit_is_left_to_desktop(self):
        self.project({'thread-aaaa1111': {'session_id': 'th-1', 'bot': 'alice', 'status': 'error', 'report_pending': True,
                                          'title': 'Correctifs', 'limit': {'at': '2026-12-12T00:00:00Z', 'tries': 0}}})
        self.turn(self.alice, 'th-1', status='terminal', outcome='failed')
        self.assertEqual(self.run_script(), 0)
        self.assertEqual(self.sent(), [], 'no error report: Desktop continues the turn when the limit resets')


class RetourNatifEnSouffrance(Deliverables):
    """Hermes Native (Académie Sophie, 2026-12-29): Desktop saw the delegated turn end, cleared
    report_pending and kept the report only in its own window storage; that window never delivered it
    and the job could not see it. The report is now owed in project.json (reports_owed) until delivered."""
    ANSWER = 'Atelier 01 : ma décision est prise, voici le plan.'

    def owed(self, text=None, turn=None, age=600, status='done'):
        m = self.load()
        text = self.ANSWER if text is None else text
        at = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - age))
        return {'ref': m.report_identity(text, turn), 'turn': turn, 'status': status, 'text': text[:1200], 'at': at}

    def native(self, **extra):
        rec = {'session_id': 'th-1', 'bot': 'alice', 'status': 'idle', 'title': 'Atelier 01', 'summary': 'Atelier 01'}
        rec.update(extra)
        self.project({'thread-aaaa1111': rec}, {'atelier-01': 'thread-aaaa1111'})

    def doc(self):
        return json.loads((self.root / 'projects' / 'demo' / 'project.json').read_text())

    def test_report_desktop_cleared_but_never_delivered_reaches_the_coordinator_once(self):
        o = self.owed()
        self.native(reports_owed=[o])                        # no report_pending: Desktop already cleared it
        self.turn(self.alice, 'th-1', text=self.ANSWER)
        self.assertEqual(self.run_script(), 0)
        s = self.sent()
        self.assertEqual(len(s), 1, 'the owed report goes from the job')
        self.assertRegex(s[0]['text'], r'^\[THREAD REPORT thread=thread-aaaa1111 bot=alice status=done ref=%s ' % o['ref'])
        self.assertIn(self.ANSWER, s[0]['text'])
        rec = self.doc()['threads']['thread-aaaa1111']
        self.assertNotIn('reports_owed', rec, 'delivered: no longer owed')
        self.assertEqual(rec['summary'], 'Atelier 01', 'Desktop already settled the thread: left as is')
        self.coord.execute('INSERT INTO messages (session_id, role, content) VALUES (?,?,?)', ('main-1', 'user', s[0]['text']))
        self.coord.commit()
        self.run_script()
        self.assertEqual(len(self.sent()), 1, 'never twice')

    def test_a_private_turn_after_the_delegated_one_never_replaces_the_owed_report(self):
        self.native(reports_owed=[self.owed()], summary_private=True)
        self.turn(self.alice, 'th-1', text=self.ANSWER)
        self.turn(self.alice, 'th-1', text='Réponse privée à la personne.')
        self.assertEqual(self.run_script(), 0)
        self.assertIn(self.ANSWER, self.sent()[0]['text'])
        self.assertNotIn('Réponse privée', self.sent()[0]['text'])

    def test_desktop_gets_the_first_chance_and_an_already_delivered_report_is_only_cleared(self):
        o = self.owed(age=10)
        self.native(reports_owed=[o])
        self.turn(self.alice, 'th-1', text=self.ANSWER)
        self.run_script()
        self.assertEqual(self.sent(), [], 'too recent: the Desktop that saw the turn end sends it')
        self.native(reports_owed=[self.owed()])
        self.coord.execute('INSERT INTO messages (session_id, role, content) VALUES (?,?,?)',
                           ('main-1', 'user', '[THREAD REPORT thread=thread-aaaa1111 bot=alice status=done ref=%s title=Atelier 01]\n…' % o['ref']))
        self.coord.commit()
        self.run_script()
        self.assertEqual(self.sent(), [], 'Desktop delivered it')
        self.assertNotIn('reports_owed', self.doc()['threads']['thread-aaaa1111'])

    def test_waits_while_the_coordinator_is_busy(self):
        self.native(reports_owed=[self.owed()])
        self.turn(self.coord, 'main-1', status='running', outcome=None)
        self.run_script()
        self.assertEqual(self.sent(), [])
        self.assertIn('reports_owed', self.doc()['threads']['thread-aaaa1111'], 'still owed for the next pass')
