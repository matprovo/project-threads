import json
import tempfile
import unittest
from pathlib import Path
from fastapi import FastAPI
from fastapi.testclient import TestClient
from dashboard.plugin_api import make_router, PLUGIN_VERSION, PLUGIN_UPDATE_URL, _plugin_version, _plugin_update_url


class ProjectsHTTP(unittest.TestCase):
    def test_status_and_seed_report_the_single_source_version(self):
        # La version vient de plugin.yaml (source unique), est exposée par /status et sert de seed.
        import re
        manifest = (Path(__file__).resolve().parent.parent / 'plugin.yaml').read_text()
        expected = re.search(r'^version:\s*(.+)$', manifest, re.M).group(1).strip().strip('"\'')
        self.assertEqual(PLUGIN_VERSION, expected)
        self.assertEqual(_plugin_version(), expected)
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            app = FastAPI()
            app.include_router(make_router(home / 'projects', bootstrap_from=home))
            c = TestClient(app)
            self.assertEqual(c.get('/status').json()['version'], expected)
            seeded = c.post('/projects', json={'id': 'proj', 'name': 'Proj'})
            self.assertEqual(seeded.status_code, 200)
            import json
            self.assertEqual(json.loads(seeded.json()['files']['project.json']['text'])['version'], expected)

    def test_tracked_git_install_does_not_advertise_a_release_feed(self):
        import json
        import re
        root = Path(__file__).resolve().parent.parent
        manifest = (root / 'plugin.yaml').read_text()
        self.assertIsNone(re.search(r'^update_url:', manifest, re.M))
        self.assertNotIn('update_url', json.loads((root / 'dashboard/manifest.json').read_text()))
        self.assertIsNone(PLUGIN_UPDATE_URL)
        self.assertIsNone(_plugin_update_url())
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            app = FastAPI()
            app.include_router(make_router(home / 'projects', bootstrap_from=home))
            c = TestClient(app)
            self.assertIsNone(c.get('/status').json()['update_url'])

    def test_create_read_reopen_and_keep_pilot(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / 'test').mkdir()
            pilot = home / 'test' / 'project.json'
            original = '{"id":"test","main":{"session_id":"main-existing"}}'
            pilot.write_text(original)
            (home / 'projects').mkdir()
            outside = home / 'outside'
            outside.mkdir()
            (outside / 'CONTEXT.md').write_text('outside')
            (home / 'projects' / 'linked').symlink_to(outside)
            def client():
                app = FastAPI()
                app.include_router(make_router(home / 'projects', keep_pilot=True))
                return TestClient(app)
            c = client()
            self.assertEqual(c.post('/projects',json={'id':'application-lapin','name':'Application Lapin'}).status_code, 200)
            self.assertEqual(c.post('/projects',json={'id':'application-lapin','name':'Duplicate'}).status_code, 409)
            self.assertEqual(c.post('/projects',json={'id':'test','name':'Reserved'}).status_code, 422)
            self.assertEqual(c.get('/projects/linked/files/CONTEXT.md').status_code, 403)
            self.assertEqual(c.get('/projects/application-lapin/files/.threads.json').status_code, 403)
            f = '/projects/application-lapin/files/CONTEXT.md'
            old = c.get(f).json()
            self.assertEqual(c.put(f,json={'text':'recette','expected_sha256':old['sha256']}).status_code, 200)
            self.assertEqual(c.put(f,json={'text':'overwrite','expected_sha256':old['sha256']}).status_code, 409)
            fresh = client()
            self.assertEqual({p['id'] for p in fresh.get('/projects').json()['projects']}, {'application-lapin','test'})
            # The list carries each coordinator's stored session id (read-only) so Desktop can pin it in Chats.
            sessions = {p['id']: p['session'] for p in fresh.get('/projects').json()['projects']}
            self.assertEqual(sessions, {'application-lapin': None, 'test': 'main-existing'})
            self.assertEqual(fresh.get(f).json()['text'],'recette')
            self.assertEqual(fresh.get('/projects/test/files/project.json').json()['text'],original)
            self.assertEqual(pilot.read_text(),original)

    def test_fresh_install_initializes_data_and_refuses_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            app = FastAPI()
            app.include_router(make_router(home / 'hermes-projects' / 'projects', bootstrap_from=home))
            self.assertFalse((home / 'hermes-projects').exists())
            c = TestClient(app)
            self.assertEqual(c.get('/projects').json(), {'projects': []})
            self.assertEqual((home / 'hermes-projects' / 'projects').stat().st_mode & 0o777, 0o700)
            (home / 'hermes-projects' / 'projects').rmdir()
            (home / 'hermes-projects' / 'projects').symlink_to(home)
            self.assertEqual(c.post('/projects', json={'id': 'lapin', 'name': 'Lapin'}).status_code, 403)
            self.assertFalse((home / 'lapin').exists())

    def test_moved_data_dir_left_as_symlink_is_refused_with_an_actionable_message(self):
        # GX10, 2026-12-20: ~/hermes-projects moved elsewhere and a symlink left in its place.
        # Still refused (no symlink anywhere on the way), but the 403 now names the path, the
        # rule and the way out, instead of a bare "unavailable or unsafe".
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            real = home / 'Dev' / 'hermes-projects'
            (real / 'projects' / 'keep').mkdir(parents=True)
            (home / 'hermes-projects').symlink_to(real)
            app = FastAPI()
            app.include_router(make_router(home / 'hermes-projects' / 'projects', bootstrap_from=home))
            c = TestClient(app)
            r = c.get('/status')
            self.assertEqual(r.status_code, 403)
            detail = r.json()['detail']
            self.assertIn('Projects data directory is unavailable or unsafe', detail)
            self.assertIn(str(home / 'hermes-projects'), detail)
            self.assertIn('symbolic link', detail)
            self.assertIn(str(real), detail)
            self.assertIn('HERMES_PROJECTS_HOME', detail)
            self.assertEqual(c.post('/projects', json={'id': 'lapin', 'name': 'Lapin'}).status_code, 403)
            self.assertFalse((real / 'projects' / 'lapin').exists())
            # The documented way out: point HERMES_PROJECTS_HOME at the real path -> works, data intact.
            ok = FastAPI()
            ok.include_router(make_router(real / 'projects', bootstrap_from=real.parent))
            r = TestClient(ok).get('/status')
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()['projects'], ['keep'])

    def test_data_dir_that_is_a_file_or_unreadable_says_which_path_and_why(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            (home / 'hermes-projects').write_text('oops')
            app = FastAPI()
            app.include_router(make_router(home / 'hermes-projects' / 'projects', bootstrap_from=home))
            r = TestClient(app).get('/status')
            self.assertEqual(r.status_code, 403)
            self.assertIn(f'{home / "hermes-projects"} is not a directory', r.json()['detail'])
            if os.geteuid() != 0:
                (home / 'hermes-projects').unlink()
                (home / 'hermes-projects').mkdir(mode=0o000)
                try:
                    r = TestClient(app).get('/status')
                    self.assertEqual(r.status_code, 403)
                    self.assertIn('permission denied', r.json()['detail'])
                finally:
                    (home / 'hermes-projects').chmod(0o700)


class GenericInstall(unittest.TestCase):
    def test_seed_is_neutral_without_settings_and_follows_settings_json(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            app = FastAPI()
            app.include_router(make_router(home / 'hermes-projects' / 'projects', keep_pilot=True, bootstrap_from=home))
            c = TestClient(app)
            seed = json.loads(c.post('/projects', json={'id': 'a', 'name': 'A'}).json()['files']['project.json']['text'])
            self.assertEqual((seed['bots'], seed['default_bot'], seed['coordinator_bot']), ([], '', ''))
            self.assertEqual(c.get('/status').json()['settings']['labels'], {})
            (home / 'hermes-projects' / 'settings.json').write_text(json.dumps({
                'labels': {'research': 'Research', 'x/y': 'bad'}, 'coordinator_label': 'Lead',
                'default_bots': ['research', 'coder', 'voice'], 'hidden_bots': ['voice'],
                'default_coordinator_bot': 'coder', 'pilot_name': 'Original'}))
            seed = json.loads(c.post('/projects', json={'id': 'b', 'name': 'B'}).json()['files']['project.json']['text'])
            self.assertEqual(seed['bots'], ['research'])
            self.assertEqual(seed['default_bot'], 'research')
            self.assertEqual(seed['coordinator_bot'], 'coder')
            st = c.get('/status').json()['settings']
            self.assertEqual(st['labels'], {'research': 'Research'})
            self.assertEqual(st['coordinator_label'], 'Lead')
            # legacy pilot is named from settings, never from a hard-coded install name
            (home / 'hermes-projects' / 'test').mkdir()
            (home / 'hermes-projects' / 'test' / 'project.json').write_text('{"id":"test","name":"From file"}')
            rows = {p['id']: p['name'] for p in c.get('/projects').json()['projects']}
            self.assertEqual(rows['test'], 'Original')
            (home / 'hermes-projects' / 'settings.json').write_text('not json')
            rows = {p['id']: p['name'] for p in c.get('/projects').json()['projects']}
            self.assertEqual(rows['test'], 'From file')
            self.assertEqual(c.get('/status').json()['settings']['hidden_bots'], [])


class ChosenWorkingFolder(unittest.TestCase):
    """A project can work in an existing folder; the plugin writes nothing there and the pilot never moves."""

    def setUp(self):
        import json
        self.json = json
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / 'home'
        self.home.mkdir()
        (self.home / 'hermes-projects' / 'test').mkdir(parents=True)
        self.pilot_text = '{"id":"test","main":{"session_id":"local-pilot"},"coordinator_bot":"default"}'
        (self.home / 'hermes-projects' / 'test' / 'project.json').write_text(self.pilot_text)
        self.repo = self.home / 'Dev' / 'My Repo'
        (self.repo / '.git').mkdir(parents=True)
        (self.repo / '.git' / 'HEAD').write_text('ref: refs/heads/feature/x\n')
        (self.repo / '.git' / 'config').write_text('[core]\n\tbare = false\n[remote "origin"]\n\turl = https://user:secret@github.com/owner/repo.git\n')
        (self.repo / 'README.md').write_text('mine')
        self.before = sorted(p.name for p in self.repo.iterdir())
        app = FastAPI()
        app.include_router(make_router(self.home / 'hermes-projects' / 'projects', keep_pilot=True,
                                       bootstrap_from=self.home, home=self.home))
        self.c = TestClient(app)

    def tearDown(self):
        self.tmp.cleanup()

    def test_check_reports_canonical_folder_and_repository_without_credentials(self):
        r = self.c.post('/workdir/check', json={'path': '~/Dev/My Repo/'})
        self.assertEqual(r.status_code, 200, r.text)
        out = r.json()
        self.assertEqual(out['path'], str(self.repo.resolve()))
        self.assertTrue(out['writable'])
        self.assertEqual(out['git'], {'origin': 'https://github.com/owner/repo.git', 'branch': 'feature/x'})
        self.assertNotIn('secret', r.text)
        self.assertTrue(self.c.get('/status').json()['workdir'])

    def test_invalid_or_dangerous_folders_are_refused_with_a_code(self):
        (self.home / 'file.txt').write_text('x')
        (self.home / '.ssh').mkdir()
        cases = {'relative/path': 'workdir.relative', '/does/not/exist': 'workdir.notFound',
                 str(self.home / 'file.txt'): 'workdir.notDir', '/': 'workdir.dangerous', '~': 'workdir.dangerous',
                 '/etc': 'workdir.dangerous', str(self.home / '.ssh'): 'workdir.dangerous',
                 str(self.home / 'Dev' / '..' / 'Dev'): 'workdir.invalid', 'a\nb': 'workdir.invalid',
                 str(self.home / 'hermes-projects' / 'test'): 'workdir.reserved',
                 str(self.home / 'hermes-projects'): 'workdir.reserved'}
        for path, code in cases.items():
            r = self.c.post('/workdir/check', json={'path': path})
            self.assertEqual((r.status_code, r.json().get('detail')), (422, code), path)
        r = self.c.post('/projects', json={'id': 'bad', 'name': 'Bad', 'workdir': '/'})
        self.assertEqual((r.status_code, r.json()['detail']), (422, 'workdir.dangerous'))
        self.assertFalse((self.home / 'hermes-projects' / 'projects' / 'bad').exists())

    def test_create_in_existing_folder_writes_nothing_there_and_pilot_is_untouched(self):
        r = self.c.post('/projects', json={'id': 'repo', 'name': 'Repo', 'workdir': str(self.repo)})
        self.assertEqual(r.status_code, 200, r.text)
        seed = self.json.loads(r.json()['files']['project.json']['text'])
        self.assertEqual(seed['workdir'], str(self.repo.resolve()))
        # project files live in the plugin's data folder, never in the chosen folder
        self.assertTrue((self.home / 'hermes-projects' / 'projects' / 'repo' / 'project.json').is_file())
        self.assertEqual(sorted(p.name for p in self.repo.iterdir()), self.before)
        # default creation keeps the managed folder (no workdir key)
        plain = self.json.loads(self.c.post('/projects', json={'id': 'plain', 'name': 'Plain'}).json()['files']['project.json']['text'])
        self.assertNotIn('workdir', plain)
        # the pilot can never get a working folder, and stays byte-identical
        cur = self.c.get('/projects/test/files/project.json').json()
        w = self.c.put('/projects/test/files/project.json', json={'text': '{"id":"test","workdir":"%s"}' % self.repo, 'expected_sha256': cur['sha256']})
        self.assertEqual((w.status_code, w.json()['detail']), (422, 'workdir.pilot'))
        self.assertEqual((self.home / 'hermes-projects' / 'test' / 'project.json').read_text(), self.pilot_text)

    def test_change_folder_through_project_json_is_validated(self):
        self.c.post('/projects', json={'id': 'p', 'name': 'P'})
        def put(doc):
            cur = self.c.get('/projects/p/files/project.json').json()
            return self.c.put('/projects/p/files/project.json', json={'text': self.json.dumps(doc), 'expected_sha256': cur['sha256']})
        self.assertEqual(put({'id': 'p', 'workdir': '/etc'}).json()['detail'], 'workdir.dangerous')
        self.assertEqual(put({'id': 'p', 'workdir': str(self.home / 'Dev' / 'My Repo') + '/'}).json()['detail'], 'workdir.notCanonical')
        self.assertEqual(put({'id': 'p', 'workdir': str(self.repo.resolve())}).status_code, 200)
        # unchanged value is kept even if the folder disappears later (no lock-out of other edits)
        moved = self.home / 'gone'
        self.repo.rename(moved)
        self.assertEqual(put({'id': 'p', 'workdir': str(self.repo.resolve()), 'goal': 'x'}).status_code, 200)
        # back to the managed folder
        self.assertEqual(put({'id': 'p', 'workdir': ''}).status_code, 200)


class ScheduledTasksViaHermesCron(unittest.TestCase):
    """Scheduled tasks drive `hermes cron` through a FAKE CLI in a temp HERMES_HOME: no real job is created."""

    def setUp(self):
        import json, os, sys
        from dashboard.plugin_api import CronBridge
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.hhome = root / 'hermes-home'
        (self.hhome / 'cron').mkdir(parents=True)
        # A job that belongs to the user, not to any project: must never be listed or touched.
        (self.hhome / 'cron' / 'jobs.json').write_text(json.dumps({'jobs': [
            {'id': 'mine01', 'name': 'Backup nightly', 'schedule': '0 3 * * *', 'prompt': 'backup', 'deliver': 'local'}]}))
        cli = root / 'bin' / 'hermes'
        cli.parent.mkdir()
        cli.write_text('#!/bin/sh\nexec ' + sys.executable + ' ' + str(Path(__file__).resolve().parent / 'fake_hermes.py') + ' "$@"\n')
        cli.chmod(0o755)
        env = dict(os.environ, HERMES_HOME=str(self.hhome), HERMES_CLI=str(cli))
        self.bridge = CronBridge(env=env)
        app = FastAPI()
        app.include_router(make_router(root / 'projects', bootstrap_from=root, cron=self.bridge))
        self.c = TestClient(app)
        self.root = root
        self.assertEqual(self.c.post('/projects', json={'id': 'demo', 'name': 'Demo'}).status_code, 200)
        pj = self.c.get('/projects/demo/files/project.json').json()
        data = json.loads(pj['text']); data['coordinator_bot'] = 'alice'
        self.c.put('/projects/demo/files/project.json', json={'text': json.dumps(data), 'expected_sha256': pj['sha256']})

    def tearDown(self):
        self.tmp.cleanup()

    def argv(self):
        import json
        return [json.loads(l) for l in (self.hhome / 'argv.log').read_text().splitlines()]

    def test_scheduled_task_runs_in_the_chosen_working_folder(self):
        with tempfile.TemporaryDirectory() as work:
            real = str(Path(work).resolve())
            self.assertEqual(self.c.post('/projects', json={'id': 'inrepo', 'name': 'In repo', 'workdir': real}).status_code, 200)
            self.assertEqual(self.c.post('/projects/inrepo/schedules', json={'name': 'T', 'schedule': '30m', 'prompt': 'x'}).status_code, 200)
            create = [a for a in self.argv() if a[:2] == ['cron', 'create'] and '--help' not in a][-1]
            self.assertIn('--workdir=' + real, create)

    def test_create_list_pause_resume_remove_only_project_jobs(self):
        import json
        out = self.c.get('/projects/demo/schedules').json()
        self.assertTrue(out['available'], out['reason'])
        self.assertEqual(out['deliver'], 'bot-chat:alice')       # coordinator bot read from project.json
        self.assertEqual(out['jobs'], [])                         # the user's own job is not listed
        r = self.c.post('/projects/demo/schedules', json={'name': 'Daily digest', 'schedule': '0 9 * * 1-5', 'prompt': '--summarize the repo'})
        self.assertEqual(r.status_code, 200, r.text)
        job = r.json()['job']
        self.assertEqual(job['name'], 'Daily digest'); self.assertEqual(job['schedule'], '0 9 * * 1-5')
        self.assertEqual(job['deliver'], 'bot-chat:alice'); self.assertFalse(job['paused'])
        create = [a for a in self.argv() if a[:2] == ['cron', 'create'] and '--help' not in a][0]
        self.assertIn('--name=[project:demo] Daily digest', create)
        self.assertIn('--deliver=bot-chat:alice', create)
        self.assertIn('--workdir=' + str(self.root / 'projects' / 'demo'), create)
        self.assertEqual(create[-3:], ['--', '0 9 * * 1-5', '--summarize the repo'])  # a prompt starting with -- stays a value
        # duplicate name refused, bad schedule refused by our guard and by the CLI
        self.assertEqual(self.c.post('/projects/demo/schedules', json={'name': 'Daily digest', 'schedule': '30m', 'prompt': 'x'}).status_code, 409)
        self.assertEqual(self.c.post('/projects/demo/schedules', json={'name': 'X', 'schedule': '-rf', 'prompt': 'x'}).status_code, 422)
        bad = self.c.post('/projects/demo/schedules', json={'name': 'X', 'schedule': 'bad', 'prompt': 'x'})
        self.assertEqual(bad.status_code, 422); self.assertIn('invalid schedule', bad.json()['detail'])
        jid = job['id']
        self.assertTrue(self.c.post(f'/projects/demo/schedules/{jid}/pause').json()['jobs'][0]['paused'])
        self.assertFalse(self.c.post(f'/projects/demo/schedules/{jid}/resume').json()['jobs'][0]['paused'])
        # another project's or the user's job cannot be touched
        self.assertEqual(self.c.post('/projects/demo/schedules/mine01/remove').status_code, 404)
        self.assertEqual(self.c.post('/projects/demo/schedules/mine01/explode').status_code, 422)
        self.assertEqual(self.c.post(f'/projects/demo/schedules/{jid}/remove').json()['jobs'], [])
        self.assertIn(['cron', 'remove', '--yes', jid], self.argv())
        left = json.loads((self.hhome / 'cron' / 'jobs.json').read_text())['jobs']
        self.assertEqual([j['id'] for j in left], ['mine01'])   # the user's job is intact

    def test_unavailable_is_reported_not_simulated(self):
        import os
        from dashboard.plugin_api import CronBridge
        app = FastAPI()
        off = CronBridge(env=dict(os.environ, HERMES_PROJECTS_CRON='0', HERMES_HOME=str(self.hhome)))
        app.include_router(make_router(self.root / 'projects', bootstrap_from=self.root, cron=off))
        c = TestClient(app)
        out = c.get('/projects/demo/schedules').json()
        self.assertFalse(out['available']); self.assertIn('HERMES_PROJECTS_CRON', out['reason'])
        r = c.post('/projects/demo/schedules', json={'name': 'X', 'schedule': '30m', 'prompt': 'x'})
        self.assertEqual(r.status_code, 501)
        missing = CronBridge(env={'HERMES_HOME': str(self.hhome), 'HERMES_CLI': '/nonexistent/hermes', 'PATH': ''})
        self.assertFalse(missing.capabilities()['available'])

    def test_profile_backend_uses_the_root_hermes_home(self):
        # Projects open from any Desktop profile: a profile backend (HERMES_HOME=<root>/profiles/<name>)
        # must read and write the root cron jobs, not the profile's own.
        prof = self.hhome / 'profiles' / 'bob'
        prof.mkdir(parents=True)
        seen = {}
        def runner(argv, **kw):
            seen['home'] = kw['env']['HERMES_HOME']
            import subprocess
            return subprocess.CompletedProcess(argv, 0, '', '')
        from dashboard.plugin_api import CronBridge
        b = CronBridge(env={'HERMES_HOME': str(prof), 'HERMES_CLI': '/bin/true'}, runner=runner)
        self.assertEqual(b.home(), self.hhome)
        self.assertEqual(b.jobs_file(), self.hhome / 'cron' / 'jobs.json')
        b._exec(['list'])
        self.assertEqual(seen['home'], str(self.hhome))
        self.assertEqual(CronBridge(env={'HERMES_HOME': str(self.hhome)}).home(), self.hhome)

    def test_help_parsing_handles_click_style_usage(self):
        from dashboard.plugin_api import _usage_positionals
        self.assertEqual(_usage_positionals('Usage: hermes cron create [OPTIONS] SCHEDULE PROMPT\n\nOptions:\n  --name TEXT', 'create'), ['schedule', 'prompt'])
        self.assertEqual(_usage_positionals('usage: hermes cron create [-h] [--name NAME] [--x [Y ...]] schedule prompt\n', 'create'), ['schedule', 'prompt'])


class BotInbox(unittest.TestCase):
    def setUp(self):
        import os
        self._env = os.environ.pop('HERMES_PROJECTS_INBOX_TOKEN', None)
        self.addCleanup(lambda: os.environ.pop('HERMES_PROJECTS_INBOX_TOKEN', None) if self._env is None
                        else os.environ.__setitem__('HERMES_PROJECTS_INBOX_TOKEN', self._env))

    def test_inbox_opt_in_token_queue_ack_and_cli_interop(self):
        import json, os, subprocess, sys
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = FastAPI()
            app.include_router(make_router(root / 'projects', bootstrap_from=root))
            c = TestClient(app)
            c.post('/projects', json={'id': 'recette', 'name': 'Recette CRM'})
            path = '/projects/recette/inbox'
            body = {'from': 'alice', 'text': 'Fix the CSV export.', 'chantier': 'csv-export'}
            hdr = {'X-Projects-Inbox-Token': 's3cret'}

            # Disabled until a token exists: honest 403 and /status says so.
            self.assertFalse(c.get('/status').json()['inbox_enabled'])
            self.assertEqual(c.post(path, json=body, headers=hdr).status_code, 403)
            self.assertFalse(c.get(path).json()['enabled'])

            # Enabled by the token FILE next to projects/ (no service restart needed).
            (root / 'inbox.token').write_text('s3cret\n')
            os.chmod(root / 'inbox.token', 0o600)
            self.assertTrue(c.get('/status').json()['inbox_enabled'])
            self.assertEqual(c.post(path, json=body).status_code, 401)
            self.assertEqual(c.post(path, json=body, headers={'X-Projects-Inbox-Token': 'nope'}).status_code, 401)
            self.assertEqual(c.post(path, json={**body, 'from': 'Bad Name'}, headers=hdr).status_code, 422)
            ok = c.post(path, json=body, headers=hdr)
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(ok.json()['pending'], 1)
            item = c.get(path).json()['items'][0]
            self.assertEqual((item['from'], item['text'], item['chantier']), ('alice', 'Fix the CSV export.', 'csv-export'))
            # Never served as a project file, project.json untouched.
            self.assertEqual(c.get('/projects/recette/files/inbox.json').status_code, 403)
            self.assertNotIn('inbox', c.get('/projects/recette/files/project.json').json()['text'])

            # The bots' CLI writes the same queue (same lock), resolving the project by its NAME.
            cli = Path(__file__).resolve().parent.parent / 'scripts' / 'project-inbox.py'
            env = {**os.environ, 'HERMES_PROJECTS_HOME': str(root), 'HOME': str(root)}
            run = lambda *a, stdin=None: subprocess.run([sys.executable, '-I', str(cli), *a], env=env, input=stdin,
                                                        capture_output=True, text=True)
            r = run('--project', 'recette crm', '--from', 'bob', 'Second task')
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn('2 pending', r.stdout)
            r = run('--project', 'recette', '--from', 'bob', '--chantier', 'csv-export', stdin='From stdin')
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn('recette\tRecette CRM\t3 pending', run('--list').stdout)
            self.assertEqual(run('--project', 'ghost', 'x').returncode, 2)
            items = c.get(path).json()['items']
            self.assertEqual([i['from'] for i in items], ['alice', 'bob', 'bob'])
            self.assertEqual(items[2]['text'], 'From stdin')

            # Ack removes delivered items only.
            self.assertEqual(c.post(path + '/ack', json={'ids': ['in-unknown']}).json(), {'acked': 0, 'pending': 3})
            self.assertEqual(c.post(path + '/ack', json={'ids': [items[0]['id'], items[1]['id']]}).json(), {'acked': 2, 'pending': 1})

            # Token removed → CLI refuses (exit 3), nothing queued.
            (root / 'inbox.token').unlink()
            self.assertEqual(run('--project', 'recette', '--from', 'bob', 'x').returncode, 3)
            self.assertEqual(c.get(path).json()['pending'], 1)
            # Bounds: too long text, unknown project.
            os.environ['HERMES_PROJECTS_INBOX_TOKEN'] = 's3cret'
            self.assertEqual(c.post(path, json={**body, 'text': 'x' * 9000}, headers=hdr).status_code, 422)
            self.assertEqual(c.post('/projects/ghost/inbox', json=body, headers=hdr).status_code, 404)

    def test_allowed_senders_per_project(self):
        """project.json inbox_allowed_from: empty = open (as before), else only those bots, over HTTP and
        through the local CLI; a malformed list refuses everyone and the API refuses to write one."""
        import json, os, subprocess, sys
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = FastAPI()
            app.include_router(make_router(root / 'projects', bootstrap_from=root))
            c = TestClient(app)
            c.post('/projects', json={'id': 'recette', 'name': 'Recette'})
            c.post('/projects', json={'id': 'autre', 'name': 'Autre'})
            (root / 'inbox.token').write_text('s3cret\n')
            os.chmod(root / 'inbox.token', 0o600)
            hdr = {'X-Projects-Inbox-Token': 's3cret'}
            post = lambda pid, sender, text: c.post('/projects/%s/inbox' % pid, json={'from': sender, 'text': text}, headers=hdr)
            self.assertEqual(post('recette', 'mallory', 'open by default').status_code, 200)

            def set_allowed(pid, value):
                cur = c.get('/projects/%s/files/project.json' % pid).json()
                doc = json.loads(cur['text'])
                doc['inbox_allowed_from'] = value
                return c.put('/projects/%s/files/project.json' % pid, json={'text': json.dumps(doc), 'expected_sha256': cur['sha256']})

            self.assertEqual(set_allowed('recette', ['alice', 'Bob']).status_code, 200)
            self.assertEqual(set_allowed('recette', ['Bad Name']).status_code, 422)
            self.assertEqual(set_allowed('recette', 'alice').status_code, 422)
            r = post('recette', 'mallory', 'refused')
            self.assertEqual(r.status_code, 403)
            self.assertIn('inbox.senderNotAllowed', r.json()['detail'])
            self.assertEqual(post('recette', 'alice', 'accepted').status_code, 200)
            self.assertEqual(post('recette', 'bob', 'accepted too').status_code, 200)
            self.assertEqual(post('autre', 'mallory', 'other project stays open').status_code, 200)
            self.assertEqual([i['from'] for i in c.get('/projects/recette/inbox').json()['items']], ['mallory', 'alice', 'bob'])

            cli = Path(__file__).resolve().parent.parent / 'scripts' / 'project-inbox.py'
            env = {**os.environ, 'HERMES_PROJECTS_HOME': str(root), 'HOME': str(root)}
            run = lambda *a: subprocess.run([sys.executable, '-I', str(cli), *a], env=env, capture_output=True, text=True)
            r = run('--project', 'recette', '--from', 'mallory', '--json', 'via the CLI')
            self.assertEqual(r.returncode, 5, r.stderr)
            self.assertEqual(json.loads(r.stdout.splitlines()[0])['code_name'], 'sender_not_allowed')
            self.assertEqual(run('--project', 'recette', '--from', 'alice', 'via the CLI').returncode, 0)

            # A list made malformed by hand refuses everyone (fails closed).
            pj = root / 'projects' / 'recette' / 'project.json'
            doc = json.loads(pj.read_text())
            doc['inbox_allowed_from'] = 'alice'
            pj.write_text(json.dumps(doc))
            self.assertEqual(post('recette', 'alice', 'malformed list').status_code, 403)
            # Empty list = open again.
            doc['inbox_allowed_from'] = []
            pj.write_text(json.dumps(doc))
            self.assertEqual(post('recette', 'mallory', 'open again').status_code, 200)


class ProjectLifecycle(unittest.TestCase):
    """Archive / restore / delete-to-trash. Fake `hermes cron` (tests/fake_hermes.py), throwaway dirs."""

    def setUp(self):
        import json, os, sys
        from dashboard.plugin_api import CronBridge
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.root = root
        self.hhome = root / 'hermes-home'
        (self.hhome / 'cron').mkdir(parents=True)
        (self.hhome / 'cron' / 'jobs.json').write_text(json.dumps({'jobs': [
            {'id': 'mine01', 'name': 'Backup nightly', 'schedule': '0 3 * * *', 'prompt': 'backup', 'deliver': 'local'},
            {'id': 'other1', 'name': '[project:other] Digest', 'schedule': '30m', 'prompt': 'x', 'deliver': 'local'}]}))
        cli = root / 'bin' / 'hermes'
        cli.parent.mkdir()
        cli.write_text('#!/bin/sh\nexec ' + sys.executable + ' ' + str(Path(__file__).resolve().parent / 'fake_hermes.py') + ' "$@"\n')
        cli.chmod(0o755)
        self.bridge = CronBridge(env=dict(os.environ, HERMES_HOME=str(self.hhome), HERMES_CLI=str(cli)))
        # Pilot (original project) with its coordinator session: must stay untouched.
        (root / 'test').mkdir()
        self.pilot = '{"id":"test","name":"Original project","main":{"session_id":"local-pilot0001","bot":"default"}}'
        (root / 'test' / 'project.json').write_text(self.pilot)
        (root / 'test' / 'CONTEXT.md').write_text('# pilot\n')
        # A working folder chosen by the person, with a git repository inside.
        self.worktmp = tempfile.TemporaryDirectory()      # outside the plugin data folder (refused there)
        self.work = Path(self.worktmp.name) / 'my-repo'
        (self.work / '.git').mkdir(parents=True)
        (self.work / '.git' / 'HEAD').write_text('ref: refs/heads/main\n')
        (self.work / 'README.md').write_text('mine')
        app = FastAPI()
        app.include_router(make_router(root / 'projects', keep_pilot=True, bootstrap_from=root, cron=self.bridge))
        self.c = TestClient(app)
        self.assertEqual(self.c.post('/projects', json={'id': 'demo', 'name': 'Demo CRM', 'workdir': str(self.work.resolve())}).status_code, 200)
        pj = self.c.get('/projects/demo/files/project.json').json()
        data = json.loads(pj['text'])
        data['main'] = {'session_id': 'stored-main', 'bot': 'default', 'status': 'idle'}
        data['threads'] = {'thread-aaaaaaaa': {'session_id': 'stored-t1', 'bot': 'alice', 'title': 'Export CSV', 'status': 'active'},
                           'thread-bbbbbbbb': {'session_id': 'stored-t2', 'bot': 'bob', 'title': 'Docs', 'status': 'idle'}}
        self.c.put('/projects/demo/files/project.json', json={'text': json.dumps(data), 'expected_sha256': pj['sha256']})
        self.assertEqual(self.c.post('/projects/demo/schedules', json={'name': 'Daily', 'schedule': '30m', 'prompt': 'x'}).status_code, 200)

    def tearDown(self):
        self.tmp.cleanup()
        self.worktmp.cleanup()

    def jobs(self):
        import json
        return {j['id']: j['name'] for j in json.loads((self.hhome / 'cron' / 'jobs.json').read_text())['jobs']}

    def test_pilot_can_be_neither_archived_nor_deleted(self):
        import json
        self.assertTrue(self.c.get('/status').json()['lifecycle'])
        self.assertEqual(self.c.post('/projects/test/archive', json={'archived': True}).json()['detail'], 'project.pilot')
        self.assertEqual(self.c.get('/projects/test/delete').status_code, 403)
        r = self.c.post('/projects/test/delete', json={'confirm_name': 'Original project', 'allow_running': True})
        self.assertEqual((r.status_code, r.json()['detail']), (403, 'project.pilot'))
        # Not through a raw project.json write either.
        pj = self.c.get('/projects/test/files/project.json').json()
        doc = json.loads(pj['text']); doc['archived'] = True
        self.assertEqual(self.c.put('/projects/test/files/project.json', json={'text': json.dumps(doc), 'expected_sha256': pj['sha256']}).status_code, 403)
        self.assertEqual((self.root / 'test' / 'project.json').read_text(), self.pilot)
        self.assertFalse((self.root / '.trash').exists())

    def test_archive_hides_and_restore_brings_back(self):
        rows = {p['id']: p for p in self.c.get('/projects').json()['projects']}
        self.assertFalse(rows['demo']['archived'])
        self.assertEqual(self.c.post('/projects/demo/archive', json={'archived': True}).json(), {'project': 'demo', 'archived': True})
        rows = {p['id']: p for p in self.c.get('/projects').json()['projects']}
        self.assertTrue(rows['demo']['archived']); self.assertNotIn('archived', rows['test'])
        self.assertTrue((self.root / 'projects' / 'demo' / 'CONTEXT.md').exists())   # nothing removed
        self.assertEqual(len([j for j in self.jobs().values() if j.startswith('[project:demo]')]), 1)
        self.c.post('/projects/demo/archive', json={'archived': False})
        rows = {p['id']: p for p in self.c.get('/projects').json()['projects']}
        self.assertFalse(rows['demo']['archived'])
        self.assertNotIn('archived', self.c.get('/projects/demo/files/project.json').json()['text'])

    def test_gallery_list_carries_a_read_only_card_summary(self):
        import json
        pj = self.c.get('/projects/demo/files/project.json').json()
        doc = json.loads(pj['text'])
        doc.update({'goal': 'Refaire le CRM', 'icon': '📦', 'repo_url': 'https://github.com/acme/crm', 'repo_branch': 'main',
                    'main': {'session_id': 's-main', 'updated_at': '2026-12-12T01:00:00Z'},
                    'threads': {'thread-a': {'status': 'active', 'updated_at': '2026-12-12T03:00:00Z', 'unread': True, 'title': 'x' * 50},
                                'thread-b': {'status': 'idle', 'review': 'awaiting_input', 'updated_at': '2026-12-11T03:00:00Z'}}})
        self.assertEqual(self.c.put('/projects/demo/files/project.json', json={'text': json.dumps(doc), 'expected_sha256': pj['sha256']}).status_code, 200)
        rows = {p['id']: p for p in self.c.get('/projects').json()['projects']}
        d = rows['demo']
        self.assertEqual((d['goal'], d['icon'], d['repo_url'], d['repo_branch']), ('Refaire le CRM', '📦', 'https://github.com/acme/crm', 'main'))
        self.assertEqual(d['updated_at'], '2026-12-12T03:00:00Z')
        self.assertEqual(sorted(d['threads'], key=lambda r: r['status']), [
            {'status': 'active', 'review': '', 'unread': True, 'archived': False}, {'status': 'idle', 'review': 'awaiting_input', 'unread': False, 'archived': False}])
        self.assertEqual(d['session'], 's-main')
        self.assertIs(d['paused'], False)
        pj = self.c.get('/projects/demo/files/project.json').json()
        self.assertEqual(d['harness'], '')   # no project default engine → no badge
        doc = json.loads(pj['text']); doc['paused'] = True; doc['defaults'] = {'harness': 'claude-code'}
        self.assertEqual(self.c.put('/projects/demo/files/project.json', json={'text': json.dumps(doc), 'expected_sha256': pj['sha256']}).status_code, 200)
        again = {p['id']: p for p in self.c.get('/projects').json()['projects']}['demo']
        self.assertIs(again['paused'], True)
        self.assertEqual(again['harness'], 'claude-code')
        self.assertIn('threads', rows['test'])   # the pilot gets a card summary too, read-only
        self.assertEqual((self.root / 'test' / 'project.json').read_text(), self.pilot)

    def test_delete_plan_then_delete_to_trash_keeps_workdir_sessions_and_other_jobs(self):
        plan = self.c.get('/projects/demo/delete').json()
        self.assertEqual(plan['name'], 'Demo CRM')
        self.assertEqual(plan['managed_dir'], str(self.root / 'projects' / 'demo'))
        self.assertEqual(plan['trash_dir'], str(self.root / '.trash'))
        self.assertIn('project.json', plan['files']); self.assertIn('CONTEXT.md', plan['files'])
        self.assertEqual([j['name'] for j in plan['jobs']], ['Daily'])
        self.assertEqual([s['session_id'] for s in plan['sessions']], ['stored-main', 'stored-t1', 'stored-t2'])
        self.assertEqual([s['title'] for s in plan['running']], ['Export CSV'])
        self.assertEqual(plan['workdir'], str(self.work.resolve()))
        # Wrong name → refused; running thread → refused unless acknowledged.
        r = self.c.post('/projects/demo/delete', json={'confirm_name': 'demo'})
        self.assertEqual((r.status_code, r.json()['detail']), (422, 'project.confirmName'))
        r = self.c.post('/projects/demo/delete', json={'confirm_name': 'Demo CRM'})
        self.assertEqual((r.status_code, r.json()['detail']), (409, 'project.running'))
        self.assertTrue((self.root / 'projects' / 'demo').is_dir())
        r = self.c.post('/projects/demo/delete', json={'confirm_name': 'Demo CRM', 'allow_running': True})
        self.assertEqual(r.status_code, 200, r.text)
        out = r.json()
        # Moved to the trash, not erased.
        self.assertFalse((self.root / 'projects' / 'demo').exists())
        trashed = Path(out['trashed_to'])
        self.assertEqual(trashed.parent, self.root / '.trash')
        self.assertTrue(trashed.name.startswith('demo-'))
        self.assertTrue((trashed / 'project.json').is_file() and (trashed / 'CONTEXT.md').is_file())
        # Only this project's scheduled task removed; the user's and another project's kept.
        self.assertEqual(out['removed_jobs'], ['Daily'])
        self.assertEqual(self.jobs(), {'mine01': 'Backup nightly', 'other1': '[project:other] Digest'})
        # Sessions are only reported as detached (nothing calls Hermes to delete them).
        self.assertEqual(out['sessions_detached'], ['stored-main', 'stored-t1', 'stored-t2'])
        # Working folder and its repository untouched.
        self.assertEqual(out['workdir_kept'], str(self.work.resolve()))
        self.assertEqual((self.work / 'README.md').read_text(), 'mine')
        self.assertTrue((self.work / '.git' / 'HEAD').is_file())
        # Gone from the gallery; pilot intact; a new project may reuse the id.
        self.assertEqual([p['id'] for p in self.c.get('/projects').json()['projects']], ['test'])
        self.assertEqual((self.root / 'test' / 'project.json').read_text(), self.pilot)
        self.assertEqual(self.c.get('/projects/demo/delete').status_code, 404)
        self.assertEqual(self.c.post('/projects', json={'id': 'demo', 'name': 'Demo CRM'}).status_code, 200)

    def test_delete_refused_when_cron_is_unreadable(self):
        (self.hhome / 'cron' / 'jobs.json').write_text('{not json')
        r = self.c.post('/projects/demo/delete', json={'confirm_name': 'Demo CRM', 'allow_running': True})
        self.assertEqual((r.status_code, r.json()['detail']), (503, 'project.cronUnreadable'))
        self.assertTrue((self.root / 'projects' / 'demo').is_dir())


class BotImages(unittest.TestCase):
    """GET /projects/<id>/media : images livrées par les bots (MEDIA:<chemin>), lecture bornée."""
    PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 24

    def _client(self, home, settings=None):
        import json
        from dashboard.plugin_api import CronBridge
        if settings is not None:
            (home / 'settings.json').write_text(json.dumps(settings))
        app = FastAPI()
        app.include_router(make_router(home / 'projects', bootstrap_from=home, home=home,
                                       cron=CronBridge(env={}, home=home / '.hermes')))
        c = TestClient(app)
        self.assertEqual(c.post('/projects', json={'id': 'proj', 'name': 'Proj'}).status_code, 200)
        return c

    def test_image_in_project_hermes_home_and_settings_roots_is_read_as_data_url(self):
        import base64
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            extra = home / 'shots'
            extra.mkdir()
            c = self._client(home, {'media_roots': [str(extra), 'relative/no', '/x/../y']})
            self.assertTrue(c.get('/status').json()['media'])
            self.assertEqual(c.get('/status').json()['settings']['media_roots'], [str(extra)])
            work = home / 'projects' / 'proj' / 'work'
            work.mkdir()
            (work / 'capture.png').write_bytes(self.PNG)
            (home / '.hermes' / 'cache').mkdir(parents=True)
            (home / '.hermes' / 'cache' / 'shot.png').write_bytes(self.PNG)
            (extra / 'graph.png').write_bytes(self.PNG)
            for p in (work / 'capture.png', home / '.hermes' / 'cache' / 'shot.png', extra / 'graph.png'):
                r = c.get('/projects/proj/media', params={'path': str(p)})
                self.assertEqual(r.status_code, 200, r.text)
                body = r.json()
                self.assertEqual(body['mime'], 'image/png')
                self.assertEqual(base64.b64decode(body['data_url'].split(',', 1)[1]), self.PNG)

    def test_refuses_outside_roots_non_images_disguised_files_symlinks_out_and_too_large(self):
        from dashboard import plugin_api
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            c = self._client(home)
            work = home / 'projects' / 'proj'
            outside = home / 'elsewhere'
            outside.mkdir()
            (outside / 'x.png').write_bytes(self.PNG)
            (work / 'notes.txt').write_text('secret')
            (work / 'fake.png').write_text('API_KEY=abc')
            (work / 'link.png').symlink_to(outside / 'x.png')
            cases = {
                str(outside / 'x.png'): (403, 'media.outside'),
                str(work / 'notes.txt'): (415, 'media.notImage'),
                str(work / 'fake.png'): (415, 'media.notImage'),
                str(work / 'link.png'): (403, 'media.outside'),
                str(work / 'missing.png'): (404, 'media.notFound'),
                'relative/a.png': (422, 'media.invalid'),
                str(work) + '/../elsewhere/x.png': (422, 'media.invalid'),
                '/etc/passwd': (415, 'media.notImage'),
            }
            for path, (code, detail) in cases.items():
                r = c.get('/projects/proj/media', params={'path': path})
                self.assertEqual((r.status_code, r.json()['detail']), (code, detail), path)
            big = work / 'big.png'
            big.write_bytes(self.PNG + b'\x00' * (plugin_api.MEDIA_LIMIT + 1))
            r = c.get('/projects/proj/media', params={'path': str(big)})
            self.assertEqual((r.status_code, r.json()['detail']), (413, 'media.tooLarge'))
            self.assertEqual(c.get('/projects/nope/media', params={'path': str(work / 'x.png')}).status_code, 404)


class HarnessDiagnostics(unittest.TestCase):
    """Harness contract seen from the backend: settings exposed without MCP definitions, status read
    from the supervisor's cache, a forced probe never runs a task."""

    def test_engine_chosen_at_creation(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            app = FastAPI()
            app.include_router(make_router(home / 'hermes-projects' / 'projects', bootstrap_from=home))
            c = TestClient(app)
            c.get('/status')
            (home / 'hermes-projects' / 'settings.json').write_text(json.dumps({'harnesses': {'enabled': ['claude-code'], 'default': 'hermes-native'}}))
            self.assertEqual(c.post('/projects', json={'id': 'a', 'name': 'A', 'engine': 'claude-code'}).status_code, 200)
            pj = json.loads((home / 'hermes-projects' / 'projects' / 'a' / 'project.json').read_text())
            self.assertEqual(pj['defaults']['harness'], 'claude-code')
            self.assertEqual(c.post('/projects', json={'id': 'b', 'name': 'B', 'engine': 'codex'}).status_code, 422, 'not enabled')
            self.assertEqual(c.post('/projects', json={'id': 'n', 'name': 'N', 'engine': 'hermes-native'}).status_code, 200)
            self.assertNotIn('defaults', json.loads((home / 'hermes-projects' / 'projects' / 'n' / 'project.json').read_text()))
            self.assertEqual(c.post('/projects', json={'id': 'd', 'name': 'D'}).status_code, 200)
            self.assertNotIn('defaults', json.loads((home / 'hermes-projects' / 'projects' / 'd' / 'project.json').read_text()), 'install default = native')

    def test_settings_status_and_probe(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            app = FastAPI()
            app.include_router(make_router(home / 'hermes-projects' / 'projects', bootstrap_from=home))
            c = TestClient(app)
            h = c.get('/status').json()['settings']['harnesses']
            self.assertEqual((h['enabled'], h['default']), (['hermes-native'], 'hermes-native'))
            (home / 'hermes-projects' / 'settings.json').write_text(json.dumps({'harnesses': {
                'enabled': ['future-engine'], 'default': 'future-engine', 'on_unavailable': 'next',
                'engines': {'claude-code': {'mcp_servers': {'docs': {'command': 'x', 'env': {'TOKEN': 'secret-value'}}}}}}}))
            h = c.get('/status').json()['settings']['harnesses']
            self.assertEqual(h['enabled'], ['hermes-native', 'future-engine'])
            self.assertEqual(h['engines']['claude-code']['mcp_servers'], ['docs'])
            self.assertNotIn('secret-value', json.dumps(c.get('/status').json()))
            self.assertEqual(c.get('/harnesses').json()['engines'], {})
            probed = c.post('/harnesses/probe').json()
            self.assertEqual(probed['engines']['future-engine']['error'], 'not_implemented')
            self.assertIn('hermes-native', probed['implemented'])
            self.assertTrue((home / 'hermes-projects' / 'harnesses.status.json').is_file())
            # « Re-detect » also reports the implemented engines that are not enabled yet
            for hid in [h for h in probed['implemented'] if h != 'hermes-native']:
                self.assertIn(hid, probed['engines'])
                self.assertIn('searched', probed['engines'][hid])
            # a typed path: only checked, never saved here
            r = c.post('/harnesses/check-binary', json={'harness': 'codex', 'path': 'relative/codex'})
            self.assertEqual(r.json(), {'ok': False, 'reason': 'not_absolute'})
            self.assertEqual(c.post('/harnesses/check-binary', json={'harness': 'hermes-native', 'path': '/bin/sh'}).status_code, 422)
            self.assertNotIn('binary', json.loads((home / 'hermes-projects' / 'settings.json').read_text())['harnesses']['engines'].get('codex', {}))


class SupervisorKick(unittest.TestCase):
    def test_run_state_shows_what_the_wrapper_already_knows(self):
        # The record says 'starting' until a supervisor pass reads the pid; the engine already runs (or
        # already ended): the run route reads the wrapper's own files, without writing the record.
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            app = FastAPI()
            app.include_router(make_router(home / 'hermes-projects' / 'projects', bootstrap_from=home))
            c = TestClient(app)
            self.assertEqual(c.post('/projects', json={'id': 'a', 'name': 'A'}).status_code, 200)
            runs = home / 'hermes-projects' / 'projects' / 'a' / 'runs'
            runs.mkdir(mode=0o700)
            rid = 'r-0123456789ab'
            rec = {'id': rid, 'state': 'starting', 'harness': 'claude-code', 'argv': ['claude'], 'on_exit': ['x']}
            (runs / (rid + '.json')).write_text(json.dumps(rec))
            self.assertEqual(c.get('/projects/a/runs/' + rid).json()['state'], 'starting')
            (runs / (rid + '.pid')).write_text('4242')
            out = c.get('/projects/a/runs/' + rid).json()
            self.assertEqual((out['state'], out['cancelable']), ('running', True))
            self.assertNotIn('on_exit', out)
            self.assertNotIn('argv', out)
            (runs / (rid + '.exit')).write_text('{"code": 0}')
            out = c.get('/projects/a/runs/' + rid).json()
            self.assertEqual((out['state'], out['cancelable']), ('finishing', False))
            self.assertEqual(json.loads((runs / (rid + '.json')).read_text())['state'], 'starting', 'never written back')

    def test_kick_starts_one_detached_pass_for_this_project_only(self):
        import dashboard.plugin_api as api
        calls = []

        class P:
            def wait(self):
                return 0
        orig = api._spawn
        api._spawn = lambda argv, env: (calls.append((argv, env)), P())[1]
        api._KICKS.clear()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                app = FastAPI()
                app.include_router(make_router(home / 'hermes-projects' / 'projects', bootstrap_from=home))
                c = TestClient(app)
                self.assertEqual(c.post('/projects', json={'id': 'a', 'name': 'A'}).status_code, 200)
                self.assertEqual(c.post('/projects/nope/supervisor/kick').status_code, 404)
                self.assertEqual(c.post('/projects/a/supervisor/kick').json(), {'started': True})
                self.assertEqual(c.post('/projects/a/supervisor/kick').json(), {'started': False, 'reason': 'recent'}, 'one pass at a time')
                (argv, env), = calls
                self.assertTrue(argv[1].endswith('project-retour.py'))
                self.assertEqual(argv[2:], ['--once-project', 'a', '--wait-lease', str(api.KICK_WAIT_LEASE)], 'a kick waits for a running pass instead of being dropped')
                self.assertEqual(env['HERMES_PROJECTS_HOME'], str(home / 'hermes-projects'))
        finally:
            api._spawn = orig
            api._KICKS.clear()
