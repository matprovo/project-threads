#!/usr/bin/env python3
"""Client of the Project Threads runner (runner/pt-runner.mjs) over its Unix socket. Stdlib only.

The runner listens on <data root>/runner.sock (mode 0600), never on a network port. Used by
scripts/pt_harness.py (transport "acp"), scripts/pt_threads.py and dashboard/plugin_api.py.
"""
from __future__ import annotations

import http.client
import json
import os
import socket
from pathlib import Path


class RunnerError(Exception):
    def __init__(self, status: int, error: str, body: dict | None = None):
        super().__init__('%s (%s)' % (error, status))
        self.status, self.error, self.body = status, error, body or {}


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__('runner', timeout=timeout)
        self._path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._path)
        self.sock = s


def data_root() -> Path:
    return Path(os.environ.get('HERMES_PROJECTS_HOME') or (Path.home() / 'hermes-projects'))


def socket_path(root: Path | None = None) -> str:
    return os.environ.get('PT_RUNNER_SOCK') or str(Path(root or data_root()) / 'runner.sock')


def request(method: str, path: str, body: dict | None = None, root: Path | None = None, timeout: float = 10.0) -> dict:
    """One call. Raises RunnerError (status 0 = runner not reachable) on any failure."""
    sock = socket_path(root)
    if not os.path.exists(sock):
        raise RunnerError(0, 'runner_not_running')
    conn = _UnixConnection(sock, timeout)
    try:
        data = json.dumps(body).encode('utf-8') if body is not None else None
        conn.request(method, path, body=data, headers={'content-type': 'application/json'} if data else {})
        res = conn.getresponse()
        raw = res.read(1024 * 1024)
    except (OSError, http.client.HTTPException) as e:
        raise RunnerError(0, 'runner_not_reachable: %s' % e) from None
    finally:
        conn.close()
    try:
        out = json.loads(raw.decode('utf-8') or '{}')
    except ValueError:
        out = {}
    if res.status >= 300:
        raise RunnerError(res.status, str(out.get('error') or 'runner error'), out)
    return out


def health(root: Path | None = None, timeout: float = 2.0) -> dict | None:
    """The runner's /health, or None when it is not running."""
    try:
        return request('GET', '/health', root=root, timeout=timeout)
    except RunnerError:
        return None


def serves(harness: str, root: Path | None = None) -> bool:
    """True when a runner is up and has an ACP adapter installed for this engine."""
    h = health(root)
    return bool(h and ((h.get('adapters') or {}).get(harness) or {}).get('installed'))
