"""Optional project integration settings; never migrate legacy documents."""
import json
import tempfile
import unittest
from pathlib import Path
from fastapi import FastAPI
from fastapi.testclient import TestClient
from dashboard import plugin_api as api


class ProjectSettings(unittest.TestCase):
    def test_effective_settings(self):
        for kanban, bot in [('off', 'off'), ('tracking', 'off'), ('full', 'thin'), ('full', 'full')]:
            with self.subTest(kanban=kanban, bot=bot):
                values = dict(kanban_integration=kanban, bot_mode=bot)
                self.assertEqual(api.project_settings({'settings': values}), values)
        for raw in [None, [], 'bad', {}, {'kanban_integration': [], 'bot_mode': {}},
                    {'kanban_integration': 'FULL', 'bot_mode': 'unknown'}]:
            self.assertEqual(api.project_settings({'settings': raw}),
                             {'kanban_integration': 'off', 'bot_mode': 'full'})
        self.assertEqual(api.project_settings({}), {'kanban_integration': 'off', 'bot_mode': 'full'})

    def test_new_projects_explicit_off_off_legacy_still_off_full(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = FastAPI()
            app.include_router(api.make_router(Path(tmp) / 'projects', bootstrap_from=Path(tmp)))
            c = TestClient(app)
            r = c.post('/projects', json={'id': 'sample', 'name': 'Sample'})
            self.assertEqual(r.status_code, 200)
            doc = json.loads(r.json()['files']['project.json']['text'])
            self.assertEqual(doc['settings'], {'kanban_integration': 'off', 'bot_mode': 'off'})
            legacy = {'id': 'old', 'main': {'session_id': 'kept'}}
            self.assertEqual(api.project_settings(legacy), {'kanban_integration': 'off', 'bot_mode': 'full'})
            self.assertNotIn('settings', legacy)
            self.assertEqual(legacy['main']['session_id'], 'kept')

    def test_creation_explicit_coordinator_role_and_engine(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = FastAPI()
            app.include_router(api.make_router(Path(tmp) / 'projects', bootstrap_from=Path(tmp)))
            c = TestClient(app)
            for mode in ('thin', 'full'):
                r = c.post('/projects', json={'id': mode, 'name': mode,
                                             'engine': 'hermes-native', 'bot_mode': mode})
                self.assertEqual(r.status_code, 200, r.text)
                doc = json.loads(r.json()['files']['project.json']['text'])
                self.assertEqual(doc['settings'], {'kanban_integration': 'off', 'bot_mode': mode})
                self.assertNotIn('defaults', doc)
            (Path(tmp) / 'settings.json').write_text(json.dumps({'harnesses': {'enabled': ['codex']}}))
            r = c.post('/projects', json={'id': 'direct', 'name': 'Direct',
                                         'engine': 'codex', 'bot_mode': 'off'})
            self.assertEqual(r.status_code, 200, r.text)
            doc = json.loads(r.json()['files']['project.json']['text'])
            self.assertEqual(doc['defaults'], {'harness': 'codex'})
            self.assertEqual(doc['settings'], {'kanban_integration': 'off', 'bot_mode': 'off'})
            self.assertEqual(c.post('/projects', json={'id': 'bad', 'name': 'Bad',
                                                      'bot_mode': 'invalid'}).status_code, 422)

    def test_write_normalizes_only_explicit_settings_and_keeps_cas(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = FastAPI()
            app.include_router(api.make_router(Path(tmp) / 'projects', bootstrap_from=Path(tmp)))
            c = TestClient(app)
            c.post('/projects', json={'id': 'sample', 'name': 'Sample'})
            url = '/projects/sample/files/project.json'
            before = c.get(url).json()
            legacy = json.dumps({'id': 'sample', 'extra': 'kept'}, indent=4)
            saved = c.put(url, json={'text': legacy, 'expected_sha256': before['sha256']}).json()
            self.assertEqual(saved['text'], legacy)
            for settings in [dict(kanban_integration=k, bot_mode=b) for k, b in
                             [('off', 'off'), ('tracking', 'off'), ('full', 'thin'), ('full', 'full')]] + [None, {'bot_mode': [], 'future': 7}]:
                raw = {'id': 'sample', 'extra': 'kept', 'settings': settings}
                response = c.put(url, json={'text': json.dumps(raw), 'expected_sha256': saved['sha256']})
                self.assertEqual(response.status_code, 200)
                saved = response.json()
                doc = json.loads(saved['text'])
                self.assertEqual({k: doc['settings'][k] for k in ('kanban_integration', 'bot_mode')}, api.project_settings(raw))
                self.assertEqual(doc['extra'], 'kept')
                if isinstance(settings, dict) and 'future' in settings:
                    self.assertEqual(doc['settings']['future'], 7)
            self.assertEqual(c.put(url, json={'text': legacy, 'expected_sha256': before['sha256']}).status_code, 409)
