"""Direct chat through the real supervisor and fake CLI; no Hermes coordinator."""
import json
import test_supervisor_external as TE


class DirectChat(TE.External):
    locals().update({n: None for n in dir(TE.External) if n.startswith('test')})

    def queue(self, bot='off', task='Direct task'):
        pj=self.root/'projects'/'demo'/'project.json'
        p=self.proj();p['settings']={'kanban_integration':'off','bot_mode':bot}
        p['direct_thread']='thread-direct0001'
        rec=p['threads'].setdefault(p['direct_thread'],{
            'direct_chat':True,'session_id':None,'bot':'default','harness':'claude-code',
            'title':'Direct','status':'creating','report_pending':False})
        rec['pending_followups']=[{'task':task,'from':'person','ref':'person-1'}]
        pj.write_text(json.dumps(p))

    def test_off_reaches_cli_and_resumes_same_provider_history_without_hermes(self):
        original=self.proj()['main']
        self.queue();self.assertEqual(self.run_script(),0);self.wait_run();self.run_script()
        self.assertEqual(len(self.runs()),1)
        r=self.proj()['threads']['thread-direct0001'];sid=r['harness_session']['session_id']
        self.assertEqual(r['run_state'],'completed');self.assertFalse(r['report_pending'])
        self.assertEqual(self.sent(),[]);self.assertEqual(self.proj()['main'],original)
        self.queue(task='Second task');self.run_script();self.wait_run(2);self.run_script()
        self.assertEqual(len(self.runs()),2)
        argv=self.runs()[1]['argv'];self.assertEqual(argv[argv.index('--resume')+1],sid)
        self.assertEqual(self.sent(),[])
        self.assertEqual(len(self.proj()['threads']['thread-direct0001']['runs']),2)

    def test_thin_delegates_normally_but_does_not_run_old_direct_queue(self):
        self.queue(bot='thin');self.directive();self.run_script()
        self.wait_run()
        self.assertEqual(len(self.runs()),1)
        self.assertEqual(len(self.proj()['threads']),2)
        self.assertEqual(self.proj()['threads']['thread-direct0001']['pending_followups'][0]['task'],'Direct task')

    def test_unavailable_cli_keeps_message_without_native_fallback(self):
        self.fake({'auth':{'loggedIn':False}})
        self.queue();self.assertEqual(self.run_script(),0)
        self.assertEqual(self.runs(),[]);self.assertEqual(self.sent(),[])
        r=self.proj()['threads']['thread-direct0001']
        self.assertEqual(r['pending_followups'][0]['task'],'Direct task')
        self.assertIn('engine:',r['integration_error'])
