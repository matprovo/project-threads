"""Claude Code engine (scripts/pt_harness_claude.py) against a fake `claude` CLI: detection, official
sign-in status (subscription vs API billing), folder guard flags, permission mapping, run lifecycle,
errors and quotas. Never the real tool, never the network."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if 'pt_harness' not in sys.modules:
    spec = importlib.util.spec_from_file_location('pt_harness', ROOT / 'scripts' / 'pt_harness.py')
    mod = importlib.util.module_from_spec(spec)
    sys.modules['pt_harness'] = mod
    spec.loader.exec_module(mod)
H = sys.modules['pt_harness']
H._load_engines()
FAKE = str(Path(__file__).parent / 'fake_claude.py')


class ClaudeBase(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.pdir = self.home / 'projects' / 'demo-a'
        self.pdir.mkdir(parents=True)
        self.work = self.home / 'work'
        self.work.mkdir()
        self.cfg({})

    def cfg(self, d):
        (self.home / 'fake-claude.json').write_text(json.dumps(d))

    def ad(self, **opts):
        conf = {'harnesses': {'enabled': ['claude-code'], 'engines': {'claude-code': {'binary': FAKE, **opts}}}}
        env = {'PATH': os.environ.get('PATH', ''), 'HOME': str(self.home), 'ANTHROPIC_API_KEY': 'sk-ant-should-not-pass',
               'CLAUDE_CODE_OAUTH_TOKEN': 'tok', 'HERMES_SECRET': 'x'}
        return H.adapter('claude-code', conf, env)

    def argv_log(self):
        return [json.loads(l) for l in (self.home / 'claude-argv.log').read_text().splitlines()]


class Detection(ClaudeBase):
    def test_detect_auth_and_capabilities(self):
        st = self.ad().status()
        self.assertEqual(st['detect']['version'], '2.1.330')
        self.assertEqual((st['auth']['state'], st['auth']['method']), ('ok', 'claude.ai'))
        caps = st['manifest']['capabilities']
        for k in ('run.headless', 'session.preassign_id', 'session.resume', 'guard.project_config', 'approvals.denials_reported'):
            self.assertIs(caps[k], True, k)
        self.assertEqual(caps['turn.cancel'], 'graceful')
        self.assertIs(caps['approvals.delegated'], False)      # run level: approvals are a policy fixed before the run
        self.assertIs(caps['models.list'], False)
        self.assertIs(caps['model.local'], False)
        self.assertEqual(caps['permission.levels'], list(H.PERMISSION_LEVELS))

    def test_logged_out_and_expired(self):
        self.cfg({'auth': {'loggedIn': False, 'authMethod': 'none'}, 'auth_code': 1})
        a = self.ad().auth_status()
        self.assertEqual(a['state'], 'missing')
        self.assertIn('claude auth login', a['detail'])
        self.cfg({'auth': {'authMethod': 'claude.ai', 'loginExpiresAt': '2020-01-01T00:00:00Z'}})
        self.assertEqual(self.ad().auth_status()['state'], 'expired')

    def test_subscription_mode_refuses_api_billing(self):
        self.cfg({'auth': {'authMethod': 'api_key'}})
        a = self.ad().auth_status()
        self.assertEqual((a['state'], a['reason']), ('blocked', 'not_subscription'))
        self.assertEqual(self.ad(auth_mode='api').auth_status()['state'], 'ok')

    def test_status_command_gets_no_api_key_in_subscription_mode(self):
        self.ad().auth_status()
        env = self.argv_log()[-1]['env']
        for k in ('ANTHROPIC_API_KEY', 'CLAUDE_CODE_OAUTH_TOKEN', 'HERMES_SECRET'):
            self.assertNotIn(k, env)

    def test_old_cli_without_guard_flags_cannot_run(self):
        self.cfg({'help_without': ['--setting-sources']})
        caps = self.ad().status()['manifest']['capabilities']
        self.assertIs(caps['run.headless'], False)
        self.assertIn('setting-sources', caps['unsupported'])
        self.cfg({'version': '1.0.9'})
        self.assertIs(self.ad().status()['manifest']['capabilities']['run.headless'], False)

    def test_missing_binary(self):
        conf = {'harnesses': {'engines': {'claude-code': {}}}}
        with patch.object(H, 'search_dirs', return_value=[str(self.home)]):
            st = H.adapter('claude-code', conf, {'PATH': str(self.home)}).status()
        self.assertFalse(st['detect']['installed'])
        self.assertEqual(st['detect']['reason'], 'not_found')
        self.assertEqual(st['auth']['state'], 'unknown')


class Command(ClaudeBase):
    def test_subscription_command_guards_the_folder(self):
        ad = self.ad(model='sonnet', max_turns=20)
        argv = ad.command(ad.probe(), session_id='0' * 8 + '-0000-4000-8000-' + '0' * 12, resume=False, permission='workspace-write')
        s = ' '.join(argv)
        self.assertIn('-p --output-format stream-json --verbose', s)
        self.assertIn('--session-id', argv)
        self.assertNotIn('--bare', argv)                          # --bare would ignore the claude.ai login
        self.assertEqual(argv[argv.index('--setting-sources') + 1], 'user')
        self.assertIn('--strict-mcp-config', argv)
        self.assertEqual(json.loads(argv[argv.index('--mcp-config') + 1]), {'mcpServers': {}})
        self.assertEqual(argv[argv.index('--permission-mode') + 1], 'acceptEdits')
        self.assertEqual(argv[argv.index('--permission-prompts') + 1], 'none')
        self.assertEqual(argv[argv.index('--model') + 1], 'sonnet')
        self.assertNotIn('bypassPermissions', s)
        self.assertNotIn('dangerously', s)

    def test_permission_mapping_and_api_mode(self):
        ad = self.ad(auth_mode='api')
        sid = '11111111-2222-4333-8444-555555555555'
        m = ad.probe()
        self.assertEqual(ad.command(m, session_id=sid, resume=False, permission='read-only')[ad.command(m, session_id=sid, resume=False, permission='read-only').index('--permission-mode') + 1], 'plan')
        argv = ad.command(m, session_id=sid, resume=True, permission='full')
        self.assertIn('--bare', argv)
        self.assertEqual(argv[argv.index('--resume') + 1], sid)
        self.assertNotIn('--session-id', argv)
        self.assertEqual(argv[argv.index('--permission-mode') + 1], 'auto')

    def test_local_git_rules_by_project_never_push(self):
        ad = self.ad()
        m, sid = ad.probe(), '11111111-2222-4333-8444-555555555555'
        def rules(argv, flag):
            if flag not in argv:
                return []
            out = []
            for a in argv[argv.index(flag) + 1:]:
                if a.startswith('--'):
                    break
                out.append(a)
            return out
        ww = ad.command(m, session_id=sid, resume=False, permission='workspace-write', git='local')
        self.assertIn('Bash(git commit *)', rules(ww, '--allowedTools'))
        self.assertIn('Bash(git switch *)', rules(ww, '--allowedTools'))
        self.assertFalse([r for r in rules(ww, '--allowedTools') if 'push' in r or 'remote' in r])
        self.assertIn('Bash(git push *)', rules(ww, '--disallowedTools'))
        self.assertEqual(ww[ww.index('--permission-mode') + 1], 'acceptEdits')
        self.assertNotIn('bypassPermissions', ' '.join(ww))
        # read-only project, or git off for the project: no git rule pre-approved (only the harmless
        # utilities), push still refused
        ro = ad.command(m, session_id=sid, resume=False, permission='read-only', git='local')
        self.assertFalse([r for r in rules(ro, '--allowedTools') if 'git' in r])
        off = ad.command(m, session_id=sid, resume=False, permission='workspace-write', git='none')
        self.assertFalse([r for r in rules(off, '--allowedTools') if 'git' in r])
        self.assertEqual(ww.count('--allowedTools'), 1, 'one allow list')
        self.assertIn('Bash(git push *)', rules(off, '--disallowedTools'))
        self.assertEqual(H.project_git({}), 'local')
        self.assertEqual(H.project_git({'security': {'git': 'none'}}), 'none')

    def test_harmless_utilities_pre_approved_at_every_level(self):
        """GX10 recette 0.9.5: in « write in the folder » mode, `date` was refused (no one answers a prompt
        in a background run) and the thread called itself blocked. The harmless utilities go by rule."""
        import fnmatch
        ad = self.ad()
        m, sid = ad.probe(), '11111111-2222-4333-8444-555555555555'

        def rules(argv, flag):
            out = []
            for a in argv[argv.index(flag) + 1:] if flag in argv else []:
                if a.startswith('--'):
                    break
                out.append(a)
            return out

        def hit(rule, cmd):   # Claude Code rule shape: * = any text; « X * » also matches the bare X
            inner = rule[len('Bash('):-1]
            return fnmatch.fnmatchcase(cmd, inner) or (inner.endswith(' *') and cmd == inner[:-2])

        for perm in ('read-only', 'workspace-write', 'full'):
            argv = ad.command(m, session_id=sid, resume=False, permission=perm, git='local')
            allow, deny = rules(argv, '--allowedTools'), rules(argv, '--disallowedTools')
            self.assertNotIn('bypassPermissions', ' '.join(argv))

            def ok(cmd):
                return any(hit(r, cmd) for r in allow) and not any(hit(r, cmd) for r in deny)
            for cmd in ('date', 'date +%Y-%m-%d', 'date -u +%H:%M:%S', 'date -Iseconds', 'uname -a', 'whoami', 'hostname', 'sleep 2'):
                self.assertTrue(ok(cmd), '%s should run without a prompt at %s' % (cmd, perm))
            for cmd in ('date -f /etc/shadow', 'date +%s --file=x', 'date -r secret.txt', 'date -s 2020-01-01', 'date --set=x',
                        'env', 'printenv', 'sort -o out in', 'jq . ~/.codex/auth.json', 'xargs rm', 'curl x', 'hostname evil',
                        'python3 -c 1', 'rm -rf /'):
                self.assertFalse(ok(cmd), '%s must not be pre-approved at %s' % (cmd, perm))
        self.assertFalse([r for r in H.SAFE_SHELL_RULES if r.startswith('Bash(git')])

    def test_denials_become_a_blocked_status_with_the_setting(self):
        run = {'state': 'completed', 'result': {'result': 'Analyse faite.'}, 'denials': 2, 'permission': 'workspace-write',
               'git': 'local', 'denied_tools': ['Bash(git push origin x)']}
        t = H.result_text(run, 'fr')
        self.assertIn('```hermes-status', t)
        self.assertIn('"state": "blocked"', t)
        self.assertIn('push/PR/fusion', t)
        run2 = {**run, 'git': 'none', 'denied_tools': ['Bash(git commit -m x)']}
        self.assertIn('Git local', H.result_text(run2, 'fr'))
        declared = {**run, 'result': {'result': 'x\n```hermes-status\n{"state":"waiting","note":"q"}\n```'}}
        self.assertEqual(H.result_text(declared, 'fr').count('```hermes-status'), 1, 'the thread\'s own status wins')

    def test_refuses_bad_session_id(self):
        ad = self.ad()
        with self.assertRaises(H.HarnessError):
            ad.command(ad.probe(), session_id='x; rm -rf /', resume=True, permission='read-only')


class Runs(ClaudeBase):
    def run_once(self, scenario, **kw):
        self.cfg({'scenario': scenario})
        ad = self.ad()
        m = ad.probe()
        run = H.start(self.pdir, ad, m, thread='thread-abcdef012345', bot='alpha', prompt='Corrige l’export CSV',
                      cwd=str(self.work), permission='workspace-write', **kw)
        t0 = time.time()
        while time.time() - t0 < 15:
            r = H.poll(self.pdir, run['id'], ad)
            if r['state'] in H.TERMINAL:
                return run, r
            time.sleep(0.1)
        return run, H.poll(self.pdir, run['id'], ad)

    def test_refused_push_is_reported_blocked_with_the_command(self):
        run, end = self.run_once('git_denied', git='local')
        self.assertEqual(end['state'], 'completed')
        self.assertIn('--allowedTools', run['argv'])
        t = H.result_text(H.load_run(self.pdir, run['id']), 'fr')
        self.assertIn('Bash(git push origin fix/x)', t)
        self.assertIn('"state": "blocked"', t)
        self.assertIn('push/PR/fusion', t)

    def test_completed_with_same_session_and_denials(self):
        run, end = self.run_once('ok')
        self.assertEqual(end['state'], 'completed')
        self.assertEqual(end['session_id'], run['session_id'])
        self.assertEqual(end['model'], 'claude-test')
        self.assertEqual(end['denials'], 1)
        self.assertIn('Export corrigé', H.result_text(end))
        self.assertIn('refusée', H.result_text(end, 'fr'))
        last = self.argv_log()[-1]
        self.assertEqual(last['cwd'], str(self.work))
        self.assertNotIn('ANTHROPIC_API_KEY', last['env'])
        # follow-up resumes the SAME session
        run2, end2 = self.run_once('ok', session_id=end['session_id'])
        self.assertEqual(end2['session_id'], end['session_id'])
        self.assertIn('--resume', self.argv_log()[-1]['argv'])

    def test_usage_limit_is_blocked_quota(self):
        _, end = self.run_once('limit')
        self.assertEqual((end['state'], end['error']['category']), ('blocked_quota', 'quota'))

    def test_auth_failure_is_blocked_auth(self):
        _, end = self.run_once('auth')
        self.assertEqual((end['state'], end['error']['category']), ('blocked_auth', 'auth'))

    def test_max_turns_and_crash(self):
        _, end = self.run_once('max_turns')
        self.assertEqual((end['state'], end['error']['category']), ('failed', 'max_turns'))
        _, end = self.run_once('crash')
        self.assertEqual((end['state'], end['error']['category'], end['exit_code']), ('failed', 'harness_crash', 7))
        self.assertIn('boom', end['stderr_tail'])

    def test_cancel_is_graceful(self):
        self.cfg({'scenario': 'slow'})
        ad = self.ad()
        run = H.start(self.pdir, ad, ad.probe(), thread='thread-abcdef012345', bot='alpha', prompt='x', cwd=str(self.work), permission='read-only')
        t0 = time.time()
        while time.time() - t0 < 10 and H.poll(self.pdir, run['id'], ad)['state'] != 'running':
            time.sleep(0.1)
        time.sleep(0.5)
        self.assertEqual(H.cancel(self.pdir, run['id']), 'requested')
        t0 = time.time()
        while time.time() - t0 < 10:
            end = H.poll(self.pdir, run['id'], ad)
            if end['state'] in H.TERMINAL:
                break
            time.sleep(0.1)
        self.assertEqual(end['state'], 'canceled')


if __name__ == '__main__':
    unittest.main()
