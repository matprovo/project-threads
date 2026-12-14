#!/usr/bin/env python3
"""Fake `claude` CLI for tests (never the real tool, never the network). Behaviour from
$HOME/fake-claude.json: {"version", "auth": {...auth status json...}, "auth_code", "help_without": [flags],
"scenario": ok|limit|auth|max_turns|crash|slow}. Every argv is appended to $HOME/claude-argv.log,
with the environment names it received."""
import json, os, sys, time
home = os.environ.get('HOME', '')
cfg = {}
try:
    cfg = json.load(open(os.path.join(home, 'fake-claude.json')))
except (OSError, ValueError):
    pass
args = sys.argv[1:]
with open(os.path.join(home, 'claude-argv.log'), 'a') as f:
    f.write(json.dumps({'argv': args, 'env': sorted(os.environ), 'cwd': os.getcwd()}) + '\n')
if args[:1] in (['--version'], ['-v']):
    print('%s (Claude Code)' % cfg.get('version', '2.1.330')); sys.exit(0)
if args[:1] == ['--help']:
    flags = ['--session-id', '--resume', '--fork-session', '--output-format', '--permission-mode', '--permission-prompts',
             '--setting-sources', '--strict-mcp-config', '--mcp-config', '--bare', '--json-schema', '--max-turns',
             '--disable-slash-commands', '--model', '--verbose', '--input-format', '--allowedTools', '--disallowedTools']
    print('Usage: claude [options]\n' + '\n'.join('  %s <x>  doc' % f for f in flags if f not in cfg.get('help_without', [])))
    if '--effort' not in cfg.get('help_without', []):
        print('  --effort <level>  Effort level (choices: "%s")' % '", "'.join(cfg.get('efforts', ['alpha', 'beta', 'gamma'])))
    sys.exit(0)
if args[:2] == ['auth', 'status']:
    print(json.dumps(cfg.get('auth', {'loggedIn': True, 'authMethod': 'claude.ai'}))); sys.exit(cfg.get('auth_code', 0))
if '-p' not in args:
    sys.exit(2)
prompt = sys.stdin.read()
with open(os.path.join(home, 'claude-prompts.log'), 'a') as f:
    f.write(json.dumps(prompt) + '\n')
sid = args[args.index('--session-id') + 1] if '--session-id' in args else args[args.index('--resume') + 1]
def out(d):
    print(json.dumps(d), flush=True)
sc = cfg.get('scenario', 'ok')
out({'type': 'system', 'subtype': 'init', 'session_id': sid, 'model': 'claude-test', 'mcp_servers': [], 'capabilities': ['interrupt_receipt_v1']})
if sc == 'ok':
    out({'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'Je corrige.'}, {'type': 'tool_use', 'id': 'tu1', 'name': 'Edit'}]}, 'parent_tool_use_id': None, 'session_id': sid})
    out({'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': 'tu1'}]}, 'session_id': sid})
    out({'type': 'system', 'subtype': 'permission_denied', 'tool_name': 'Bash', 'session_id': sid})
    out({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': 'Export corrigé. ' + prompt.strip()[-30:], 'session_id': sid,
         'total_cost_usd': 0.12, 'num_turns': 3, 'permission_denials': [{'tool_name': 'Bash'}]})
elif sc == 'git_denied':
    out({'type': 'system', 'subtype': 'permission_denied', 'tool_name': 'Bash', 'tool_input': {'command': 'git push origin fix/x'}, 'session_id': sid})
    out({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': 'Commit fait sur fix/x.', 'session_id': sid,
         'total_cost_usd': 0.01, 'num_turns': 2, 'permission_denials': [{'tool_name': 'Bash'}]})
elif sc == 'limit':
    out({'type': 'result', 'subtype': 'success', 'is_error': True, 'result': 'Claude AI usage limit reached|1797800000', 'session_id': sid})
    sys.exit(1)
elif sc == 'auth':
    out({'type': 'system', 'subtype': 'api_retry', 'error': 'authentication_failed', 'attempt': 1, 'session_id': sid})
    out({'type': 'result', 'subtype': 'success', 'is_error': True, 'result': 'Invalid API key · Please run /login', 'session_id': sid})
    sys.exit(1)
elif sc == 'max_turns':
    out({'type': 'result', 'subtype': 'error_max_turns', 'is_error': True, 'result': '', 'session_id': sid}); sys.exit(1)
elif sc == 'crash':
    print('boom', file=sys.stderr); sys.exit(7)
elif sc == 'slow':
    import signal
    def stop(*_):
        out({'type': 'result', 'subtype': 'error_during_execution', 'is_error': True, 'result': 'interrupted', 'session_id': sid}); sys.exit(130)
    signal.signal(signal.SIGINT, stop)
    time.sleep(30)
