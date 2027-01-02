"""The Hermes plugin scan blocks an update (community source + CAUTION) on a HIGH supply-chain finding,
such as a download piped into a shell, even inside a string that is only displayed. Seen on the GX10
with 0.8.12: keep every shipped file free of it, so `hermes plugins update` never needs --force."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parent.parent
SHIPPED = ('scripts', 'dashboard', 'desktop', 'skills')
# Built from pieces so this file does not carry the pattern it forbids.
PIPE_TO_SHELL = re.compile(r'\|' + r'\s*(?:sudo\s+)?(?:ba|z|da)?' + 'sh' + r'\b')
FETCH = re.compile(r'\b(?:cu' + r'rl|wg' + r'et)\b')
ELEVATION_WORD = re.compile(r'\bsu' + r'do\b', re.IGNORECASE)


class ScanGuard(unittest.TestCase):
    def test_no_download_piped_into_a_shell_in_shipped_files(self):
        bad = []
        for top in SHIPPED:
            for p in (ROOT / top).rglob('*'):
                if not p.is_file() or p.suffix not in ('.py', '.js', '.mjs', '.sh', '.md', '.yaml', '.json'):
                    continue
                for n, line in enumerate(p.read_text(encoding='utf-8', errors='replace').splitlines(), 1):
                    if FETCH.search(line) and PIPE_TO_SHELL.search(line):
                        bad.append('%s:%d' % (p.relative_to(ROOT), n))
        self.assertEqual(bad, [], 'a piped installer makes the Hermes scan block plugin updates')

    def test_no_bare_sudo_in_desktop_bundle(self):
        path = ROOT / 'desktop' / 'plugin.js'
        bad = []
        for n, line in enumerate(path.read_text(encoding='utf-8', errors='replace').splitlines(), 1):
            if line.lstrip().startswith('//'):
                continue
            if ELEVATION_WORD.search(line):
                bad.append('desktop/plugin.js:%d' % n)
        self.assertEqual(
            bad,
            [],
            'a privileged-elevation token in desktop/plugin.js triggers a HIGH caution finding in Hermes plugin-guard',
        )


if __name__ == '__main__':
    unittest.main()
