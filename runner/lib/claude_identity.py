"""Private runner subprocess. Only ask the registered Hermes provider for its active login.

Managed logins require the provider capability. Only an explicit host selection
enables the single-login compatibility path. Never read credential files.
"""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import sys


def primary(profile, home, owner):
    """Explicit single-login bridge for the DirectSDK provider. Never a fallback for pooled accounts."""
    from hermes_cli.auth_external_process import external_process_command_and_path
    from hermes_cli.web_routers.oauth_cli_login import account_rows

    blocked = {'error': 'claude_account.unavailable'}
    if owner != 'default' or home.resolve() != (Path.home() / '.hermes').resolve():
        return blocked
    # Provider 0.5.5 always declares login_dir_env_var (= it CAN add pooled accounts). That alone is not
    # a pooled login: refuse only real pool rows, or the login-folder variable actually forced here.
    # (Before: any 0.5.5 provider closed the single-login path for every bot of the host.)
    forced = getattr(profile, 'login_dir_env_var', None)
    if account_rows(profile.name) or (forced and os.environ.get(forced)):
        return blocked
    # The registered provider, with exactly the same profile selection as setup_status.
    # Legacy DirectSDK has no handoff contract. Refuse unknown or non-primary overrides.
    setup = sys.modules[type(profile).__module__]._directsdk_setup
    _, binary = external_process_command_and_path(profile)
    if not binary or not Path(binary).is_absolute():
        return blocked
    env = {k: os.environ[k] for k in ('HOME', 'PATH', 'LANG') if k in os.environ}
    child = setup.apply_login(setup.apply_config_dir(env.copy()))
    if child != env or not profile.setup_status(command=[binary], env=env, timeout=3).get('logged_in'):
        return blocked
    auth = setup.read_auth_status([binary], child, 3) or {}
    ok, plan, metered = setup.subscription_verdict(auth)
    email = (auth.get('email') or '').strip().lower()
    if not ok or not email or not plan or metered or auth.get('authMethod') != 'claude.ai':
        return blocked
    scope = (profile.name, owner, 'primary', str(home.resolve()))
    return {'id': 'primary', 'profile': owner, 'binary': binary, 'primary': True,
            'subject': hashlib.sha256(email.encode()).hexdigest(),
            'binding': hashlib.sha256(chr(0).join((*scope, email)).encode()).hexdigest()}


def resolve():
    # Source installs have a venv directly under the Hermes checkout. -I excludes
    # the project cwd and PYTHONPATH, even if a thread works in a Python project.
    core = Path(sys.prefix).parent
    if (core / 'hermes_constants.py').is_file():
        sys.path.insert(0, str(core))
    from providers import get_provider_profile
    from hermes_constants import get_hermes_home, profile_name_for_home
    profile = get_provider_profile('claude-subscription-directsdk-experimental')
    if os.environ.get('PT_CLAUDE_PRIMARY_PROFILE'):
        owner = profile_name_for_home(get_hermes_home())
        if owner != os.environ['PT_CLAUDE_PRIMARY_PROFILE']:
            return {'error': 'claude_account.unavailable'}
        return primary(profile, get_hermes_home(), owner)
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
