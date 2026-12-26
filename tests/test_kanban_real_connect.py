"""Real hermes_cli.kanban_db (no injected kb=) on an isolated HERMES_HOME."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from scripts import pt_integration as I


class RealKanbanConnect(unittest.TestCase):
    def test_before_start_and_observe_open_native_connection(self):
        try:
            import hermes_cli.kanban_db  # noqa: F401
            import hermes_cli.kanban_db_connect  # noqa: F401
        except ImportError:
            self.skipTest('Native Hermes package is not installed')
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'HERMES_HOME': tmp, 'HERMES_KANBAN_HOME': tmp}):
            # Native resolution: HERMES_KANBAN_DB, then HERMES_KANBAN_HOME, then the default Hermes root.
            for name in ('HERMES_KANBAN_DB', 'HERMES_KANBAN_BOARD', 'HERMES_KANBAN_TASK'):
                os.environ.pop(name, None)
            project = {'settings': {'kanban_integration': 'tracking', 'bot_mode': 'thin'}}
            rec = {'title': 'Task', 'status': 'creating'}
            self.assertTrue(I.before_start('demo', tmp, project, 'thread-a', rec))
            I.observe('demo', tmp, project, 'thread-a', rec)
            self.assertTrue(rec['kanban']['id'])
            self.assertTrue(any(Path(tmp).rglob('kanban.db')), 'kanban.db must live in the isolated temporary directory')


if __name__ == '__main__':
    unittest.main()
