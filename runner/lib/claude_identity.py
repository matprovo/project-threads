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
    rows = account_rows(profile.name)
    managed_id = None
    # Provider 0.5.5+ always declares login_dir_env_var (= it CAN add pooled accounts). That alone is not
    # a pooled login. Refuse the login-folder variable actually forced here, or pool rows that are not
    # the sole, explicitly enrolled default CLI folder.
    forced = getattr(profile, 'login_dir_env_var', None)
    if forced and os.environ.get(forced):
        return blocked
    if rows:
        if (forced != 'CLAUDE_CONFIG_DIR' or len(rows) != 1
                or rows[0].get('state') != 'active' or not rows[0].get('can_sign_in')):
            return blocked
        from agent.credential_pool import load_pool, STATUS_DEAD, STATUS_EXHAUSTED
        row = load_pool(profile.name).peek()
        folder = Path.home() / '.claude'
        pool = sys.modules[type(profile).__module__]._login_pool
        if (not row or not row.id or row.id != rows[0]['id'] or row.provider != profile.name
                or row.last_status in (STATUS_DEAD, STATUS_EXHAUSTED)
                or row.source != pool.SOURCES['config_dir']
                or (row.extra or {}).get('login_dir') != str(folder)
                or pool.pool_login(row.access_token) != ('config_dir', str(folder))
                or folder.resolve() != folder or folder.stat().st_uid != os.getuid()):
            return blocked
        managed_id = row.id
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
    if managed_id:
        status = pool.login_status(('config_dir', str(folder)), command=[binary], timeout=3)
        if (not status.get('logged_in') or status.get('metered') or
                (status.get('email') or '').strip().lower() != email):
            return blocked
    scope = (profile.name, owner, managed_id or 'primary', str(home.resolve()))
    return {'id': 'primary', 'profile': owner, 'binary': binary, 'primary': True, 'managed_id': managed_id,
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
