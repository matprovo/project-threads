#!/usr/bin/env python3
"""Test-only Python for the runner's drain hook: registers the test ACP engine of tests/test_live_threads.py,
then runs the script it was given (scripts/pt_threads.py drain ...), exactly as the real hook does."""
import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
import pt_harness as H  # noqa: E402

H._load_engines()


class _AcpTest(sys.modules['pt_harness_claude'].ClaudeCode):
    id, label = 'acp-test', 'ACP test engine'


H.register(_AcpTest)
H.ACP_ENGINES = H.ACP_ENGINES + ('acp-test',)
script = sys.argv[1]
sys.argv = sys.argv[1:]
runpy.run_path(script, run_name='__main__')
