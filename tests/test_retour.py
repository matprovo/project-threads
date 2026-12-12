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
sys.exit(int(os.environ.get('FAKE_CODE', '0')))
'''


def mkdb(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute('CREATE TABLE session_admissions (seq INTEGER PRIMARY KEY, target_session_id TEXT, status TEXT, outcome TEXT, completed_at REAL)')
    db.execute('CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, finish_reason TEXT, timestamp REAL)')
    db.commit()
    return db


class Retour(unittest.TestCase):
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


if __name__ == '__main__':
    unittest.main()
