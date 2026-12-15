#!/usr/bin/env python3
"""Which Claude account a Claude Code thread may run on. Stdlib only.

Rule (2026-12-15): a Claude Code thread runs ONLY on the account chosen in Hermes, Settings -> Providers,
provider ``claude-subscription-directsdk-experimental`` ("Claude Code (subscription)"), and keeps it for
life (same account, same ACP session id, same history). No API key, no second sign-in, no login that the
terminal's Claude Code would use by default, no token read or passed by the plugin, no folder handed in
by hand. Anything else is an explicit refusal: no other account, no other transport, no new session.

The optional provider capability is proposed in integrations/. The runner owns
the provider lookup and launches with a clean environment. Project Threads only
stores an opaque fingerprint. Stock Hermes refuses without the capability.
"""
from __future__ import annotations

PROVIDER = 'claude-subscription-directsdk-experimental'
ENGINES = ('claude-code',)            # engines that may run only on a Hermes-chosen account
UNSUPPORTED = 'claude_account.unsupported'

CODES = {
    'claude_account.mismatch': 'The active subscription differs from the one bound to this thread or project.',
    'claude_account.unavailable': 'The selected Claude subscription is unavailable. Check Settings -> Providers.',
    'claude_account.session_mismatch': 'The original ACP session cannot be verified. No new session was created.',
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


def check(harness, expected=None, actual=None):
    if not needs_account(harness):
        return None
    if not expected or not actual:
        raise AccountError(UNSUPPORTED)
    if actual.get('error'):
        raise AccountError(actual['error'] if actual['error'] in CODES else UNSUPPORTED)
    if (not isinstance(expected, str) or len(expected) != 64
            or any(c not in '0123456789abcdef' for c in expected) or actual.get('binding') != expected):
        raise AccountError('claude_account.mismatch')
    return expected


def blocked_error(e: AccountError) -> dict:
    """The error of a refused turn, as stored on a run record or a thread's harness_block."""
    return {'category': 'auth', 'code': e.code, 'message': e.message}
