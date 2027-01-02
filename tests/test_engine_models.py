"""Model and reasoning level of a project's engine: read from each CLI's own catalog (never a list in the
plugin), passed with each engine's official flag, fixed per thread at its creation, independent of the
coordinator's Hermes model. Synthetic CLIs and data only."""
import json
from pathlib import Path
import sys
import time
import unittest

import importlib.util

ROOT = Path(__file__).resolve().parent.parent
if 'pt_harness' not in sys.modules:          # same loading as the other harness tests (one module instance)
    _spec = importlib.util.spec_from_file_location('pt_harness', ROOT / 'scripts' / 'pt_harness.py')
    _mod = importlib.util.module_from_spec(_spec)
    sys.modules['pt_harness'] = _mod
    _spec.loader.exec_module(_mod)
H = sys.modules['pt_harness']
H._load_engines()
C, X, A = sys.modules['pt_harness_claude'], sys.modules['pt_harness_codex'], sys.modules['pt_harness_antigravity']
import test_supervisor_external as TE  # noqa: E402

FAKE = Path(__file__).resolve().parent


class Catalogs(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = Path(tempfile.mkdtemp())
        self.env = {'HOME': str(self.tmp), 'PATH': '/usr/bin:/bin'}

    def test_effort_choices_read_from_help(self):
        self.assertEqual(H.effort_choices('  --effort <l>  Effort (choices: "a1", "b2")\n  --x', '--effort'), ['a1', 'b2'])
        self.assertEqual(H.effort_choices('  --effort <l>  one of: lo, mid, hi\n', '--effort'), ['lo', 'mid', 'hi'])
        self.assertIsNone(H.effort_choices('  --model <m>\n', '--effort'))

    def test_claude_has_no_catalog_but_its_effort_levels_come_from_help(self):
        ad = C.ClaudeCode({'binary': str(FAKE / 'fake_claude.py')}, self.env)
        r = ad.list_models()
        self.assertEqual((r['source'], r['models'], r['effort_flag'], r['efforts']), ('none', [], True, ['alpha', 'beta', 'gamma']))
        (self.tmp / 'fake-claude.json').write_text(json.dumps({'help_without': ['--effort']}))
        r = C.ClaudeCode({'binary': str(FAKE / 'fake_claude.py')}, self.env).list_models()
        self.assertEqual((r['effort_flag'], r['efforts']), (False, None))

    def test_codex_catalog_from_debug_models(self):
        r = X.Codex({'binary': str(FAKE / 'fake_codex.py')}, self.env).list_models()
        self.assertEqual(r['source'], 'cli')
        self.assertEqual([m['id'] for m in r['models']], ['synthetic-a'], 'hidden models are left out')
        self.assertEqual((r['models'][0]['efforts'], r['models'][0]['default_effort']), (['low', 'high'], 'low'))
        self.assertEqual(X.parse_codex_catalog([{'id': 'b', 'supportedReasoningEfforts': ['x1'], 'isDefault': True}])[0]['default'], True)

    def test_antigravity_catalog_and_orchestrator(self):
        r = A.Antigravity({'binary': str(FAKE / 'fake_agy.py')}, self.env).list_models()
        self.assertEqual(r['source'], 'cli')
        self.assertEqual([(m['id'], m['orchestrator']) for m in r['models']], [('synthetic-neon-high', False), ('synthetic-orchestrator', True)])
        self.assertIsNone(r['efforts'], 'agy: the level is part of the model id, no separate flag')

    def test_flags_per_engine(self):
        cm = {'capabilities': {'run.headless': True, 'session.preassign_id': True}, 'flags': ['--effort'], 'detected': {'binary': '/x/claude'}}
        argv = C.ClaudeCode({}, self.env).command(cm, session_id='11111111-2222-4333-8444-555555555555', resume=False,
                                                    permission='workspace-write', model='syn-1', effort='beta')
        self.assertEqual(argv[argv.index('--model') + 1], 'syn-1')
        self.assertEqual(argv[argv.index('--effort') + 1], 'beta')
        with self.assertRaises(H.HarnessError):
            C.ClaudeCode({}, self.env).command({**cm, 'flags': []}, session_id='11111111-2222-4333-8444-555555555555',
                                              resume=False, permission='workspace-write', effort='beta')
        xm = {'capabilities': {'run.headless': True, 'session.resume': True}, 'detected': {'binary': '/x/codex'}}
        argv = X.Codex({}, self.env).command(xm, session_id=None, resume=False, permission='workspace-write', model='synthetic-a', effort='high')
        self.assertIn('model_reasoning_effort="high"', argv)
        self.assertEqual(argv[argv.index('--model') + 1], 'synthetic-a')
        am = {'capabilities': {'run.headless': True, 'permission.levels': ['read-only', 'workspace-write']}, 'detected': {'binary': '/x/agy'}}
        argv = A.Antigravity({}, self.env).command(am, session_id=None, resume=False, permission='workspace-write', model='synthetic-orchestrator', effort='high')
        self.assertEqual(argv[argv.index('--model') + 1], 'synthetic-orchestrator')
        self.assertNotIn('high', argv, 'no effort flag for agy')
        self.assertEqual(H.project_engine_options({'defaults': {'harness_options': {'codex': {'model': 'bad id!', 'effort': 'high'}}}}, 'codex'), {'effort': 'high'})

    def test_codex_merges_live_cache_priority_and_formats_errors(self):
        codex_home = self.tmp / 'codex-home'
        codex_home.mkdir()
        (codex_home / 'models_cache.json').write_text(json.dumps({'models': [
            {'slug': 'live-low-prio', 'display_name': 'Live Second', 'priority': 5, 'visibility': 'list', 'supported_reasoning_levels': [{'effort': 'low'}]},
            {'slug': 'live-top', 'display_name': 'Live Top', 'priority': 1, 'visibility': 'list', 'supported_reasoning_levels': [{'effort': 'high'}]},
            {'slug': 'live-none', 'visibility': 'none'},
            {'slug': 'synthetic-a', 'display_name': 'Live Override A', 'priority': 2, 'visibility': 'list', 'supported_reasoning_levels': [{'effort': 'medium'}]},
        ]}), encoding='utf-8')
        # Also verify leading warning lines before JSON in `codex debug models`
        wrapper = self.tmp / 'codex-warn.py'
        wrapper.write_text(
            '#!/usr/bin/env python3\nimport json, sys\n'
            'if sys.argv[1:3] == ["debug", "models"]:\n'
            '    print("warning: cache stale")\n'
            '    print(json.dumps({"models": [{"slug": "synthetic-a", "display_name": "CLI A"}, {"slug": "cli-only", "display_name": "CLI Only"}]}))\n'
            '    sys.exit(0)\n'
            'sys.exit(0)\n',
            encoding='utf-8',
        )
        wrapper.chmod(0o755)
        r = X.Codex({'binary': str(wrapper)}, {**self.env, 'CODEX_HOME': str(codex_home)}).list_models()
        self.assertEqual(r['source'], 'cli')
        self.assertIn('codex debug models', r['command'])
        self.assertEqual([m['id'] for m in r['models']], ['live-top', 'synthetic-a', 'live-low-prio', 'cli-only'])
        self.assertEqual(r['models'][1]['label'], 'Live Override A', 'live cache entry wins over bundled CLI entry')

        # Error formatting turns raw JSON envelopes into readable text, still classified as model_not_found
        raw = json.dumps({'type': 'error', 'status': 400, 'error': {
            'type': 'invalid_request_error',
            'message': "The 'gpt-6.3-astra' model is not supported when using Codex with a ChatGPT account.",
            'code': 'model_not_found',
            'subreason': 'model_not_in_accessible_catalog',
        }})
        evs = X.Codex.normalize({'type': 'error', 'message': raw})
        self.assertEqual(evs[0][0], 'error')
        self.assertNotIn('{"type"', evs[0][1]['message'])
        self.assertIn('model_not_in_accessible_catalog', evs[0][1]['message'])
        self.assertEqual(X.Codex().final_state({'exit_code': 1, 'result': {'is_error': True, 'result': evs[0][1]['message']}}), ('failed', 'model_not_found'))

    def test_agy_models_parser_handles_ansi_markers_json_and_uppercase(self):
        noisy = (
            '\x1b[1mAvailable models for your account:\x1b[0m\n'
            '-----------------------------------\n'
            'ID                 NAME\n'
            '* gemini-4-neon-high   Gemini 4 Neon High (default)\n'
            '• Gemini-Pro-Custom: Custom Pro\n'
            '▸ gemini-4-neon-high   Duplicate ignored\n'
            'claude-opus-5-5\n'
        )
        parsed = A.parse_agy_models(noisy)
        self.assertEqual([m['id'] for m in parsed], ['gemini-4-neon-high', 'Gemini-Pro-Custom', 'claude-opus-5-5'])
        self.assertTrue(parsed[0].get('default'))
        as_json = A.parse_agy_models(json.dumps({'models': [{'slug': 'agy-json-1', 'display_name': 'JSON One', 'isDefault': True}, 'agy-json-2']}))
        self.assertEqual([m['id'] for m in as_json], ['agy-json-1', 'agy-json-2'])
        self.assertTrue(as_json[0].get('default'))


class PerThread(TE.External):
    """New threads take the project's model and level; a later change touches no existing thread."""
    locals().update({n: None for n in dir(TE.External) if n.startswith('test')})

    def set_opts(self, **o):
        pj = self.root / 'projects' / 'demo' / 'project.json'
        p = json.loads(pj.read_text())
        p.setdefault('defaults', {})['harness_options'] = {'claude-code': o}
        pj.write_text(json.dumps(p))

    def test_model_and_effort_fixed_per_thread(self):
        self.set_opts(model='synthetic-model', effort='beta')
        self.directive()
        self.run_script()
        (key, rec), = self.proj()['threads'].items()
        self.assertEqual((rec['harness_model'], rec['harness_effort']), ('synthetic-model', 'beta'))
        self.wait_run()
        argv = self.runs()[0]['argv']
        self.assertEqual((argv[argv.index('--model') + 1], argv[argv.index('--effort') + 1]), ('synthetic-model', 'beta'))
        self.run_script()
        # the person changes the project's model: the open thread keeps its own
        self.set_opts(model='synthetic-other')
        self.directive(text=TE.FOLLOW)
        self.run_script()
        self.wait_run(2)
        argv = self.runs()[-1]['argv']
        self.assertEqual((argv[argv.index('--model') + 1], argv[argv.index('--effort') + 1]), ('synthetic-model', 'beta'))
        # the coordinator's Hermes profile model is never touched (nothing is sent to it but the report)
        self.assertFalse(any('config.set' in json.dumps(s) for s in self.sent()))


if __name__ == '__main__':
    unittest.main()
