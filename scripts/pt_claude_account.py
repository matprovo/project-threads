#!/usr/bin/env python3
"""Which Claude account a Claude Code thread may run on. Stdlib only.

Rule (2026-12-15): a Claude Code thread runs ONLY on the account chosen in Hermes, Settings -> Providers,
provider ``claude-subscription-directsdk-experimental`` ("Claude Code (subscription)"), and keeps it for
life (same account, same ACP session id, same history). No API key, no second sign-in, no login that the
terminal's Claude Code would use by default, no token read or passed by the plugin, no folder handed in
by hand. Anything else is an explicit refusal: no other account, no other transport, no new session.

Why every Claude Code turn is refused today
-------------------------------------------
Project Threads needs a PUBLIC Hermes interface that launches (or names, without a secret) the login of
one account id, so that a third-party process (the ACP adapter) runs on exactly that account. None exists
on Hermes stable 1.0.4, even with the provider plugin 0.5.5:

- ``agent.credential_pool_plugin.external_process_pool_key(provider)`` is not an identity: it returns the
  raw value of the row the pool's strategy would serve NEXT (rotation, benching), and that value can be a
  ``claude setup-token`` secret.
- ``GET /api/providers/oauth/<provider>/accounts`` (hermes-agent#169055) lists rows {id, label, state,
  can_sign_in} for the Desktop; it gives no way to launch on an id. Reaching a row's sign-in folder would
  need private functions (``oauth_cli_login._pool_entry``, ``web_server_profiles._profile_scope``) and the
  row's internal re-sign-in data (``extra.login_dir``): not a supported interface.
- On the GX10 (stable 3158e0779add, plugin 0.5.3) that route answers 400 anyway.

So ``launch_identity()`` refuses with ``claude_account.unsupported``. It is the one place to change when
Hermes publishes such an interface; until then nothing in Project Threads accepts an account or a folder,
and every entry refuses BEFORE writing anything: the supervisor (new thread, follow-up), the thread chat
(send, queue, interrupt, drain), the harness start (print or acp, new or resumed) and the runner's socket.
"""
from __future__ import annotations

PROVIDER = 'claude-subscription-directsdk-experimental'
ENGINES = ('claude-code',)            # engines that may run only on a Hermes-chosen account
UNSUPPORTED = 'claude_account.unsupported'

CODES = {
    UNSUPPORTED: 'Claude Code threads are off: this Hermes has no public way to run another program on the '
                 'Claude Code (subscription) account chosen in Settings -> Providers. Nothing was started '
                 '(no API key, no other login, no new session).',
}


class AccountError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code

    @property
    def message(self) -> str:
        return CODES.get(self.code, self.code)


def needs_account(harness) -> bool:
    return harness in ENGINES


def launch_identity(pdir=None, thread=None):
    """The account a turn of `thread` must run on. Always refused today (see the module docstring)."""
    raise AccountError(UNSUPPORTED)


def check(harness, pdir=None, thread=None) -> None:
    """Raises AccountError when a turn of `harness` cannot run on a Hermes-chosen account."""
    if needs_account(harness):
        launch_identity(pdir, thread)


def blocked_error(e: AccountError) -> dict:
    """The error of a refused turn, as stored on a run record or a thread's harness_block."""
    return {'category': 'auth', 'code': e.code, 'message': e.message}
