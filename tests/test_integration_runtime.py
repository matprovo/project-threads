"""Native integration tests: injected Kanban, never the real database."""
import contextlib
import copy
import unittest
from types import SimpleNamespace
from scripts import pt_integration as I


class Kanban:
    DEFAULT_BOARD = 'default'
    def __init__(self):
        self.cards = {}; self.comments = []; self.calls = []; self.keys = {}
    @contextlib.contextmanager
    def connect_closing(self, **kw):
        self.calls.append(('connect', kw)); yield self
    def create_task(self, conn, **kw):
        self.calls.append(('create', kw))
        key = kw['idempotency_key']
        if key not in self.keys:
            tid = 't_%08x' % (len(self.cards) + 1)
            self.keys[key] = tid
            self.cards[tid] = SimpleNamespace(id=tid, status=kw['initial_status'], claim_lock=None, current_run_id=None, idempotency_key=key)
        return self.keys[key]
    def get_task(self, conn, tid): return self.cards.get(tid)
    def list_comments(self, conn, tid): return [SimpleNamespace(body=b) for t,b in self.comments if t==tid]
    def add_comment(self, conn, tid, author, body): self.comments.append((tid,body))
    def claim_task(self, conn, tid, **kw):
        self.calls.append(('claim',kw))
        t=self.cards[tid]
        if t.status!='ready': return None
        t.status='running';t.claim_lock=kw['claimer'];t.current_run_id=7
        return t
    def heartbeat_claim(self, conn, tid, **kw):
        self.calls.append(('heartbeat', kw)); return True
    def request_review(self, conn, tid, **kw):
        self.calls.append(('review',kw));self.cards[tid].status='review';return True
    def block_task(self, conn, tid, **kw):
        self.calls.append(('block',kw));self.cards[tid].status='blocked';return True


class IntegrationRuntime(unittest.TestCase):
    def test_off_is_zero_kanban_io_including_legacy(self):
        for project in [{}, {'settings':{'kanban_integration':'off','bot_mode':'off'}}]:
            kb=Kanban();r={'status':'active'};before=copy.deepcopy(r)
            self.assertTrue(I.before_start('demo', '/isolated', project, 'thread-a', r, kb=kb))
            I.observe('demo','/isolated',project,'thread-a',r,kb=kb)
            self.assertEqual(kb.calls,[]);self.assertEqual(r,before)

    def test_tracking_never_dispatches_even_if_card_changes(self):
        kb=Kanban();p={'settings':{'kanban_integration':'tracking','bot_mode':'off'}}
        r={'title':'Task','status':'creating'}
        self.assertTrue(I.before_start('demo','/isolated',p,'thread-a',r,kb=kb))
        card=kb.cards[r['kanban']['id']]
        self.assertEqual(card.status,'blocked') # parked: native dispatcher must never execute tracking cards
        card.status='done'
        r.update(status='idle',run_state='completed',summary='PR #42 SHA abc1234')
        I.observe('demo','/isolated',p,'thread-a',r,kb=kb)
        I.observe('demo','/isolated',p,'thread-a',r,kb=kb)
        self.assertEqual(len(kb.cards),1)
        self.assertEqual(len(kb.comments),2)
        self.assertIn('PR #42',kb.comments[-1][1])
        self.assertTrue(I.before_start('demo','/isolated',p,'thread-a',r,kb=kb))
        self.assertEqual(card.status,'done')

    def test_full_claims_only_ready_and_returns_review_never_completes_itself(self):
        for bot in ['thin','full']:
            kb=Kanban();p={'settings':{'kanban_integration':'full','bot_mode':bot}}
            r={'title':'Task','status':'creating'}
            self.assertFalse(I.before_start('demo','/isolated',p,'thread-a',r,kb=kb))
            card=kb.cards[r['kanban']['id']];card.status='ready'
            self.assertTrue(I.before_start('demo','/isolated',p,'thread-a',r,kb=kb))
            self.assertEqual(card.status,'running')
            r.update(status='idle',run_state='completed',summary='PR #42')
            I.observe('demo','/isolated',p,'thread-a',r,kb=kb)
            self.assertEqual(card.status,'review')
            self.assertFalse(I.before_start('demo','/isolated',p,'thread-a',r,kb=kb))
            card.status='done'
            I.observe('demo','/isolated',p,'thread-a',r,kb=kb)
            self.assertEqual(r['review'],'resolved')

    def test_full_never_adopts_another_workers_claim_and_private_summary_not_copied(self):
        kb=Kanban();p={'settings':{'kanban_integration':'full'}};r={'status':'creating'}
        I.before_start('demo','/isolated',p,'thread-a',r,kb=kb)
        card=kb.cards[r['kanban']['id']];card.status='running';card.claim_lock='somebody-else'
        self.assertFalse(I.before_start('demo','/isolated',p,'thread-a',r,kb=kb))
        r.update(summary_private=True,summary='SECRET')
        I.observe('demo','/isolated',p,'thread-a',r,kb=kb)
        self.assertNotIn('SECRET',str(kb.comments))

    def test_full_active_run_stops_when_card_blocks_or_claim_is_lost(self):
        kb=Kanban();p={'settings':{'kanban_integration':'full'}};r={'status':'creating'}
        I.before_start('demo','/isolated',p,'thread-a',r,kb=kb)
        task=kb.cards[r['kanban']['id']];task.status='ready'
        self.assertTrue(I.before_start('demo','/isolated',p,'thread-a',r,kb=kb))
        r['status']='active'
        self.assertFalse(I.observe('demo','/isolated',p,'thread-a',r,kb=kb))
        task.status='blocked'
        self.assertTrue(I.observe('demo','/isolated',p,'thread-a',r,kb=kb))


    def test_claim_generation_is_fenced_before_heartbeat_or_transition(self):
        for status in ('active', 'idle', 'error'):
            for change in ('same', 'replacement', 'other_owner', 'missing'):
                with self.subTest(status=status, change=change):
                    kb=Kanban();p={'settings':{'kanban_integration':'full'}}
                    r={'status':'creating'}
                    I.before_start('demo','/isolated',p,'thread-a',r,kb=kb)
                    task=kb.cards[r['kanban']['id']];task.status='ready'
                    self.assertTrue(I.before_start('demo','/isolated',p,'thread-a',r,kb=kb))
                    r.update(status=status, run_state='completed')
                    if change=='replacement': task.current_run_id=8
                    if change=='other_owner': task.claim_lock='another-worker'
                    if change=='missing': r['kanban'].pop('claim')
                    kb.calls.clear()
                    stop=I.observe('demo','/isolated',p,'thread-a',r,kb=kb)
                    mutations=[name for name,kw in kb.calls if name in ('heartbeat','review','block')]
                    if change!='same':
                        self.assertEqual(stop, status=='active')
                        self.assertEqual(mutations, [])
                    else:
                        self.assertFalse(stop)
                        self.assertIn('heartbeat', mutations)
                        for name, kw in kb.calls:
                            if name in ('review','block'): self.assertEqual(kw['expected_run_id'],7)

    def test_before_start_does_not_adopt_replaced_or_unknown_running_claim(self):
        for saved in (7, None):
            with self.subTest(saved=saved):
                kb=Kanban();p={'settings':{'kanban_integration':'full'}};r={'status':'creating'}
                I.before_start('demo','/isolated',p,'thread-a',r,kb=kb)
                task=kb.cards[r['kanban']['id']]
                task.status='running';task.claim_lock=I._owner('/isolated','demo','thread-a');task.current_run_id=8
                r['kanban']['claim']=saved
                kb.calls.clear()
                self.assertFalse(I.before_start('demo','/isolated',p,'thread-a',r,kb=kb))
                self.assertEqual(r['kanban']['claim'],saved)
                self.assertFalse(any(name=='heartbeat' for name,kw in kb.calls))


    def test_active_run_cannot_reclaim_a_ready_card(self):
        kb=Kanban();p={'settings':{'kanban_integration':'full'}};r={'status':'creating'}
        I.before_start('demo','/isolated',p,'thread-a',r,kb=kb)
        task=kb.cards[r['kanban']['id']];task.status='ready'
        r.update(status='active');r['kanban']['claim']=7
        kb.calls.clear()
        self.assertFalse(I.before_start('demo','/isolated',p,'thread-a',r,kb=kb))
        self.assertFalse(any(name in ('claim','heartbeat') for name,kw in kb.calls))
        self.assertEqual(r['kanban']['claim'],7)

    def test_heartbeat_rejection_or_concurrent_replacement_stops_run(self):
        from unittest.mock import patch
        for replacement in (False, True):
            with self.subTest(replacement=replacement):
                kb=Kanban();p={'settings':{'kanban_integration':'full'}};r={'status':'creating'}
                I.before_start('demo','/isolated',p,'thread-a',r,kb=kb)
                task=kb.cards[r['kanban']['id']];task.status='ready'
                self.assertTrue(I.before_start('demo','/isolated',p,'thread-a',r,kb=kb))
                r['status']='active'
                def heartbeat(*args, **kwargs):
                    if replacement: task.current_run_id=8
                    return replacement
                with patch.object(kb,'heartbeat_claim',side_effect=heartbeat):
                    self.assertTrue(I.observe('demo','/isolated',p,'thread-a',r,kb=kb))
                self.assertEqual(r['kanban']['claim'],7)

    def test_forged_link_cannot_mutate_another_projects_card(self):
        kb=Kanban();p={'settings':{'kanban_integration':'full'}};r={'status':'creating'}
        I.before_start('owner','/isolated',p,'thread-a',r,kb=kb)
        before=list(kb.comments)
        with self.assertRaisesRegex(ValueError,'foreign_card'):
            I.before_start('other','/isolated',p,'thread-a',r,kb=kb)
        self.assertEqual(kb.comments,before)


class BackendIntegration(unittest.TestCase):
    def test_prepare_uses_native_api_and_never_touches_legacy_kanban(self):
        import json, tempfile
        from pathlib import Path
        from unittest.mock import patch
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from dashboard import plugin_api as api
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);app=FastAPI();app.include_router(api.make_router(root/'projects',bootstrap_from=root))
            client=TestClient(app);client.post('/projects',json={'id':'sample','name':'Sample'})
            path=root/'projects'/'sample'/'project.json'
            for mode in ['off','tracking','full']:
                doc={'id':'sample','settings':{'kanban_integration':mode,'bot_mode':'full'},
                     'main':{'session_id':'historic','title':'Work','status':'idle'}}
                path.write_text(json.dumps(doc));kb=Kanban()
                with patch.object(api.I,'_module',return_value=kb) as get:
                    r=client.post('/projects/sample/integration/main/prepare',json={'text':'Fix widget'})
                    self.assertEqual(r.status_code,200)
                    self.assertEqual(r.json()['allowed'],mode!='full')
                    saved=json.loads(path.read_text());self.assertEqual(saved['main']['session_id'],'historic')
                    if mode=='off':
                        get.assert_not_called();self.assertEqual(saved,doc)
                    else:
                        self.assertEqual(len(kb.cards),1)
                        self.assertIn('Fix widget',next(c[1]['body'] for c in kb.calls if c[0]=='create'))
                        if mode=='full':
                            kb.cards[saved['main']['kanban']['id']].status='ready'
                            self.assertTrue(client.post('/projects/sample/integration/main/prepare',json={'text':'Fix widget'}).json()['allowed'])
                            self.assertEqual(len(kb.cards),1)

    def test_observation_failure_stops_only_active_full_external_runs(self):
        import importlib.util, json, tempfile
        from pathlib import Path
        from unittest.mock import patch
        spec=importlib.util.spec_from_file_location('failure_retour',Path(__file__).resolve().parents[1]/'scripts'/'project-retour.py')
        r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)
        for mode in ('off', 'tracking', 'full'):
            for status in ('active', 'idle'):
                with self.subTest(mode=mode,status=status), tempfile.TemporaryDirectory() as tmp:
                    path=Path(tmp)/'project.json'
                    doc={'settings':{'kanban_integration':mode}, 'threads':{
                        'thread-external':{'harness':'codex','status':status,'run':'r-test','kanban':{'id':'t-test'}},
                        'thread-native':{'harness':'hermes-native','status':status,'session_id':'historic','kanban':{'id':'t-native'}}}}
                    path.write_text(json.dumps(doc))
                    with patch.object(r.I,'observe',side_effect=RuntimeError('Kanban unavailable')) as observe, patch.object(r.HX,'cancel') as cancel:
                        r.integration_observe('demo',path)
                        if mode=='full' and status=='active': cancel.assert_called_once_with(path.parent,'r-test')
                        else: cancel.assert_not_called()
                        saved=json.loads(path.read_text())
                        self.assertEqual(saved['threads']['thread-native']['session_id'],'historic')
                        if mode=='off': observe.assert_not_called(); self.assertEqual(saved,doc)
                        else: self.assertIn('Kanban unavailable',saved['threads']['thread-external']['integration_error'])

    def test_full_external_run_waits_for_card_then_uses_existing_harness(self):
        import importlib.util, json, tempfile, os
        from pathlib import Path
        from unittest.mock import patch
        spec=importlib.util.spec_from_file_location('integration_retour',Path(__file__).resolve().parents[1]/'scripts'/'project-retour.py')
        r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'project.json';key='thread-example01'
            doc={'id':'sample','settings':{'kanban_integration':'full','bot_mode':'full'},'defaults':{'harness':'codex'},
                 'threads':{key:{'harness':'codex','status':'creating','report_pending':True,'bot':'default','title':'Work'}}}
            path.write_text(json.dumps(doc));kb=Kanban()
            result={'id':'r-123456789012','harness':'codex','session_id':'provider-1','state':'starting'}
            with patch.object(r,'data_root',return_value=Path(tmp)), patch.object(r.I,'_module',return_value=kb), patch.object(r.HX,'adapter',return_value='adapter'), \
                 patch.object(r.HX,'availability',return_value={'codex':{'manifest':{}}}), \
                 patch.object(r.HX,'start',return_value=result) as start, \
                 patch.object(r.HX,'resolve',return_value={'harness':'codex','decision':'run','permission':'workspace-write'}), \
                 patch.object(r,'send_to_coordinator',side_effect=AssertionError('no Hermes send')):
                self.assertIsNone(r._ext_start('sample',path,doc,{},'en',key,'codex',None,'Task'))
                start.assert_not_called()
                saved=json.loads(path.read_text());tid=saved['threads'][key]['kanban']['id']
                kb.cards[tid].status='ready'
                self.assertEqual(r.external_threads('sample',path,saved,{},'en',0,False),1)
                start.assert_called_once();self.assertTrue(start.call_args.kwargs['prompt'].endswith('Task'))
                self.assertEqual(start.call_args.kwargs['thread'],key)
                self.assertEqual(json.loads(path.read_text())['threads'][key]['run'],result['id'])
