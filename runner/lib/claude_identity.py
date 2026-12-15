"""Private runner subprocess. Only ask the registered Hermes provider for its active login.

An installation without this optional provider capability returns no identity. Never
resolve an account by reading a credential file, or from the caller's environment.
"""
import contextlib
import json
from pathlib import Path
import sys


def resolve():
    # Source installs have a venv directly under the Hermes checkout. -I excludes
    # the project cwd and PYTHONPATH, even if a thread works in a Python project.
    core = Path(sys.prefix).parent
    if (core / 'hermes_constants.py').is_file():
        sys.path.insert(0, str(core))
    from providers import get_provider_profile
    from hermes_constants import get_hermes_home, profile_name_for_home
    profile = get_provider_profile('claude-subscription-directsdk-experimental')
    resolver = getattr(profile, 'resolve_cli_account', None)
    if not callable(resolver):
        return {'error': 'claude_account.unsupported'}
    row = resolver()
    if not row or row.get('profile') != profile_name_for_home(get_hermes_home()):
        return {'error': 'claude_account.unavailable'}
    return {'id': row['id'], 'profile': row['profile'], 'binding': row['binding'],
            'binary': row['command'], 'directory': row['env']['CLAUDE_CONFIG_DIR']}


if __name__ == '__main__':
    try:
        with contextlib.redirect_stdout(sys.stderr):
            result = resolve()
    except (Exception, SystemExit):
        result = {'error': 'claude_account.unsupported'}
    print(json.dumps(result))
