"""Supervisor killed (SIGKILL) between the launch of a follow-up turn and its record in the thread:
the next pass takes the launched run back, the instruction never runs twice."""
import json
import shutil
import signal
import subprocess
import sys

import test_supervisor as TS
import test_supervisor_external as TE

QUEUED = '        def pop(p, k=key, r=run):\n'
DELEGATED = '                def relaunch(p, k=old_key, r=run):\n'


class FollowupKilled(TE.External):
    locals().update({n: None for n in dir(TE.External) if n.startswith('test')})

    def update(self, **fields):
        pj = self.root / 'projects' / 'demo' / 'project.json'
        p = self.proj()
        p['threads'][self.key].update(fields)
        pj.write_text(json.dumps(p))

    def first_turn(self):
        self.directive()
        self.run_script()
        self.wait_run()
        self.run_script()                                    # settled and reported
        (self.key, t), = self.proj()['threads'].items()
        self.assertEqual((t['status'], len(t['runs'])), ('idle', 1))

    def killed_pass(self, before):
        """One pass whose supervisor gets SIGKILL just before the given line."""
        stage = self.tmp / 'killed'
        shutil.copytree(self.script.parent, stage)
        script = stage / TS.SCRIPT.name
        src = script.read_text(encoding='utf-8')
        self.assertEqual(src.count(before), 1)
        indent = before[:len(before) - len(before.lstrip())]
        script.write_text(src.replace(before, indent + 'os.kill(os.getpid(), 9)\n' + before), encoding='utf-8')
        killed = subprocess.run([sys.executable, '-I', str(script)], env=self.env, capture_output=True, timeout=60)
        self.assertEqual(killed.returncode, -signal.SIGKILL, killed.stderr)
        self.wait_run(2)
        self.assertEqual(len(self.proj()['threads'][self.key]['runs']), 1, 'launched, not recorded')

    def assert_ran_once(self, reports):
        for _ in range(4):
            self.run_script()
        t = self.proj()['threads'][self.key]
        files = {f.stem for f in (self.root / 'projects' / 'demo' / 'runs').glob('r-*.json')}
        self.assertEqual(len(self.runs()), 2, 'first turn + one follow-up')
        self.assertEqual((t['status'], t['run_state'], set(t['runs']), len(t['runs'])), ('idle', 'completed', files, 2))
        self.assertNotIn('pending_followups', t)
        self.assertEqual(len([s for s in self.sent() if '[THREAD REPORT ' in s['text']]), reports)

    def test_queued_message_of_the_person(self):
        self.first_turn()
        self.update(pending_followups=[{'ref': 'person-1', 'task': 'Ajoute un test.', 'from': 'person'}])
        self.killed_pass(QUEUED)
        self.assert_ran_once(reports=1)                      # a person's turn is not reported

    def test_queued_follow_up_of_the_coordinator(self):
        self.first_turn()
        self.update(pending_followups=[{'ref': 'abc12345', 'task': 'Ajoute un test.'}], report_pending=False)
        self.killed_pass(QUEUED)
        self.assert_ran_once(reports=2)

    def test_follow_up_sent_without_queueing(self):
        self.first_turn()
        self.update(report_pending=False)
        self.directive(text=TE.FOLLOW)
        self.killed_pass(DELEGATED)
        self.assert_ran_once(reports=2)

    def test_another_instruction_is_not_mistaken_for_the_launched_one(self):
        self.first_turn()
        first, second = ({'ref': 'person-%d' % n, 'task': 'Message %d' % n, 'from': 'person'} for n in (1, 2))
        self.update(pending_followups=[first, second])
        self.killed_pass(QUEUED)
        self.run_script()                                    # takes the first one back
        self.run_script()                                    # the second one is launched at the latest here
        self.wait_run(3)
        self.run_script()
        prompts = [json.loads(l) for l in (self.tmp / 'claude-prompts.log').read_text().splitlines()]
        self.assertEqual(prompts[1:], ['Message 1', 'Message 2'])
        self.assertEqual(len(self.proj()['threads'][self.key]['runs']), 3)

    def test_the_same_instruction_given_again_later_is_launched(self):
        self.first_turn()
        for n in (2, 3):
            self.update(pending_followups=[{'ref': 'abc12345', 'task': 'Relance les tests.', 'from': 'person'}], runs=[])
            self.run_script()
            self.wait_run(n)
            self.run_script()
        self.assertEqual(len(self.runs()), 3)
