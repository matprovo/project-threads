"""Return to the source Bot Chat (lot 2c, scripts/project-retour.py + scripts/pt_mandates.py).

A delivered mandate whose threads are all finished sends ONE [MANDATE RESULT] envelope into the Bot
Chat of the bot that dropped it, through the same CLI transport Bot Mode uses for its own DMs.
Temporary Hermes databases, a fake `hermes` CLI, synthetic profiles only."""
import json
from pathlib import Path
import sys
import time
import unittest

from test_retour import Base

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
import pt_mandates as M  # noqa: E402

OLD = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - 3600))


class MandateReturn(Base):
    def setUp(self):
        super().setUp()
        self.pdir = self.root / 'projects' / 'demo'
        self.mid = self.drop('Prépare l’export du mois.', age=3600)

    def drop(self, text, age=0, source='bob', via='carol'):
        t = time.time() - age
        fd = M.open_dir(self.pdir)
        try:
            with M.Locked(fd):
                item = M.new_item(via, text, key=M.derive_key('demo', source, text), source=source, via=via, at=t)
                M.submit(fd, 'demo', item, t)
                M.claim(fd, 'supervisor:1', t)
                M.ack(fd, [item['id']], 'supervisor:1', t, ref='test')
        finally:
            M.os.close(fd)
        return item['id']

    def record(self, mid=None):
        return json.loads((self.pdir / 'mandates' / ((mid or self.mid) + '.json')).read_text())

    def threads(self, **over):
        rec = {'session_id': 'th-1', 'bot': 'alice', 'status': 'idle', 'title': 'Export', 'updated_at': OLD,
               'mandates': [self.mid], **over}
        self.project({'thread-aaaa1111': rec}, {'export': 'thread-aaaa1111'})

    def results(self):
        return [s for s in self.sent() if '-c' in s['argv']]

    def test_finished_mandate_goes_back_once_to_the_bot_chat_of_the_bot_that_dropped_it(self):
        self.threads()
        self.turn(self.alice, 'th-1', text='Export prêt : /srv/demo/export.csv\n```hermes-memory\n{"remember":"x"}\n```')
        self.assertEqual(self.run_script(), 0)
        r = self.results()
        self.assertEqual(len(r), 1)
        argv = r[0]['argv']
        self.assertEqual(argv[:3], ['-p', 'carol', 'chat'])
        self.assertEqual(argv[argv.index('-c') + 1], 'Bot Chat')
        self.assertNotIn('--create-if-missing', argv, 'no Bot Chat = no return, never a new conversation')
        self.assertIn('-Q', argv)
        text = r[0]['text']
        self.assertTrue(text.startswith('[MANDATE RESULT id=%s project=demo status=done source=bob]\n' % self.mid))
        self.assertTrue(text.endswith('[/MANDATE RESULT]'))
        self.assertIn('Export prêt : /srv/demo/export.csv', text)
        self.assertNotIn('hermes-memory', text, 'plugin blocks stay out of the result')
        self.assertIn('relaie ce résultat à bob avec message_agent (expects_reply=false)', text)
        rec = self.record()
        self.assertEqual((rec['status'], rec['return']['state'], rec['returned_to']), ('done', 'sent', 'carol'))
        self.run_script()
        self.assertEqual(len(self.results()), 1, 'never returned twice')
        # the relayed result can never come back as a new mandate
        fd = M.open_dir(self.pdir)
        try:
            self.assertTrue(M.is_mandate_result(text))
        finally:
            M.os.close(fd)

    def test_external_result_uses_shared_summary_without_a_native_session(self):
        for engine in ('codex', 'antigravity', 'claude-code'):
            with self.subTest(engine=engine):
                self.mid = self.drop(engine, age=3600)
                before = len(self.results())
                attrs = dict(harness=engine, session_id=None, run='r-123456789abc',
                             harness_session={'harness': engine, 'session_id': 'provider-only'},
                             run_state='completed', summary='COBALT 5058')
                for change in [dict(report_pending=True), dict(pending_followups=[{'task': 'Next'}]),
                               dict(run_state='running'), dict(review='awaiting_input'), dict(status='active')]:
                    self.threads(**{**attrs, **change})
                    self.run_script('--once-project', 'demo')
                    self.assertEqual(len(self.results()), before)
                self.threads(**attrs)
                self.run_script('--once-project', 'demo')
                self.run_script()
                self.assertEqual(len(self.results()), before + 1)
                self.assertIn('COBALT 5058', self.results()[-1]['text'])
                self.assertEqual(self.record()['status'], 'done')

    def test_early_return_requires_one_matching_delegation_report_and_final_answer(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('retour_early', Path(__file__).resolve().parents[1] / 'scripts/project-retour.py')
        rt = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rt)
        block = '```hermes-delegate\n' + json.dumps(dict(task='Test', chantier='demo', mandate=self.mid)) + '\n```'
        self.threads(session_id=None, harness='codex', run='r-123456789abc', run_state='completed',
                     summary='COBALT 5058', updated_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                     ref=rt.delegation_ref(rt.parse_delegations(block)[0]))
        def message(text):
            self.coord.execute("INSERT INTO messages (session_id,role,content) VALUES ('main-1','user',?)", (text,))
            self.coord.commit()
        message(M.wrap_out_of_band('carol', 'Test', self.mid))
        self.turn(self.coord, 'main-1', text=block)
        message('[THREAD REPORT thread=thread-aaaa1111 bot=default status=done ref=12345678 title=Test]\nCOBALT 5058')
        self.turn(self.coord, 'main-1', text='COBALT 5058\n' + block)
        self.run_script()
        self.assertEqual(self.results(), [])
        self.coord.execute("UPDATE messages SET content='Test — COBALT 5058' WHERE id=(SELECT MAX(id) FROM messages)")
        self.coord.commit()
        self.run_script()
        self.run_script()
        self.assertEqual(len(self.results()), 1)

    def test_external_private_followup_never_goes_to_the_bot(self):
        self.threads(session_id=None, harness='codex', run='r-123456789abc', run_state='completed',
                     summary_private=True, summary='private note', delegated_summary='public answer')
        self.run_script()
        (result,) = self.results()
        self.assertIn('public answer', result['text'])
        self.assertNotIn('private note', result['text'])

    def test_external_result_uses_the_run_for_this_mandate_not_the_next_one(self):
        import pt_harness as hx
        ids = ['r-111111111111', 'r-222222222222']
        for rid, mid, text in zip(ids, [self.mid, 'm-222222222222'], ['Full report', 'Another task']):
            hx.save_run(self.pdir, dict(id=rid, thread='thread-aaaa1111', harness='codex',
                                       mandate=mid, state='completed', result={'result': text}))
        self.threads(session_id=None, harness='codex', run=ids[-1], runs=ids, run_state='completed',
                     summary='Another task', mandates=[self.mid, 'm-222222222222'])
        self.run_script()
        (result,) = self.results()
        self.assertIn('Full report', result['text'])
        self.assertNotIn('Another task', result['text'])

    def test_no_result_from_a_private_turn_after_an_unanswered_mandate(self):
        self.project({})
        env = M.wrap_out_of_band('carol', 'Question', self.mid)
        self.coord.executemany("INSERT INTO messages (session_id,role,content,finish_reason) VALUES ('main-1',?,?,?)",
                               [('user', env, None), ('assistant', 'Checking', 'tool_calls'),
                                ('user', 'Private question', None), ('assistant', 'Private answer', 'stop')])
        self.coord.commit()
        self.run_script()
        self.assertEqual(self.results(), [])

    def test_private_answer_is_not_a_mandate_result(self):
        self.threads(summary_private=True, summary='Réponse privée.', delegated_summary='Export prêt.')
        self.turn(self.alice, 'th-1', text='Réponse privée.')
        self.assertEqual(self.run_script(), 0)
        self.assertNotIn('Réponse privée.', self.results()[0]['text'])
        self.assertIn('Export prêt.', self.results()[0]['text'])

    def test_waits_while_a_thread_of_the_mandate_is_working_or_just_reported(self):
        self.threads(status='active', report_pending=True)
        self.turn(self.alice, 'th-1', text='Fini.')
        self.run_script()
        self.threads(updated_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - 30)))
        self.run_script()
        self.threads(pending_followups=[{'ref': 'r', 'task': 'Encore'}])
        self.run_script()
        self.assertEqual(self.results(), [])
        self.assertNotIn('return', self.record())

    def test_failed_thread_gives_a_failed_result_and_self_relay_when_the_source_is_the_dropper(self):
        self.mid = self.drop('Autre tâche.', age=3600, source='', via='carol')
        self.threads(status='error')
        self.run_script()
        (r,) = self.results()
        self.assertRegex(r['text'], r'^\[MANDATE RESULT id=%s project=demo status=failed\]' % self.mid)
        self.assertIn('N’appelle pas message_agent', r['text'])

    def test_thread_never_created_ends_the_mandate_failed_and_returns_once(self):
        # Seen on a real GX10: the gateway stalled, `chat --create-if-missing` exited before any session,
        # the thread stayed without session_id and report_pending: the mandate must still come back.
        for st in ('uncertain_create', 'error'):
            with self.subTest(st=st):
                self.mid = self.drop('Tâche %s.' % st, age=3600)
                self.threads(session_id=None, status=st, report_pending=True, summary='')
                before = len(self.results())
                self.run_script()
                r = self.results()[before:]
                self.assertEqual(len(r), 1)
                self.assertRegex(r[0]['text'], r'^\[MANDATE RESULT id=%s project=demo status=failed source=bob\]' % self.mid)
                self.assertIn('(alice, %s)' % st, r[0]['text'])
                self.assertEqual(self.record()['status'], 'failed')
                self.run_script()
                self.assertEqual(len(self.results()), before + 1, 'never returned twice')

    def test_mandate_stuck_on_a_thread_gives_up_after_the_deadline(self):
        self.mid = self.drop('Tâche figée.', age=8 * 86400)
        self.threads(status='active', report_pending=True)
        self.run_script()
        (r,) = self.results()
        self.assertRegex(r['text'], r'^\[MANDATE RESULT id=%s project=demo status=failed' % self.mid)

    def test_send_failure_is_recorded_and_not_retried_at_once(self):
        self.threads()
        self.turn(self.alice, 'th-1', text='Fini.')
        self.assertEqual(self.run_script(code=1), 4)
        rec = self.record()
        self.assertEqual((rec['status'], rec['return']['state'], rec['return']['tries']), ('delivered', 'failed', 1))
        self.run_script()
        self.assertEqual(len(self.results()), 1, 'retry only after the retry delay')

    def test_failure_after_admission_is_uncertain_and_never_resent(self):
        from test_retour import mkdb
        carol = mkdb(self.home / 'profiles' / 'carol' / 'state.db')
        self.threads()
        self.turn(self.alice, 'th-1', text='Fini.')
        carol.execute('INSERT INTO messages (session_id, role, content) VALUES (?,?,?)',
                      ('bc-1', 'user', '[MANDATE RESULT id=%s project=demo status=done source=bob]\n…' % self.mid))
        carol.commit()
        self.assertEqual(self.run_script(code=1), 0, 'already in the Bot Chat: recorded as sent, nothing sent')
        self.assertEqual(self.results(), [])
        self.assertEqual(self.record()['return']['state'], 'sent')

    def test_nonzero_exit_once_admitted_is_uncertain(self):
        from test_retour import mkdb
        carol = mkdb(self.home / 'profiles' / 'carol' / 'state.db')
        self.threads()
        self.turn(self.alice, 'th-1', text='Fini.')
        # the fake CLI "admits" the turn by writing it into carol's store, then exits 1
        fake = self.tmp / 'fake_admit.py'
        fake.write_text("import json,os,sys,sqlite3\nargs=sys.argv[1:]\nq=args[args.index('--query-file')+1]\n"
                        "t=open(q,encoding='utf-8').read()\n"
                        "open(os.environ['FAKE_LOG'],'a',encoding='utf-8').write(json.dumps({'argv':args,'text':t})+'\\n')\n"
                        "d=sqlite3.connect(os.environ['CAROL_DB']);d.execute(\"INSERT INTO messages (session_id,role,content) VALUES ('bc-1','user',?)\",(t,));d.commit()\n"
                        "sys.exit(1)\n")
        self.env.update(HERMES_CLI='%s %s' % (sys.executable, fake), CAROL_DB=str(self.home / 'profiles' / 'carol' / 'state.db'))
        self.run_script()
        self.assertEqual(len(self.results()), 1)
        self.assertEqual(self.record()['return']['state'], 'uncertain')
        self.run_script()
        self.assertEqual(len(self.results()), 1, 'never resent')

    def test_mandate_answered_by_the_coordinator_itself(self):
        self.project({})
        env = M.wrap_out_of_band('carol', 'Prépare l’export du mois.', self.mid)
        self.coord.execute('INSERT INTO messages (session_id, role, content) VALUES (?,?,?)', ('main-1', 'user', '[Contexte]\n' + env))
        self.coord.execute('INSERT INTO messages (session_id, role, content, finish_reason) VALUES (?,?,?,?)',
                           ('main-1', 'assistant', 'C’est déjà fait depuis hier.', 'stop'))
        self.coord.commit()
        self.run_script()
        (r,) = self.results()
        self.assertIn('C’est déjà fait depuis hier.', r['text'])

    def test_coordinator_delegated_without_the_mandate_id_threads_are_attached(self):
        self.project({'thread-aaaa1111': {'session_id': 'th-1', 'bot': 'alice', 'status': 'active', 'title': 'Export',
                                          'updated_at': OLD}}, {'export': 'thread-aaaa1111'})
        env = M.wrap_out_of_band('carol', 'Prépare l’export du mois.', self.mid)
        self.coord.execute('INSERT INTO messages (session_id, role, content) VALUES (?,?,?)', ('main-1', 'user', env))
        self.coord.execute('INSERT INTO messages (session_id, role, content, finish_reason) VALUES (?,?,?,?)',
                           ('main-1', 'assistant', '```hermes-delegate\n{"bot":"alice","chantier":"export","task":"Fais-le."}\n```', 'stop'))
        self.coord.commit()
        self.run_script('--no-inbox')
        self.assertEqual(self.results(), [])
        p = json.loads((self.pdir / 'project.json').read_text())
        self.assertEqual(p['threads']['thread-aaaa1111']['mandates'], [self.mid])

    def test_coordinator_hand_off_without_any_thread_is_never_reported_done(self):
        # Real GX10: the coordinator delegated, no thread was ever created, and its "Je confie…" answer was
        # sent back as the mandate's result with status=done after NO_THREAD_WAIT.
        self.project({})
        env = M.wrap_out_of_band('carol', 'Prépare l’export du mois.', self.mid)
        self.coord.execute('INSERT INTO messages (session_id, role, content) VALUES (?,?,?)', ('main-1', 'user', env))
        self.coord.execute('INSERT INTO messages (session_id, role, content, finish_reason) VALUES (?,?,?,?)',
                           ('main-1', 'assistant', 'Je confie ça.\n```hermes-delegate\n{"bot":"alice","chantier":"export","task":"Fais-le."}\n```', 'stop'))
        self.coord.commit()
        self.run_script('--no-inbox')
        self.assertEqual(self.results(), [], 'a hand-off is not a result')
        self.mid = self.drop('Autre export.', age=8 * 86400)
        env = M.wrap_out_of_band('carol', 'Autre export.', self.mid)
        self.coord.execute('INSERT INTO messages (session_id, role, content) VALUES (?,?,?)', ('main-1', 'user', env))
        self.coord.execute('INSERT INTO messages (session_id, role, content, finish_reason) VALUES (?,?,?,?)',
                           ('main-1', 'assistant', '```hermes-delegate\n{"bot":"alice","chantier":"autre","task":"Fais-le."}\n```', 'stop'))
        self.coord.commit()
        self.run_script('--no-inbox')
        r = [x for x in self.results() if 'id=%s ' % self.mid in x['text']]
        self.assertEqual(len(r), 1)
        self.assertIn('status=failed', r[0]['text'])
        self.assertIn('aucun fil', r[0]['text'])

    def test_parse_delegations_keeps_the_mandate_out_of_the_ref(self):
        from importlib import util
        from test_retour import SCRIPT
        spec = util.spec_from_file_location('retour_m', SCRIPT)
        m = util.module_from_spec(spec)
        spec.loader.exec_module(m)
        a = m.parse_delegations('```hermes-delegate\n{"bot":"alice","chantier":"x","task":"T","mandate":"m-0123456789ab"}\n```')[0]
        b = m.parse_delegations('```hermes-delegate\n{"bot":"alice","chantier":"x","task":"T","mandate":"pas-un-id"}\n```')[0]
        self.assertEqual(a['mandate'], 'm-0123456789ab')
        self.assertNotIn('mandate', b)
        self.assertEqual(m.delegation_ref(a), m.delegation_ref(b))


if __name__ == '__main__':
    unittest.main()
