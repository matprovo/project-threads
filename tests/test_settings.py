"""Settings page backend: versioned, additive and reversible migration of settings.json, no secrets."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path


from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from dashboard.plugin_api import make_router  # noqa: E402

V1 = {'labels': {'research': 'Research'}, 'default_bots': ['research'], 'hidden_bots': [], 'default_coordinator_bot': 'lead',
      'language': 'en', 'mandates': {'return_to_bot_chat': True}, 'custom_from_another_tool': {'keep': [1, 2]}}


class SettingsPage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'hermes-projects'
        self.root.mkdir()
        app = FastAPI()
        app.include_router(make_router(self.root / 'projects', bootstrap_from=Path(self.tmp.name)))
        self.c = TestClient(app)

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, doc, sha, code=200):
        r = self.c.put('/settings', json={'settings': doc, 'expected_sha256': sha})
        self.assertEqual(r.status_code, code, r.text)
        return r.json()

    def test_fresh_install_has_no_file_and_first_write_is_v2_without_backup(self):
        doc = self.c.get('/settings').json()
        self.assertEqual((doc['exists'], doc['schema_version'], doc['sha256'], doc['settings']), (False, 0, None, {}))
        self.assertEqual(self.c.get('/status').json()['settings_page'], 2)
        out = self.put({'default_coordinator_bot': 'any-profile'}, None)
        self.assertEqual(out['schema_version'], 2)
        self.assertEqual(out['backups'], {'v1': False, 'previous': False})
        self.assertEqual(self.c.get('/status').json()['settings']['default_coordinator_bot'], 'any-profile')

    def test_v1_migration_is_additive_keeps_unknown_keys_and_is_reversible(self):
        original = json.dumps(V1)
        (self.root / 'settings.json').write_text(original)
        doc = self.c.get('/settings').json()
        self.assertEqual(doc['schema_version'], 1)
        new = dict(doc['settings'], delegation={'max_auto_rounds': 3},
                   harnesses={'enabled': ['hermes-native', 'claude-code'], 'default': 'hermes-native', 'on_unavailable': 'ask',
                              'permission': 'workspace-write', 'engines': {'claude-code': {'auth_mode': 'subscription', 'env_pass': ['LANG']}}},
                   agents={'research': {'harness': 'claude-code', 'harnesses': ['hermes-native', 'claude-code'], 'permission': 'read-only'}})
        out = self.put(new, doc['sha256'])
        self.assertEqual((out['schema_version'], out['backups']), (2, {'v1': True, 'previous': True}))
        saved = json.loads((self.root / 'settings.json').read_text())
        for k, v in V1.items():
            self.assertEqual(saved[k], v, 'v1 key kept: ' + k)
        self.assertEqual((self.root / 'settings.json.bak-v1').read_text(), original)
        self.assertEqual(oct(os.stat(self.root / 'settings.json').st_mode & 0o777), '0o600')
        # the v1 reader (load_settings, also what an older plugin reads) still understands the file
        st = self.c.get('/status').json()['settings']
        self.assertEqual((st['labels'], st['default_coordinator_bot'], st['max_auto_rounds']), ({'research': 'Research'}, 'lead', 3))
        # a second write never overwrites the v1 backup
        out = self.put(dict(saved, coordinator_label='Lead'), out['sha256'])
        self.assertEqual((self.root / 'settings.json.bak-v1').read_text(), original)
        # roll back to v1, then forward again (the restore itself is undoable)
        back = self.c.post('/settings/restore', json={'backup': 'v1', 'expected_sha256': out['sha256']}).json()
        self.assertEqual((back['schema_version'], back['settings']), (1, V1))
        again = self.c.post('/settings/restore', json={'backup': 'previous', 'expected_sha256': back['sha256']}).json()
        self.assertEqual((again['schema_version'], again['settings']['coordinator_label']), (2, 'Lead'))

    def test_conflict_validation_and_no_secret(self):
        out = self.put({'language': 'fr'}, None)
        self.put({'language': 'en'}, None, 409)                      # stale revision
        for bad in ({'language': 'de'}, {'default_bots': ['../x']}, {'harnesses': {'permission': 'root'}},
                    {'harnesses': {'engines': {'codex': {'env_pass': ['HERMES_SECRET_DIR']}}}},
                    {'delegation': {'max_auto_rounds': 99}}, {'agents': {'x': {'harness': 'Bad Id'}}}):
            self.put(bad, out['sha256'], 422)
        r = self.c.put('/settings', json={'settings': {'harnesses': {'engines': {'claude-code': {'api_key': 'sk-x'}}}}, 'expected_sha256': out['sha256']})
        self.assertEqual((r.status_code, r.json()['detail']), (422, 'settings.secret'))
        self.assertNotIn('sk-x', (self.root / 'settings.json').read_text())

    def test_export_redacts_and_never_carries_the_inbox_token(self):
        (self.root / 'settings.json').write_text(json.dumps({'labels': {}, 'legacy_token': 'abc123', 'nested': {'password': 'p'}}))
        (self.root / 'inbox.token').write_text('very-secret-inbox')
        ex = self.c.get('/settings/export').json()
        blob = json.dumps(ex)
        self.assertNotIn('abc123', blob)
        self.assertNotIn('very-secret-inbox', blob)
        self.assertEqual(ex['settings']['nested']['password'], '[redacted]')
        self.assertTrue(ex['inbox_enabled'])


if __name__ == '__main__':
    unittest.main()


class InboxSwitch(SettingsPage):
    locals().update({n: None for n in dir(SettingsPage) if n.startswith('test')})

    def test_switch_creates_a_private_secret_then_puts_it_aside_and_back(self):
        os.environ.pop('HERMES_PROJECTS_INBOX_TOKEN', None)
        self.assertFalse(self.c.get('/status').json()['inbox_enabled'])
        r = self.c.post('/inbox/enabled', json={'enabled': True})
        self.assertEqual(r.json(), {'enabled': True, 'source': 'file'})
        tok = self.root / 'inbox.token'
        self.assertEqual(oct(tok.stat().st_mode & 0o777), '0o600')
        secret = tok.read_text()
        self.assertNotIn(secret.strip(), r.text + self.c.get('/status').text, 'the secret is never returned')
        self.assertTrue(self.c.get('/status').json()['inbox_enabled'])
        self.assertEqual(self.c.post('/inbox/enabled', json={'enabled': False}).json()['enabled'], False)
        self.assertFalse(tok.exists())
        self.assertEqual((self.root / 'inbox.token.off').read_text(), secret, 'kept aside, not deleted')
        self.c.post('/inbox/enabled', json={'enabled': True})
        self.assertEqual(tok.read_text(), secret, 'the same secret comes back')

    def test_environment_token_cannot_be_turned_off_here(self):
        os.environ['HERMES_PROJECTS_INBOX_TOKEN'] = 'env-secret'
        try:
            self.assertEqual(self.c.post('/inbox/enabled', json={'enabled': False}).status_code, 409)
            self.assertEqual(self.c.post('/inbox/enabled', json={'enabled': True}).json(), {'enabled': True, 'source': 'env'})
        finally:
            os.environ.pop('HERMES_PROJECTS_INBOX_TOKEN', None)



class BotSkill(SettingsPage):
    locals().update({n: None for n in dir(SettingsPage) if n.startswith('test')})

    def test_skill_added_to_a_profile_then_removed_only_if_ours(self):
        home = Path(self.tmp.name) / 'hermes'
        (home / 'profiles' / 'ops').mkdir(parents=True)
        old = os.environ.get('HERMES_HOME')
        os.environ['HERMES_HOME'] = str(home)
        try:
            st = self.c.get('/bots/skill', params={'profiles': 'default,ops,ghost'}).json()
            self.assertTrue(st['available'])
            self.assertEqual([(x['profile'], x['installed']) for x in st['profiles']], [('default', False), ('ops', False), ('ghost', False)])
            r = self.c.post('/bots/skill', json={'profile': 'ops', 'enabled': True}).json()
            self.assertTrue(r['installed'] and r['current'])
            f = home / 'profiles' / 'ops' / 'skills' / 'project-threads-mandate' / 'SKILL.md'
            self.assertTrue(f.is_file())
            self.assertFalse((home / 'skills').exists(), 'other profiles untouched')
            self.assertEqual(self.c.post('/bots/skill', json={'profile': 'ghost', 'enabled': True}).status_code, 404)
            self.assertEqual(self.c.post('/bots/skill', json={'profile': '../x', 'enabled': True}).status_code, 404)
            # a hand-edited copy is never overwritten nor removed
            f.write_text('my own notes')
            self.assertEqual(self.c.post('/bots/skill', json={'profile': 'ops', 'enabled': False}).status_code, 409)
            self.assertEqual(f.read_text(), 'my own notes')
            f.write_text(f.read_text() if False else (Path(__file__).resolve().parent.parent / 'skills' / 'project-threads-mandate' / 'SKILL.md').read_text())
            self.assertFalse(self.c.post('/bots/skill', json={'profile': 'ops', 'enabled': False}).json()['installed'])
            self.assertFalse(f.exists())
        finally:
            if old is None:
                os.environ.pop('HERMES_HOME', None)
            else:
                os.environ['HERMES_HOME'] = old


class UpdatesEndpoint(SettingsPage):
    locals().update({n: None for n in dir(SettingsPage) if n.startswith('test')})

    def test_updates_endpoint_release_states_url_guard_and_runner_version(self):
        import http.server
        import socket
        import threading

        payload = {'data': {'tag_name': 'v99.1.0', 'html_url': 'https://github.com/matprovo/project-threads/releases/tag/v99.1.0', 'published_at': '2027-01-02T00:00:00Z'}}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps(payload['data']).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()

        # Fake Unix socket runner returning version 0.10.0 on /health
        sock_path = self.root / 'runner.sock'
        usock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        usock.bind(str(sock_path))
        usock.listen(4)
        stop_runner = threading.Event()

        def serve_runner():
            usock.settimeout(0.2)
            while not stop_runner.is_set():
                try:
                    conn, _ = usock.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                with conn:
                    conn.recv(4096)
                    body = b'{"ok":true,"version":"0.10.0"}'
                    conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: ' + str(len(body)).encode() + b'\r\n\r\n' + body)

        rt = threading.Thread(target=serve_runner, daemon=True)
        rt.start()
        old_url = os.environ.get('HERMES_PROJECTS_RELEASE_URL')
        old_sock = os.environ.get('PT_RUNNER_SOCK')
        os.environ['HERMES_PROJECTS_RELEASE_URL'] = 'http://127.0.0.1:%d/releases/latest' % port
        os.environ['PT_RUNNER_SOCK'] = str(sock_path)
        try:
            # Newer release + outdated runner
            r = self.c.get('/updates')
            self.assertEqual(r.status_code, 200)
            d = r.json()
            self.assertTrue(d['ok'])
            self.assertTrue(d['update_available'])
            self.assertEqual(d['latest'], '99.1.0')
            self.assertEqual(d['url'], 'https://github.com/matprovo/project-threads/releases/tag/v99.1.0')
            self.assertEqual(d['runner'], {'running': True, 'version': '0.10.0'})
            self.assertTrue(d['runner_outdated'])

            # Up-to-date release and non-GitHub html_url stripped
            payload['data'] = {'tag_name': 'v0.0.1', 'html_url': 'https://evil.invalid/release', 'published_at': '2026-01-01T00:00:00Z'}
            d2 = self.c.get('/updates').json()
            self.assertTrue(d2['ok'])
            self.assertFalse(d2['update_available'])
            self.assertIsNone(d2['url'])

            # Invalid URL rejected without raising
            os.environ['HERMES_PROJECTS_RELEASE_URL'] = 'https://evil.invalid/api'
            d3 = self.c.get('/updates').json()
            self.assertFalse(d3['ok'])
            self.assertFalse(d3['update_available'])
            self.assertEqual(d3['error'], 'invalid_release_url')

            # Unreachable local URL returns ok=False
            srv.shutdown()
            srv.server_close()
            os.environ['HERMES_PROJECTS_RELEASE_URL'] = 'http://127.0.0.1:%d/releases/latest' % port
            d4 = self.c.get('/updates').json()
            self.assertFalse(d4['ok'])
            self.assertFalse(d4['update_available'])
        finally:
            stop_runner.set()
            usock.close()
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
            if old_url is None:
                os.environ.pop('HERMES_PROJECTS_RELEASE_URL', None)
            else:
                os.environ['HERMES_PROJECTS_RELEASE_URL'] = old_url
            if old_sock is None:
                os.environ.pop('PT_RUNNER_SOCK', None)
            else:
                os.environ['PT_RUNNER_SOCK'] = old_sock

