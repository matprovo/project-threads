"""A long-lived host (the Hermes gateway) re-imports dashboard/plugin_api.py when the plugin is
reactivated after an update, but keeps the modules it loaded before. Seen on the GX10 with 0.8.16:
POST /harnesses/probe -> 500, availability() got an unexpected keyword argument (old pt_harness kept)."""
import importlib.util
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parent.parent


def load_api(base: Path, tag: str):
    spec = importlib.util.spec_from_file_location('pt_reload_api_' + tag, base / 'dashboard' / 'plugin_api.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class HarnessReload(unittest.TestCase):
    def setUp(self):
        self.saved = {n: m for n, m in sys.modules.items() if n == 'pt_harness' or n.startswith('pt_harness_')}
        for n in self.saved:
            sys.modules.pop(n)
        self.base = Path(tempfile.mkdtemp())
        shutil.copytree(ROOT / 'dashboard', self.base / 'dashboard')
        shutil.copytree(ROOT / 'scripts', self.base / 'scripts')
        shutil.copy(ROOT / 'plugin.yaml', self.base / 'plugin.yaml')

    def tearDown(self):
        for n in [n for n in sys.modules if n == 'pt_harness' or n.startswith('pt_harness_')]:
            sys.modules.pop(n)
        sys.modules.update(self.saved)
        shutil.rmtree(self.base, ignore_errors=True)

    def test_reactivation_after_an_update_runs_the_new_harness_code(self):
        first = load_api(self.base, 'a')
        self.assertIsNotNone(first.HX)
        self.assertFalse(hasattr(first.HX, 'UPDATED_MARKER'))
        again = load_api(self.base, 'b')
        self.assertIs(again.HX, first.HX, 'unchanged files: the loaded module is reused')
        time.sleep(0.01)
        f = self.base / 'scripts' / 'pt_harness.py'
        f.write_text(f.read_text(encoding='utf-8') + '\nUPDATED_MARKER = True\n', encoding='utf-8')
        eng = self.base / 'scripts' / 'pt_harness_codex.py'
        eng.write_text(eng.read_text(encoding='utf-8') + '\nENGINE_MARKER = True\n', encoding='utf-8')
        after = load_api(self.base, 'c')
        self.assertTrue(getattr(after.HX, 'UPDATED_MARKER', False), 'the updated pt_harness.py is the one in use')
        after.HX._load_engines()
        self.assertTrue(getattr(sys.modules['pt_harness_codex'], 'ENGINE_MARKER', False), 'engine modules reloaded too')
        self.assertIn('codex', after.HX.ADAPTERS)


if __name__ == '__main__':
    unittest.main()
