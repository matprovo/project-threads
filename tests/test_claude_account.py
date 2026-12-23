"""Claude Code may run only on the account chosen in Hermes (Settings -> Providers -> Claude Code
(subscription)). Hermes 1.0.4 has no public interface that runs another program on a chosen account id,
so without the provider extension every Claude Code turn is refused, explicitly, BEFORE anything is written: no run, no queue change, no
interrupt, no new session, no other transport. Tested on the REAL scripts (no test override of the rule).
Synthetic data only; the fake `claude` CLI would log any call."""
import ast
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

import test_supervisor as TS

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / 'scripts'
FAKE_CLAUDE = str(Path(__file__).resolve().parent / 'fake_claude.py')
CODE = 'claude_account.unsupported'

sys.path.insert(0, str(SCRIPTS))
import pt_harness as H  # noqa: E402
H._load_engines()
import pt_threads as PT  # noqa: E402
CA = H.account_module()


class Env:
    """A data root with one project and one existing Claude Code thread (ACP session, history, a pending
    follow-up), and no runner."""

    def __init__(self, transport='acp'):
        self.root = Path(tempfile.mkdtemp())
        self.pdir = self.root / 'projects' / 'recette'
        self.pdir.mkdir(parents=True)
        self.work = Path(tempfile.mkdtemp())
        self.key = 't1'
        self.conf = {'harnesses': {'enabled': ['hermes-native', 'claude-code'],
                                   'engines': {'claude-code': {'binary': FAKE_CLAUDE}}}}
        (self.root / 'settings.json').write_text(json.dumps(self.conf))
        self.proj = {'id': 'recette', 'defaults': {'harness': 'claude-code'}, 'threads': {self.key: {
            'harness': 'claude-code', 'transport': transport, 'bot': 'coord', 'cwd': str(self.work),
            'status': 'active', 'title': 'T', 'permission': 'workspace-write',
            'harness_session': 'acp-session-1', 'runs': ['r-old000000001'], 'run': 'r-old000000001',
            'pending_followups': [{'text': 'déjà en file', 'sender': 'person', 'ref': 'q-1'}]}}}
        (self.pdir / 'project.json').write_text(json.dumps(self.proj))
        (self.pdir / 'runs').mkdir()
        (self.pdir / 'runs' / 'r-old000000001.json').write_text(json.dumps(
            {'id': 'r-old000000001', 'harness': 'claude-code', 'state': 'completed', 'thread': self.key}))
        self.before = self.snapshot()

    def snapshot(self):
        files = {}
        for f in sorted(self.root.rglob('*')):
            if f.is_file():
                files[str(f.relative_to(self.root))] = f.read_bytes()
        return files

    def unchanged(self, test):
        after = self.snapshot()
        test.assertEqual(sorted(after), sorted(self.before), 'no file created or removed')
        for k, v in self.before.items():
            test.assertEqual(after[k], v, '%s unchanged' % k)


class Rule(unittest.TestCase):
    def test_claude_code_is_refused_and_other_engines_are_not_concerned(self):
        with self.assertRaises(CA.AccountError) as cm:
            CA.check('claude-code')
        self.assertEqual(cm.exception.code, CODE)
        self.assertIn('Settings -> Providers', cm.exception.message)
        for h in ('hermes-native', 'codex', 'antigravity', None):
            CA.check(h)       # no error
        with self.assertRaises(H.AccountRefused) as cm:
            H.check_account('claude-code')
        self.assertEqual((cm.exception.category, cm.exception.code), ('auth', CODE))

    def test_legacy_terminal_status_is_never_used_or_refreshed(self):
        env = Env()
        root = env.root
        conf = env.conf
        opts = conf['harnesses']['engines']['claude-code']
        opts['auth_mode'] = 'api'
        cached = {'options_sig': json.dumps(opts, sort_keys=True), 'probed_at': H.now_iso(),
                  'detect': {'installed': True}, 'auth': {'state': 'ok', 'method': 'api_key'}}
        (root / H.STATUS_FILE).write_text(json.dumps({'engines': {'claude-code': cached}}))
        self.assertNotIn('claude-code', H.public_status(root)['engines'])
        for force in (False, True):
            av = H.availability(conf, root, force=force, env={'HOME': str(root), 'PATH': os.environ['PATH']})
            self.assertEqual(av['claude-code']['auth']['reason'], CODE)
            self.assertTrue(av['claude-code']['detect']['installed'])
            self.assertFalse((root / 'claude-argv.log').exists())
            item = H.public_status(root)['engines']['claude-code']
            self.assertFalse(item['login'])
            self.assertEqual(item['auth']['state'], 'blocked')

    def test_no_private_hermes_function_no_token_no_folder(self):
        src = (SCRIPTS / 'pt_claude_account.py').read_text(encoding='utf-8')
        tree = ast.parse(src)
        imports = [n for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))]
        self.assertEqual([getattr(n, 'module', None) for n in imports], ['__future__'], 'stdlib only, no Hermes import')
        code = ast.unparse(tree.body[1:])
        for word in ('_pool_entry', '_profile_scope', 'login_dir', 'CLAUDE_CONFIG_DIR', 'CLAUDE_CODE_OAUTH_TOKEN', 'open('):
            self.assertNotIn(word, code)
        # transport_for never falls back to the one-process-per-turn path because the runner is down
        self.assertEqual(H.transport_for('claude-code', {}, Path(tempfile.mkdtemp())), 'acp')


class Entries(unittest.TestCase):
    def setUp(self):
        self.old = os.environ.get('HERMES_PROJECTS_HOME')
        self.e = Env()
        os.environ['HERMES_PROJECTS_HOME'] = str(self.e.root)
        os.environ['HOME'] = str(self.e.root)      # the fake CLI would log under $HOME

    def tearDown(self):
        if self.old is None:
            os.environ.pop('HERMES_PROJECTS_HOME', None)
        else:
            os.environ['HERMES_PROJECTS_HOME'] = self.old

    def no_claude_call(self):
        self.assertFalse((self.e.root / 'claude-argv.log').exists(), 'the claude CLI was never called')

    def test_harness_start_refused_new_and_resumed_print_and_acp(self):
        ad = H.adapter('claude-code', self.e.conf)
        for transport in ('print', 'acp'):
            for sid in (None, 'acp-session-1'):
                with self.assertRaises(H.AccountRefused):
                    H.start(self.e.pdir, ad, {}, thread=self.e.key, bot='coord', prompt='x', cwd=str(self.e.work),
                            permission='workspace-write', session_id=sid, transport=transport)
        self.e.unchanged(self)
        self.no_claude_call()

    def test_codex_case_existing_thread_with_queue_and_runner_down(self):
        """The recette bug: 200 queued, queue 1 -> 2 and a run created although the runner was down."""
        for interrupt in (False, True):
            with self.assertRaises(PT.ThreadError) as cm:
                PT.send(self.e.pdir, self.e.key, 'encore', 'person', interrupt, 'ref-x')
            self.assertEqual((cm.exception.status, cm.exception.code), (409, CODE))
        out = PT.drain(self.e.pdir, self.e.key, self.e.conf)
        self.assertEqual(out, {'sent': False, 'why': CODE})
        self.e.unchanged(self)      # queue (1 entry), session, runs: identical, zero new run
        rec = json.loads((self.e.pdir / 'project.json').read_text())['threads'][self.e.key]
        self.assertEqual(len(rec['pending_followups']), 1)
        self.assertEqual(rec['harness_session'], 'acp-session-1')
        self.assertEqual(sorted(p.name for p in (self.e.pdir / 'runs').iterdir()), ['r-old000000001.json'])
        self.no_claude_call()

    def test_print_thread_is_refused_too(self):
        e = Env(transport='print')
        with self.assertRaises(PT.ThreadError) as cm:
            PT.send(e.pdir, e.key, 'encore', 'person')
        self.assertEqual(cm.exception.code, CODE)
        e.unchanged(self)


class Backend(unittest.TestCase):
    def setUp(self):
        try:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest('fastapi not installed')
        import dashboard.plugin_api as api
        self.old = os.environ.get('HERMES_PROJECTS_HOME')
        self.e = Env()
        os.environ['HERMES_PROJECTS_HOME'] = str(self.e.root)
        os.environ.pop('PT_RUNNER_SOCK', None)
        app = FastAPI()
        app.include_router(api.make_router(self.e.root / 'projects'))
        self.c = TestClient(app)

    def tearDown(self):
        if self.old is None:
            os.environ.pop('HERMES_PROJECTS_HOME', None)
        else:
            os.environ['HERMES_PROJECTS_HOME'] = self.old

    def test_message_refused_before_any_write(self):
        base = '/projects/recette/threads/t1/messages'
        for body in ({'text': 'encore'}, {'text': 'encore', 'interrupt': True}):
            r = self.c.post(base, json=body)
            self.assertEqual(r.status_code, 409, r.text)
            self.assertEqual(r.json()['detail'], CODE)
        self.e.unchanged(self)

    def test_claude_connection_says_only_cli_and_runner(self):
        r = self.c.get('/claude-connection')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {'cli': True, 'runner': False})     # fake binary set in settings, no runner
        (self.e.root / 'settings.json').write_text(json.dumps({'harnesses': {'engines': {'claude-code': {'binary': '/nope/claude'}}}}))
        old = os.environ.get('PATH'), os.environ.get('HOME')
        os.environ['PATH'] = os.environ['HOME'] = str(self.e.work)    # no claude anywhere
        try:
            self.assertEqual(self.c.get('/claude-connection').json(), {'cli': False, 'runner': False})
        finally:
            os.environ['PATH'], os.environ['HOME'] = old
        self.assertEqual(self.e.snapshot().keys() - self.e.before.keys(), set(), 'read only')

    def test_no_route_to_choose_or_pass_an_account(self):
        for method in ('put', 'post', 'delete'):
            r = getattr(self.c, method)('/projects/recette/claude-account', **({} if method == 'delete' else {'json': {'id': 'x', 'login_dir': '/tmp'}}))
            self.assertIn(r.status_code, (404, 405))


class AccountBinding(unittest.TestCase):
    def test_existing_thread_never_inherits_a_new_project_account(self):
        from unittest.mock import patch
        env = Env()
        pj = env.pdir / 'project.json'
        a, b = 'a' * 64, 'b' * 64
        env.proj['defaults']['claude_binding'] = b
        pj.write_text(json.dumps(env.proj))
        with patch.object(H, 'runner_identity', return_value={'binding': b}):
            self.assertEqual(H.check_account('claude-code', env.pdir), b)
            with self.assertRaises(H.AccountRefused):  # legacy thread without a binding
                H.check_account('claude-code', env.pdir, env.key)
            env.proj['threads'][env.key]['claude_binding'] = a
            pj.write_text(json.dumps(env.proj))
            with self.assertRaises(H.AccountRefused) as error:
                H.check_account('claude-code', env.pdir, env.key)
            self.assertEqual(error.exception.code, 'claude_account.mismatch')
        with patch.object(H, 'runner_identity', return_value={'binding': a}):
            self.assertEqual(H.check_account('claude-code', env.pdir, env.key), a)
            with self.assertRaises(H.AccountRefused):
                H.check_account('claude-code', env.pdir)


class SupervisorRefuses(TS.Supervisor):
    """The real supervisor script: a Claude Code directive gives a thread that states the refusal, no run."""
    locals().update({n: None for n in dir(TS.Supervisor) if n.startswith('test')})

    def setUp(self):
        super().setUp()
        self.env['HOME'] = str(self.tmp)
        (self.root / 'settings.json').write_text(json.dumps({
            'labels': {'alice': 'Alice'}, 'language': 'fr',
            'harnesses': {'enabled': ['claude-code'], 'default': 'claude-code',
                          'engines': {'claude-code': {'binary': FAKE_CLAUDE}}}}))
        pj = self.root / 'projects' / 'demo' / 'project.json'
        p = json.loads(pj.read_text())
        p['defaults'] = {'harness': 'claude-code'}
        pj.write_text(json.dumps(p))

    def test_existing_busy_thread_cannot_queue_or_lose_its_identity(self):
        self.directive()
        for transport in ('print', 'acp'):
            with self.subTest(transport=transport):
                rec = {'harness': 'claude-code', 'transport': transport, 'status': 'active',
                       'bot': 'default', 'chantier': 'export-csv',
                       'harness_session': {'session_id': 'prior', 'account_id': 'original'},
                       'pending_followups': [{'ref': 'prior', 'task': 'Prior message'}]}
                self.write({'thread-prior': rec}, refs=[], chantiers={'export-csv': 'thread-prior'})
                self.assertEqual(self.run_script(), 0)
                p = self.proj()
                self.assertEqual(list(p['threads']), ['thread-prior'])
                saved = p['threads']['thread-prior']
                self.assertEqual(saved['pending_followups'], rec['pending_followups'])
                self.assertEqual(saved['harness_session'], rec['harness_session'])
                self.assertEqual(saved['harness_block']['category'], CODE)
                self.assertEqual(len(p['main']['delegated_refs']), 1)
                self.assertNotIn('run', saved)
                self.assertEqual(self.creates(), [])

    def test_new_thread_states_the_refusal_and_starts_nothing(self):
        self.directive()
        self.assertEqual(self.run_script(), 0)
        p = self.proj()
        (key, rec), = p['threads'].items()
        self.assertEqual(rec['harness'], 'claude-code')
        self.assertEqual(rec['status'], 'error')
        self.assertEqual(rec['harness_block'], {'state': 'blocked_auth', 'category': CODE, 'decision': 'fail'})
        self.assertNotIn('run', rec)
        self.assertFalse(rec.get('session_id'))
        self.assertFalse((self.root / 'projects' / 'demo' / 'runs').exists() and any((self.root / 'projects' / 'demo' / 'runs').iterdir()))
        self.assertEqual(rec['transport'], 'acp')
        log = self.tmp / 'claude-argv.log'
        calls = [json.loads(l)['argv'] for l in log.read_text().splitlines()] if log.exists() else []
        self.assertEqual(calls, [], 'no terminal login probe or Claude Code turn')
        self.assertEqual(self.creates(), [], 'no Hermes session either')
        self.assertEqual(len(p['main']['delegated_refs']), 1, 'the directive is consumed once, never retried')
        self.run_script()
        self.assertEqual(len(self.proj()['threads']), 1)


if __name__ == '__main__':
    unittest.main()


class HostBinding(unittest.TestCase):
    """One Claude Code sign-in per host: approved once in settings.json, used by every project that has
    no binding of its own. A project's own binding still wins; an existing thread keeps its own."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.pdir = self.root / 'projects' / 'reveal'
        self.pdir.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.root, True)
        self.host, self.other = 'a' * 64, 'b' * 64

    def write(self, settings=None, defaults=None):
        (self.root / 'settings.json').write_text(json.dumps(settings or {}))
        (self.pdir / 'project.json').write_text(json.dumps({'id': 'reveal', 'defaults': {'harness': 'claude-code', **(defaults or {})}, 'threads': {}}))

    def check(self, actual):
        orig = H.runner_identity
        H.runner_identity = lambda root: actual
        try:
            return H.check_account('claude-code', self.pdir)
        finally:
            H.runner_identity = orig

    def test_project_without_binding_uses_the_host_binding(self):
        self.write({'harnesses': {'claude_binding': self.host}})
        self.assertEqual(H.project_claude_binding(json.loads((self.pdir / 'project.json').read_text()), self.root), self.host)
        self.assertEqual(self.check({'profile': 'default', 'id': 'x', 'binding': self.host}), self.host)
        with self.assertRaises(H.AccountRefused):
            self.check({'profile': 'default', 'id': 'x', 'binding': self.other})

    def test_own_binding_wins_and_nothing_approved_means_refused(self):
        self.write({'harnesses': {'claude_binding': self.host}}, {'claude_binding': self.other})
        with self.assertRaises(H.AccountRefused):
            self.check({'profile': 'default', 'id': 'x', 'binding': self.host})
        self.write({})
        with self.assertRaises(H.AccountRefused):
            self.check({'profile': 'default', 'id': 'x', 'binding': self.host})
        self.write({'harnesses': {'claude_binding': 'not-hex'}})
        self.assertEqual(H.host_claude_binding(self.root), '')

    def test_settings_expose_it_and_validation_rejects_garbage(self):
        self.assertEqual(H.harness_settings({'harnesses': {'claude_binding': self.host}})['claude_binding'], self.host)
        self.assertEqual(H.harness_settings({'harnesses': {'claude_binding': 'x'}})['claude_binding'], '')
