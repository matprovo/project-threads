"""Native creation/relaunch with memory Kanban and a mocked existing Hermes CLI."""
import contextlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from test_integration_runtime import Kanban

ROOT = Path(os.environ.get('PT_TEST_BASE') or Path(__file__).resolve().parents[1])


class NativeIntegration(unittest.TestCase):
    def test_full_native_creation_and_followup_require_card_for_thin_and_full(self):
        spec=importlib.util.spec_from_file_location('native_retour',ROOT/'scripts'/'project-retour.py')
        r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)
        for bot in ('thin','full'):
            with self.subTest(bot=bot), tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
                root=Path(tmp);pj=root/'project.json';q=root/'queue';q.mkdir()
                doc={'id':'demo','main':{'bot':'default','session_id':'main-history','delegated_refs':[]},
                     'thread_model':'chosen-model','thread_provider':'chosen-provider','bots':['alice'],'defaults':{'harness':'hermes-native'},'threads':{},
                     'settings':{'kanban_integration':'full','bot_mode':bot}}
                pj.write_text(json.dumps(doc));kb=Kanban();create=kb.create_task
                kb.create_task=lambda conn,**kw: create(conn,**dict(kw,initial_status='blocked'))
                for name,value in [('queue_dir',q),('data_root',root),('hermes_cmd',['fake-hermes']),('_session_from','native-history')]:
                    stack.enter_context(patch.object(r,name,return_value=value))
                stack.enter_context(patch.object(r,'_unique_title',side_effect=lambda bot,title:title))
                stack.enter_context(patch.object(r,'ro',side_effect=lambda *a:contextlib.nullcontext(None)))
                answers=stack.enter_context(patch.object(r,'recent_answers'))
                answers.return_value=[('```hermes-delegate\n{"bot":"alice","chantier":"Task","title":"Task","task":"Implement"}\n```',0)]
                stack.enter_context(patch.object(r.I,'_module',return_value=kb))
                popen=stack.enter_context(patch.object(r.subprocess,'Popen'))
                self.assertEqual(r.new_threads('demo',pj,doc,{},'en',0,time.time(),False,wait=1),0)
                popen.assert_not_called()
                saved=json.loads(pj.read_text());self.assertEqual(len(saved['threads']),1)
                key,rec=next(iter(saved['threads'].items()));tid=rec['kanban']['id']
                self.assertEqual(rec['integration_pending']['task'],'Implement')
                kb.cards[tid].status='ready'
                self.assertEqual(r.new_threads('demo',pj,saved,{},'en',0,time.time(),False,wait=1),1)
                self.assertEqual(popen.call_count,1)
                argv=popen.call_args.args[0]
                self.assertEqual(argv[argv.index('--model')+1],'chosen-model')
                self.assertEqual(argv[argv.index('--provider')+1],'chosen-provider')
                saved=json.loads(pj.read_text());self.assertEqual(saved['threads'][key]['session_id'],'native-history')
                self.assertEqual(saved['main']['session_id'],'main-history')
                self.assertEqual(saved['threads'][key]['kanban']['id'],tid)
                r.integration_observe('demo',pj)
                saved=json.loads(pj.read_text());saved['threads'][key].update(status='idle',report_pending=False,summary='PR #78 SHA abc123')
                pj.write_text(json.dumps(saved));r.integration_observe('demo',pj)
                self.assertEqual(kb.cards[tid].status,'review')
                self.assertEqual(json.loads(pj.read_text())['threads'][key]['review'],'ready_review')
                self.assertIn('PR #78',str(kb.comments))
                answers.return_value=[('```hermes-delegate\n{"bot":"alice","chantier":"Task","task":"Follow up"}\n```',0)]
                stack.enter_context(patch.object(r,'latest_turn',return_value=('done',0)))
                stack.enter_context(patch.object(r,'turn_seq',return_value=4))
                saved=json.loads(pj.read_text())
                self.assertEqual(r.follow_ups('demo',pj,saved,0,time.time(),False,{}),0)
                self.assertEqual(popen.call_count,1)
                kb.cards[tid].status='ready'
                saved=json.loads(pj.read_text())
                self.assertEqual(r.follow_ups('demo',pj,saved,0,time.time(),False,{}),1)
                self.assertEqual(popen.call_count,2)
                self.assertIn('native-history',popen.call_args.args[0])
                self.assertEqual(len(json.loads(pj.read_text())['threads']),1)

    def test_native_lost_control_interrupts_and_fences_results(self):
        from unittest.mock import Mock
        for mode in ('off', 'tracking', 'full'):
            for loss in ('valid', 'missing', 'replaced', 'other', 'blocked', 'outage'):
                with self.subTest(mode=mode, loss=loss), tempfile.TemporaryDirectory() as tmp:
                    spec=importlib.util.spec_from_file_location('r6_retour',ROOT/'scripts'/'project-retour.py')
                    r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)
                    pj=Path(tmp)/'project.json';key='thread-example01';kb=Kanban()
                    rec={'bot':'alice','harness':'hermes-native','status':'idle','session_id':'history','report_pending':True,'summary':'previous'}
                    doc={'id':'demo','settings':{'kanban_integration':mode},'main':{'session_id':'main'},'threads':{key:rec}}
                    r.I.before_start('demo',str(pj.parent),doc,key,rec,kb=kb)
                    rec['status']='active'
                    if kb.cards:
                        card=kb.cards[rec['kanban']['id']]
                        if loss=='missing': card.current_run_id=None
                        if loss=='replaced': card.current_run_id=8
                        if loss=='other': card.claim_lock='other'
                        if loss=='blocked': card.status='blocked'
                    pj.write_text(json.dumps(doc));kb.calls.clear();before=list(kb.comments)
                    ld=Mock();ld._authority_rpc.side_effect=[{'session_id':'history','stored_session_id':'history','running':True,'execution_generation':12},{}]
                    with patch.object(r,'core_live_delivery',return_value=ld), patch.object(r.I,'_module',side_effect=RuntimeError('offline') if loss=='outage' else None,return_value=kb):
                        r.integration_observe('demo',pj)
                    saved=json.loads(pj.read_text());got=saved['threads'][key]
                    if mode=='full' and loss!='valid':
                        self.assertEqual(ld._authority_rpc.call_count,2)
                        self.assertEqual(ld._authority_rpc.call_args_list[-1].args[1], 'session.interrupt')
                        self.assertEqual(ld._authority_rpc.call_args_list[-1].args[2], {'session_id':'history','execution_generation':12,'profile':'alice','hold_queue':True})
                        self.assertEqual(got['review'],'blocked')
                        self.assertEqual(got['status'],'blocked')
                        self.assertEqual(got['integration_stop']['state'],'pending')
                        self.assertTrue(got['integration_stop']['requested'])
                        self.assertFalse(got.get('report_pending'))
                        self.assertEqual(kb.comments,before)
                        r.settle_thread(saved,key,'done','stale result')
                        self.assertEqual(saved['threads'][key]['summary'],'previous')
                        with patch.object(r,'ro',side_effect=AssertionError('fenced result read')):
                            self.assertEqual(r.candidates('demo',saved,{},'en',0,time.time()),[])
                    else:
                        ld._authority_rpc.assert_not_called()
                    if mode=='off': self.assertEqual(kb.calls,[])
                    self.assertEqual(got['session_id'],'history')

    def test_closed_card_new_cycle_through_prepare_endpoint(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from dashboard import plugin_api as api
        import copy
        for mode in ('off','tracking','full'):
            for harness in ('codex','hermes-native'):
                for closed in ('done','archived'):
                    with self.subTest(mode=mode,harness=harness,closed=closed), tempfile.TemporaryDirectory() as tmp:
                        root=Path(tmp);app=FastAPI();app.include_router(api.make_router(root/'projects',bootstrap_from=root))
                        client=TestClient(app);client.post('/projects',json={'id':'demo','name':'Demo'})
                        pj=root/'projects'/'demo'/'project.json';key='thread-example01'
                        doc={'id':'demo','settings':{'kanban_integration':mode,'bot_mode':'thin'},'threads':{key:{'harness':harness,'session_id':'history','status':'idle','title':'Work'}}}
                        pj.write_text(json.dumps(doc));kb=Kanban()
                        with patch.object(api.I,'_module',return_value=kb) as module:
                            url=f'/projects/demo/integration/{key}/prepare'
                            first=client.post(url,json={'text':'Turn 1'});self.assertTrue(first.json()['allowed'])
                            saved=json.loads(pj.read_text());rec=saved['threads'][key]
                            if mode!='off':
                                old=rec['kanban']['id'];card=kb.cards[old]
                                card.status=closed;card.claim_lock=None;card.current_run_id=None
                                rec['kanban']['seen_active']=True
                                oldcard=copy.deepcopy(vars(card));oldcomments=list(kb.comments)
                            pj.write_text(json.dumps(saved))
                            second=client.post(url,json={'text':'Turn 2'})
                            self.assertTrue(second.json()['allowed'],second.text)
                            saved=json.loads(pj.read_text());rec=saved['threads'][key]
                            self.assertEqual(rec['session_id'],'history')
                            if mode=='off': module.assert_not_called();self.assertEqual(saved,doc)
                            else:
                                self.assertEqual(len(kb.cards),2)
                                self.assertNotEqual(rec['kanban']['id'],old)
                                self.assertEqual(rec['kanban_history'][0]['id'],old)
                                self.assertEqual(vars(kb.cards[old]),oldcard)
                                self.assertEqual([c for c in kb.comments if c[0]==old],[c for c in oldcomments if c[0]==old])
                                self.assertEqual(sum(c.current_run_id is not None for c in kb.cards.values()),1)
                                self.assertIn(old,str([c for c in kb.calls if c[0]=='create'][-1]))
                                self.assertTrue(any(t==rec['kanban']['id'] and old in text for t,text in kb.comments))
                                if mode=='full': self.assertNotIn('review',rec)

    def test_native_stop_failure_stays_fenced_and_retry_never_stops_successor(self):
        from unittest.mock import Mock
        spec=importlib.util.spec_from_file_location('stop_retour',ROOT/'scripts'/'project-retour.py')
        r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)
        with tempfile.TemporaryDirectory() as tmp:
            pj=Path(tmp)/'project.json';key='thread-example01';kb=Kanban()
            rec={'bot':'alice','harness':'hermes-native','status':'idle','session_id':'history','summary':'previous'}
            doc={'id':'demo','settings':{'kanban_integration':'full'},'threads':{key:rec}}
            r.I.before_start('demo',str(pj.parent),doc,key,rec,kb=kb)
            rec['status']='active';card=kb.cards[rec['kanban']['id']];card.status='blocked'
            pj.write_text(json.dumps(doc))
            ld=Mock();snap={'session_id':'history','stored_session_id':'history','running':True,'execution_generation':12}
            ld._authority_rpc.side_effect=[snap,RuntimeError('permission denied')]
            with patch.object(r,'core_live_delivery',return_value=ld), patch.object(r.I,'_module',return_value=kb):
                r.integration_observe('demo',pj)
                saved=json.loads(pj.read_text());got=saved['threads'][key]
                self.assertEqual(got['integration_stop']['state'],'pending')
                self.assertIn('permission denied',got['integration_error'])
                comments=list(kb.comments);card.status='ready'
                self.assertFalse(r._native_gate('demo',pj,key))
                self.assertEqual(kb.comments,comments)
                ld._authority_rpc.reset_mock();ld._authority_rpc.side_effect=[dict(snap,execution_generation=13)]
                r.integration_observe('demo',pj)
                self.assertEqual(ld._authority_rpc.call_count,1) # resume only: generation 13 is not ours
                self.assertEqual(json.loads(pj.read_text())['threads'][key]['integration_stop']['state'],'stopped')
                self.assertTrue(r._native_gate('demo',pj,key))
                self.assertNotIn('integration_stop',json.loads(pj.read_text())['threads'][key])

    def test_full_new_card_still_requires_native_ready_gate(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from dashboard import plugin_api as api
        for harness in ('codex','hermes-native'):
            with self.subTest(harness=harness), tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp);app=FastAPI();app.include_router(api.make_router(root/'projects',bootstrap_from=root))
                client=TestClient(app);client.post('/projects',json={'id':'demo','name':'Demo'})
                pj=root/'projects'/'demo'/'project.json';key='thread-example01';kb=Kanban()
                doc={'id':'demo','settings':{'kanban_integration':'full'},'threads':{key:{'harness':harness,'session_id':'history','status':'idle'}}}
                pj.write_text(json.dumps(doc));url=f'/projects/demo/integration/{key}/prepare'
                with patch.object(api.I,'_module',return_value=kb):
                    self.assertTrue(client.post(url,json={'text':'One'}).json()['allowed'])
                    old=next(iter(kb.cards.values()));old.status='done';old.claim_lock=None;old.current_run_id=None
                    create=kb.create_task
                    kb.create_task=lambda conn,**kw:create(conn,**dict(kw,initial_status='blocked'))
                    self.assertFalse(client.post(url,json={'text':'Two'}).json()['allowed'])
                    rec=json.loads(pj.read_text())['threads'][key];new=kb.cards[rec['kanban']['id']]
                    self.assertEqual(len(kb.cards),2);self.assertIsNone(new.current_run_id)
                    new.status='ready'
                    self.assertTrue(client.post(url,json={'text':'Two'}).json()['allowed'])
                    self.assertEqual(len(kb.cards),2);self.assertEqual(old.status,'done')
                    self.assertEqual(new.status,'running');self.assertIsNone(old.current_run_id)

    def test_pending_stop_survives_mode_change_until_native_end_confirmed(self):
        from unittest.mock import Mock
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from dashboard import plugin_api as api
        for mode in ('off', 'tracking', 'legacy'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                spec=importlib.util.spec_from_file_location('r8_retour',ROOT/'scripts'/'project-retour.py')
                r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)
                root=Path(tmp);app=FastAPI();app.include_router(api.make_router(root/'projects',bootstrap_from=root))
                client=TestClient(app);client.post('/projects',json={'id':'demo','name':'Demo'})
                pj=root/'projects'/'demo'/'project.json';key='thread-example01';kb=Kanban()
                rec={'bot':'alice','harness':'hermes-native','status':'idle','session_id':'history','summary':'previous'}
                doc={'id':'demo','settings':{'kanban_integration':'full'},'threads':{key:rec}}
                r.I.before_start('demo',str(pj.parent),doc,key,rec,kb=kb)
                rec['status']='active';card=kb.cards[rec['kanban']['id']];card.status='blocked'
                pj.write_text(json.dumps(doc))
                ld=Mock();snap={'session_id':'history','stored_session_id':'history','running':True,'execution_generation':12}
                ld._authority_rpc.side_effect=[snap,RuntimeError('RPC unavailable')]
                with patch.object(r,'core_live_delivery',return_value=ld), patch.object(r.I,'_module',return_value=kb):
                    r.integration_observe('demo',pj)
                saved=json.loads(pj.read_text());self.assertEqual(saved['threads'][key]['integration_stop']['state'],'pending')
                if mode=='legacy': saved.pop('settings')
                else: saved['settings']['kanban_integration']=mode
                pj.write_text(json.dumps(saved));url=f'/projects/demo/integration/{key}/prepare'
                kb.calls.clear();comments=list(kb.comments)
                with patch.object(r,'core_live_delivery',return_value=ld), patch.object(r.I,'_module',return_value=kb) as module, patch.object(api.I,'_module',return_value=kb) as api_module:
                    for phase in ('failed', 'requested'):
                        with self.subTest(phase=phase):
                            current=json.loads(pj.read_text());thread=current['threads'][key]
                            self.assertFalse(r.I.before_start('demo',str(pj.parent),current,key,thread))
                            self.assertFalse(r._native_gate('demo',pj,key))
                            with patch.object(r.HX,'adapter',side_effect=AssertionError('fenced engine launch')):
                                self.assertIsNone(r._ext_start('demo',pj,current,{},'en',key,'codex',None,'next'))
                            self.assertFalse(client.post(url,json={'text':'next'}).json()['allowed'])
                            self.assertEqual(card.status,'blocked');module.assert_not_called();api_module.assert_not_called()
                            if phase=='failed':
                                ld._authority_rpc.reset_mock();ld._authority_rpc.side_effect=[snap,{}]
                                r.integration_observe('demo',pj)
                                self.assertEqual(ld._authority_rpc.call_count,2)
                                self.assertEqual(ld._authority_rpc.call_args.args[1],'session.interrupt')
                                self.assertEqual(json.loads(pj.read_text())['threads'][key]['integration_stop']['state'],'pending')
                    ld._authority_rpc.reset_mock();ld._authority_rpc.side_effect=[dict(snap,running=False)]
                    r.integration_observe('demo',pj)
                    self.assertEqual(ld._authority_rpc.call_count,1);module.assert_not_called()
                    self.assertEqual(json.loads(pj.read_text())['threads'][key]['integration_stop']['state'],'stopped')
                    self.assertEqual(kb.comments,comments);self.assertEqual(card.status,'blocked')
                    self.assertTrue(client.post(url,json={'text':'next'}).json()['allowed'])
                    final=json.loads(pj.read_text());self.assertNotIn('integration_stop',final['threads'][key])
                    self.assertEqual(final['threads'][key]['session_id'],'history')
                    self.assertTrue(r._native_gate('demo',pj,key))
                    if mode=='tracking': self.assertEqual(card.status,'running')
                    else: module.assert_not_called();api_module.assert_not_called();self.assertEqual(kb.calls,[])
