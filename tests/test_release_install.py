"""Release assets -> real updater -> isolated install, with no network or service access."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent

# Both downloader entry points are replaced, including auth and /status.
DOWNLOADER = r'''#!/usr/bin/env python3
import json, os, pathlib, shutil, sys
args = sys.argv[1:]
assets = pathlib.Path(os.environ['FAKE_ASSETS'])
files = sorted(assets.iterdir())
if pathlib.Path(sys.argv[0]).name == 'gh':
    if args[:2] == ['auth', 'status']:
        sys.exit(0 if os.environ['FAKE_GH'] == '1' else 1)
    if args[:2] == ['auth', 'token']:
        print('fake-token')
    elif args[:2] == ['release', 'view']:
        print('v99.0.0')
    elif args[:2] == ['release', 'download']:
        dest = pathlib.Path(args[args.index('-D') + 1])
        for i, arg in enumerate(args):
            if arg == '-p':
                name = args[i + 1]
                if not (assets / name).is_file():
                    print('Missing asset: ' + name, file=sys.stderr)
                    sys.exit(1)
                shutil.copyfile(assets / name, dest / name)
    else:
        sys.exit(2)
else:
    url = args[-1]
    if url.endswith('/status'):
        print('{"version":"0.0.1"}')
    elif url.endswith('/releases/latest'):
        print(json.dumps({'tag_name': 'v99.0.0', 'assets': [
            {'id': i, 'name': p.name} for i, p in enumerate(files)]}))
    elif '/releases/assets/' in url and '-o' in args:
        shutil.copyfile(files[int(url.rsplit('/', 1)[1])], args[args.index('-o') + 1])
    else:
        sys.exit(2)
'''


class ReleaseInstallTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.assets = self.root / 'assets'
        self.assets.mkdir()
        # Assemble exactly the files passed to `gh release create` in the workflow.
        workflow = (ROOT / '.github/workflows/release.yml').read_text()
        upload = workflow.split('gh release create "$TAG"', 1)[1].split('--target', 1)[0]
        for name in re.findall(r'^\s+([^\s]+)\s+\\$', upload, re.M):
            src = ROOT / name
            dst = self.assets / Path(name).name
            if name == 'pt-runner.tar.gz' and not src.exists():
                subprocess.run(['tar', '-czf', str(dst), '--exclude=node_modules', '--exclude=test', 'runner'],
                               cwd=ROOT, check=True)
            else:
                shutil.copyfile(src, dst)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        for name in ('gh', 'curl'):
            path = self.bin / name
            path.write_text(DOWNLOADER)
            path.chmod(0o755)
        self.home = self.root / 'home'
        self.plugin = self.home / '.hermes/plugins/hermes-projects'
        self.desktop = self.home / '.hermes/desktop-plugins/hermes-projects'
        self.cron = self.home / '.hermes/scripts/project-retour.py'
        self.cron.parent.mkdir(parents=True)
        self.cron.write_text('old cron copy\n')
        for path in (self.plugin, self.desktop):
            path.mkdir(parents=True)
            (path / 'plugin.yaml').write_text('version: 0.0.1\n')
            (path / 'preserved').write_text('existing installation\n')
        self.env = dict(os.environ, HOME=str(self.home), HERMES_HOME=str(self.home / '.hermes'),
                        HERMES_PROJECTS_HOME=str(self.home / 'hermes-projects'),
                        PLUGIN_DIR=str(self.plugin), DESKTOP_PLUGIN_DIR=str(self.desktop),
                        HERMES_PLUGIN_BACKUP_DIR=str(self.root / 'backups'),
                        TMPDIR=str(self.root), FAKE_ASSETS=str(self.assets), FAKE_GH='0',
                        PATH=str(self.bin) + os.pathsep + os.environ['PATH'],
                        GH_TOKEN='', GITHUB_TOKEN='', HERMES_AUTH='',
                        HERMES_STATUS_URL='https://offline.invalid/status',
                        PYTHONPATH='', HERMES_PROJECTS_RETOUR_DELEGATED='')

    def update(self):
        return subprocess.run(['bash', str(ROOT / 'scripts/update.sh')], env=self.env,
                              cwd=self.root, text=True, capture_output=True, timeout=30)

    def snapshot(self):
        return {str(p.relative_to(self.home)): p.read_bytes()
                for p in self.home.rglob('*') if p.is_file()}

    def test_release_contains_integration_and_checks_it_before_publication(self):
        self.assertTrue((self.assets / 'pt_integration.py').is_file())
        workflow = (ROOT / '.github/workflows/release.yml').read_text()
        check = re.search(r'for f in (.+?); do', workflow).group(1).split()
        self.assertIn('scripts/pt_integration.py', check)

    def test_updated_package_starts_and_legacy_remains_off_full(self):
        for gh in ('0', '1'):
            with self.subTest(downloader='gh' if gh == '1' else 'curl'):
                self.env['FAKE_GH'] = gh
                result = self.update()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                # Both the installed script and the existing scheduled copy must start.
                for script in (self.plugin / 'scripts/project-retour.py', self.cron):
                    result = subprocess.run([sys.executable, str(script), '--help'], env=self.env,
                                            cwd=self.root, capture_output=True, text=True, timeout=15)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual((self.plugin / 'scripts/pt_integration.py').read_bytes(),
                                 (ROOT / 'scripts/pt_integration.py').read_bytes())
                code = '''import importlib.util, sys
s = importlib.util.spec_from_file_location('installed_api', sys.argv[1])
a = importlib.util.module_from_spec(s)
s.loader.exec_module(a)
p = {'id': 'legacy', 'threads': []}
assert a.project_settings(p) == {'kanban_integration': 'off', 'bot_mode': 'full'}
def forbidden():
    raise AssertionError('legacy must not open Kanban')
a.I._module = forbidden
r = {'status': 'active'}
assert a.I.before_start('legacy', '.', p, 'thread', r)
assert a.I.observe('legacy', '.', p, 'thread', r) is None
assert r == {'status': 'active'}
assert p == {'id': 'legacy', 'threads': []}
'''
                result = subprocess.run([sys.executable, '-c', code,
                                         str(self.plugin / 'dashboard/plugin_api.py')], env=self.env,
                                        cwd=self.root, capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_missing_or_empty_required_asset_leaves_installation_untouched(self):
        for gh in ('0', '1'):
            for empty in (False, True):
                with self.subTest(gh=gh, empty=empty):
                    self.env['FAKE_GH'] = gh
                    asset = self.assets / 'pt_integration.py'
                    if empty:
                        asset.write_text('')
                    else:
                        asset.unlink(missing_ok=True)
                    before = self.snapshot()
                    result = self.update()
                    self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn('pt_integration.py', result.stdout + result.stderr)
                    self.assertEqual(self.snapshot(), before)
                    self.assertFalse((self.root / 'backups').exists())

    def test_installer_aborts_before_activation_when_required_asset_is_missing(self):
        (self.assets / 'pt_integration.py').unlink(missing_ok=True)
        calls = self.root / 'service-calls'
        service = self.bin / 'systemctl'
        service.write_text('#!/bin/sh\nprintf called > "' + str(calls) + '"\nexit 93\n')
        service.chmod(0o755)
        self.env.update(UPDATE_SH=str(ROOT / 'scripts/update.sh'), SYSTEMCTL=str(service))
        before = self.snapshot()
        result = subprocess.run(['bash', str(ROOT / 'scripts/install-and-restart.sh'), '--yes'],
                                env=self.env, cwd=self.root, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('pt_integration.py', result.stdout + result.stderr)
        self.assertFalse(calls.exists(), 'An incomplete release must never reach activation')
        self.assertEqual(self.snapshot(), before)
