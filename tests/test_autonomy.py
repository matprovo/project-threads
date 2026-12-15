"""Bot autonomy and data separation (0.9.0 mandate).

1. The same Hermes agent answers an ad-hoc request in its own Bot Chat, then receives a separate
   mandate handled in Project Threads: the Bot Chat is never read into the project, never resumed,
   never written; the project thread is another session of the SAME profile (no second profile).
2. An external engine gets only what the project gives it: no Hermes environment, no profile memory,
   no Hermes connectors, and the coordinator's own model is never changed by the project's engine.

Temporary databases, fake `hermes` and `claude` CLIs, synthetic profiles only."""
import json
import os
import time
import unittest

import test_supervisor as TS
import test_supervisor_external as TE
from test_mandates import M

BOT_CHAT = 'bc-alice'
ADHOC_Q = 'Peux-tu me rappeler la météo de demain ?'
ADHOC_A = 'Demain : ensoleillé, 4 °C.'
PRIVATE = 'MEMOIRE-PRIVEE-ALICE-7f3a'


def bot_chat_turn(test, text_q, text_a, age=600):
    """An ordinary Bot Chat exchange in alice's own profile, finished long enough ago to be 'settled'."""
    test.alice.execute('INSERT INTO messages (session_id, role, content, finish_reason, timestamp) VALUES (?,?,?,?,?)',
                       (BOT_CHAT, 'user', text_q, None, time.time() - age))
    test.alice.execute('INSERT INTO messages (session_id, role, content, finish_reason, timestamp) VALUES (?,?,?,?,?)',
                       (BOT_CHAT, 'assistant', text_a, 'stop', time.time() - age))
    test.alice.execute('INSERT INTO session_admissions (target_session_id, status, outcome, completed_at) VALUES (?,?,?,?)',
                       (BOT_CHAT, 'terminal', 'completed', time.time() - age))
    test.alice.commit()


def bot_chat_rows(test):
    return test.alice.execute('SELECT role, content FROM messages WHERE session_id=? ORDER BY id', (BOT_CHAT,)).fetchall()


class BotChatThenMandate(TS.Supervisor):
    locals().update({n: None for n in dir(TS.Supervisor) if n.startswith('test')})   # only this file's tests

    def setUp(self):
        super().setUp()
        # alice's own memory, outside any project: must never reach a project thread
        mem = self.home / 'profiles' / 'alice' / 'memories'
        mem.mkdir(parents=True, exist_ok=True)
        (mem / 'MEMORY.md').write_text('- ' + PRIVATE + '\n')

    def drop_mandate(self, text):
        (self.root / 'inbox.token').write_text('t0k')
        d = M.open_dir(self.root / 'projects' / 'demo')
        try:
            with M.Locked(d):
                return M.submit(d, 'demo', M.new_item('alice', text, key='k-autonomie', source='bravo',
                                                      at=time.time() - 120))['mandate_id']
        finally:
            os.close(d)

    def touches_bot_chat(self):
        return [s for s in self.sent() if BOT_CHAT in json.dumps(s['argv']) or 'Bot Chat' in json.dumps(s['argv'])]

    def test_ad_hoc_bot_chat_request_then_a_separate_mandate(self):
        # 1. ad-hoc request in alice's Bot Chat: answered by alice herself, the plugin does nothing
        bot_chat_turn(self, ADHOC_Q, ADHOC_A)
        before = bot_chat_rows(self)
        self.assertEqual(self.run_script(), 0)
        self.assertEqual(self.sent(), [], 'an ad-hoc Bot Chat turn is not a project event: nothing sent anywhere')
        self.assertEqual(self.proj()['threads'], {}, 'no thread made out of a Bot Chat conversation')
        # 2. a mandate for alice, dropped by another bot: it goes to the project's coordinator only
        mid = self.drop_mandate('Corriger l’export CSV du projet')
        self.run_script()
        env = [s for s in self.sent() if 'OUT-OF-BAND' in s['text']]
        self.assertEqual(len(env), 1)
        self.assertEqual(env[0]['argv'][:3], ['chat', '--resume', 'main-1'], 'delivered to the coordinator session')
        self.assertIn('mandate=' + mid, env[0]['text'])
        self.assertNotIn(ADHOC_Q, env[0]['text'], 'the Bot Chat conversation is never copied into the project')
        # 3. the coordinator delegates it to alice: a NEW titled session of the same profile
        self.directive()
        self.run_script()
        c = self.creates()
        self.assertEqual(len(c), 1)
        argv = c[0]['argv']
        self.assertEqual(argv[:2], ['-p', 'alice'], 'same Hermes profile, no second profile for the same agent')
        self.assertEqual(argv[argv.index('-c') + 1], 'Démo · Export')
        self.assertNotIn(PRIVATE, c[0]['text'], 'alice keeps her own memory; the plugin never copies it')
        self.assertNotIn(ADHOC_A, c[0]['text'])
        (key, rec), = self.proj()['threads'].items()
        self.assertEqual(rec['bot'], 'alice')
        self.assertNotEqual(rec['session_id'], BOT_CHAT)
        self.assertEqual(self.touches_bot_chat(), [], 'the Bot Chat is never resumed nor written by the plugin')
        self.assertEqual(bot_chat_rows(self), before, 'Bot Chat history unchanged')
        # 4. alice keeps answering ad-hoc requests in her Bot Chat; none of it becomes a project report
        n = len(self.sent())
        bot_chat_turn(self, 'Et après-demain ?', 'Nuageux.')
        self.run_script()
        self.assertFalse(any('Nuageux' in s['text'] for s in self.sent()[n:]), 'Bot Chat answers never reported to the project')
        self.assertEqual(self.touches_bot_chat(), [])
        self.assertEqual(len(self.creates()), 1)


class ExternalEngineGetsOnlyTheProject(TE.External):
    locals().update({n: None for n in dir(TE.External) if n.startswith('test')})

    def setUp(self):
        super().setUp()
        mem = self.home / 'profiles' / 'default' / 'memories'
        mem.mkdir(parents=True, exist_ok=True)
        (mem / 'MEMORY.md').write_text('- ' + PRIVATE + '\n')
        (self.home / 'config.yaml').write_text('model:\n  default: coordo-hermes-model\nmcp_servers:\n  crm: {command: crm-mcp}\n')
        self.env['HERMES_TOKEN'] = 'secret-token'
        self.env['OPENAI_API_KEY'] = 'sk-test'
        pj = self.root / 'projects' / 'demo' / 'project.json'
        p = json.loads(pj.read_text())
        p['defaults']['harness_options'] = {'claude-code': {'model': 'sonnet', 'effort': 'beta'}}
        pj.write_text(json.dumps(p))

    def test_no_hermes_env_memory_or_connectors_and_coordinator_model_untouched(self):
        main_before = dict(self.proj()['main'])
        config_before = (self.home / 'config.yaml').read_text()
        self.directive()
        self.run_script()
        self.wait_run()
        run = self.runs()[0]
        for name in ('HERMES_HOME', 'HERMES_PROJECTS_HOME', 'HERMES_TOKEN', 'OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'HERMES_CLI'):
            self.assertNotIn(name, run['env'], name + ' must not reach the external engine')
        argv = run['argv']
        self.assertIn('--strict-mcp-config', argv)
        self.assertEqual(json.loads(argv[argv.index('--mcp-config') + 1]), {'mcpServers': {}}, 'no Hermes connector inherited')
        self.assertNotIn('crm', ' '.join(argv))
        self.assertEqual(argv[argv.index('--model') + 1], 'sonnet', 'the project\'s engine model')
        self.assertEqual(argv[argv.index('--effort') + 1], 'beta')
        prompts = '\n'.join(json.loads(l) for l in (self.tmp / 'claude-prompts.log').read_text().splitlines())
        self.assertNotIn(PRIVATE, prompts, 'the profile memory is not given to the engine')
        self.assertIn('Objectif synthétique.', prompts, 'only the project context is')
        # the coordinator keeps its own model and session
        self.assertEqual((self.home / 'config.yaml').read_text(), config_before)
        self.assertEqual({k: self.proj()['main'].get(k) for k in ('session_id', 'bot')}, {k: main_before.get(k) for k in ('session_id', 'bot')})
        to_coord = [s for s in self.sent() if '--resume' in s['argv'] and 'main-1' in s['argv']]
        self.assertFalse(any(a in ('--model', '-m', '--provider') for s in to_coord for a in s['argv']), 'coordinator model never switched')


class ExternalIgnoresAllowedAgents(TE.External):
    locals().update({n: None for n in dir(TE.External) if n.startswith('test')})

    def test_allowed_agents_do_not_gate_an_external_engine(self):
        pj = self.root / 'projects' / 'demo' / 'project.json'
        p = json.loads(pj.read_text())
        p['bots'] = ['bob']                                  # alice not allowed: only matters for Hermes Native
        pj.write_text(json.dumps(p))
        self.directive()
        self.run_script()
        (key, rec), = self.proj()['threads'].items()
        self.assertEqual((rec['harness'], rec['bot'], rec['delegated_bot']), ('claude-code', 'default', 'alice'))
        self.wait_run()
        self.assertEqual(len(self.runs()), 1)


class ExternalDirectiveWithoutAgent(TE.External):
    locals().update({n: None for n in dir(TE.External) if n.startswith('test')})

    def test_block_without_bot_runs_in_the_coordinator_name(self):
        self.directive(text='Je lance.\n```hermes-delegate\n{"chantier":"Export CSV","title":"Export","task":"Corrige l’export."}\n```')
        self.run_script()
        (key, rec), = self.proj()['threads'].items()
        self.assertEqual((rec['harness'], rec['bot'], rec['delegated_bot']), ('claude-code', 'default', 'default'))
        self.wait_run()
        self.assertEqual(len(self.runs()), 1)


class PersonWritesToExternalThread(TE.External):
    locals().update({n: None for n in dir(TE.External) if n.startswith('test')})

    def test_message_queued_by_the_desktop_resumes_the_same_session_once(self):
        self.directive()
        self.run_script()
        self.wait_run()
        self.run_script()                                   # settle the first run
        (key, rec), = self.proj()['threads'].items()
        sid = rec['harness_session']['session_id']
        pj = self.root / 'projects' / 'demo' / 'project.json'
        p = json.loads(pj.read_text())
        p['threads'][key]['pending_followups'] = [{'ref': 'person-1', 'task': 'Ajoute aussi un test.', 'from': 'person'}]
        pj.write_text(json.dumps(p))
        self.run_script()
        self.wait_run(2)
        argv = self.runs()[-1]['argv']
        self.assertEqual(argv[argv.index('--resume') + 1], sid, 'same engine session')
        self.assertNotIn('pending_followups', self.proj()['threads'][key], 'taken off the queue when launched')
        self.run_script()
        self.assertEqual(len(self.runs()), 2, 'never sent twice')
        self.assertEqual(len([s for s in self.sent() if '[THREAD REPORT ' in s['text']]), 1,
                         'only the delegated turn goes to the coordinator')


if __name__ == '__main__':
    unittest.main()
