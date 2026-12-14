#!/usr/bin/env python3
"""Fake `codex` CLI for tests (never the real tool, never the network). Behaviour from
$HOME/fake-codex.json: {"version", "login": "chatgpt|apikey|none", "scenario": ok|limit|auth|crash|slow,
"no_resume": bool}. Every argv (and the environment names) is appended to $HOME/codex-argv.log."""
import json, os, sys, time, uuid
home = os.environ.get('HOME', '')
try:
    cfg = json.load(open(os.path.join(home, 'fake-codex.json')))
except (OSError, ValueError):
    cfg = {}
args = sys.argv[1:]
with open(os.path.join(home, 'codex-argv.log'), 'a') as f:
    f.write(json.dumps({'argv': args, 'env': sorted(os.environ), 'cwd': os.getcwd()}) + '\n')
if args[:1] == ['--version']:
    print('codex-cli %s' % cfg.get('version', '0.98.0')); sys.exit(0)
if args[:2] == ['login', 'status']:
    l = cfg.get('login', 'chatgpt')
    if l == 'none':
        print('Not logged in', file=sys.stderr); sys.exit(1)
    print('Logged in using ChatGPT' if l == 'chatgpt' else 'Logged in using an API key - sk-proj-***ABCD'); sys.exit(0)
if args[:2] == ['debug', 'models']:
    print(json.dumps(cfg.get('catalog', {'models': [
        {'slug': 'synthetic-a', 'display_name': 'Synthetic A', 'supported_reasoning_levels': [{'effort': 'low'}, {'effort': 'high'}], 'default_reasoning_level': 'low'},
        {'slug': 'synthetic-hidden', 'visibility': 'hide'}]}))); sys.exit(0)
if args[:2] == ['exec', '--help']:
    print('Usage: codex exec [OPTIONS] [PROMPT]\n\nCommands:\n  resume  Resume a previous session\n' if not cfg.get('no_resume') else 'Usage: codex exec\n')
    print('  --json\n  -s, --sandbox <MODE>\n  --skip-git-repo-check\n  -m, --model <M>\n  -C, --cd <DIR>\n  --output-schema <F>'); sys.exit(0)
if args[:1] != ['exec'] or '--json' not in args:
    sys.exit(2)
prompt = sys.stdin.read()
tid = args[args.index('resume') + 1] if 'resume' in args else str(uuid.uuid4())
def out(d):
    print(json.dumps(d), flush=True)
sc = cfg.get('scenario', 'ok')
out({'type': 'thread.started', 'thread_id': tid})
out({'type': 'turn.started'})
if sc == 'ok':
    out({'type': 'item.started', 'item': {'id': 'item_1', 'type': 'command_execution', 'command': 'pytest', 'status': 'in_progress'}})
    out({'type': 'item.completed', 'item': {'id': 'item_1', 'type': 'command_execution', 'command': 'pytest', 'exit_code': 0, 'status': 'completed'}})
    out({'type': 'item.completed', 'item': {'id': 'item_2', 'type': 'agent_message', 'text': 'Export corrigé (codex). ' + prompt.strip()[-20:]}})
    out({'type': 'turn.completed', 'usage': {'input_tokens': 10, 'cached_input_tokens': 0, 'output_tokens': 5}})
elif sc == 'limit':
    out({'type': 'error', 'message': "You've hit your usage limit. Try again later."})
    out({'type': 'turn.failed', 'error': {'message': "You've hit your usage limit."}}); sys.exit(1)
elif sc == 'auth':
    out({'type': 'turn.failed', 'error': {'message': 'unexpected status 401 Unauthorized'}}); sys.exit(1)
elif sc == 'crash':
    print('panic', file=sys.stderr); sys.exit(101)
elif sc == 'slow':
    time.sleep(30)
