"""A thread the person deleted (moved by Desktop from `threads` to `deleted_threads`, chantier freed, ref
marked done) never comes back through the supervisor: no re-creation from its re-read directive, a new
task on the same chantier opens a NEW thread, and no late report — even when the deletion lands during
the pass. Temporary folders, fake `hermes` CLI, synthetic profiles only."""
import json
import os
import sys
from importlib import util
import time
import unittest
from unittest import mock

from test_retour import SCRIPT
import test_supervisor as S
import test_supervisor_external as TE
from test_supervisor import DIRECTIVE

OLD = 'thread-dead00000001'


def module():
    spec = util.spec_from_file_location('retour_del', SCRIPT)
    m = util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class DeletedThread(S.Supervisor):
    def delete_on_disk(self):
        """What Desktop's deleteThread writes (desktop/plugin.js)."""
        p = self.proj()
        p['deleted_threads'] = {k: {**r, 'deleted_at': '2026-12-26T00:00:00Z'} for k, r in p['threads'].items()}
        p['threads'] = {}
        p['chantiers'] = {s: k for s, k in p['chantiers'].items() if k not in p['deleted_threads']}
        refs = [r.get('ref') for r in p['deleted_threads'].values() if r.get('ref')]
        p['main']['delegated_refs'] = list(dict.fromkeys(p['main']['delegated_refs'] + refs))
        (self.root / 'projects' / 'demo' / 'project.json').write_text(json.dumps(p))

    def test_reread_directive_does_not_recreate_a_deleted_thread(self):
        self.directive()
        ref = module().delegation_ref(module().parse_delegations(DIRECTIVE)[0])
        self.write({OLD: {'session_id': None, 'bot': 'alice', 'status': 'error', 'title': 'Export', 'ref': ref, 'chantier': 'export-csv'}},
                   refs=[], chantiers={'export-csv': OLD})
        self.delete_on_disk()
        self.run_script()
        self.run_script()
        self.assertEqual(self.creates(), [])
        p = self.proj()
        self.assertEqual(p['threads'], {})
        self.assertEqual(p['deleted_threads'][OLD]['status'], 'error', 'kept, recoverable')

    def test_same_chantier_after_delete_opens_a_new_thread(self):
        self.write({OLD: {'session_id': 'th-old', 'bot': 'alice', 'status': 'idle', 'review': 'blocked', 'title': 'Export', 'ref': 'old-ref'}},
                   refs=['old-ref'], chantiers={'export-csv': OLD})
        self.delete_on_disk()
        self.directive()                                   # new task, same chantier « Export CSV »
        self.run_script()
        self.assertEqual(len(self.creates()), 1)
        p = self.proj()
        (key, rec), = p['threads'].items()
        self.assertNotEqual(key, OLD)
        self.assertEqual(p['chantiers'], {'export-csv': key})
        self.assertEqual(rec['session_id'], 'stored-new-1', 'a fresh session, not the deleted one')
        self.assertIn(OLD, p['deleted_threads'])

    def test_deleted_thread_sends_no_late_report(self):
        self.write({OLD: {'session_id': 'th-1', 'bot': 'alice', 'status': 'active', 'report_pending': True, 'title': 'Attente'}}, refs=[])
        self.turn(self.alice, 'th-1', text='Fini, en attente de ta réponse.')
        self.delete_on_disk()
        self.run_script()
        self.assertEqual(self.sent(), [])

    def test_deletion_during_the_pass_stops_the_report(self):
        self.write({OLD: {'session_id': 'th-1', 'bot': 'alice', 'status': 'active', 'report_pending': True, 'title': 'Attente'}}, refs=[])
        self.turn(self.alice, 'th-1', text='Fini.')
        m, seen, sent = module(), [], []
        orig = m.candidates

        def candidates(*a):
            out = orig(*a)
            seen.extend(out)
            self.delete_on_disk()                           # the person deletes it right after the snapshot
            return out
        m.candidates = candidates
        m.send_to_coordinator = lambda *a: sent.append(a) or (0, '')
        with mock.patch.dict(os.environ, {**self.env, 'HERMES_PROJECTS_RETOUR_DELEGATED': '1'}):
            m.main(['--once-project', 'demo', '--no-inbox'])
        self.assertEqual(len(seen), 1, 'the report was ready before the deletion')
        self.assertEqual(sent, [])
        self.assertIn(OLD, self.proj()['deleted_threads'])


class ExternalDeleted(TE.External):
    """The person deletes the Desktop placeholder while the supervisor prepares it: refuse() and add() must not
    write it back into `threads` (nor start a run)."""
    delete_on_disk = DeletedThread.delete_on_disk

    def pass_with_deletion_before(self, name):
        # Load the test's plugin copy and ITS helper modules (not the real ones other tests imported).
        with mock.patch.dict(sys.modules), mock.patch.object(sys, 'path', [str(self.script.parent)] + sys.path):
            for mod in [k for k in sys.modules if k.startswith('pt_')]:
                del sys.modules[mod]
            self._run_pass(name)

    def _run_pass(self, name):
        spec = util.spec_from_file_location('retour_ext_del', self.script)
        m = util.module_from_spec(spec)
        spec.loader.exec_module(m)
        orig, hit = m.write_project, []

        def write_project(path, change, *a, **kw):
            if getattr(change, '__name__', '') == name and not hit:
                hit.append(name)
                self.delete_on_disk()
            return orig(path, change, *a, **kw)
        m.write_project = write_project
        with mock.patch.dict(os.environ, {**self.env, 'HERMES_PROJECTS_RETOUR_DELEGATED': '1'}):
            m.main(['--once-project', 'demo', '--no-inbox'])
        self.assertEqual(hit, [name], 'the deletion landed right before ' + name + '()')

    def check_not_back(self):
        p = self.proj()
        self.assertEqual(p['threads'], {}, 'never written back')
        self.assertEqual(p['chantiers'], {})
        self.assertIn('thread-desk0001', p['deleted_threads'])
        self.assertEqual(self.runs(), [], 'no run started')

    def test_add_never_writes_back_a_deleted_placeholder(self):
        self.directive()
        self._placeholder(self._ref())
        self.pass_with_deletion_before('add')
        self.check_not_back()

    def test_refuse_never_writes_back_a_deleted_placeholder(self):
        self.fake({'auth': {'authMethod': 'none'}, 'auth_code': 1})
        self.directive()
        self._placeholder(self._ref())
        self.pass_with_deletion_before('refuse')
        self.check_not_back()


for _cls, _base in ((DeletedThread, S.Supervisor), (ExternalDeleted, TE.External)):   # inherited cases run in their own files
    for _name in dir(_base):
        if _name.startswith('test_'):
            setattr(_cls, _name, None)
del _cls, _base, _name                               # a TestCase left in the module namespace would run again


if __name__ == '__main__':
    unittest.main()
