#!/usr/bin/env python3
"""Fake `agy` (Antigravity CLI) for tests (never the real tool, never the network). Behaviour from
$HOME/fake-agy.json: {"version": str|null, "signed_in": bool, "scenario": ok|denied|denied_empty|streamed|empty|limit|auth|unknown_model|crash|slow,
"no_sandbox": bool}. Every argv, the environment names and stdin are appended to $HOME/agy-argv.log."""
import json, os, signal, sys, time, uuid
home = os.environ.get('HOME', '')
try:
    cfg = json.load(open(os.path.join(home, 'fake-agy.json')))
except (OSError, ValueError):
    cfg = {}
args = sys.argv[1:]
stdin = '' if args[:1] in (['--version'], ['--help'], ['usage']) else sys.stdin.read()
with open(os.path.join(home, 'agy-argv.log'), 'a') as f:
    f.write(json.dumps({'argv': args, 'env': sorted(os.environ), 'cwd': os.getcwd(), 'stdin': stdin}) + '\n')
if args[:1] == ['--version']:
    if cfg.get('version', '1.6.2') is None:
        print('error: unknown flag --version', file=sys.stderr); sys.exit(2)
    print('agy %s' % cfg.get('version', '1.6.2')); sys.exit(0)
if args[:1] == ['--help']:
    print('Usage: agy [flags]\n  -p, --print, --prompt <text>\n  --output-format text|json|stream-json\n'
          '  --input-format text|stream-json\n  --mode accept-edits|auto|plan\n  --model <id>\n  -c, --continue\n'
          '  --conversation <id>\n  --dangerously-skip-permissions')
    if not cfg.get('no_sandbox'):
        print('  --sandbox')
    sys.exit(0)
if args[:1] == ['models']:
    print('ID                         NAME\nsynthetic-neon-high        Synthetic Neon (High)\nsynthetic-orchestrator     Orchestrator (Synthetic)'); sys.exit(0)
if args[:1] == ['usage']:
    if not cfg.get('signed_in', True):
        print('Error: authentication required', file=sys.stderr); sys.exit(1)
    print(json.dumps({'pools': [{'name': 'gemini', 'remaining': 0.8}]})); sys.exit(0)
if '-p' not in args or 'stream-json' not in args:
    sys.exit(2)
try:
    content = json.loads(stdin.splitlines()[0])['message']['content']
except (ValueError, IndexError, KeyError):
    print('invalid JSON on stdin', file=sys.stderr); sys.exit(1)
cid = args[args.index('--conversation') + 1] if '--conversation' in args else str(uuid.uuid4())
def out(d):
    print(json.dumps(d), flush=True)
sc = cfg.get('scenario', 'ok')
if sc == 'auth':
    print('Error: authentication required', file=sys.stderr); sys.exit(1)
out({'event': 'init', 'conversation_id': cid, 'init': {'cwd': os.getcwd(), 'tools': ['run_command'], 'permission_mode': 'request-review', 'model': 'gemini-4-pro'}})
out({'event': 'step_update', 'step_update': {'conversation_id': cid, 'step_index': 0, 'state': 'DONE', 'step_type': 'user_input'}})
def result(status, response='', error=None, code=0):
    r = {'conversation_id': cid, 'status': status, 'response': response, 'duration_seconds': 1.2, 'num_turns': 1,
         'usage': {'input_tokens': 12, 'output_tokens': 7, 'total_tokens': 19}}
    if error:
        r['error'] = error
    out({'event': 'result', 'result': r}); sys.exit(code)
if sc in ('ok', 'denied'):
    out({'event': 'step_update', 'step_update': {'conversation_id': cid, 'step_index': 1, 'state': 'ACTIVE', 'step_type': 'tool', 'tool_name': 'run_command'}})
    out({'event': 'step_update', 'step_update': {'conversation_id': cid, 'step_index': 1, 'state': 'DONE', 'step_type': 'tool', 'tool_name': 'run_command'}})
    if sc == 'denied':
        print('Permission required for command(git push): soft-denied in headless mode. To allow it, add "command(git push)" to permissions.allow', file=sys.stderr)
    result('SUCCESS', 'Export corrigé (antigravity). ' + content.strip()[-20:])
elif sc == 'denied_empty':
    # Shape seen with agy 1.6.2 on the GX10 (2026-12-22): the first shell command is auto-denied, the turn
    # stops with an empty response, and agy still reports SUCCESS / exit 0.
    out({'event': 'step_update', 'step_update': {'conversation_id': cid, 'step_index': 1, 'state': 'ACTIVE', 'step_type': 'tool', 'tool_name': 'run_command'}})
    out({'event': 'step_update', 'step_update': {'conversation_id': cid, 'step_index': 1, 'state': 'ERROR', 'step_type': 'tool', 'tool_name': 'run_command',
         'tool_info': {'error': 'permission check failed for unsandboxed "git clone https://example.invalid/x.git": user denied permission to run command. Proceed without performing this action'}}})
    out({'event': 'step_update', 'step_update': {'conversation_id': cid, 'step_index': 2, 'state': 'DONE', 'step_type': 'agent_response', 'duration_seconds': 3.1}})
    print('jetski: no output produced \u2014 a tool required the "command" permission that headless mode cannot prompt for, so it was auto-denied. '
          'Add an allow-rule under permissions.allow in settings.json (e.g. command(<target>)).', file=sys.stderr)
    out({'event': 'result', 'result': {'conversation_id': cid, 'status': 'SUCCESS', 'response': '', 'duration_seconds': 14.1, 'num_turns': 1,
         'usage': {'input_tokens': 30156, 'output_tokens': 823, 'total_tokens': 30979}, 'denied_actions': [{'action': 'command', 'display_name': 'Bash'}]}})
    sys.exit(0)
elif sc in ('no_userns', 'no_userns_ok'):
    # agy 1.6.4 on a host with kernel.apparmor_restrict_unprivileged_userns=1 (GX10, 2026-12-26).
    if '--mode' in args and args[args.index('--mode') + 1] == 'auto':
        print('warning: --mode auto is not available: AppArmor restricts unprivileged user namespaces '
              '(kernel.apparmor_restrict_unprivileged_userns = 1; fix: add an AppArmor profile granting userns); continuing in the default mode.', file=sys.stderr)
    if sc == 'no_userns_ok':
        result('SUCCESS', 'TEST OBSIDIAN OK')
    out({'event': 'step_update', 'step_update': {'conversation_id': cid, 'step_index': 3, 'state': 'ERROR', 'step_type': 'tool', 'tool_name': 'run_command',
         'tool_info': {'error': 'permission check failed for unsandboxed "ps aux": user denied permission to run command. Proceed without performing this action'}}})
    print('agy: no output produced \u2014 a tool required the "command" permission that headless mode cannot prompt for, so it was auto-denied.', file=sys.stderr)
    out({'event': 'result', 'result': {'conversation_id': cid, 'status': 'SUCCESS', 'response': '', 'num_turns': 1,
         'usage': {'input_tokens': 900, 'output_tokens': 40, 'total_tokens': 940}, 'denied_actions': [{'action': 'command', 'display_name': 'Bash'}]}})
    sys.exit(0)
elif sc == 'streamed':
    for i, part in enumerate(['Analyse ', 'terminée.']):
        out({'event': 'step_update', 'step_update': {'conversation_id': cid, 'step_index': 1, 'state': 'ACTIVE', 'step_type': 'agent_response', 'text_delta': part}})
    out({'event': 'step_update', 'step_update': {'conversation_id': cid, 'step_index': 1, 'state': 'DONE', 'step_type': 'agent_response', 'text_delta': 'Analyse terminée.'}})
    result('SUCCESS', '')
elif sc == 'empty':
    result('SUCCESS', '')
elif sc == 'limit':
    result('ERROR', error={'message': 'Quota exceeded for the Gemini pool. Resets in 4h.'}, code=1)
elif sc == 'unknown_model':
    result('ERROR', error={'message': 'unknown model: gemini-nope'}, code=1)
elif sc == 'crash':
    print('segfault', file=sys.stderr); sys.exit(139)
elif sc == 'slow':
    def stop(*_):
        result('INTERRUPTED', code=130)
    signal.signal(signal.SIGINT, stop)
    time.sleep(30)
