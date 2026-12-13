#!/usr/bin/env python3
"""Fake external engine for the harness contract tests ("fake-harness"): reads the prompt on stdin and
prints scripted JSON lines. Never a real tool, never the network. argv: <scenario> <session_id>"""
import json, sys, time
scenario, sid = sys.argv[1], sys.argv[2]
prompt = sys.stdin.read()
def out(d):
    print(json.dumps(d), flush=True)
out({'type': 'init', 'session': sid, 'model': 'fake-1'})
if scenario == 'ok':
    out({'type': 'msg', 'text': 'working on: ' + prompt[:40]})
    out({'type': 'done', 'ok': True, 'text': 'Fixed. PR https://github.com/example/demo/pull/7'})
elif scenario == 'quota':
    out({'type': 'done', 'ok': False, 'text': 'usage limit reached, resets at 18:00'})
    sys.exit(1)
elif scenario == 'slow':
    time.sleep(30)
    out({'type': 'done', 'ok': True, 'text': 'late'})
elif scenario == 'crash':
    sys.exit(3)
elif scenario == 'env':
    import os
    out({'type': 'done', 'ok': True, 'text': ','.join(sorted(k for k in os.environ if k.startswith(('HERMES', 'ANTHROPIC', 'SECRET'))))})
