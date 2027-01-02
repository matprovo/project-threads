"""R12: a new Kanban card for a queued follow-up shows the follow-up actually launched (B), not the first task (A)."""
import contextlib
import copy
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from test_integration_runtime import Kanban

ROOT = Path(os.environ.get('PT_TEST_BASE') or Path(__file__).resolve().parents[1])


def load():
    spec = importlib.util.spec_from_file_location('r12_retour', ROOT / 'scripts' / 'project-retour.py')
    r = importlib.util.module_from_spec(spec); spec.loader.exec_module(r)
    return r


def bodies(kb):
    return [kw['body'] for name, kw in kb.calls if name == 'create']


class FollowupCardTask(unittest.TestCase):
    def _closed_first_card(self, r, kb, doc, key, closed, root):
        rec = doc['threads'][key]
        self.assertTrue(r.I.before_start('demo', root, doc, key, rec, kb=kb))
        self.assertIn('TACHE_A', bodies(kb)[0])               # control: first turn shows A
        old = rec['kanban']['id']; card = kb.cards[old]
        card.status = closed; card.claim_lock = None; card.current_run_id = None
        rec['kanban']['seen_active'] = True
        rec.update(status='idle', report_pending=False, pending_followups=[{'ref': 'r2', 'task': 'TACHE_B'}])
        return old, copy.deepcopy(vars(card))

    def _check_new_card(self, kb, saved, key, old, oldcard, oldcomments):
        rec = saved['threads'][key]
        self.assertEqual(len(kb.cards), 2)
        self.assertNotEqual(rec['kanban']['id'], old)
        self.assertEqual(rec['kanban_history'][-1]['id'], old)
        body = bodies(kb)[-1]
        self.assertIn('TACHE_B', body); self.assertNotIn('TACHE_A', body)
        self.assertIn('Previous card: ' + old, body)
        self.assertEqual(vars(kb.cards[old]), oldcard)
        # Tracking may still mirror the idle state on the old card (pre-existing); its history is kept and B never lands there.
        mine = [c for c in kb.comments if c[0] == old]
        self.assertEqual(mine[:len([c for c in oldcomments if c[0] == old])], [c for c in oldcomments if c[0] == old])
        self.assertNotIn('TACHE_B', str(mine))

    def test_external_pending_followup_new_card_shows_b(self):
        for mode in ('tracking', 'full'):
            for closed in ('done', 'archived'):
                with self.subTest(mode=mode, closed=closed), tempfile.TemporaryDirectory() as tmp:
                    r = load(); pj = Path(tmp) / 'project.json'; key = 'thread-example01'; kb = Kanban()
                    doc = {'id': 'demo', 'settings': {'kanban_integration': mode, 'bot_mode': 'thin'}, 'threads': {key: {
                        'bot': 'alice', 'harness': 'codex', 'title': 'Work', 'status': 'creating', 'integration_task': 'TACHE_A',
                        'harness_session': {'harness': 'codex', 'session_id': 'sess-1'}}}}
                    old, oldcard = self._closed_first_card(r, kb, doc, key, closed, str(pj.parent))
                    oldcomments = list(kb.comments)
                    pj.write_text(json.dumps(doc))
                    run = {'id': 'run-2', 'harness': 'codex', 'session_id': 'sess-1', 'state': 'running'}
                    with patch.object(r.I, '_module', return_value=kb), patch.object(r.HX, 'adapter'), \
                            patch.object(r.HX, 'availability', return_value={'codex': {'manifest': {'capabilities': {'permission.levels': ['read-only', 'workspace-write']}}}}), patch.object(r.HX, 'start', return_value=run) as start:
                        self.assertEqual(r.external_threads('demo', pj, doc, {}, 'en', time.time(), False), 1)
                    self.assertEqual(start.call_args.kwargs['prompt'], 'TACHE_B')
                    self._check_new_card(kb, json.loads(pj.read_text()), key, old, oldcard, oldcomments)

    def test_native_pending_followup_new_card_shows_b(self):
        for mode in ('tracking', 'full'):
            for closed in ('done', 'archived'):
                with self.subTest(mode=mode, closed=closed), tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
                    r = load(); root = Path(tmp); pj = root / 'project.json'; key = 'thread-example01'; kb = Kanban()
                    (root / 'queue').mkdir()
                    doc = {'id': 'demo', 'settings': {'kanban_integration': mode, 'bot_mode': 'thin'}, 'main': {'bot': 'default', 'session_id': 'main', 'delegated_refs': []}, 'threads': {key: {
                        'bot': 'alice', 'harness': 'hermes-native', 'title': 'Work', 'status': 'creating', 'session_id': 'history',
                        'integration_task': 'TACHE_A'}}}
                    old, oldcard = self._closed_first_card(r, kb, doc, key, closed, str(pj.parent))
                    oldcomments = list(kb.comments)
                    pj.write_text(json.dumps(doc))
                    for name, value in [('queue_dir', root / 'queue'), ('hermes_cmd', ['fake-hermes']), ('latest_turn', ('done', 0)), ('turn_seq', 4), ('recent_answers', [])]:
                        stack.enter_context(patch.object(r, name, return_value=value))
                    stack.enter_context(patch.object(r, 'ro', side_effect=lambda *a: contextlib.nullcontext(None)))
                    stack.enter_context(patch.object(r.I, '_module', return_value=kb))
                    popen = stack.enter_context(patch.object(r.subprocess, 'Popen'))
                    self.assertEqual(r.follow_ups('demo', pj, doc, 0, time.time(), False, {}), 1)
                    popen.assert_called_once()
                    self._check_new_card(kb, json.loads(pj.read_text()), key, old, oldcard, oldcomments)

    def test_off_and_legacy_pending_followup_zero_kanban_io(self):
        for settings in ({'kanban_integration': 'off', 'bot_mode': 'thin'}, None):
            with self.subTest(settings=settings), tempfile.TemporaryDirectory() as tmp:
                r = load(); pj = Path(tmp) / 'project.json'; key = 'thread-example01'
                doc = {'id': 'demo', 'threads': {key: {
                    'bot': 'alice', 'harness': 'codex', 'title': 'Work', 'status': 'idle', 'report_pending': False,
                    'harness_session': {'harness': 'codex', 'session_id': 'sess-1'}, 'pending_followups': [{'ref': 'r2', 'task': 'TACHE_B'}]}}}
                if settings: doc['settings'] = settings
                pj.write_text(json.dumps(doc))
                run = {'id': 'run-2', 'harness': 'codex', 'session_id': 'sess-1', 'state': 'running'}
                with patch.object(r.I, '_module', side_effect=AssertionError('Kanban I/O')) as module, patch.object(r.HX, 'adapter'), \
                        patch.object(r.HX, 'availability', return_value={'codex': {'manifest': {'capabilities': {'permission.levels': ['read-only', 'workspace-write']}}}}), patch.object(r.HX, 'start', return_value=run):
                    self.assertEqual(r.external_threads('demo', pj, doc, {}, 'en', time.time(), False), 1)
                module.assert_not_called()
                rec = json.loads(pj.read_text())['threads'][key]
                self.assertNotIn('kanban', rec); self.assertNotIn('integration_task', rec)


if __name__ == '__main__':
    unittest.main()
