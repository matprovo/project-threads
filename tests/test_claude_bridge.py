"""Opt-in, offline. Real Hermes, provider and runner. Synthetic CLI and ACP responses."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_supervisor as supervisor
from test_live_threads import H, PT, RUNNER, FAKE_AGENT, ROOT, NODE, HAVE_RUNNER, wait

ENGINE = 'claude-code'
PROVIDER = 'claude-subscription-directsdk-experimental'
SOURCE = os.getenv('PT_TEST_CLAUDE_PROVIDER')
PATCH = ROOT / 'integrations' / 'claude-subscription-directsdk-0.5.5.patch'


@unittest.skipUnless(SOURCE and HAVE_RUNNER, 'requires clean provider 0.5.5 and Hermes interpreter')
class ProviderBridge(supervisor.Supervisor):
    locals().update({n: None for n in dir(supervisor.Supervisor) if n.startswith('test')})

    def test_account_and_session(self):
        root = self.root
        home = self.home
        self.addCleanup(self.coord.close)
        self.addCleanup(self.alice.close)
        provider = home / 'plugins' / PROVIDER
        shutil.copytree(SOURCE, provider)
        subprocess.run(['git', 'apply', '-p2', str(PATCH)], cwd=provider, check=True)
        cli = root / 'claude'
        cli.write_text("""#!/bin/sh
test "$CLAUDE_CONFIG_DIR" = "$HERMES_HOME/cli-logins/claude-subscription-directsdk-experimental/account-demo" || exit 2
test "$1 $2" = "auth status" || exit 2
cat "$HOME/answer"
""")
        cli.chmod(0o700)
        env = dict(HOME=str(root), HERMES_HOME=str(home), HERMES_PROJECTS_HOME=str(root),
                   PATH=f'{root}:/usr/bin:/bin', PT_PYTHON=sys.executable)
        self.env = dict(env, HERMES_CLI=self.env['HERMES_CLI'], FAKE_LOG=self.env['FAKE_LOG'])
        with patch.dict(os.environ, env, clear=True):
            self.exercise(root, cli)

    def exercise(self, root, cli):
        test_adapter = root / 'adapter.mjs'
        test_adapter.write_text("""
if (process.env.ANTHROPIC_API_KEY || process.env.CLAUDE_CODE_OAUTH_TOKEN ||
    process.env.CLAUDE_CODE_EXECUTABLE !== process.env.HOME + '/claude' ||
    !process.env.CLAUDE_CONFIG_DIR?.endsWith('/account-demo')) process.exit(8);
process.env.FAKE_ACP_STATE = process.env.HOME + '/agent.json';
await import(%s);
""" % json.dumps(FAKE_AGENT.as_uri()))
        source = """
import {Runner} from %s;
const r = new Runner();
Object.assign(r.adapters['claude-code'], {command:process.execPath, args:[%s]});
r.reconcile();
await r.listen();
process.on('SIGTERM', async () => {await r.close(); process.exit(0);});
""" % (json.dumps(RUNNER.as_uri()), json.dumps(str(test_adapter)))

        def start():
            env = dict(self.env, ANTHROPIC_API_KEY='must-not-pass', CLAUDE_CONFIG_DIR='/wrong',
                       CLAUDE_CODE_OAUTH_TOKEN='must-not-pass')
            proc = subprocess.Popen([NODE, '--input-type=module', '-e', source], cwd=root, env=env)
            def stop():
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(8)
            self.addCleanup(stop)
            wait(lambda: (root / 'runner.sock').exists())
            return stop

        stop = start()
        self.assertEqual(H.runner_identity(root), {'error': 'claude_account.unavailable'})
        def login(email):
            (root / 'answer').write_text(json.dumps(dict(loggedIn=bool(email), authMethod='claude.ai',
                apiProvider='firstParty', subscriptionType='max', email=email)))
        login('a@example.invalid')
        # Use the provider's own enrollment API with a synthetic directory, never the user's profile.
        subprocess.run([sys.executable, '-I', '-B', '-c', """
from pathlib import Path
from types import SimpleNamespace
import sys
sys.path.insert(0,str(Path(sys.prefix).parent))
from providers import get_provider_profile
from hermes_constants import get_hermes_home
key = 'claude-subscription-directsdk-experimental'
folder = get_hermes_home() / 'cli-logins' / key / 'account-demo'
folder.mkdir(parents=True)
get_provider_profile(key).auth_handler('add', SimpleNamespace(api_key=str(folder)))
"""], cwd=root, check=True, stdout=subprocess.DEVNULL)
        identity = H.runner_identity(root)
        self.assertEqual(set(identity), {'id', 'profile', 'binding'})
        binding = identity['binding']
        pdir = root / 'projects' / 'demo'
        pj = pdir / 'project.json'
        project = self.proj()
        project.update(defaults=dict(harness=ENGINE, claude_binding=binding), security={'worktrees':'off'})
        pj.write_text(json.dumps(project))
        conf = {'harnesses': {'enabled': ['hermes-native', ENGINE], 'engines': {ENGINE: {'binary': str(cli)}}}}
        (root / 'settings.json').write_text(json.dumps(conf))
        decision = H.resolve_project(conf, project, 'coord', pdir)
        self.assertEqual(decision['decision'], 'run', decision)
        self.directive(text=supervisor.DIRECTIVE.replace('Corrige l’export.', 'PT-BRIDGE-TEST'))
        self.assertEqual(self.run_script(), 0)
        (key, rec), = self.proj()['threads'].items()
        self.assertEqual(rec.get('claude_binding'), binding, rec)
        def done(rid):
            return wait(lambda: (r if (r := H.load_run(pdir, rid)) and r['state'] in H.TERMINAL else None))
        r = done(rec['run'])
        self.assertEqual(r['state'], 'completed', r)
        # No manual second supervisor pass. The runner must cause a report on completion.
        wait(lambda: self.sent() and not self.proj()['threads'][key].get('report_pending'))
        reports = [msg for msg in self.sent() if '[THREAD REPORT' in msg['text']]
        self.assertEqual(len(reports), 1, self.proj()['threads'][key])
        self.assertEqual(reports[0]['argv'][:3], ['chat', '--resume', 'main-1'])
        self.assertIn('thread=' + key, reports[0]['text'])
        self.assertIn('PT-BRIDGE-RESULT', reports[0]['text'])
        self.assertEqual(self.run_script(), 0)
        self.assertEqual(len(self.sent()), 1)
        stop()
        start()
        second = done(PT.send(pdir, key, 'history?', 'person')['run'])
        self.assertEqual(second['session_id'], r['session_id'])
        self.assertEqual(second['result']['result'], 'prompts in this session: 2')
        wait(lambda: self.proj()['threads'][key]['status'] == 'idle')
        self.assertEqual(len(self.sent()), 1, 'the direct message must stay in the thread')
        # A new delegated turn may have exactly the same answer. Its report must still arrive once.
        again = PT.send(pdir, key, 'PT-BRIDGE-TEST', 'coordinator', ref='repeat-result')
        third = done(again['run'])
        self.assertEqual(third['session_id'], r['session_id'])
        wait(lambda: len(self.sent()) == 2 and not self.proj()['threads'][key].get('report_pending'))
        self.assertIn('PT-BRIDGE-RESULT', self.sent()[1]['text'])
        self.assertNotIn('history?', self.sent()[1]['text'])
        self.assertNotEqual(self.sent()[0]['text'].splitlines()[0], self.sent()[1]['text'].splitlines()[0])
        self.assertEqual(self.run_script(), 0)
        self.assertEqual(len(self.sent()), 2)
        before = (pj.read_bytes(), sorted(H.runs_dir(pdir).iterdir()))
        for email, reason in [('b@example.invalid', 'mismatch'), ('', 'unavailable')]:
            login(email)
            with self.assertRaisesRegex(PT.ThreadError, 'claude_account.' + reason):
                PT.send(pdir, key, 'refuse this', 'person')
            self.assertEqual(before, (pj.read_bytes(), sorted(H.runs_dir(pdir).iterdir())))


if __name__ == '__main__':
    unittest.main()
