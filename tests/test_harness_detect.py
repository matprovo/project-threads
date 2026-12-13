"""Finding installed CLIs outside the service PATH (~/.local/bin, nvm…), path typed by the person
(only `--version` is run), « Re-detect » probing engines not enabled yet. Synthetic home, fake CLIs."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('pt_harness', ROOT / 'scripts' / 'pt_harness.py')
H = sys.modules.get('pt_harness') or importlib.util.module_from_spec(spec)
if 'pt_harness' not in sys.modules:
    sys.modules['pt_harness'] = H
    spec.loader.exec_module(H)


def fake_cli(path: Path, version='2.5.1', log=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    body = '#!/bin/sh\n'
    if log:
        body += 'echo "$@" >> %s\n' % log
    body += 'case "$1" in --version) echo "%s (Fake)";; *) echo "unexpected $1" >&2; exit 3;; esac\n' % version
    path.write_text(body)
    path.chmod(0o755)
    return str(path)


class Find(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.env = {'HOME': str(self.home), 'PATH': '/nonexistent-service-path'}

    def test_found_in_local_bin_although_not_on_the_service_path(self):
        b = fake_cli(self.home / '.local' / 'bin' / 'claude')
        path, searched, reason = H.find_binary(('claude',), None, self.env)
        self.assertEqual((path, reason), (b, ''))
        self.assertTrue(searched[0].startswith('PATH'))

    def test_newest_nvm_node_wins_and_its_folder_goes_first_on_the_child_path(self):
        fake_cli(self.home / '.nvm' / 'versions' / 'node' / 'v18.19.0' / 'bin' / 'codex', '0.1.0')
        b = fake_cli(self.home / '.nvm' / 'versions' / 'node' / 'v22.11.0' / 'bin' / 'codex', '0.9.0')
        self.assertEqual(H.find_binary(('codex',), None, self.env)[0], b)
        env = H.with_binary_dir({'PATH': '/usr/bin'}, b)
        self.assertEqual(env['PATH'].split(os.pathsep)[0], os.path.dirname(b))

    def test_not_found_lists_where_it_looked(self):
        path, searched, reason = H.find_binary(('agy-test-absent',), None, self.env)
        self.assertIsNone(path)
        self.assertEqual(reason, 'not_found')
        self.assertIn(str(self.home / '.local' / 'bin'), searched)

    def test_configured_path_must_exist_and_be_executable(self):
        f = self.home / 'notexec'
        f.write_text('x')
        self.assertEqual(H.find_binary(('claude',), str(f), self.env)[2], 'configured_not_executable')
        self.assertEqual(H.find_binary(('claude',), str(self.home / 'nope'), self.env)[2], 'configured_missing')

    def test_adapter_reports_install_and_login_commands_when_missing(self):
        H._load_engines()
        d = H.adapter('claude-code', {}, {'HOME': str(self.home), 'PATH': ''}).detect()
        if d.get('installed'):
            self.skipTest('a real claude is installed in a system folder of this machine')
        self.assertFalse(d['installed'])
        self.assertIn('claude auth login', d['login'])
        self.assertTrue(any('npm install -g @anthropic-ai/claude-code' in c for c in d['install']))
        self.assertTrue(d['searched'])

    def test_adapter_detects_the_local_bin_cli(self):
        H._load_engines()
        b = fake_cli(self.home / '.local' / 'bin' / 'codex', '0.144.1')
        d = H.adapter('codex', {}, {'HOME': str(self.home), 'PATH': ''}).detect()
        self.assertEqual((d['installed'], d['binary'], d['version']), (True, b, '0.144.1'))


class CheckTypedPath(unittest.TestCase):
    def test_only_version_is_run(self):
        home = Path(tempfile.mkdtemp())
        log = home / 'calls.log'
        b = fake_cli(home / 'tools' / 'claude', '2.1.300', log)
        out = H.check_binary(b, {'HOME': str(home), 'PATH': ''})
        self.assertEqual((out['ok'], out['version']), (True, '2.1.300'))
        self.assertEqual(log.read_text().split(), ['--version'])

    def test_refusals(self):
        home = Path(tempfile.mkdtemp())
        self.assertEqual(H.check_binary('relative/claude')['reason'], 'not_absolute')
        self.assertEqual(H.check_binary('/tmp/../etc/passwd')['reason'], 'not_absolute')
        self.assertEqual(H.check_binary(str(home / 'nope'))['reason'], 'missing')
        f = home / 'plain'
        f.write_text('x')
        self.assertEqual(H.check_binary(str(f))['reason'], 'not_executable')
        bad = home / 'bad'
        bad.write_text('#!/bin/sh\necho hello\n')
        bad.chmod(0o755)
        self.assertEqual(H.check_binary(str(bad), {'HOME': str(home), 'PATH': ''})['reason'], 'no_version')


class Redetect(unittest.TestCase):
    def test_every_probes_engines_not_enabled_and_keeps_them_in_the_cache(self):
        home = Path(tempfile.mkdtemp())
        root = Path(tempfile.mkdtemp())
        fake_cli(home / '.local' / 'bin' / 'codex', '0.144.1')
        env = {'HOME': str(home), 'PATH': ''}
        H._load_engines()
        H.availability({}, root, env=env, force=True, every=True)
        pub = H.public_status(root)
        self.assertTrue(pub['engines']['codex']['installed'])
        self.assertEqual(pub['engines']['codex']['binary'], str(home / '.local' / 'bin' / 'codex'))
        # a later pass on the enabled engines only does not drop what « Re-detect » found
        H.availability({}, root, env=env, force=True)
        self.assertIn('codex', H.public_status(root)['engines'])


if __name__ == '__main__':
    unittest.main()
