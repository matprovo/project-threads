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
