"""Live threads (transport "acp"): the real runner process (runner/pt-runner.mjs) with the fake ACP agent,
driven from Python like the backend and the supervisor do (pt_harness.start, pt_threads.send/drain).
Covers the direct chat, the queue drained by the runner at the end of a turn, "interrupt and send",
the coordinator note, structured results, and the worktree service. Never a real engine, never the network."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parent.parent
RUNNER = ROOT / 'runner' / 'pt-runner.mjs'
FAKE_AGENT = ROOT / 'runner' / 'test' / 'fake-acp-agent.mjs'
FAKE_CLAUDE = str(Path(__file__).parent / 'fake_claude.py')
NODE = shutil.which('node')
HAVE_RUNNER = bool(NODE) and (ROOT / 'runner' / 'node_modules' / '@agentclientprotocol' / 'sdk').is_dir()

sys.path.insert(0, str(ROOT / 'scripts'))
if 'pt_harness' not in sys.modules:
    spec = importlib.util.spec_from_file_location('pt_harness', ROOT / 'scripts' / 'pt_harness.py')
    mod = importlib.util.module_from_spec(spec)
    sys.modules['pt_harness'] = mod
    spec.loader.exec_module(mod)
H = sys.modules['pt_harness']
H._load_engines()
# The runner and the thread chat are engine-agnostic. Claude Code itself is refused everywhere until Hermes
# offers a public way to hand it the chosen account (tests/test_claude_account.py): these tests drive the
# same machinery with a test-only engine (the Claude Code adapter under another id, fake CLI, fake ACP agent).
ENGINE = 'acp-test'


class _AcpTest(sys.modules['pt_harness_claude'].ClaudeCode):
    id, label = ENGINE, 'ACP test engine'


H.register(_AcpTest)
if ENGINE not in H.ACP_ENGINES:
    H.ACP_ENGINES = H.ACP_ENGINES + (ENGINE,)
# The backend re-imports pt_harness unless it is this install's unchanged file: mark it so (same signature).
H._PT_SIG = tuple((str(f), f.stat().st_size, f.stat().st_mtime_ns) for f in sorted((ROOT / 'scripts').glob('pt_harness*.py')))
import pt_threads as PT  # noqa: E402
import pt_worktree as WT  # noqa: E402


def wait(fn, timeout=15.0):
    t0 = time.time()
    while True:
        v = fn()
        if v:
            return v
        if time.time() - t0 > timeout:
            raise AssertionError('timeout')
        time.sleep(0.05)


@unittest.skipUnless(HAVE_RUNNER, 'runner dependencies not installed (npm ci in runner/)')
class LiveThreads(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(tempfile.mkdtemp())
        cls.old_env = dict(os.environ)
        os.environ['HERMES_PROJECTS_HOME'] = str(cls.root)
        os.environ.pop('PT_RUNNER_SOCK', None)
        # The runner's drain hook runs pt_threads.py with PT_PYTHON: a wrapper that also registers the test engine.
        py = cls.root / 'python-acp-test'
        py.write_text('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (sys.executable, Path(__file__).with_name('acp_test_python.py')))
        py.chmod(0o755)
        env = dict(os.environ, PT_PYTHON=str(py), PT_APPROVAL_TIMEOUT_S='5',
                   PT_RUNNER_ADAPTERS=json.dumps({ENGINE: {'command': NODE, 'args': [str(FAKE_AGENT)],
                                                                  'env': {'FAKE_ACP_STATE': str(cls.root / 'fake.json'),
                                                                          'FAKE_ACP_STEER': '1'}}}))
        cls.proc = subprocess.Popen([NODE, str(RUNNER)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        wait(lambda: (cls.root / 'runner.sock').exists())
        cls.conf = {'harnesses': {'enabled': ['hermes-native', ENGINE], 'engines': {ENGINE: {'binary': FAKE_CLAUDE}}}}
        (cls.root / 'settings.json').write_text(json.dumps(cls.conf))

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        os.environ.clear()
        os.environ.update(cls.old_env)

    def setUp(self):
        self.pid = 'p-' + os.urandom(3).hex()
        self.pdir = self.root / 'projects' / self.pid
        self.pdir.mkdir(parents=True)
        self.work = Path(tempfile.mkdtemp())
        self.key = 'thread-' + os.urandom(6).hex()
        proj = {'id': self.pid, 'threads': {self.key: {'harness': ENGINE, 'transport': 'acp', 'bot': 'coord', 'cwd': str(self.work),
                                                      'status': 'creating', 'title': 'T', 'permission': 'workspace-write'}}}
        (self.pdir / 'project.json').write_text(json.dumps(proj))

    def proj(self):
        return json.loads((self.pdir / 'project.json').read_text())

    def rec(self):
        return self.proj()['threads'][self.key]

    def run_of(self, rid):
        return H.load_run(self.pdir, rid)

    def done(self, rid, timeout=15.0):
        return wait(lambda: (lambda r: r if r and r.get('state') in H.TERMINAL else None)(self.run_of(rid)), timeout)

    def first_turn(self, text='hello'):
        ad = H.adapter(ENGINE, self.conf)
        run = H.start(self.pdir, ad, {}, thread=self.key, bot='coord', prompt='[context]\n' + text, cwd=str(self.work),
                      permission='workspace-write', transport='acp', user_text=text, ref='ref-first')
        p = self.proj()
        p['threads'][self.key].update(run=run['id'], runs=[run['id']], status='active')
        (self.pdir / 'project.json').write_text(json.dumps(p))
        return self.done(run['id'])

    def test_first_turn_then_direct_message_in_the_same_session(self):
        r1 = self.first_turn('hello')
        self.assertEqual(r1['state'], 'completed')
        self.assertEqual(r1['transport'], 'acp')
        self.assertTrue(r1['session_id'])
        ev = [json.loads(l) for l in (H.runs_dir(self.pdir) / (r1['id'] + '.events.jsonl')).read_text().splitlines()]
        self.assertEqual(ev[0]['kind'], 'user.message')
        self.assertEqual(ev[0]['data']['text'], 'hello')           # the chat shows the task, not the context block
        out = PT.send(self.pdir, self.key, 'history?', 'person')
        self.assertFalse(out['queued'])
        r2 = self.done(out['run'])
        self.assertEqual(r2['session_id'], r1['session_id'])
        self.assertEqual(r2['result']['result'], 'prompts in this session: 2')
        rec = self.rec()
        self.assertEqual(rec['harness_session']['session_id'], r1['session_id'])
        self.assertFalse(rec['report_pending'], 'a private turn cannot be forwarded')
        self.assertNotIn('person_notes', rec)
        self.assertEqual(rec['report_turn'], r2['id'])
        tv = PT.thread_events(self.pdir, rec)
        self.assertEqual([x['run']['id'] for x in tv['runs']], [r1['id'], r2['id']])
        since = {x['run']['id']: x['run']['last_event_seq'] for x in tv['runs']}
        self.assertEqual(PT.thread_events(self.pdir, rec, since)['runs'], [])

    def test_message_while_busy_is_queued_then_sent_by_the_runner_at_the_end_of_the_turn(self):
        self.first_turn()
        slow = PT.send(self.pdir, self.key, 'slow please', 'person')
        wait(lambda: self.run_of(slow['run'])['state'] == 'running')
        q = PT.send(self.pdir, self.key, 'hello again', 'person')
        self.assertEqual((q['queued'], q['position']), (True, 1))
        self.assertEqual(self.done(slow['run'])['state'], 'completed')
        # The runner calls `pt_threads.py drain` itself: no 2-minute pass, no Desktop needed.
        rid = wait(lambda: (lambda r: r['run'] if r.get('run') != slow['run'] else None)(self.rec()))
        self.assertEqual(self.done(rid)['result']['result'], 'Echo: hello again')
        self.assertNotIn('pending_followups', self.rec())

    def test_interrupt_and_send(self):
        self.first_turn()
        slow = PT.send(self.pdir, self.key, 'slow please', 'person')
        wait(lambda: self.run_of(slow['run'])['state'] == 'running')
        out = PT.send(self.pdir, self.key, 'history?', 'person', interrupt=True)
        self.assertTrue(out['interrupt'])
        self.assertEqual(out['cancel'], 'requested')
        rs = self.done(slow['run'])
        self.assertEqual(rs['state'], 'canceled')
        rid = wait(lambda: (lambda r: r['run'] if r.get('run') != slow['run'] else None)(self.rec()))
        self.assertEqual(self.done(rid)['result']['result'], 'prompts in this session: 3')

    def test_steer_joins_the_running_turn_no_queue_no_new_run(self):
        self.first_turn()
        slow = PT.send(self.pdir, self.key, 'slow please', 'person')
        wait(lambda: self.run_of(slow['run'])['state'] == 'running')
        time.sleep(0.3)
        out = PT.steer(self.pdir, self.key, 'only the tests', ref='person-s1')
        self.assertEqual((out['steered'], out['run']), (True, slow['run']))
        self.assertNotIn('pending_followups', self.rec())        # not queued
        rs = self.done(slow['run'])
        self.assertEqual(rs['state'], 'completed')
        self.assertIn('steered: only the tests', rs['result']['result'])
        self.assertTrue(rs['steering'])
        self.assertEqual(self.rec()['run'], slow['run'])            # no new turn
        evs = [json.loads(l) for l in (H.runs_dir(self.pdir) / (slow['run'] + '.events.jsonl')).read_text().splitlines()]
        st = [e['data'] for e in evs if e['kind'] == 'user.message' and e['data'].get('steer')]
        self.assertEqual([(d['text'], d['from']) for d in st], [('only the tests', 'person')])
        # Idle thread: refused with the exact reason, nothing sent, nothing queued.
        with self.assertRaises(PT.ThreadError) as e:
            PT.steer(self.pdir, self.key, 'too late')
        self.assertEqual((e.exception.status, e.exception.code), (409, 'steer.idle'))
        self.assertNotIn('pending_followups', self.rec())

    def test_steer_refused_for_a_print_turn(self):
        run = {'id': 'r-' + os.urandom(6).hex(), 'contract': 1, 'thread': self.key, 'harness': ENGINE, 'state': 'running',
               'transport': 'print', 'last_event_seq': 0}
        H.save_run(self.pdir, run)
        p = self.proj()
        p['threads'][self.key].update(run=run['id'], runs=[run['id']], status='active')
        (self.pdir / 'project.json').write_text(json.dumps(p))
        with self.assertRaises(PT.ThreadError) as e:
            PT.steer(self.pdir, self.key, 'change course')
        self.assertEqual(e.exception.code, 'steer.unsupported')

    def test_queue_is_bounded_and_needs_a_live_external_thread(self):
        self.first_turn()
        slow = PT.send(self.pdir, self.key, 'slow please', 'person')
        wait(lambda: self.run_of(slow['run'])['state'] == 'running')
        for i in range(PT.QUEUE_MAX):
            PT.send(self.pdir, self.key, 'm%d' % i, 'person')
        with self.assertRaises(PT.ThreadError) as e:
            PT.send(self.pdir, self.key, 'one too many', 'person')
        self.assertEqual(e.exception.code, 'queue.full')
        H.cancel(self.pdir, slow['run'])
        p = self.proj()
        p['threads'][self.key]['transport'] = 'print'
        p['threads'][self.key].pop('pending_followups', None)
        (self.pdir / 'project.json').write_text(json.dumps(p))
        with self.assertRaises(PT.ThreadError) as e:
            PT.send(self.pdir, self.key, 'x', 'person')
        self.assertEqual(e.exception.code, 'thread.notLive')

    def test_question_and_structured_result_go_to_the_coordinator_report(self):
        self.first_turn()
        out = PT.send(self.pdir, self.key, 'ask: which database?', 'coordinator')
        r = self.done(out['run'])
        txt = H.result_text(r, 'en')
        self.assertIn('```hermes-status', txt)
        self.assertIn('"state": "waiting"', txt)
        self.assertIn('which database?', txt)
        out = PT.send(self.pdir, self.key, 'submit: ' + json.dumps({'summary': 'Done', 'files_changed': ['a.py'], 'tests_run': ['pytest -q']}), 'coordinator')
        txt = H.result_text(self.done(out['run']), 'en')
        self.assertTrue(txt.startswith('Done\nFiles changed: a.py\nTests run: pytest -q'))
        self.assertNotIn('report_mode', self.rec())                # coordinator turns are reported in full

    def test_backend_routes_chat_approval_interrupt(self):
        try:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest('fastapi not installed')
        import dashboard.plugin_api as api
        app = FastAPI()
        app.include_router(api.make_router(self.root / 'projects'))
        c = TestClient(app)
        self.assertTrue(c.get('/status').json()['live_threads'])
        self.assertTrue(c.get('/runner').json()['available'])
        self.first_turn('hello')
        base = '/projects/%s/threads/%s' % (self.pid, self.key)
        r = c.post(base + '/messages', json={'text': 'permission please'})
        self.assertEqual(r.status_code, 200, r.text)
        rid = r.json()['run']

        def pending():
            out = c.post(base + '/events', json={'since': {}}).json()
            run = [x for x in out['runs'] if x['run']['id'] == rid]
            evs = run[0]['events'] if run else []
            return [e for e in evs if e['kind'] == 'permission.request']
        req = wait(pending)[0]['data']
        self.assertIn('allow_always', req['choices'])
        bad = c.post(base + '/approvals', json={'run': 'r-nope', 'request_id': 'x', 'decision': 'allow_once'})
        self.assertEqual(bad.status_code, 404)
        ok = c.post(base + '/approvals', json={'run': rid, 'request_id': req['request_id'], 'decision': 'allow_once'})
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(self.done(rid)['state'], 'completed')
        out = c.post(base + '/events', json={'since': {}}).json()
        kinds = [e['kind'] for x in out['runs'] for e in x['events']]
        self.assertIn('permission.resolved', kinds)
        self.assertEqual(out['thread']['transport'], 'acp')
        # incremental: nothing new for finished runs already seen
        seen = {x['run']['id']: x['run']['last_event_seq'] for x in out['runs']}
        self.assertEqual(c.post(base + '/events', json={'since': seen}).json()['runs'], [])
        # interrupt and send while a slow turn runs
        r = c.post(base + '/messages', json={'text': 'slow'}).json()
        wait(lambda: (self.run_of(r['run']) or {}).get('state') == 'running')
        q = c.post(base + '/messages', json={'text': 'history?', 'interrupt': True}).json()
        self.assertTrue(q['queued'] and q['interrupt'])
        self.assertEqual(self.done(r['run'])['state'], 'canceled')
        nxt = wait(lambda: (lambda rec: rec['run'] if rec.get('run') != r['run'] else None)(self.rec()))
        self.assertEqual(self.done(nxt)['state'], 'completed')
        # steer through the backend: joins the running turn
        r = c.post(base + '/messages', json={'text': 'slow'}).json()
        wait(lambda: (self.run_of(r['run']) or {}).get('state') == 'running')
        time.sleep(0.3)
        s = c.post(base + '/steer', json={'text': 'shorter please'})
        self.assertEqual(s.status_code, 200, s.text)
        self.assertEqual(s.json()['run'], r['run'])
        self.assertIn('steered: shorter please', self.done(r['run'])['result']['result'])
        idle = c.post(base + '/steer', json={'text': 'again'})
        self.assertEqual((idle.status_code, idle.json()['detail']), (409, 'steer.idle'))
        self.assertEqual(c.post(base + '/steer', json={'text': 'x', 'extra': 1}).status_code, 422)
        self.assertEqual(c.post(base + '/messages', json={'text': ''}).status_code, 422)
        self.assertEqual(c.post('/projects/%s/threads/nope/messages' % self.pid, json={'text': 'x'}).status_code, 404)

    def test_transport_choice(self):
        self.assertEqual(H.transport_for(ENGINE, self.conf, self.root), 'acp')
        pinned = {'harnesses': {'engines': {ENGINE: {'transport': 'print'}}}}
        self.assertEqual(H.transport_for(ENGINE, pinned, self.root), 'print')
        self.assertEqual(H.transport_for('codex', self.conf, self.root), 'print')
        self.assertEqual(H.transport_for('antigravity', self.conf, self.root), 'print')
        for eng in ('codex', 'antigravity'):
            opted = {'harnesses': {'engines': {eng: {'transport': 'acp'}}}}
            self.assertEqual(H.transport_for(eng, opted, self.root), 'acp')
            self.assertEqual(H.transport_for(eng, opted, Path(tempfile.mkdtemp())), 'acp')
        # No runner there: still 'acp' (the turn then fails explicitly), never a silent switch to 'print'.
        self.assertEqual(H.transport_for(ENGINE, self.conf, Path(tempfile.mkdtemp())), 'acp')
        self.assertEqual(H.transport_for('claude-code', self.conf, Path(tempfile.mkdtemp())), 'acp')


class RunnerDown(unittest.TestCase):
    def test_acp_turn_without_runner_fails_honestly(self):
        root = Path(tempfile.mkdtemp())
        pdir = root / 'projects' / 'demo'
        pdir.mkdir(parents=True)
        old = os.environ.get('HERMES_PROJECTS_HOME')
        os.environ['HERMES_PROJECTS_HOME'] = str(root)
        try:
            ad = H.adapter(ENGINE, {'harnesses': {'engines': {ENGINE: {'binary': FAKE_CLAUDE}}}})
            run = H.start(pdir, ad, {}, thread='thread-abcdefgh', bot='b', prompt='x', cwd=str(pdir), permission='read-only', transport='acp')
        finally:
            if old is None:
                os.environ.pop('HERMES_PROJECTS_HOME', None)
            else:
                os.environ['HERMES_PROJECTS_HOME'] = old
        self.assertEqual(run['state'], 'harness_unavailable')
        self.assertIn('runner', run['error']['message'])


@unittest.skipUnless(shutil.which('git'), 'git missing')
class Worktrees(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.repo = Path(tempfile.mkdtemp())
        g = lambda *a: subprocess.run(['git', '-C', str(self.repo), *a], check=True, capture_output=True)
        g('init', '-q', '-b', 'main')
        g('-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-q', '--allow-empty', '-m', 'init')
        (self.repo / 'app').mkdir()

    def test_one_worktree_and_branch_per_thread(self):
        a = WT.create(self.repo / 'app', self.root, 'demo', 'thread-aaaaaaaa', 'Fix the login page!')
        b = WT.create(self.repo / 'app', self.root, 'demo', 'thread-bbbbbbbb', 'Other')
        self.assertNotEqual(a['path'], b['path'])
        self.assertEqual(a['branch'], 'threads/thread-aaaaaaaa-fix-the-login-page')
        self.assertEqual(a['base_ref'], 'HEAD')                   # no remote here
        self.assertEqual(len(a['base_sha']), 40)
        self.assertTrue(a['cwd'].endswith('/app'))
        out = subprocess.run(['git', '-C', a['path'], 'branch', '--show-current'], capture_output=True, text=True).stdout.strip()
        self.assertEqual(out, a['branch'])
        # Reconciliation: a worktree no thread owns is listed as an orphan, never removed on its own.
        pdir = self.root / 'projects' / 'demo'
        pdir.mkdir(parents=True)
        (pdir / 'project.json').write_text(json.dumps({'id': 'demo', 'threads': {'thread-aaaaaaaa': {'worktree': a}}}))
        lst = WT.listing(self.root)
        self.assertEqual([o['path'] for o in lst['orphans']], [os.path.realpath(b['path'])])
        WT.remove(a)
        self.assertFalse(Path(a['path']).exists())
        self.assertEqual(WT.listing(self.root)['missing'][0]['thread'], 'thread-aaaaaaaa')

    def test_not_a_repository(self):
        self.assertIsNone(WT.create(Path(tempfile.mkdtemp()), self.root, 'demo', 'thread-cccccccc'))

    def test_status_dirty_ahead_and_root_checked_remove(self):
        wt = WT.create(self.repo / 'app', self.root, 'demo', 'thread-dddddddd', 'Status check')
        st0 = WT.status(wt)
        self.assertEqual(st0, {'exists': True, 'dirty': False, 'dirty_files': 0, 'commits_ahead': 0})
        (Path(wt['path']) / 'draft.txt').write_text('wip\n', encoding='utf-8')
        st1 = WT.status(wt)
        self.assertEqual((st1['dirty'], st1['dirty_files'], st1['commits_ahead']), (True, 1, 0))
        subprocess.run(['git', '-C', wt['path'], 'add', 'draft.txt'], check=True, capture_output=True)
        subprocess.run(['git', '-C', wt['path'], '-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-q', '-m', 'wip'], check=True, capture_output=True)
        st2 = WT.status(wt)
        self.assertEqual((st2['dirty'], st2['dirty_files'], st2['commits_ahead']), (False, 0, 1))
        # Outside managed root: strictly refused
        outside = Path(tempfile.mkdtemp())
        with self.assertRaises(WT.WorktreeError):
            WT.remove({'repo': str(self.repo), 'path': str(outside), 'branch': 'threads/evil'}, root=self.root)
        self.assertTrue(outside.is_dir())
        # project_worktrees includes enriched status + orphan folders
        orphan = self.root / 'worktrees' / 'demo' / 'thread-orphan01'
        orphan.mkdir(parents=True)
        doc = {'id': 'demo', 'threads': {'thread-dddddddd': {'title': 'Status check', 'harness': 'codex', 'status': 'idle', 'worktree': wt}}}
        listed = WT.project_worktrees(self.root, 'demo', doc)
        self.assertEqual(len(listed['worktrees']), 1)
        self.assertEqual(listed['worktrees'][0]['commits_ahead'], 1)
        self.assertEqual(listed['worktrees'][0]['harness'], 'codex')
        self.assertEqual([o['thread'] for o in listed['orphans']], ['thread-orphan01'])
        # Clean removal works with managed root and prunes missing folder cleanly
        WT.remove(wt, root=self.root)
        self.assertFalse(Path(wt['path']).exists())
        self.assertFalse(WT.status(wt)['exists'])
        WT.remove(wt, root=self.root)  # idempotent prune when already removed

    def test_worktree_api_list_and_remove_endpoints(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from dashboard.plugin_api import make_router, project_sessions
        projects_dir = self.root / 'projects'
        pdir = projects_dir / 'demo'
        pdir.mkdir(parents=True)
        wt = WT.create(self.repo / 'app', self.root, 'demo', 'thread-eeeeeeee', 'API test')
        doc = {'id': 'demo', 'name': 'Demo', 'version': '0.10.15', 'threads': {
            'thread-eeeeeeee': {
                'title': 'API test', 'harness': 'antigravity', 'bot': 'alice',
                'status': 'active', 'run_state': 'running', 'cwd': wt['cwd'], 'worktree': wt,
                'harness_session': {'harness': 'antigravity', 'session_id': 'conv-xyz123'},
            },
        }}
        (pdir / 'project.json').write_text(json.dumps(doc), encoding='utf-8')
        # project_sessions exposes harness_session.session_id when top-level session_id is absent
        sess = project_sessions(doc)
        self.assertEqual(sess[0]['session_id'], 'conv-xyz123')
        app = FastAPI()
        app.include_router(make_router(projects_dir))
        c = TestClient(app)
        res = c.get('/projects/demo/worktrees')
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertTrue(body['enabled'])
        self.assertEqual(body['worktrees'][0]['branch'], wt['branch'])
        self.assertEqual(body['worktrees'][0]['harness'], 'antigravity')
        # Active thread: refused with 409 worktree.running
        r_busy = c.post('/projects/demo/threads/thread-eeeeeeee/worktree/remove')
        self.assertEqual(r_busy.status_code, 409)
        self.assertEqual(r_busy.json()['detail'], 'worktree.running')
        self.assertTrue(Path(wt['path']).exists())
        # Settle thread to idle -> removal succeeds, clears worktree, keeps cwd intact
        doc['threads']['thread-eeeeeeee'].update(status='idle', run_state='completed')
        (pdir / 'project.json').write_text(json.dumps(doc), encoding='utf-8')
        r_ok = c.post('/projects/demo/threads/thread-eeeeeeee/worktree/remove')
        self.assertEqual(r_ok.status_code, 200, r_ok.text)
        self.assertEqual(r_ok.json()['branch'], wt['branch'])
        self.assertFalse(Path(wt['path']).exists())
        after = json.loads((pdir / 'project.json').read_text(encoding='utf-8'))['threads']['thread-eeeeeeee']
        self.assertNotIn('worktree', after)
        self.assertEqual(after['cwd'], wt['cwd'])
        self.assertEqual(after['worktree_removed']['branch'], wt['branch'])
        # Second removal returns 404 worktree.none
        self.assertEqual(c.post('/projects/demo/threads/thread-eeeeeeee/worktree/remove').status_code, 404)

    def _make_fake_gh(self, state_file: Path) -> str:
        script = state_file.parent / 'fake_gh.py'
        script.write_text(
            '#!/usr/bin/env python3\n'
            'import json, sys\n'
            'from pathlib import Path\n'
            'sf = Path(%r)\n'
            'args = sys.argv[1:]\n'
            'st = json.loads(sf.read_text()) if sf.exists() else {"prs": []}\n'
            'if args[:2] == ["pr", "list"]:\n'
            '    head = args[args.index("--head") + 1] if "--head" in args else ""\n'
            '    found = [p for p in st["prs"] if p.get("headRefName") == head]\n'
            '    print(json.dumps(found[:1]))\n'
            '    sys.exit(0)\n'
            'if args[:2] == ["pr", "create"]:\n'
            '    head = args[args.index("--head") + 1]\n'
            '    title = args[args.index("--title") + 1]\n'
            '    base = args[args.index("--base") + 1] if "--base" in args else "main"\n'
            '    draft = "--draft" in args\n'
            '    num = len(st["prs"]) + 1\n'
            '    pr = {"number": num, "url": f"https://github.com/org/repo/pull/{num}", "title": title,\n'
            '          "state": "OPEN", "isDraft": draft, "reviewDecision": "", "mergeStateStatus": "CLEAN",\n'
            '          "autoMergeRequest": None, "statusCheckRollup": [], "headRefName": head, "baseRefName": base}\n'
            '    st["prs"].append(pr)\n'
            '    sf.write_text(json.dumps(st))\n'
            '    print(pr["url"])\n'
            '    sys.exit(0)\n'
            'sys.stderr.write("unexpected args: " + repr(args))\n'
            'sys.exit(2)\n' % str(state_file),
            encoding='utf-8',
        )
        script.chmod(0o755)
        return str(script)

    def _setup_origin_remote(self):
        bare = Path(tempfile.mkdtemp())
        subprocess.run(['git', 'init', '--bare', '-q', '-b', 'main', str(bare)], check=True, capture_output=True)
        subprocess.run(['git', '-C', str(self.repo), 'remote', 'add', 'origin', str(bare)], check=True, capture_output=True)
        subprocess.run(['git', '-C', str(self.repo), 'push', '-q', '-u', 'origin', 'main'], check=True, capture_output=True)
        return bare

    def test_worktree_diff_redacts_secrets_and_checks_root(self):
        wt = WT.create(self.repo / 'app', self.root, 'demo', 'thread-diff0001', 'Diff check')
        wpath = Path(wt['path'])
        secret = 'ghp_' + 'A1b2C3d4E5f6G7h8I9j0K1l2'
        (wpath / 'tracked.txt').write_text('hello\nTOKEN=' + secret + '\n', encoding='utf-8')
        subprocess.run(['git', '-C', wt['path'], 'add', 'tracked.txt'], check=True, capture_output=True)
        subprocess.run(['git', '-C', wt['path'], '-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-q', '-m', 'Add tracked file'], check=True, capture_output=True)
        (wpath / 'untracked.txt').write_text('wip\n', encoding='utf-8')
        d = WT.diff(wt, root=self.root)
        self.assertTrue(d['exists'])
        self.assertTrue(d['dirty'])
        self.assertEqual(d['commits_ahead'], 1)
        self.assertEqual(d['commits'][0]['subject'], 'Add tracked file')
        self.assertIn({'path': 'tracked.txt', 'status': 'modified', 'added': 2, 'removed': 0}, d['files'])
        self.assertIn({'path': 'untracked.txt', 'status': 'untracked', 'added': None, 'removed': None}, d['files'])
        self.assertNotIn(secret, d['diff'])
        self.assertIn('[redacted]', d['diff'])
        self.assertFalse(d['truncated'])
        dt = WT.diff(wt, root=self.root, max_diff_bytes=20)
        self.assertTrue(dt['truncated'])
        self.assertLessEqual(len(dt['diff'].encode('utf-8')), 20)
        outside = Path(tempfile.mkdtemp())
        with self.assertRaises(WT.WorktreeError):
            WT.diff({'repo': str(self.repo), 'path': str(outside), 'branch': 'threads/evil'}, root=self.root)

    def test_worktree_pr_status_and_push_create_with_fake_gh(self):
        bare = self._setup_origin_remote()
        wt = WT.create(self.repo / 'app', self.root, 'demo', 'thread-pr000001', 'PR loop')
        state_file = Path(tempfile.mkdtemp()) / 'gh_state.json'
        gh = self._make_fake_gh(state_file)
        # Missing gh -> available False
        self.assertEqual(WT.pr_status(wt, root=self.root, gh_bin='')['available'], False)
        # No PR yet
        st0 = WT.pr_status(wt, root=self.root, gh_bin=gh)
        self.assertEqual(st0, {'available': True, 'branch': wt['branch'], 'pr': None})
        # 0 commits ahead -> refused
        with self.assertRaises(WT.WorktreeError) as e0:
            WT.push_and_create_pr(wt, title='Empty', root=self.root, gh_bin=gh)
        self.assertEqual(str(e0.exception), 'pr.noCommits')
        # Dirty -> refused
        (Path(wt['path']) / 'feature.txt').write_text('ok\n', encoding='utf-8')
        with self.assertRaises(WT.WorktreeError) as e1:
            WT.push_and_create_pr(wt, title='Dirty', root=self.root, gh_bin=gh)
        self.assertEqual(str(e1.exception), 'pr.dirty')
        # Commit -> push + create draft PR
        subprocess.run(['git', '-C', wt['path'], 'add', 'feature.txt'], check=True, capture_output=True)
        subprocess.run(['git', '-C', wt['path'], '-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-q', '-m', 'Add feature'], check=True, capture_output=True)
        created = WT.push_and_create_pr(wt, title='Add feature', body='desc', draft=True, root=self.root, gh_bin=gh)
        self.assertTrue(created['pushed'])
        self.assertTrue(created['created'])
        self.assertEqual((created['pr']['number'], created['pr']['draft'], created['pr']['state']), (1, True, 'OPEN'))
        refs = subprocess.run(['git', '-C', str(bare), 'branch', '--list', wt['branch']], capture_output=True, text=True, check=True).stdout
        self.assertIn(wt['branch'], refs)
        # Re-run reuses open PR instead of duplicating
        reused = WT.push_and_create_pr(wt, title='Add feature again', root=self.root, gh_bin=gh)
        self.assertTrue(reused['pushed'])
        self.assertFalse(reused['created'])
        self.assertEqual(reused['pr']['number'], 1)
        # Simulate CheckRun + StatusContext rollup and landing state
        st = json.loads(state_file.read_text())
        st['prs'][0].update(isDraft=False, reviewDecision='APPROVED', autoMergeRequest={'enabled': True}, statusCheckRollup=[
            {'name': 'tests', 'status': 'COMPLETED', 'conclusion': 'SUCCESS'},
            {'context': 'lint', 'state': 'FAILURE'},
            {'name': 'build', 'status': 'IN_PROGRESS', 'conclusion': ''},
        ])
        state_file.write_text(json.dumps(st))
        polled = WT.pr_status(wt, root=self.root, gh_bin=gh)['pr']
        self.assertTrue(polled['landing'])
        self.assertEqual(polled['checks'], {
            'total': 3, 'passed': 1, 'failed': 1, 'pending': 1, 'failed_names': ['lint'], 'pending_names': ['build'],
        })

    def test_worktree_diff_and_pr_api_endpoints(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from dashboard.plugin_api import make_router
        self._setup_origin_remote()
        projects_dir = self.root / 'projects'
        pdir = projects_dir / 'demo'
        pdir.mkdir(parents=True)
        wt = WT.create(self.repo / 'app', self.root, 'demo', 'thread-api00001', 'API PR')
        (Path(wt['path']) / 'api.txt').write_text('api\n', encoding='utf-8')
        subprocess.run(['git', '-C', wt['path'], 'add', 'api.txt'], check=True, capture_output=True)
        subprocess.run(['git', '-C', wt['path'], '-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-q', '-m', 'Add api'], check=True, capture_output=True)
        doc = {'id': 'demo', 'name': 'Demo', 'version': '0.10.16', 'threads': {
            'thread-api00001': {'title': 'API PR', 'harness': 'codex', 'bot': 'alice', 'status': 'active', 'cwd': wt['cwd'], 'worktree': wt},
            'thread-nowt0001': {'title': 'No WT', 'harness': 'hermes-native', 'bot': 'alice', 'status': 'idle'},
        }}
        (pdir / 'project.json').write_text(json.dumps(doc), encoding='utf-8')
        gh = self._make_fake_gh(Path(tempfile.mkdtemp()) / 'gh_api.json')
        app = FastAPI()
        app.include_router(make_router(projects_dir))
        c = TestClient(app)
        old_gh = os.environ.get('PT_GH_BIN')
        os.environ['PT_GH_BIN'] = gh
        try:
            self.assertEqual(c.get('/projects/demo/threads/thread-nowt0001/worktree/diff').status_code, 404)
            self.assertEqual(c.get('/projects/demo/threads/thread-nowt0001/pr').status_code, 404)
            rd = c.get('/projects/demo/threads/thread-api00001/worktree/diff')
            self.assertEqual(rd.status_code, 200, rd.text)
            self.assertEqual(rd.json()['commits_ahead'], 1)
            rp0 = c.get('/projects/demo/threads/thread-api00001/pr')
            self.assertEqual(rp0.status_code, 200, rp0.text)
            self.assertIsNone(rp0.json()['pr'])
            # Active thread refused with 409 worktree.running
            r_busy = c.post('/projects/demo/threads/thread-api00001/pr', json={'title': 'API PR', 'draft': True})
            self.assertEqual(r_busy.status_code, 409)
            self.assertEqual(r_busy.json()['detail'], 'worktree.running')
            # Idle thread pushes, creates draft PR, persists deliverables and rec.pr
            doc['threads']['thread-api00001']['status'] = 'idle'
            (pdir / 'project.json').write_text(json.dumps(doc), encoding='utf-8')
            r_ok = c.post('/projects/demo/threads/thread-api00001/pr', json={'title': 'API PR', 'body': 'body', 'draft': True})
            self.assertEqual(r_ok.status_code, 200, r_ok.text)
            pr_url = r_ok.json()['pr']['url']
            self.assertIn('/pull/1', pr_url)
            after = json.loads((pdir / 'project.json').read_text(encoding='utf-8'))['threads']['thread-api00001']
            self.assertIn({'kind': 'pr', 'ref': pr_url}, after['deliverables'])
            self.assertEqual(after['pr']['url'], pr_url)
        finally:
            if old_gh is None:
                os.environ.pop('PT_GH_BIN', None)
            else:
                os.environ['PT_GH_BIN'] = old_gh

    def test_print_live_events_and_multi_turn_thread_events(self):
        import pt_threads as PT
        pdir = self.root / 'projects' / 'demo-stream'
        pdir.mkdir(parents=True)
        rdir = H.runs_dir(pdir)
        # Turn 1: completed Codex print run with persisted events
        r1 = {'id': 'r-000000000001', 'contract': H.CONTRACT, 'thread': 'thread-s1', 'bot': 'default', 'harness': 'codex',
              'transport': 'print', 'state': 'completed', 'started_at': '2027-01-01T00:00:00Z', 'ended_at': '2027-01-01T00:00:05Z',
              'updated_at': '2027-01-01T00:00:05Z', 'last_event_seq': 2, 'user_text': 'First ask', 'sender': 'coordinator',
              'result': {'result': 'First done'}}
        H.save_run(pdir, r1)
        (rdir / 'r-000000000001.events.jsonl').write_text(
            json.dumps({'seq': 1, 'at': '2027-01-01T00:00:01Z', 'kind': 'message', 'data': {'text': 'First done'}}) + '\n'
            + json.dumps({'seq': 2, 'at': '2027-01-01T00:00:05Z', 'kind': 'turn.completed', 'data': {'result': 'First done'}}) + '\n',
            encoding='utf-8',
        )
        # Turn 2: active Antigravity print run with un-polled JSONL lines in .out (including cumulative deltas)
        r2 = {'id': 'r-000000000002', 'contract': H.CONTRACT, 'thread': 'thread-s1', 'bot': 'default', 'harness': 'antigravity',
              'transport': 'print', 'state': 'starting', 'started_at': '2027-01-01T00:01:00Z',
              'updated_at': '2027-01-01T00:01:01Z', 'last_event_seq': 0, 'out_offset': 0, 'user_text': 'Second ask', 'sender': 'person'}
        H.save_run(pdir, r2)
        (rdir / 'r-000000000002.pid').write_text('999999', encoding='utf-8')
        out2 = (
            json.dumps({'event': 'step_update', 'step_update': {'step_index': 1, 'step_type': 'tool', 'tool_name': 'read_file', 'state': 'ACTIVE'}}) + '\n'
            + json.dumps({'event': 'step_update', 'step_update': {'step_index': 1, 'step_type': 'tool', 'tool_name': 'read_file', 'state': 'DONE'}}) + '\n'
            + json.dumps({'event': 'step_update', 'step_update': {'step_index': 2, 'step_type': 'agent_response', 'text_delta': 'Hel'}}) + '\n'
            + json.dumps({'event': 'step_update', 'step_update': {'step_index': 2, 'step_type': 'agent_response', 'text_delta': 'Hello world'}}) + '\n'
        )
        (rdir / 'r-000000000002.out').write_text(out2, encoding='utf-8')
        before_json = (rdir / 'r-000000000002.json').read_text(encoding='utf-8')
        ev_file = rdir / 'r-000000000002.events.jsonl'
        self.assertFalse(ev_file.exists())

        rec = {'harness': 'antigravity', 'transport': 'print', 'runs': ['r-000000000001', 'r-000000000002']}
        res = PT.thread_events(pdir, rec, {})
        self.assertEqual(len(res['runs']), 2)
        # Strict read-only: run.json and .events.jsonl untouched
        self.assertEqual((rdir / 'r-000000000002.json').read_text(encoding='utf-8'), before_json)
        self.assertFalse(ev_file.exists())
        # Turn 2 reflects pid -> running, user.message, tool transitions, deduplicated text deltas, replace=True
        t2 = res['runs'][1]
        self.assertTrue(t2['replace'])
        self.assertEqual(t2['durable_seq'], 0)
        self.assertEqual(t2['run']['state'], 'running')
        kinds2 = [e['kind'] for e in t2['events']]
        self.assertEqual(kinds2, ['user.message', 'tool', 'tool', 'message.delta', 'message.delta'])
        self.assertEqual(t2['events'][0]['data'], {'text': 'Second ask', 'from': 'person'})
        self.assertEqual(t2['events'][1]['data']['status'], 'in_progress')
        self.assertEqual(t2['events'][2]['data']['status'], 'completed')
        self.assertEqual(''.join(e['data']['text'] for e in t2['events'] if e['kind'] == 'message.delta'), 'Hello world')
        # Completed turn 1 is skipped once since cursor meets durable_seq
        self.assertEqual(res['runs'][0]['durable_seq'], 2)
        res2 = PT.thread_events(pdir, rec, {'r-000000000001': 2})
        self.assertEqual([x['run']['id'] for x in res2['runs']], ['r-000000000002'])

    def test_print_events_dedup_error_message(self):
        msg = "The 'bad-model' model is not supported (model_not_found)"
        run = {'id': 'r-err1', 'state': 'failed', 'started_at': '2027-01-01T00:00:00Z',
               'ended_at': '2027-01-01T00:00:01Z', 'result': {'is_error': True, 'result': msg}}
        raw = [
            {'seq': 1, 'at': '2027-01-01T00:00:00Z', 'kind': 'error', 'data': {'message': msg}},
            {'seq': 2, 'at': '2027-01-01T00:00:01Z', 'kind': 'turn.completed', 'data': {'is_error': True, 'result': msg}},
        ]
        live = PT.print_events_to_live(run, raw)
        self.assertEqual([e['kind'] for e in live], ['error'])
        self.assertEqual(live[0]['data']['message'], msg)


@unittest.skipUnless(shutil.which('git'), 'git missing')
class PrWatchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.repo = Path(tempfile.mkdtemp())
        g = lambda *a: subprocess.run(['git', '-C', str(self.repo), *a], check=True, capture_output=True)
        g('init', '-q', '-b', 'main')
        g('-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-q', '--allow-empty', '-m', 'init')
        self.pdir = self.root / 'projects' / 'demo'
        self.pdir.mkdir(parents=True)
        self.pj = self.pdir / 'project.json'
        self.wt = WT.create(self.repo, self.root, 'demo', 'thread-prwatch1', 'Fix CI')
        self.gh_log = self.root / 'gh.log'
        self.gh_json = self.root / 'gh.json'
        self.gh = self.root / 'fake-gh'
        self.gh.write_text(
            '#!/usr/bin/env python3\n'
            'import os, sys\n'
            f'open({str(self.gh_log)!r}, "a", encoding="utf-8").write(" ".join(sys.argv[1:]) + "\\n")\n'
            f'print(open({str(self.gh_json)!r}, "r", encoding="utf-8").read())\n',
            encoding='utf-8',
        )
        self.gh.chmod(0o755)
        self._old_env = {k: os.environ.get(k) for k in ('HERMES_PROJECTS_HOME', 'PT_GH_BIN')}
        os.environ['HERMES_PROJECTS_HOME'] = str(self.root)
        os.environ['PT_GH_BIN'] = str(self.gh)
        spec = importlib.util.spec_from_file_location('project_retour_prw', ROOT / 'scripts' / 'project-retour.py')
        self.retour = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.retour)

    def tearDown(self):
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _write_proj(self, mode='watch', *, paused=False, thread_extra=None):
        rec = {'harness': 'codex', 'transport': 'print', 'status': 'idle', 'worktree': self.wt}
        if thread_extra:
            rec.update(thread_extra)
        doc = {'security': {'pr_watch': mode}, 'paused': paused, 'threads': {'thread-prwatch1': rec}}
        self.pj.write_text(json.dumps(doc), encoding='utf-8')
        return doc

    def _set_pr(self, state='OPEN', draft=False, review='', checks=None):
        pr = {'number': 12, 'url': 'https://github.com/acme/repo/pull/12', 'state': state, 'isDraft': draft,
              'reviewDecision': review, 'statusCheckRollup': checks or []}
        self.gh_json.write_text(json.dumps([pr]), encoding='utf-8')

    def _read_thread(self):
        return json.loads(self.pj.read_text(encoding='utf-8'))['threads']['thread-prwatch1']

    def test_pr_watch_modes_dedup_cap_and_pause(self):
        now = 1800000000.0
        # off -> untouched
        proj = self._write_proj('off')
        self._set_pr(checks=[{'name': 'tests', 'status': 'COMPLETED', 'conclusion': 'FAILURE'}])
        self.assertEqual(self.retour.pr_watch_pass('demo', self.pj, proj, {}, 'en', now), 0)
        self.assertNotIn('pr', self._read_thread())

        # watch: green non-draft -> ready_review
        proj = self._write_proj('watch')
        self._set_pr(checks=[{'name': 'tests', 'status': 'COMPLETED', 'conclusion': 'SUCCESS'}])
        self.assertEqual(self.retour.pr_watch_pass('demo', self.pj, proj, {}, 'en', now), 0)
        t = self._read_thread()
        self.assertEqual(t['review'], 'ready_review')
        self.assertEqual(t['deliverables'][0]['ref'], 'https://github.com/acme/repo/pull/12')

        # watch: failing CI -> awaiting_input, no autofix queued
        proj = self._write_proj('watch')
        self._set_pr(checks=[{'name': 'tests', 'status': 'COMPLETED', 'conclusion': 'FAILURE'}])
        self.assertEqual(self.retour.pr_watch_pass('demo', self.pj, proj, {}, 'en', now + 200), 0)
        t = self._read_thread()
        self.assertEqual(t['review'], 'awaiting_input')
        self.assertFalse(t.get('pending_followups'))

        # watch: merged -> resolved
        proj = self._write_proj('watch')
        self._set_pr(state='MERGED')
        self.assertEqual(self.retour.pr_watch_pass('demo', self.pj, proj, {}, 'en', now + 400), 0)
        self.assertEqual(self._read_thread()['review'], 'resolved')

        # autofix: queues once per signature, caps at PR_AUTOFIX_MAX=2, skips paused
        proj = self._write_proj('autofix')
        self._set_pr(checks=[{'name': 'ci-a', 'status': 'COMPLETED', 'conclusion': 'FAILURE'}])
        self.assertEqual(self.retour.pr_watch_pass('demo', self.pj, proj, {}, 'en', now), 1)
        t = self._read_thread()
        self.assertEqual(t['pr']['autofix_count'], 1)
        self.assertEqual(len(t['pending_followups']), 1)
        self.assertNotIn('review', t)

        # Same signature after follow-up drained -> deduped (count remains 1)
        t.pop('pending_followups', None)
        t['pr']['checked_at'] = '2020-01-01T00:00:00Z'
        proj = {'security': {'pr_watch': 'autofix'}, 'paused': False, 'threads': {'thread-prwatch1': t}}
        self.pj.write_text(json.dumps(proj), encoding='utf-8')
        self.assertEqual(self.retour.pr_watch_pass('demo', self.pj, proj, {}, 'en', now + 300), 0)
        self.assertEqual(self._read_thread()['pr']['autofix_count'], 1)

        # Second distinct failure -> count reaches 2
        self._set_pr(checks=[{'name': 'ci-b', 'status': 'COMPLETED', 'conclusion': 'FAILURE'}])
        proj = json.loads(self.pj.read_text(encoding='utf-8'))
        self.assertEqual(self.retour.pr_watch_pass('demo', self.pj, proj, {}, 'en', now + 600), 1)
        t = self._read_thread()
        self.assertEqual(t['pr']['autofix_count'], 2)

        # Third distinct failure -> capped at 2
        t.pop('pending_followups', None)
        t['pr']['checked_at'] = '2020-01-01T00:00:00Z'
        proj = {'security': {'pr_watch': 'autofix'}, 'paused': False, 'threads': {'thread-prwatch1': t}}
        self.pj.write_text(json.dumps(proj), encoding='utf-8')
        self._set_pr(checks=[{'name': 'ci-c', 'status': 'COMPLETED', 'conclusion': 'FAILURE'}])
        self.assertEqual(self.retour.pr_watch_pass('demo', self.pj, proj, {}, 'en', now + 900), 0)
        self.assertEqual(self._read_thread()['pr']['autofix_count'], 2)

        # Paused project -> never queues autofix
        proj = self._write_proj('autofix', paused=True)
        self._set_pr(checks=[{'name': 'ci-d', 'status': 'COMPLETED', 'conclusion': 'FAILURE'}])
        self.assertEqual(self.retour.pr_watch_pass('demo', self.pj, proj, {}, 'en', now + 1200), 0)
        self.assertFalse(self._read_thread().get('pending_followups'))

        # Never auto-merges
        for line in self.gh_log.read_text(encoding='utf-8').splitlines():
            self.assertTrue(line.startswith('pr list '), line)


if __name__ == '__main__':
    unittest.main()
