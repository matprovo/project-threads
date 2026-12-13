"""Native Kanban cards read by exact id, read-only. Synthetic boards only (fake kanban module)."""
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from dashboard.plugin_api import kanban_lookup


def board_db(path, rows, extra_cols=True):
    con = sqlite3.connect(path)
    cols = 'id TEXT PRIMARY KEY, title TEXT, status TEXT, assignee TEXT' + (', branch_name TEXT, body TEXT' if extra_cols else '')
    con.execute('CREATE TABLE tasks (' + cols + ')')
    for r in rows:
        con.execute('INSERT INTO tasks (id,title,status,assignee' + (',branch_name' if extra_cols else '') + ') VALUES (?,?,?,?' + (',?' if extra_cols else '') + ')', r)
    con.commit()
    con.close()


class FakeKB:
    DEFAULT_BOARD = 'default'

    def __init__(self, root, boards):
        self.root, self.boards = Path(root), boards

    def list_boards(self, include_archived=False):
        return [{'slug': b} for b in self.boards]

    def kanban_db_path(self, slug):
        return self.root / ('kanban.db' if slug == 'default' else slug + '.db')


class KanbanLookupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        board_db(root / 'kanban.db', [('t_8171f55e', 'Fix login', 'running', 'ops', 'fix/login')])
        board_db(root / 'side.db', [('t_55c01c3c', 'Review', 'done', None)], extra_cols=False)
        self.kb = FakeKB(root, ['default', 'side', 'gone'])

    def tearDown(self):
        self.tmp.cleanup()

    def test_exact_ids_across_boards_in_asked_order(self):
        out = kanban_lookup(['t_55c01c3c', 't_8171f55e', 't_00000000'], kb=self.kb)
        self.assertTrue(out['available'])
        self.assertEqual([t['id'] for t in out['tasks']], ['t_55c01c3c', 't_8171f55e'])
        self.assertEqual(out['tasks'][0]['board'], 'side')
        self.assertIsNone(out['tasks'][0]['branch_name'])  # column absent on that board → None
        self.assertEqual(out['tasks'][1]['branch_name'], 'fix/login')
        self.assertNotIn('body', out['tasks'][1])

    def test_rejects_anything_that_is_not_an_exact_id(self):
        out = kanban_lookup(["t_8171f55e' OR 1=1 --", 'T_8171F55E', 't_8171f55', 'login', 't_8171f55e9'], kb=self.kb)
        self.assertEqual(out['tasks'], [])

    def test_read_only_and_nothing_created(self):
        root = Path(self.tmp.name)
        before = {p.name: p.stat().st_mtime_ns for p in root.iterdir()}
        kanban_lookup(['t_8171f55e', 't_55c01c3c'], kb=self.kb)
        after = {p.name: p.stat().st_mtime_ns for p in root.iterdir()}
        self.assertEqual(before, after)  # no new db for board "gone", no write to existing ones

    def test_unavailable_module(self):
        import dashboard.plugin_api as api
        orig = api._kanban_module
        api._kanban_module = lambda: None
        try:
            self.assertEqual(kanban_lookup(['t_8171f55e']), {'available': False, 'reason': 'kanban.unavailable', 'tasks': []})
        finally:
            api._kanban_module = orig

    def test_route(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import dashboard.plugin_api as api
        orig = api._kanban_module
        api._kanban_module = lambda: self.kb
        try:
            with tempfile.TemporaryDirectory() as tmp:
                app = FastAPI()
                app.include_router(api.make_router(Path(tmp) / 'projects', bootstrap_from=Path(tmp)))
                c = TestClient(app)
                r = c.post('/kanban/lookup', json={'ids': ['t_8171f55e']})
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.json()['tasks'][0]['title'], 'Fix login')
                self.assertEqual(c.post('/kanban/lookup', json={'ids': ['t_8171f55e'] * 65}).status_code, 422)
        finally:
            api._kanban_module = orig


if __name__ == '__main__':
    unittest.main()
