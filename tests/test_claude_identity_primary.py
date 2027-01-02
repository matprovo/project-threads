"""Single-login bridge (runner/lib/claude_identity.py primary()) against a fake provider 0.5.5.

Bug 2026-12-19: provider 0.5.5 always declares login_dir_env_var ("can add pooled accounts"),
and primary() refused on that alone, so Claude Code was blocked for every bot of the host even
though `claude auth status` was signed in. One host sign-in must serve every bot; real pooled
rows, a forced login folder, API billing or a changed environment still block."""
import hashlib
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / 'runner' / 'lib' / 'claude_identity.py'
EMAIL = 'someone@example.invalid'


def load():
    spec = importlib.util.spec_from_file_location('pt_claude_identity_test', SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Primary(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.binary = str(self.tmp / 'claude')
        self.rows = []
        self.auth = {'email': EMAIL, 'authMethod': 'claude.ai', 'subscriptionType': 'max'}
        self.verdict = (True, 'max', False)
        self.change_env = False
        test = self

        setup = types.ModuleType('fake_directsdk_setup')
        setup.apply_config_dir = lambda env: env
        def apply_login(env):
            if test.change_env:
                env['CLAUDE_CONFIG_DIR'] = '/elsewhere'
            return env
        setup.apply_login = apply_login
        setup.read_auth_status = lambda cmd, env, timeout: dict(test.auth)
        setup.subscription_verdict = lambda auth: test.verdict
        provider_mod = types.ModuleType('fake_directsdk_provider')
        provider_mod._directsdk_setup = setup
        sys.modules['fake_directsdk_provider'] = provider_mod

        class Profile:
            name = 'claude-subscription-directsdk-experimental'
            login_dir_env_var = 'CLAUDE_CONFIG_DIR'      # what provider 0.5.5 declares, always
            def setup_status(self, command, env, timeout):
                return {'logged_in': True}
        Profile.__module__ = 'fake_directsdk_provider'
        self.profile = Profile()

        ext = types.ModuleType('hermes_cli.auth_external_process')
        ext.external_process_command_and_path = lambda prof: ([self.binary], self.binary)
        oauth = types.ModuleType('hermes_cli.web_routers.oauth_cli_login')
        oauth.account_rows = lambda pid: list(test.rows)
        self.modules = {'hermes_cli': types.ModuleType('hermes_cli'),
                        'hermes_cli.web_routers': types.ModuleType('hermes_cli.web_routers'),
                        'hermes_cli.auth_external_process': ext,
                        'hermes_cli.web_routers.oauth_cli_login': oauth}
        self.mod = load()

    def tearDown(self):
        sys.modules.pop('fake_directsdk_provider', None)

    def run_primary(self, env=None):
        home = self.tmp / '.hermes'
        home.mkdir(exist_ok=True)
        base = {'HOME': str(self.tmp), 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}
        with patch.dict(sys.modules, self.modules), patch.dict(os.environ, {**base, **(env or {})}, clear=True):
            return self.mod.primary(self.profile, home, 'default')

    def test_provider_055_single_login_serves_the_host(self):
        row = self.run_primary()
        self.assertEqual((row['id'], row['profile'], row['primary'], row['binary']), ('primary', 'default', True, self.binary))
        self.assertEqual(row['subject'], hashlib.sha256(EMAIL.encode()).hexdigest())
        self.assertRegex(row['binding'], '^[0-9a-f]{64}$')
        self.assertNotIn(EMAIL, repr(row))
        self.assertNotIn('directory', row)
        # Same host login -> same binding on every call (any bot, same fingerprint).
        self.assertEqual(self.run_primary()['binding'], row['binding'])

    def test_real_pool_rows_still_block(self):
        self.rows = [{'id': 'acct-1', 'state': 'active'}]
        self.assertEqual(self.run_primary(), {'error': 'claude_account.unavailable'})

    def test_forced_login_folder_still_blocks(self):
        self.assertEqual(self.run_primary({'CLAUDE_CONFIG_DIR': '/tmp/other'}), {'error': 'claude_account.unavailable'})

    def test_environment_change_api_billing_and_other_owner_still_block(self):
        self.change_env = True
        self.assertEqual(self.run_primary(), {'error': 'claude_account.unavailable'})
        self.change_env = False
        self.verdict = (True, 'max', True)              # metered = API billing
        self.assertEqual(self.run_primary(), {'error': 'claude_account.unavailable'})
        self.verdict = (True, 'max', False)
        self.auth['authMethod'] = 'api_key'
        self.assertEqual(self.run_primary(), {'error': 'claude_account.unavailable'})
        self.auth['authMethod'] = 'claude.ai'
        with patch.dict(sys.modules, self.modules), patch.dict(os.environ, {'HOME': str(self.tmp)}, clear=True):
            self.assertEqual(self.mod.primary(self.profile, self.tmp / '.hermes', 'julien'), {'error': 'claude_account.unavailable'})


if __name__ == '__main__':
    unittest.main()
