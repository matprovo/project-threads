"""STAGED — NOT WIRED. Multi-project successor to plugin_api.py.

Activation is a maintenance-window task (see docs/INSTALL.md): it replaces the
frozen single-project router and needs one Hermes restart, because the router is mounted once
at gateway start and is not hot-reloaded. Do NOT import this from __init__ or the dashboard
until that window — leaving it here changes nothing at runtime.

Keeps the security posture of plugin_api.py (component-wise O_NOFOLLOW open of the base dir,
plain-unlinked-file checks, atomic temp+rename writes, compare-and-swap) and generalises the
single `test` root to a base directory that holds one subdirectory per project.

Self-check: run it directly with the Hermes venv to exercise create/list/read/write/CAS and the
path-safety guards against a throwaway base dir, no server needed:
    ~/.hermes/hermes-agent/venv/bin/python plugin_api.multiproject.py
"""
import base64
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from fastapi import APIRouter, Header, HTTPException, Query
import importlib.util as _ilu
from pydantic import BaseModel, ConfigDict, Field

LIMIT = 64 * 1024
FILES = frozenset(('CONTEXT.md', 'MEMORY.md', 'project.json'))   # MEMORY.md: project memory, optional
PID_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,62}$')  # safe directory name; no dots, no '..', no slashes


def _plugin_version() -> str:
    """Single source of truth for the plugin version: the `version:` line of plugin.yaml, found
    by walking up from this file. Env override for packaging; '0.0.0' means « version inconnue »
    (plugin.yaml absent de l'install) — jamais une version inventée."""
    env = os.environ.get('HERMES_PROJECTS_VERSION')
    if env and env.strip():
        return env.strip()
    here = Path(__file__).resolve()
    for d in (here.parent, *here.parents):
        manifest = d / 'plugin.yaml'
        try:
            if manifest.is_file():
                m = re.search(r'^version:\s*(.+)$', manifest.read_text(encoding='utf-8'), re.M)
                if m:
                    return m.group(1).strip().strip('"\'')
        except OSError:
            pass
    return '0.0.0'


def _plugin_update_url() -> str | None:
    """URL du canal de mise à jour natif (dernière Release GitHub), lue depuis plugin.yaml.
    None si absente. Exposée par /status pour que l'UI/le cœur sachent où tirer la mise à jour."""
    here = Path(__file__).resolve()
    for d in (here.parent, *here.parents):
        manifest = d / 'plugin.yaml'
        try:
            if manifest.is_file():
                m = re.search(r'^update_url:\s*(.+)$', manifest.read_text(encoding='utf-8'), re.M)
                if m:
                    return m.group(1).strip().strip('"\'')
        except OSError:
            pass
    return None


PLUGIN_VERSION = _plugin_version()
PLUGIN_UPDATE_URL = _plugin_update_url()
GITHUB_RELEASE_API = 'https://api.github.com/repos/matprovo/project-threads/releases/latest'
_SEMVER_RE = re.compile(r'^v?(\d+)\.(\d+)\.(\d+)')


def _semver_tuple(v) -> tuple[int, int, int] | None:
    if not isinstance(v, str):
        return None
    m = _SEMVER_RE.match(v.strip())
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def check_latest_release(*, url: str | None = None, timeout: float = 5.0) -> dict:
    """Strictly read-only check against GitHub Releases (never sends tokens, never downloads assets)."""
    target = (url or os.environ.get('HERMES_PROJECTS_RELEASE_URL') or GITHUB_RELEASE_API).strip()
    if not target.startswith(('https://api.github.com/repos/', 'http://127.0.0.1:', 'http://localhost:')):
        return {'ok': False, 'latest': None, 'tag': None, 'url': None, 'published_at': None, 'error': 'invalid_release_url'}
    req = urllib.request.Request(
        target,
        headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'hermes-projects/' + _plugin_version()},
        method='GET',
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(64 * 1024)
        data = json.loads(raw.decode('utf-8'))
        if not isinstance(data, dict):
            return {'ok': False, 'latest': None, 'tag': None, 'url': None, 'published_at': None, 'error': 'unreadable_release'}
    except (urllib.error.HTTPError, urllib.error.URLError, OSError, ValueError) as e:
        return {'ok': False, 'latest': None, 'tag': None, 'url': None, 'published_at': None, 'error': str(e)[:160]}
    tag = str(data.get('tag_name') or '').strip()
    tup = _semver_tuple(tag)
    latest = '%d.%d.%d' % tup if tup else None
    html_url = str(data.get('html_url') or '').strip()
    if not html_url.startswith('https://github.com/'):
        html_url = None
    published_at = str(data.get('published_at') or '').strip() or None
    if not latest:
        return {'ok': False, 'latest': None, 'tag': tag or None, 'url': html_url, 'published_at': published_at, 'error': 'unreadable_release'}
    return {'ok': True, 'latest': latest, 'tag': tag, 'url': html_url, 'published_at': published_at, 'error': None}

SETTINGS_FILE = 'settings.json'
_PROFILE_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$')


def _clean_profile(v) -> str:
    return v.strip() if isinstance(v, str) and _PROFILE_RE.fullmatch(v.strip()) else ''


def _clean_label(v, limit=40) -> str:
    return v.strip()[:limit] if isinstance(v, str) and v.strip() and not any(ord(c) < 32 for c in v) else ''


def load_settings(data_root: Path) -> dict:
    """Optional, per-install display/roster settings, read from <data_root>/settings.json.

    Nothing about a particular Hermes stack is hard-coded in the plugin: bot display names, the
    bots offered to new projects, the coordinator bot, profiles to hide and the name of a legacy
    project all come from this file. Absent or invalid file = neutral defaults (every routable
    profile is offered, the coordinator is the main `default` profile). Unknown keys are ignored.
    Read on every /status so an edit applies on the next reopen, without a restart.
    """
    out = {'labels': {}, 'coordinator_label': '', 'default_bots': [], 'default_coordinator_bot': '',
           'hidden_bots': [], 'pilot_name': '', 'media_roots': [], 'max_auto_rounds': 0, 'autonomy': '',
           'harnesses': public_harness_settings({})}
    try:
        st = os.lstat(data_root / SETTINGS_FILE)
        if not stat.S_ISREG(st.st_mode) or st.st_size > LIMIT:
            return out
        raw = json.loads((data_root / SETTINGS_FILE).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return out
    if not isinstance(raw, dict):
        return out
    if isinstance(raw.get('labels'), dict):
        out['labels'] = {k: _clean_label(v) for k, v in list(raw['labels'].items())[:64]
                         if _clean_profile(k) and _clean_label(v)}
    out['coordinator_label'] = _clean_label(raw.get('coordinator_label'))
    out['pilot_name'] = _clean_label(raw.get('pilot_name'), 120)
    out['default_coordinator_bot'] = _clean_profile(raw.get('default_coordinator_bot'))
    for key in ('default_bots', 'hidden_bots'):
        if isinstance(raw.get(key), list):
            out[key] = list(dict.fromkeys(b for b in map(_clean_profile, raw[key][:64]) if b))
    rounds = raw.get('delegation', {}).get('max_auto_rounds') if isinstance(raw.get('delegation'), dict) else None
    if isinstance(rounds, int) and not isinstance(rounds, bool) and 1 <= rounds <= 20:
        out['max_auto_rounds'] = rounds              # 0 = the plugin's built-in default
    level = raw.get('delegation', {}).get('autonomy') if isinstance(raw.get('delegation'), dict) else None
    if level in AUTONOMY_LEVELS:
        out['autonomy'] = level                      # '' = the plugin's built-in default
    if isinstance(raw.get('media_roots'), list):
        out['media_roots'] = list(dict.fromkeys(r.strip() for r in raw['media_roots'][:16]
                                                if isinstance(r, str) and r.strip().startswith('/') and len(r) <= WORKDIR_LIMIT
                                                and not any(ord(c) < 32 for c in r) and '..' not in Path(r.strip()).parts))
    out['harnesses'] = public_harness_settings(raw)
    return out


# -- Plugin settings page (Settings ▸ Plugins ▸ Project Threads) ----------------------------------
# settings.json is versioned from 0.8.3 (schema_version 2). The migration is ADDITIVE: every v1 key is
# kept with its meaning, new sections are optional, unknown keys are preserved untouched, so an older
# plugin keeps reading a v2 file (load_settings picks the keys it knows). The first v2 write saves the
# original file as settings.json.bak-v1 (once, never overwritten); every write keeps the previous file
# as settings.json.bak. Both can be restored from the page (reversible both ways).
# No secret ever lives here: a key that looks like a credential is refused on write and redacted on
# export. External engines authenticate with their own official login; this file only says WHICH
# engines may run and how, never with which token.
SETTINGS_SCHEMA = 2
SETTINGS_LOCK = '.settings.lock'
SETTINGS_BACKUPS = {'v1': 'settings.json.bak-v1', 'previous': 'settings.json.bak'}
_SECRET_KEY_RE = re.compile(r'(token|secret|passw|api[_-]?key|apikey|credential|cookie|bearer|private[_-]?key|oauth)', re.I)
_ENV_NAME_RE = re.compile(r'^[A-Z][A-Z0-9_]{0,63}$')
_ENGINE_ID_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,39}$')
HARNESS_PERMISSIONS = ('read-only', 'workspace-write', 'full')
HARNESS_ON_UNAVAILABLE = ('ask', 'next', 'fail')
# Coordinator autonomy (same levels and default as desktop/plugin.js and scripts/project-retour.py):
# ask = ask before push/PR/merge; pr = push and open PRs alone (default); merge = also merge when CI is
# green and the review clean. Production, deployment, irreversible actions, expenses and goal changes
# are always asked; no level bypasses an engine, Hermes or GitHub protection.
AUTONOMY_LEVELS = ('ask', 'pr', 'merge')


def _bad(code: str):
    raise HTTPException(422, 'settings.' + code)


def _secret_keys(obj, path=''):
    """Paths of keys that look like credentials, anywhere in the document."""
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = path + '.' + str(k) if path else str(k)
            if isinstance(k, str) and _SECRET_KEY_RE.search(k) and k not in ('auth_mode',):
                out.append(p)
            out += _secret_keys(v, p)
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:256]):
            out += _secret_keys(v, path + '[%d]' % i)
    return out


def redact_settings(obj):
    """Copy of the document with every credential-looking value replaced (export, diagnostics)."""
    if isinstance(obj, dict):
        return {k: ('[redacted]' if isinstance(k, str) and _SECRET_KEY_RE.search(k) and k != 'auth_mode' else redact_settings(v))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact_settings(v) for v in obj]
    return obj


def _profiles(v, code):
    if not isinstance(v, list) or len(v) > 64 or any(not _clean_profile(x) for x in v):
        _bad(code)
    return list(dict.fromkeys(x.strip() for x in v))


def _engines(v, code):
    if not isinstance(v, list) or len(v) > 32 or any(not isinstance(x, str) or not _ENGINE_ID_RE.fullmatch(x) for x in v):
        _bad(code)
    return list(dict.fromkeys(v))


def _int(v, lo, hi, code):
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        _bad(code)
    return v


def validate_settings(doc) -> dict:
    """Check the keys this plugin owns; keep every other key as is. Raises HTTPException(422, 'settings.<code>')."""
    if not isinstance(doc, dict):
        _bad('notObject')
    if _secret_keys(doc):
        _bad('secret')
    out = dict(doc)
    out['schema_version'] = SETTINGS_SCHEMA
    if 'labels' in out:
        if not isinstance(out['labels'], dict) or len(out['labels']) > 64:
            _bad('labels')
        for k, v in out['labels'].items():
            if not _clean_profile(k) or (v != '' and not _clean_label(v)):
                _bad('labels')
        out['labels'] = {k: v.strip() for k, v in out['labels'].items() if v.strip()}
    for key, limit in (('coordinator_label', 40), ('pilot_name', 120)):
        if key in out and (not isinstance(out[key], str) or (out[key].strip() and not _clean_label(out[key], limit))):
            _bad(key)
    if 'default_coordinator_bot' in out and out['default_coordinator_bot'] != '' and not _clean_profile(out['default_coordinator_bot']):
        _bad('default_coordinator_bot')
    for key in ('default_bots', 'hidden_bots'):
        if key in out:
            out[key] = _profiles(out[key], key)
    if 'language' in out and out['language'] not in ('', 'en', 'fr'):
        _bad('language')
    if 'media_roots' in out:
        roots = out['media_roots']
        if not isinstance(roots, list) or len(roots) > 16 or any(
                not isinstance(r, str) or not r.strip().startswith('/') or len(r) > WORKDIR_LIMIT
                or any(ord(c) < 32 for c in r) or '..' in Path(r.strip()).parts for r in roots):
            _bad('media_roots')
    if 'mandates' in out:
        m = out['mandates']
        if not isinstance(m, dict) or ('return_to_bot_chat' in m and not isinstance(m['return_to_bot_chat'], bool)):
            _bad('mandates')
    if 'delegation' in out:
        d = out['delegation']
        if not isinstance(d, dict):
            _bad('delegation')
        if 'max_auto_rounds' in d:
            _int(d['max_auto_rounds'], 1, 20, 'delegation')
        if 'autonomy' in d and d['autonomy'] not in AUTONOMY_LEVELS:
            _bad('delegation')
    if 'harnesses' in out:
        h = out['harnesses']
        if not isinstance(h, dict):
            _bad('harnesses')
        if 'enabled' in h:
            h['enabled'] = _engines(h['enabled'], 'harnesses')
        if 'default' in h and (not isinstance(h['default'], str) or not _ENGINE_ID_RE.fullmatch(h['default'])):
            _bad('harnesses')
        if 'on_unavailable' in h and h['on_unavailable'] not in HARNESS_ON_UNAVAILABLE:
            _bad('harnesses')
        if 'permission' in h and h['permission'] not in HARNESS_PERMISSIONS:
            _bad('harnesses')
        if 'claude_binding' in h and h['claude_binding'] not in ('', None) and (
                not isinstance(h['claude_binding'], str) or not re.fullmatch('[0-9a-f]{64}', h['claude_binding'])):
            _bad('harnesses')
        engines = h.get('engines', {})
        if not isinstance(engines, dict) or len(engines) > 32 or any(not _ENGINE_ID_RE.fullmatch(str(k)) or not isinstance(v, dict) for k, v in engines.items()):
            _bad('engines')
        for e in engines.values():
            if 'auth_mode' in e and e['auth_mode'] not in ('subscription', 'api'):
                _bad('engines')
            if 'env_pass' in e and (not isinstance(e['env_pass'], list) or len(e['env_pass']) > 32
                                    or any(not isinstance(n, str) or not _ENV_NAME_RE.fullmatch(n) or n.startswith('HERMES_') for n in e['env_pass'])):
                _bad('env_pass')
            if 'max_turns' in e:
                _int(e['max_turns'], 1, 500, 'engines')
            if 'permission' in e and e['permission'] not in HARNESS_PERMISSIONS:
                _bad('engines')
            if 'transport' in e and e['transport'] not in ('print', 'acp'):
                _bad('engines')
            for k in ('binary', 'model'):
                if k in e and (not isinstance(e[k], str) or len(e[k]) > 300 or any(ord(c) < 32 for c in e[k])):
                    _bad('engines')
            if e.get('binary') and (not e['binary'].startswith('/') or '..' in Path(e['binary']).parts):
                _bad('binary')
    if 'agents' in out:
        a = out['agents']
        if not isinstance(a, dict) or len(a) > 64:
            _bad('agents')
        for k, v in a.items():
            if not _clean_profile(k) or not isinstance(v, dict):
                _bad('agents')
            if v.get('harness') not in (None, '') and (not isinstance(v['harness'], str) or not _ENGINE_ID_RE.fullmatch(v['harness'])):
                _bad('agents')
            if 'harnesses' in v:
                v['harnesses'] = _engines(v['harnesses'], 'agents')
            if v.get('permission') not in (None, '') and v['permission'] not in HARNESS_PERMISSIONS:
                _bad('agents')
    text = json.dumps(out, ensure_ascii=False, indent=2)
    if len(text.encode('utf-8')) > LIMIT:
        _bad('tooLarge')
    return out


class _SettingsLock:
    def __init__(self, dir_fd: int):
        self.dir_fd = dir_fd

    def __enter__(self):
        self.fd = os.open(SETTINGS_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=self.dir_fd)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        try:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
        finally:
            os.close(self.fd)


def _read_bytes(dir_fd: int, name: str) -> bytes | None:
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    except OSError:
        raise HTTPException(403, 'settings.unreadable') from None
    with os.fdopen(fd, 'rb') as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size > LIMIT:
            raise HTTPException(403, 'settings.unreadable')
        return f.read(LIMIT + 1)


def _put_bytes(dir_fd: int, name: str, data: bytes) -> None:
    temp = '.st-' + uuid.uuid4().hex + '.tmp'
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        os.fsync(dir_fd)
    finally:
        try:
            os.unlink(temp, dir_fd=dir_fd)
        except FileNotFoundError:
            pass


def settings_doc(dir_fd: int) -> dict:
    """The raw settings document as the page edits it (unknown keys included) + its revision."""
    raw = _read_bytes(dir_fd, SETTINGS_FILE)
    doc, valid = {}, True
    if raw is not None:
        try:
            doc = json.loads(raw.decode('utf-8'))
            if not isinstance(doc, dict):
                doc, valid = {}, False
        except (ValueError, UnicodeDecodeError):
            doc, valid = {}, False
    version = doc.get('schema_version') if isinstance(doc.get('schema_version'), int) else (1 if raw is not None else 0)
    backups = {}
    for k, name in SETTINGS_BACKUPS.items():
        try:
            backups[k] = stat.S_ISREG(os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode)
        except OSError:
            backups[k] = False
    return {'settings': doc, 'sha256': hashlib.sha256(raw).hexdigest() if raw is not None else None, 'exists': raw is not None,
            'valid': valid, 'schema_version': version, 'latest_schema': SETTINGS_SCHEMA, 'backups': backups}


def write_settings(dir_fd: int, doc, expected: str | None) -> dict:
    clean = validate_settings(doc)
    data = (json.dumps(clean, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    with _SettingsLock(dir_fd):
        raw = _read_bytes(dir_fd, SETTINGS_FILE)
        if (hashlib.sha256(raw).hexdigest() if raw is not None else None) != expected:
            raise HTTPException(409, 'Revision conflict; reread before explicit retry')
        if raw is not None:
            try:
                old = json.loads(raw.decode('utf-8'))
            except (ValueError, UnicodeDecodeError):
                old = None
            first_v2 = not (isinstance(old, dict) and isinstance(old.get('schema_version'), int) and old['schema_version'] >= 2)
            if first_v2 and _read_bytes(dir_fd, SETTINGS_BACKUPS['v1']) is None:
                _put_bytes(dir_fd, SETTINGS_BACKUPS['v1'], raw)    # the original v1 file, kept once and for good
            _put_bytes(dir_fd, SETTINGS_BACKUPS['previous'], raw)
        _put_bytes(dir_fd, SETTINGS_FILE, data)
        return settings_doc(dir_fd)


def restore_settings(dir_fd: int, which: str, expected: str | None) -> dict:
    name = SETTINGS_BACKUPS.get(which)
    if not name:
        _bad('backup')
    with _SettingsLock(dir_fd):
        raw = _read_bytes(dir_fd, SETTINGS_FILE)
        if (hashlib.sha256(raw).hexdigest() if raw is not None else None) != expected:
            raise HTTPException(409, 'Revision conflict; reread before explicit retry')
        backup = _read_bytes(dir_fd, name)
        if backup is None:
            raise HTTPException(404, 'settings.noBackup')
        if raw is not None:
            _put_bytes(dir_fd, SETTINGS_BACKUPS['previous'], raw)   # restoring is itself reversible
        _put_bytes(dir_fd, SETTINGS_FILE, backup)
        return settings_doc(dir_fd)


class BotSkill(BaseModel):
    model_config = ConfigDict(extra='forbid')
    profile: str = Field(max_length=64)
    enabled: bool


class InboxEnabled(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: bool


class CheckBinary(BaseModel):
    harness: str
    path: str


class KanbanLookup(BaseModel):
    ids: list[str] = Field(default_factory=list, max_length=64)


class ThreadMessage(BaseModel):
    model_config = ConfigDict(extra='forbid')
    text: str = Field(max_length=20000)
    interrupt: bool = False
    ref: str | None = Field(default=None, max_length=64, pattern=r'^[A-Za-z0-9._:-]+$')


class ThreadSteer(BaseModel):
    model_config = ConfigDict(extra='forbid')
    text: str = Field(max_length=20000)
    ref: str | None = Field(default=None, max_length=64, pattern=r'^[A-Za-z0-9._:-]+$')


class ThreadEventsQuery(BaseModel):
    model_config = ConfigDict(extra='forbid')
    since: dict[str, int] = Field(default_factory=dict, max_length=60)


class ThreadApproval(BaseModel):
    model_config = ConfigDict(extra='forbid')
    run: str = Field(max_length=64)
    request_id: str = Field(max_length=128)
    decision: str = Field(pattern=r'^(allow_once|allow_always|deny)$')


class ThreadPrCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    title: str = Field(default='', max_length=200)
    body: str = Field(default='', max_length=16000)
    draft: bool = True


# Native Hermes Kanban, READ-ONLY. A thread links to a card only by the card's exact id (t_ + 8 hex,
# as hermes_cli.kanban_db mints them) found in the thread's own messages; nothing is matched by title.
# The board databases are opened `mode=ro` (no init, no migration, no write); boards come from the
# native list_boards(). If the Kanban module or a database is not there, the card is simply not shown.
KANBAN_ID = re.compile(r'^t_[0-9a-f]{8}$')
KANBAN_MAX = 12
KANBAN_FIELDS = ('id', 'title', 'status', 'assignee', 'branch_name')


def _kanban_module():
    try:
        from hermes_cli import kanban_db  # type: ignore
        return kanban_db
    except Exception:
        return None


def kanban_lookup(ids, kb=None):
    import sqlite3
    from urllib.parse import quote
    wanted = []
    for i in ids or []:
        if isinstance(i, str) and KANBAN_ID.match(i) and i not in wanted:
            wanted.append(i)
    wanted = wanted[:KANBAN_MAX]
    kb = kb or _kanban_module()
    if kb is None:
        return {'available': False, 'reason': 'kanban.unavailable', 'tasks': []}
    if not wanted:
        return {'available': True, 'tasks': []}
    try:
        slugs = [b.get('slug') for b in kb.list_boards(include_archived=False) if isinstance(b, dict) and b.get('slug')]
    except Exception:
        slugs = []
    default = getattr(kb, 'DEFAULT_BOARD', 'default')
    if default not in slugs:
        slugs.insert(0, default)
    found, missing = {}, set(wanted)
    for slug in slugs:
        if not missing:
            break
        try:
            path = Path(kb.kanban_db_path(slug))
        except Exception:
            continue
        if not path.is_file():
            continue
        try:
            con = sqlite3.connect('file:' + quote(str(path)) + '?mode=ro', uri=True, timeout=2)
        except Exception:
            continue
        try:
            con.row_factory = sqlite3.Row
            marks = ','.join('?' * len(missing))
            rows = con.execute('SELECT * FROM tasks WHERE id IN (' + marks + ')', tuple(missing)).fetchall()
        except Exception:
            rows = []
        finally:
            con.close()
        for r in rows:
            keys = r.keys()
            task = {k: (r[k] if k in keys else None) for k in KANBAN_FIELDS}
            task['board'] = slug
            found[task['id']] = task
            missing.discard(task['id'])
    return {'available': True, 'tasks': [found[i] for i in wanted if i in found]}


class SettingsPut(BaseModel):
    model_config = ConfigDict(extra='forbid')
    settings: dict
    expected_sha256: str | None = Field(default=None, max_length=64)


class SettingsRestore(BaseModel):
    model_config = ConfigDict(extra='forbid')
    backup: str = Field(max_length=20)
    expected_sha256: str | None = Field(default=None, max_length=64)



# -- Images produced by the bots (MEDIA:<path>) ---------------------------------------------------
# The bots answer `MEDIA:/abs/path.png` (the Hermes gateway's delivery convention). The file lives on
# THIS machine (where the sessions run), not on the Desktop that displays the chat. This read is
# deliberately narrow: images only (extension AND magic bytes), bounded size, and only under the
# project's own folders, the Hermes home and the roots this install lists in settings.json
# (`media_roots`). Never an arbitrary file read. Errors carry a `media.<code>` the Desktop translates.
MEDIA_LIMIT = 10 * 1024 * 1024
MEDIA_EXTS = frozenset(('.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp'))
_MEDIA_MAGIC = ((b'\x89PNG\r\n\x1a\n', 'image/png'), (b'\xff\xd8\xff', 'image/jpeg'), (b'GIF87a', 'image/gif'),
                (b'GIF89a', 'image/gif'), (b'BM', 'image/bmp'))


def _media_mime(head: bytes) -> str | None:
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return 'image/webp'
    return next((mime for magic, mime in _MEDIA_MAGIC if head.startswith(magic)), None)


def read_media(raw, roots, *, home: Path | None = None) -> dict:
    """Read one image under one of `roots` (absolute dirs). Returns {path, name, mime, bytes, data_url}."""
    if not isinstance(raw, str):
        raise HTTPException(422, 'media.invalid')
    text = raw.strip()
    if not text or len(text) > WORKDIR_LIMIT or any(ord(c) < 32 for c in text):
        raise HTTPException(422, 'media.invalid')
    if text.startswith('file://'):
        text = text[7:]
    if text == '~' or text.startswith('~/'):
        text = str(home or Path.home()) + text[1:]
    if not text.startswith('/') or '..' in Path(text).parts:
        raise HTTPException(422, 'media.invalid')
    if Path(text).suffix.lower() not in MEDIA_EXTS:
        raise HTTPException(415, 'media.notImage')
    real = os.path.realpath(text)
    allowed = [os.path.realpath(str(r)) for r in roots if r and os.path.isabs(str(r))]
    allowed = [r for r in allowed if r not in _EXACT_FORBIDDEN and not any(_within(r, d) for d in _INSIDE_FORBIDDEN)]
    if not any(_within(real, r) for r in allowed):
        raise HTTPException(403, 'media.outside')
    if Path(real).suffix.lower() not in MEDIA_EXTS:
        raise HTTPException(415, 'media.notImage')
    try:
        fd = os.open(real, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        raise HTTPException(404, 'media.notFound') from None
    except OSError:
        raise HTTPException(403, 'media.noAccess') from None
    with os.fdopen(fd, 'rb') as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise HTTPException(415, 'media.notImage')
        if st.st_size > MEDIA_LIMIT:
            raise HTTPException(413, 'media.tooLarge')
        data = f.read(MEDIA_LIMIT + 1)
    if len(data) > MEDIA_LIMIT:
        raise HTTPException(413, 'media.tooLarge')
    mime = _media_mime(data[:16])
    if not mime:
        raise HTTPException(415, 'media.notImage')
    return {'path': real, 'name': os.path.basename(real), 'mime': mime, 'bytes': len(data),
            'data_url': 'data:' + mime + ';base64,' + base64.b64encode(data).decode('ascii')}


class WriteFile(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    text: str = Field(max_length=LIMIT)
    expected_sha256: str | None


WORKDIR_LIMIT = 1024


class IntegrationPrepare(BaseModel):
    text: str = Field(default='', max_length=8000)


class NewProject(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    id: str = Field(min_length=1, max_length=63)
    name: str = Field(min_length=1, max_length=120)
    # Optional working folder chosen by the person (an existing folder, e.g. a repository they
    # already have). Empty = the folder managed by this plugin (<data>/projects/<id>).
    workdir: str = Field(default='', max_length=WORKDIR_LIMIT)
    # The project's ONE engine, chosen at creation (empty = the install default). Must be Hermes
    # Native or an engine enabled in Settings ▸ Harnesses; changed later in the project settings.
    engine: str = Field(default='', max_length=40)
    bot_mode: str = Field(default='off', pattern=r'^(off|thin|full)$')


class CheckFolder(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    path: str = Field(min_length=1, max_length=WORKDIR_LIMIT)


# ---------------------------------------------------------------------------
# Working folder of a project.
#
# A project's OWN files (project.json, CONTEXT.md) always stay in this plugin's data folder; they
# are never written into the working folder. The working folder is only where Hermes sessions of
# the project start (`cwd` of session.create, `--workdir` of its scheduled tasks). So pointing a
# project at an existing folder writes nothing there, and changing it moves, copies or deletes
# nothing. The folder is checked HERE, on the machine that runs this backend and the sessions,
# never trusted from the client. Errors are stable codes the Desktop translates.
_INSIDE_FORBIDDEN = ('/proc', '/sys', '/dev', '/boot', '/etc', '/bin', '/sbin', '/lib', '/lib32', '/lib64',
                     '/libx32', '/usr', '/run', '/System', '/private/etc', '/private/var')
_EXACT_FORBIDDEN = ('/', '/home', '/Users', '/var', '/tmp', '/opt', '/mnt', '/media', '/srv', '/Volumes',
                    '/private', '/private/tmp', '/root')
_HOME_PRIVATE = ('.hermes', '.ssh', '.gnupg', '.aws', '.kube', '.docker', '.config/gh')


def _within(p: str, root: str) -> bool:
    return p == root or p.startswith(root.rstrip('/') + '/')


def _git_info(folder: Path) -> dict | None:
    """Read-only peek at a repository in the folder: origin URL (credentials stripped) and branch.
    Plain file reads, no `git` process. None when the folder is not a repository."""
    dot = folder / '.git'
    try:
        if not dot.exists():
            return None
        if not dot.is_dir():
            return {'origin': '', 'branch': ''}   # worktree/submodule pointer: a repository, details elsewhere
        branch = ''
        head = (dot / 'HEAD').read_text(encoding='utf-8', errors='replace')[:300].strip()
        if head.startswith('ref: refs/heads/'):
            branch = head[len('ref: refs/heads/'):]
        origin, section = '', ''
        for line in (dot / 'config').read_text(encoding='utf-8', errors='replace')[:LIMIT].splitlines():
            line = line.strip()
            if line.startswith('['):
                section = line
            elif section == '[remote "origin"]' and line.replace(' ', '').startswith('url='):
                origin = line.split('=', 1)[1].strip()
                break
        origin = re.sub(r'^(https?://)[^/@]*@', r'\1', origin)   # never echo a token embedded in the URL
        if any(ord(c) < 32 for c in origin + branch):
            origin, branch = '', ''
        return {'origin': origin[:300], 'branch': branch[:200]}
    except OSError:
        return {'origin': '', 'branch': ''}


def check_workdir(raw, *, data_root: Path, home: Path | None = None) -> dict:
    """Validate a working folder; returns its canonical form. Raises HTTPException(422, '<code>')."""
    if not isinstance(raw, str):
        raise HTTPException(422, 'workdir.invalid')
    text = raw.strip()
    if not text or len(text) > WORKDIR_LIMIT or any(ord(c) < 32 for c in text):
        raise HTTPException(422, 'workdir.invalid')
    home = Path(home or Path.home())
    if text == '~' or text.startswith('~/'):
        text = str(home) + text[1:]
    if not text.startswith('/'):
        raise HTTPException(422, 'workdir.relative')
    if '..' in Path(text).parts:
        raise HTTPException(422, 'workdir.invalid')
    real = os.path.realpath(text)
    if not os.path.exists(real):
        raise HTTPException(422, 'workdir.notFound')
    if not os.path.isdir(real):
        raise HTTPException(422, 'workdir.notDir')
    if not os.access(real, os.R_OK | os.X_OK):
        raise HTTPException(422, 'workdir.noAccess')
    home_real = os.path.realpath(str(home))
    exact = {*_EXACT_FORBIDDEN, home_real, os.path.dirname(home_real)}
    if real in exact or any(_within(real, d) for d in _INSIDE_FORBIDDEN):
        raise HTTPException(422, 'workdir.dangerous')
    if any(_within(real, os.path.join(home_real, d)) for d in _HOME_PRIVATE):
        raise HTTPException(422, 'workdir.dangerous')
    data_real = os.path.realpath(str(data_root))
    if _within(real, data_real) or _within(data_real, real):
        raise HTTPException(422, 'workdir.reserved')
    return {'path': real, 'writable': os.access(real, os.W_OK), 'git': _git_info(Path(real))}


def _pid(pid: str) -> str:
    if not PID_RE.fullmatch(pid):
        raise HTTPException(422, 'Project id must be a lowercase slug (a-z 0-9 -)')
    return pid


def _name(name: str) -> str:
    if name not in FILES:
        raise HTTPException(403, 'Only CONTEXT.md, MEMORY.md and project.json are permitted')
    return name


def _unsafe_dir(what: str, path: Path, err: OSError, parent_fd: int | None = None) -> HTTPException:
    """403 that names the path and the rule it broke, so the person can fix it without reading code.
    The rule itself is unchanged: no symlink anywhere on the way, a real directory, readable."""
    import errno
    code = err.errno
    if code in (errno.ELOOP, errno.ENOTDIR) and parent_fd is not None:
        try:
            target = os.readlink(path.name, dir_fd=parent_fd)
        except OSError:
            target = None
        if target is not None:
            why = (f'{path} is a symbolic link (-> {target}); symbolic links are refused for safety. '
                   f'Put the real directory back at {path}, or set HERMES_PROJECTS_HOME to the real '
                   f'(non-link) path and restart the Desktop backend')
        else:
            why = f'{path} is not a directory'
    elif code == errno.ELOOP:
        why = f'{path} is a symbolic link; symbolic links are refused for safety'
    elif code == errno.ENOTDIR:
        why = f'{path} is not a directory'
    elif code == errno.ENOENT:
        why = f'{path} does not exist'
    elif code in (errno.EACCES, errno.EPERM):
        why = f'{path} is not accessible to user {_whoami()} (permission denied)'
    elif code == errno.EROFS:
        why = f'{path} is on a read-only file system'
    else:
        why = f'{path}: {os.strerror(code) if code else err}'
    return HTTPException(403, f'{what} is unavailable or unsafe: {why}')


def _whoami() -> str:
    try:
        import pwd
        return pwd.getpwuid(os.geteuid()).pw_name
    except (ImportError, KeyError, AttributeError):
        return str(getattr(os, 'geteuid', lambda: '?')())


def _open_base(base: Path, what: str = 'Projects base directory') -> int:
    """Open the base dir component by component, refusing any symlink on the way (as plugin_api.py)."""
    fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
    cur = Path('/')
    try:
        for part in base.parts[1:]:
            cur = cur / part
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nxt
        return fd
    except OSError as e:
        exc = _unsafe_dir(what, cur, e, fd)
        os.close(fd)
        raise exc from None


def _open_project(base_fd: int, pid: str) -> int:
    try:
        return os.open(pid, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=base_fd)
    except FileNotFoundError:
        raise HTTPException(404, 'Project absent') from None
    except OSError:
        raise HTTPException(403, 'Unsafe project directory') from None


def _read(dir_fd: int, name: str) -> dict:
    try:
        f = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    except FileNotFoundError:
        raise HTTPException(404, 'File absent') from None
    except OSError:
        raise HTTPException(403, 'Unsafe file') from None
    with os.fdopen(f, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise HTTPException(403, 'Only plain unlinked files')
        data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise HTTPException(413, 'File too large')
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        raise HTTPException(422, 'UTF-8 required') from None
    return {'name': name, 'text': text, 'sha256': hashlib.sha256(data).hexdigest()}


_integration_spec = _ilu.spec_from_file_location('pt_integration', Path(__file__).resolve().parent.parent / 'scripts' / 'pt_integration.py')
I = _ilu.module_from_spec(_integration_spec)
_integration_spec.loader.exec_module(I)
project_settings = I.project_settings


def _validate(name: str, text: str, pid: str) -> None:
    if len(text.encode('utf-8')) > LIMIT:
        raise HTTPException(413, 'File too large')
    if name in ('CONTEXT.md', 'MEMORY.md'):
        return
    try:
        data = json.loads(text)
    except ValueError:
        raise HTTPException(422, 'JSON required') from None
    if not isinstance(data, dict):
        raise HTTPException(422, 'Object required')
    if data.get('id') != pid:
        raise HTTPException(422, 'project.json id must match the project')
    if data.get('autonomy') not in (None, '', *AUTONOMY_LEVELS):
        raise HTTPException(422, 'autonomy.invalid: autonomy must be one of ' + ', '.join(AUTONOMY_LEVELS))
    if 'inbox_allowed_from' in data and M is not None and M.clean_allowed(data['inbox_allowed_from']) is None:
        raise HTTPException(422, 'inbox.allowedInvalid: inbox_allowed_from must be a list of at most %d lowercase profile ids'
                                 % M.ALLOWED_MAX)


PROJECT_LOCK = '.project.lock'


def _write(dir_fd: int, name: str, text: str, expected: str | None) -> dict:
    """Atomic compare-and-swap write. project.json is also written by scripts/project-retour.py (the
    Desktop-closed supervisor): both hold an flock on .project.lock around check-and-replace, so the
    compare-and-swap holds across processes."""
    if name != 'project.json':
        return _write_unlocked(dir_fd, name, text, expected)
    lk = os.open(PROJECT_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
    try:
        fcntl.flock(lk, fcntl.LOCK_EX)
        return _write_unlocked(dir_fd, name, text, expected)
    finally:
        os.close(lk)


def _write_unlocked(dir_fd: int, name: str, text: str, expected: str | None) -> dict:
    temp = '.mp-' + uuid.uuid4().hex + '.tmp'
    try:
        try:
            old = _read(dir_fd, name)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            old = None
        if (old['sha256'] if old else None) != expected:
            raise HTTPException(409, 'Revision conflict; reread before explicit retry')
        out = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
        with os.fdopen(out, 'wb') as stream:
            stream.write(text.encode('utf-8'))
            stream.flush()
            os.fsync(stream.fileno())
        if old is None:
            try:
                os.link(temp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd, follow_symlinks=False)
            except FileExistsError:
                raise HTTPException(409, 'File appeared; not replaced') from None
            os.unlink(temp, dir_fd=dir_fd)
        else:
            os.replace(temp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        os.fsync(dir_fd)
        return _read(dir_fd, name)
    finally:
        try:
            os.unlink(temp, dir_fd=dir_fd)
        except FileNotFoundError:
            pass


# ---------------------------------------------------------------------------
# Scheduled tasks = the native `hermes cron` primitive of the Hermes core.
#
# What the core offers (read on Hermes v0.23.6): jobs live in ~/.hermes/cron/jobs.json and are run
# by the GATEWAY's ticker, so they keep running with Desktop closed. A job delivers its result with
# `--deliver`: a platform, `bot-chat[:<profile>]` (a bot's Bot Chat) or `room:<id>[@<profile>]`.
# There is NO `session:<id>` target: a job cannot write into the coordinator SESSION of a project.
# There is no HTTP/RPC cron API a plugin can call either, so this backend drives the official CLI:
#   - reads go straight to jobs.json (read-only, never written here);
#   - every change (create, pause, resume, remove) runs `hermes cron <verb>` (argv list, no shell),
#     so the core keeps owning its own file format, locking and next-run computation.
# Before any create, the bridge reads `hermes cron create --help` and only passes the flags that
# this Hermes build advertises; if it cannot tag or deliver a job, it refuses and says exactly why.
# A project's jobs carry the name prefix `[project:<id>] `; jobs without it (the user's own cron
# jobs) are never listed, paused, resumed or removed by this plugin.
CRON_JOB_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$')
CRON_SCHEDULE_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9 */,:@?#-]{0,79}$')
CRON_PROMPT_LIMIT = 4000
CRON_NAME_LIMIT = 60
CRON_TIMEOUT = 20


def cron_tag(pid: str) -> str:
    return '[project:' + pid + '] '


def _first(d: dict, *keys):
    for k in keys:
        v = d.get(k)
        if v not in (None, ''):
            return v
    return None


def _scalar(v):
    """Schedule/time fields may be a string, a number or a small object ({expr|display|value})."""
    if isinstance(v, dict):
        v = _first(v, 'display', 'expr', 'expression', 'value', 'cron', 'every', 'at')
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    return v.strip()[:200] if isinstance(v, str) else None


def _usage_positionals(help_text: str, verb: str) -> list[str]:
    """Positionals in the order of the usage line, for argparse (`schedule prompt`) and click
    (`SCHEDULE PROMPT`) help alike. Bracketed groups (options) are removed first."""
    m = re.search(r'usage:\s*(.*?)(?:\n\s*\n|$)', help_text, re.I | re.S)
    if not m:
        return []
    line = ' '.join(m.group(1).split())
    cut = re.search(r'\b' + re.escape(verb) + r'\b', line)
    line = line[cut.end():] if cut else line
    prev = None
    while prev != line:
        prev, line = line, re.sub(r'\[[^\[\]]*\]', ' ', line)
    out = []
    for tok in line.split():
        tok = tok.strip('.<>{}()').lower()
        if tok and not tok.startswith('-') and re.fullmatch(r'[a-z_]+', tok) and tok != 'options':
            out.append(tok)
    return out


class CronBridge:
    """Thin adapter over the `hermes cron` CLI. `runner` and env are injectable for offline tests."""

    def __init__(self, cli: str | None = None, home: Path | None = None, runner=subprocess.run, env: dict | None = None):
        self._env = os.environ if env is None else env
        self._cli = cli
        self._home = home
        self._run = runner
        self._caps = None
        self._caps_at = 0.0

    # -- discovery ---------------------------------------------------------
    def disabled_reason(self) -> str:
        v = str(self._env.get('HERMES_PROJECTS_CRON', '')).strip().lower()
        return 'Disabled on this install (HERMES_PROJECTS_CRON=' + v + ')' if v in ('0', 'off', 'false', 'no') else ''

    def cli(self) -> str | None:
        if self._cli:
            return self._cli
        env = str(self._env.get('HERMES_CLI', '')).strip()
        if env:
            return env if os.path.isabs(env) else shutil.which(env)
        found = shutil.which('hermes')
        if found:
            return found
        guess = Path.home() / '.hermes' / 'hermes-agent' / 'venv' / 'bin' / 'hermes'
        return str(guess) if guess.is_file() else None

    def home(self) -> Path:
        if self._home:
            return Path(self._home)
        env = str(self._env.get('HERMES_HOME', '')).strip()
        if not env or not os.path.isabs(env):
            return Path.home() / '.hermes'
        p = Path(env)
        # A profile's backend runs with HERMES_HOME=<root>/profiles/<name>. Projects open from any
        # profile, so their scheduled tasks always live in the root home (the jobs the main gateway
        # ticks), never in whichever profile happened to be active in Desktop.
        return p.parent.parent if p.parent.name == 'profiles' and not p.name.startswith('.') else p

    def jobs_file(self) -> Path:
        return self.home() / 'cron' / 'jobs.json'

    def _exec(self, args: list[str]) -> subprocess.CompletedProcess:
        cli = self.cli()
        if not cli:
            raise HTTPException(503, 'The `hermes` command was not found on the backend machine (HERMES_CLI not set)')
        try:
            return self._run([cli, 'cron', *args], capture_output=True, text=True, timeout=CRON_TIMEOUT,
                             stdin=subprocess.DEVNULL, env={**self._env, 'HERMES_HOME': str(self.home())}, check=False)
        except subprocess.TimeoutExpired:
            raise HTTPException(504, '`hermes cron ' + args[0] + '` did not answer within ' + str(CRON_TIMEOUT) + ' s') from None
        except OSError as e:
            raise HTTPException(503, 'Cannot start `hermes cron`: ' + str(e)[:200]) from None

    def capabilities(self) -> dict:
        """What this Hermes build's `hermes cron` accepts, read from its own --help (cached 60 s)."""
        if self._caps is not None and time.monotonic() - self._caps_at < 60:
            return self._caps
        caps = {'available': False, 'reason': '', 'verb': None, 'positionals': [], 'flags': [], 'remove_yes': None}
        why = self.disabled_reason()
        if why:
            caps['reason'] = why
        elif not self.cli():
            caps['reason'] = 'The `hermes` command was not found on the backend machine, so `hermes cron` cannot be reached'
        else:
            try:
                for verb in ('create', 'add'):
                    out = self._exec([verb, '--help'])
                    text = (out.stdout or '') + '\n' + (out.stderr or '')
                    if out.returncode == 0 and 'usage' in text.lower():
                        caps['verb'] = verb
                        caps['positionals'] = _usage_positionals(text, verb)
                        caps['flags'] = sorted(set(re.findall(r'(?<![\w-])(--[a-z][a-z0-9-]*)', text)))
                        break
                if not caps['verb']:
                    caps['reason'] = 'This Hermes version offers neither `hermes cron create` nor `hermes cron add`'
                else:
                    flags, pos = set(caps['flags']), caps['positionals']
                    has_sched = 'schedule' in pos or '--schedule' in flags
                    has_prompt = 'prompt' in pos or '--prompt' in flags
                    if not (has_sched and has_prompt):
                        caps['reason'] = '`hermes cron ' + caps['verb'] + ' --help` exposes no recognised schedule/prompt field'
                    elif '--name' not in flags:
                        caps['reason'] = '`hermes cron ' + caps['verb'] + '` has no --name option, so project tasks cannot be tagged'
                    elif '--deliver' not in flags:
                        caps['reason'] = '`hermes cron ' + caps['verb'] + '` has no --deliver option, so results cannot be delivered to the coordinator bot'
                    else:
                        caps['available'] = True
                        rm = self._exec(['remove', '--help'])
                        rm_text = (rm.stdout or '') + (rm.stderr or '')
                        caps['remove_yes'] = next((f for f in ('--yes', '--force') if f in rm_text), None) or ('-y' if re.search(r'(?<![\w-])-y\b', rm_text) else None)
            except HTTPException as e:
                caps['reason'] = str(e.detail)
        self._caps, self._caps_at = caps, time.monotonic()
        return caps

    # -- reads -------------------------------------------------------------
    def all_jobs(self) -> list[dict]:
        path = self.jobs_file()
        try:
            st = os.stat(path)
            if not stat.S_ISREG(st.st_mode) or st.st_size > 4 * 1024 * 1024:
                raise HTTPException(503, 'The cron jobs file is unreadable (size or type)')
            raw = json.loads(path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as e:
            raise HTTPException(503, 'Cannot read ' + str(path) + ': ' + type(e).__name__) from None
        if isinstance(raw, dict):
            raw = raw.get('jobs', raw)
        if isinstance(raw, dict):
            items = [dict(v, id=v.get('id') or k) for k, v in raw.items() if isinstance(v, dict)]
        elif isinstance(raw, list):
            items = [v for v in raw if isinstance(v, dict)]
        else:
            items = []
        return items

    @staticmethod
    def normalize(job: dict, tag: str) -> dict:
        name = str(job.get('name') or '')
        paused = bool(job.get('paused')) or job.get('enabled') is False or str(job.get('state') or job.get('status') or '').lower() in ('paused', 'disabled')
        return {
            'id': str(_first(job, 'id', 'job_id') or ''),
            'name': name[len(tag):] if name.startswith(tag) else name,
            'schedule': _scalar(_first(job, 'schedule', 'cron', 'expr', 'every')) or '',
            'prompt': str(job.get('prompt') or '')[:CRON_PROMPT_LIMIT],
            'deliver': str(job.get('deliver') or ''),
            'paused': paused,
            'last_run': _scalar(_first(job, 'last_run_at', 'last_run', 'lastRun', 'last_run_time')),
            'next_run': _scalar(_first(job, 'next_run_at', 'next_run', 'nextRun', 'next_run_time')),
            'last_status': _scalar(_first(job, 'last_status', 'last_result', 'status')),
            'repeat': _scalar(job.get('repeat')),
        }

    def project_jobs(self, pid: str) -> list[dict]:
        tag = cron_tag(pid)
        return [self.normalize(j, tag) for j in self.all_jobs() if str(j.get('name') or '').startswith(tag)]

    # -- writes (always through the CLI) -------------------------------------
    def _check(self, out: subprocess.CompletedProcess, what: str):
        if out.returncode != 0:
            msg = ' '.join(((out.stderr or '') + ' ' + (out.stdout or '')).split())[-300:]
            raise HTTPException(422, 'hermes cron ' + what + ' refused: ' + (msg or 'exit code ' + str(out.returncode)))

    def create(self, pid: str, name: str, schedule: str, prompt: str, deliver: str, workdir: str | None) -> dict:
        caps = self.capabilities()
        if not caps['available']:
            raise HTTPException(501, caps['reason'] or 'hermes cron is unavailable')
        tagged = cron_tag(pid) + name
        if any(str(j.get('name') or '') == tagged for j in self.all_jobs()):
            raise HTTPException(409, 'A task of this project already has this name.')
        flags, pos = set(caps['flags']), caps['positionals']
        args = [caps['verb'], '--name=' + tagged, '--deliver=' + deliver]
        if workdir and '--workdir' in flags:
            args.append('--workdir=' + workdir)
        values = {'schedule': schedule, 'prompt': prompt}
        positional = [k for k in pos if k in values]
        for k in values:
            if k not in positional:
                args.append('--' + k + '=' + values[k])
        if positional:
            args += ['--', *[values[k] for k in positional]]
        self._check(self._exec(args), caps['verb'])
        found = [j for j in self.project_jobs(pid) if j['name'] == name]
        if not found:
            raise HTTPException(502, 'hermes cron answered OK but the task is missing from ' + str(self.jobs_file()))
        return found[-1]

    def act(self, pid: str, job_id: str, action: str) -> None:
        if action not in ('pause', 'resume', 'remove'):
            raise HTTPException(422, 'Unknown action.')
        if not CRON_JOB_ID_RE.fullmatch(job_id):
            raise HTTPException(422, 'Invalid task id.')
        if not any(j['id'] == job_id for j in self.project_jobs(pid)):
            # Never touch a job that does not carry this project's tag (the user's other cron jobs).
            raise HTTPException(404, 'No such task in this project.')
        caps = self.capabilities()
        if not caps['verb'] and not caps['available']:
            raise HTTPException(501, caps['reason'] or 'hermes cron is unavailable')
        args = [action, job_id]
        if action == 'remove' and caps.get('remove_yes'):
            args.insert(1, caps['remove_yes'])
        self._check(self._exec(args), action)


class NewSchedule(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    name: str = Field(min_length=1, max_length=CRON_NAME_LIMIT)
    schedule: str = Field(min_length=1, max_length=80)
    prompt: str = Field(min_length=1, max_length=CRON_PROMPT_LIMIT)


# -- Archive / delete a project --------------------------------------------
# Archive = a flag in project.json (hidden from the gallery, nothing removed, reversible).
# Delete  = never an rm -rf: the project's folder MANAGED BY THIS PLUGIN (<data>/projects/<id>:
# project.json, CONTEXT.md, views, inbox) is MOVED to <data>/.trash/<id>-<date>, after the
# project's own scheduled tasks (`[project:<id>] ` jobs) are removed through `hermes cron remove`.
# Never touched: the working folder chosen by the person (and its git repository), Hermes
# sessions (coordinator and threads stay in Chats, only detached), other cron jobs, the pilot.
TRASH_DIR = '.trash'
RUNNING_STATES = ('creating', 'active')


class ArchiveBody(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    archived: bool


class DeleteBody(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    confirm_name: str = Field(min_length=1, max_length=120)
    allow_running: bool = False


def project_sessions(doc: dict) -> list[dict]:
    """Hermes sessions referenced by a project (coordinator + threads). Read-only."""
    out = []
    main = doc.get('main') if isinstance(doc.get('main'), dict) else None
    if main and isinstance(main.get('session_id'), str) and main['session_id']:
        out.append({'key': 'main', 'session_id': main['session_id'][:200], 'bot': str(main.get('bot') or '')[:64],
                    'title': '', 'status': str(main.get('status') or '')[:40]})
    threads = doc.get('threads') if isinstance(doc.get('threads'), dict) else {}
    for key, rec in threads.items():
        if isinstance(rec, dict):
            sid = rec.get('session_id') or ((rec.get('harness_session') or {}).get('session_id') if isinstance(rec.get('harness_session'), dict) else '')
            out.append({'key': str(key)[:100], 'session_id': str(sid or '')[:200], 'bot': str(rec.get('bot') or '')[:64],
                        'title': str(rec.get('title') or '')[:200], 'status': str(rec.get('status') or '')[:40]})
    return out


# -- Bot inbox ---------------------------------------------------------------
# A trusted Hermes bot drops a task into a project's queue; Desktop drains it into the coordinator
# conversation as a message from the person (with the bot's name), and the coordinator delegates it
# as usual. Opt-in: the inbox is enabled only when a token is configured, either in the environment
# (HERMES_PROJECTS_INBOX_TOKEN) or in <data root>/inbox.token (mode 0600). The queue lives in a
# separate managed file (inbox.json, never served by get_file/put_file) and every read-modify-write
# holds an flock on .inbox.lock, shared with scripts/project-inbox.py which writes it locally.
def _load_mandates():
    # Shared with scripts/project-inbox.py and scripts/project-retour.py (one logic, three writers).
    path = Path(__file__).resolve().parent.parent / 'scripts' / 'pt_mandates.py'
    spec = _ilu.spec_from_file_location('hermes_projects_pt_mandates', path)
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


M = _load_mandates()


def _harness_sig(scripts: Path):
    """Path, size and mtime of the harness module and its engine modules: changes with any update."""
    out = []
    for f in sorted(scripts.glob('pt_harness*.py')):
        try:
            st = f.stat()
        except OSError:
            continue
        out.append((str(f), st.st_size, st.st_mtime_ns))
    return tuple(out)


def _load_harness():
    # Harness contract (scripts/pt_harness.py): the backend only READS the engines' status the
    # supervisor probed, and can force a light probe (detection + official sign-in status). It never runs a task.
    # A long-lived host (the gateway) re-imports this file when the plugin is reactivated after an update,
    # but keeps the modules it loaded before: reuse pt_harness only if it is THIS install's unchanged file,
    # otherwise drop it and its engine modules so the new code is what runs (seen on the GX10:
    # availability() got an unexpected keyword argument after 0.8.16 was activated).
    import sys as _sys
    scripts = Path(__file__).resolve().parent.parent / 'scripts'
    path = scripts / 'pt_harness.py'
    sig = _harness_sig(scripts)
    cached = _sys.modules.get('pt_harness')
    if cached is not None and getattr(cached, '_PT_SIG', None) == sig:
        return cached
    for name in [n for n in _sys.modules if n == 'pt_harness' or n.startswith('pt_harness_')]:
        _sys.modules.pop(name, None)
    spec = _ilu.spec_from_file_location('pt_harness', path)
    mod = _ilu.module_from_spec(spec)
    mod._PT_SIG = sig
    _sys.modules['pt_harness'] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception:
        _sys.modules.pop('pt_harness', None)
        raise
    return mod


try:
    HX = _load_harness()
except Exception:      # an older install without the module: the native path is unaffected
    HX = None


def _load_threads():
    """scripts/pt_threads.py (direct conversation with a live thread) and pt_runner_client.py, re-imported
    when their files change, like pt_harness. None on an install without them: the old thread view stays."""
    import sys as _sys
    scripts = Path(__file__).resolve().parent.parent / 'scripts'
    if HX is None or not (scripts / 'pt_threads.py').is_file():
        return None
    sig = tuple((str(f), f.stat().st_size, f.stat().st_mtime_ns)
                for f in (scripts / 'pt_threads.py', scripts / 'pt_runner_client.py') if f.is_file())
    cached = _sys.modules.get('pt_threads')
    if cached is not None and getattr(cached, '_PT_SIG', None) == sig and cached.HX is HX:
        return cached
    for name in ('pt_threads', 'pt_runner_client'):
        _sys.modules.pop(name, None)
    spec = _ilu.spec_from_file_location('pt_threads', scripts / 'pt_threads.py')
    mod = _ilu.module_from_spec(spec)
    mod._PT_SIG = sig
    _sys.modules['pt_threads'] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception:
        _sys.modules.pop('pt_threads', None)
        return None
    return mod


def _load_worktree():
    """scripts/pt_worktree.py (per-thread git worktrees), re-imported when its file changes."""
    import sys as _sys
    path = Path(__file__).resolve().parent.parent / 'scripts' / 'pt_worktree.py'
    if not path.is_file():
        return None
    st = path.stat()
    sig = (str(path), st.st_size, st.st_mtime_ns)
    cached = _sys.modules.get('pt_worktree')
    if cached is not None and getattr(cached, '_WT_SIG', None) == sig:
        return cached
    _sys.modules.pop('pt_worktree', None)
    spec = _ilu.spec_from_file_location('pt_worktree', path)
    mod = _ilu.module_from_spec(spec)
    mod._WT_SIG = sig
    _sys.modules['pt_worktree'] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception:
        _sys.modules.pop('pt_worktree', None)
        return None
    return mod


def public_harness_settings(raw) -> dict:
    """Harness settings as the Desktop sees them: ids, defaults, permission ceilings. The explicit MCP
    server definitions stay on the service side (only their names are shown)."""
    if HX is None:
        return {'enabled': ['hermes-native'], 'default': 'hermes-native', 'on_unavailable': 'ask', 'permission': 'workspace-write', 'engines': {}, 'agents': {}}
    g = HX.harness_settings(raw if isinstance(raw, dict) else {})
    for opts in g['engines'].values():
        if 'mcp_servers' in opts:
            opts['mcp_servers'] = sorted(map(str, opts['mcp_servers']))[:32]
    return g
INBOX_FILE = 'inbox.json'
INBOX_LOCK = '.inbox.lock'
INBOX_MAX = 50
INBOX_TEXT = 8 * 1024
INBOX_FROM_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,62}$')


def inbox_token(data_root: Path) -> str | None:
    env = os.environ.get('HERMES_PROJECTS_INBOX_TOKEN', '').strip()
    if env:
        return env
    try:
        fd = os.open(str(data_root / 'inbox.token'), os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    with os.fdopen(fd, 'rb') as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            return None
        tok = f.read(512).decode('utf-8', 'replace').strip()
    return tok or None


SKILL_NAME = 'project-threads-mandate'
SKILL_SRC = Path(__file__).resolve().parent.parent / 'skills' / SKILL_NAME / 'SKILL.md'


def hermes_root_home() -> Path:
    env = os.environ.get('HERMES_HOME', '').strip()
    if not env or not os.path.isabs(env):
        return Path.home() / '.hermes'
    p = Path(env)
    return p.parent.parent if p.parent.name == 'profiles' and not p.name.startswith('.') else p


def profile_home(profile: str) -> Path | None:
    """`default` = the root Hermes home; any other profile = <root>/profiles/<name> (must exist)."""
    if not _PROFILE_RE.fullmatch(profile or ''):
        return None
    root = hermes_root_home()
    home = root if profile == 'default' else root / 'profiles' / profile
    return home if home.is_dir() and not home.is_symlink() else None


def bot_skill_state(profile: str) -> dict:
    home = profile_home(profile)
    if home is None:
        return {'profile': profile, 'available': False, 'installed': False}
    dst = home / 'skills' / SKILL_NAME / 'SKILL.md'
    src = SKILL_SRC.read_text(encoding='utf-8') if SKILL_SRC.is_file() else None
    cur = dst.read_text(encoding='utf-8') if dst.is_file() and not dst.is_symlink() else None
    return {'profile': profile, 'available': src is not None, 'installed': cur is not None,
            'current': cur is not None and cur == src, 'edited': cur is not None and src is not None and cur != src
            and not cur.lstrip().startswith('---\nname: ' + SKILL_NAME)}


def set_bot_skill(profile: str, enabled: bool) -> dict:
    """Adds or removes ONLY the plugin's own skill file in that profile's skills folder. A copy the
    person edited by hand is never overwritten nor removed."""
    home = profile_home(profile)
    if home is None:
        raise HTTPException(404, 'profile.unknown')
    if not SKILL_SRC.is_file():
        raise HTTPException(503, 'skill.missing')
    src = SKILL_SRC.read_text(encoding='utf-8')
    d = home / 'skills' / SKILL_NAME
    dst = d / 'SKILL.md'
    if d.is_symlink() or dst.is_symlink():
        raise HTTPException(409, 'skill.unsafe')
    cur = dst.read_text(encoding='utf-8') if dst.is_file() else None
    if enabled:
        if cur is not None and cur != src and not cur.lstrip().startswith('---\nname: ' + SKILL_NAME):
            raise HTTPException(409, 'skill.edited')
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / '.SKILL.md.tmp'
        tmp.write_text(src, encoding='utf-8')
        os.replace(tmp, dst)
    elif cur is not None:
        if cur != src and not cur.lstrip().startswith('---\nname: ' + SKILL_NAME):
            raise HTTPException(409, 'skill.edited')
        dst.unlink()
        try:
            d.rmdir()
        except OSError:
            pass
    return bot_skill_state(profile)


def set_inbox_enabled(data_root: Path, enabled: bool) -> dict:
    """Turned on and off from the plugin settings, no command to type. On: a random secret is written to
    <data root>/inbox.token (0600), or a previously turned-off one is put back. Off: the file is renamed
    inbox.token.off (kept, nothing deleted). A token set in the environment cannot be turned off here."""
    if os.environ.get('HERMES_PROJECTS_INBOX_TOKEN', '').strip():
        if not enabled:
            raise HTTPException(409, 'inbox.env')
        return {'enabled': True, 'source': 'env'}
    on, off = data_root / 'inbox.token', data_root / 'inbox.token.off'
    if enabled:
        if inbox_token(data_root) is None:
            if off.is_file() and not off.is_symlink() and not on.exists():
                os.replace(off, on)
            if inbox_token(data_root) is None:
                if on.is_symlink():
                    raise HTTPException(409, 'inbox.unsafe')
                fd = os.open(str(on), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, 'w') as f:
                    f.write(secrets.token_urlsafe(32) + '\n')
            os.chmod(on, 0o600)
    elif on.exists() and not on.is_symlink():
        os.replace(on, off)
    return {'enabled': inbox_token(data_root) is not None, 'source': 'file'}


class _InboxLock:
    def __init__(self, dir_fd: int):
        self.dir_fd = dir_fd

    def __enter__(self):
        self.fd = os.open(INBOX_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=self.dir_fd)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        try:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
        finally:
            os.close(self.fd)


def read_inbox(dir_fd: int) -> dict:
    """Queue of a project: {items, seq, _sha}. Absent or damaged file = empty queue."""
    try:
        cur = _read(dir_fd, INBOX_FILE)
    except HTTPException as exc:
        if exc.status_code == 404:
            return {'items': [], 'seq': 0, '_sha': None}
        raise
    try:
        data = json.loads(cur['text'])
    except ValueError:
        data = {}
    data = data if isinstance(data, dict) else {}
    items = [i for i in data.get('items') or [] if isinstance(i, dict) and isinstance(i.get('id'), str)]
    seq = data.get('seq')
    return {'items': items, 'seq': seq if isinstance(seq, int) else 0, '_sha': cur['sha256']}


def write_inbox(dir_fd: int, inbox: dict) -> None:
    payload = json.dumps({'items': inbox['items'], 'seq': inbox['seq']}, ensure_ascii=False, indent=1)
    if len(payload.encode('utf-8')) > LIMIT:
        raise HTTPException(413, 'Inbox file too large')
    _write(dir_fd, INBOX_FILE, payload, inbox.get('_sha'))


def inbox_item(sender: str, text: str, chantier: str = '') -> dict:
    return {'id': 'in-' + uuid.uuid4().hex[:12], 'from': sender, 'text': text, 'chantier': chantier,
            'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}


class InboxPost(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, populate_by_name=True)
    sender: str = Field(alias='from', min_length=1, max_length=63)
    text: str = Field(min_length=1, max_length=INBOX_TEXT)
    chantier: str | None = Field(default=None, max_length=63)
    idempotency_key: str | None = Field(default=None, max_length=128)
    source: str | None = Field(default=None, max_length=63)


class InboxClaim(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    holder: str = Field(min_length=1, max_length=80)


class InboxRelease(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    id: str = Field(min_length=1, max_length=40)
    holder: str = Field(min_length=1, max_length=80)
    error: str | None = Field(default=None, max_length=300)


class InboxAck(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    ids: list[str] = Field(max_length=INBOX_MAX)
    holder: str | None = Field(default=None, max_length=80)
    ref: str | None = Field(default=None, max_length=80)


def supervisor_status(data_root: Path) -> dict:
    """What the Desktop-closed supervisor (scripts/project-retour.py, a native `hermes cron` job) last
    did: heartbeat of its lease and its last pass summary. `active` = a pass ran in the last 5 minutes."""
    out = {'active': False, 'heartbeat_at': None, 'version': None, 'last_pass': None}
    for name, key in (('supervisor.lease', 'lease'), ('supervisor.status.json', 'status')):
        try:
            fd = os.open(str(data_root / name), os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, 'rb') as f:
                data = json.loads(f.read(8192).decode('utf-8'))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if key == 'lease':
            out['heartbeat_at'] = str(data.get('heartbeat_at') or '')[:40] or None
            out['version'] = str(data.get('version') or '')[:40] or None
        else:
            out['last_pass'] = {k: data.get(k) for k in ('started_at', 'finished_at', 'threads_started') if k in data}
    hb = out['heartbeat_at']
    if hb:
        try:
            import calendar
            out['active'] = time.time() - calendar.timegm(time.strptime(hb, '%Y-%m-%dT%H:%M:%SZ')) < 300
        except ValueError:
            pass
    return out


def make_router(base: Path, *, keep_pilot: bool = False, bootstrap_from: Path | None = None,
                cron: CronBridge | None = None, home: Path | None = None) -> APIRouter:
    base = Path(base)
    cron = cron or CronBridge()
    if not base.is_absolute() or '..' in base.parts:
        raise ValueError('Projects base must be an absolute path without ".."')
    router = APIRouter()
    lock = threading.RLock()

    pilot = base.parent / 'test'
    settings = lambda: load_settings(base.parent)
    workdir_check = lambda raw: check_workdir(raw, data_root=base.parent, home=home)

    def open_data():
        if bootstrap_from is None:
            return _open_base(base)
        parts = base.relative_to(bootstrap_from).parts
        fd = _open_base(bootstrap_from, 'Projects data directory')
        cur = bootstrap_from
        try:
            for part in parts:
                cur = cur / part
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = nxt
        except OSError as e:
            exc = _unsafe_dir('Projects data directory', cur, e, fd)
            os.close(fd)
            raise exc from None
        return fd

    def has_pilot():
        return keep_pilot and pilot.is_dir() and not pilot.is_symlink()

    def open_project(fd, pid):
        return _open_base(pilot) if pid == 'test' and has_pilot() else _open_project(fd, pid)

    @router.get('/status')
    def status():
        with lock:
            fd = open_data()
            try:
                ids = sorted(e for e in os.listdir(fd) if PID_RE.fullmatch(e)
                             and stat.S_ISDIR(os.stat(e, dir_fd=fd, follow_symlinks=False).st_mode))
            finally:
                os.close(fd)
        # Read on every call: a frontend-only update changes plugin.yaml without re-importing this module.
        return {'plugin': 'hermes-projects', 'version': _plugin_version(), 'multiproject': True, 'machine': socket.gethostname(),
                'update_url': PLUGIN_UPDATE_URL,
                'root': str(base), 'legacy_root': str(pilot) if has_pilot() else None, 'files': sorted(FILES), 'projects': ids,
                'settings': settings(), 'workdir': True, 'lifecycle': True, 'media': True, 'inbox_enabled': inbox_token(base.parent) is not None, 'inbox_claim': True, 'settings_page': SETTINGS_SCHEMA,
                'supervisor': supervisor_status(base.parent), 'live_threads': _load_threads() is not None}

    # -- Settings page (Settings ▸ Plugins ▸ Project Threads) --------------------------------------
    def open_root():
        try:
            return _open_base(base.parent)
        except (HTTPException, OSError):
            raise HTTPException(403, 'settings.unreadable') from None

    @router.get('/settings')
    def get_settings():
        fd = open_root()
        try:
            return settings_doc(fd)
        finally:
            os.close(fd)

    @router.put('/settings')
    def put_settings(body: SettingsPut):
        fd = open_root()
        try:
            return write_settings(fd, body.settings, body.expected_sha256)
        finally:
            os.close(fd)

    @router.post('/settings/restore')
    def post_settings_restore(body: SettingsRestore):
        fd = open_root()
        try:
            return restore_settings(fd, body.backup, body.expected_sha256)
        finally:
            os.close(fd)

    @router.get('/settings/export')
    def export_settings():
        """Configuration to share or attach to a bug report: never a secret, never the inbox token."""
        fd = open_root()
        try:
            doc = settings_doc(fd)
        finally:
            os.close(fd)
        return {'exported_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'plugin': 'hermes-projects',
                'version': PLUGIN_VERSION, 'schema_version': doc['schema_version'], 'settings': redact_settings(doc['settings']),
                'inbox_enabled': inbox_token(base.parent) is not None, 'supervisor': supervisor_status(base.parent), 'live_threads': _load_threads() is not None}

    @router.get('/harnesses')
    def harnesses():
        if HX is None:
            raise HTTPException(503, 'harness module missing')
        return HX.public_status(base.parent)

    @router.get('/bots/skill')
    def bots_skill(profiles: str = ''):
        names = [x for x in profiles.split(',') if _PROFILE_RE.fullmatch(x)][:64]
        return {'skill': SKILL_NAME, 'available': SKILL_SRC.is_file(), 'profiles': [bot_skill_state(n) for n in names]}

    @router.post('/bots/skill')
    def bots_skill_set(body: BotSkill):
        return set_bot_skill(body.profile, body.enabled)

    @router.post('/inbox/enabled')
    def inbox_enabled(body: InboxEnabled):
        # The bot inbox switch of the settings page (the token never leaves the machine).
        data = base.parent
        data.mkdir(parents=True, exist_ok=True)
        return set_inbox_enabled(data, body.enabled)

    @router.post('/harnesses/probe')
    def harnesses_probe():
        # Detection + official sign-in status of the ENABLED engines (no task, no quota used).
        if HX is None:
            raise HTTPException(503, 'harness module missing')
        try:
            raw = json.loads((base.parent / SETTINGS_FILE).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            raw = {}
        with lock:
            HX.availability(raw if isinstance(raw, dict) else {}, base.parent, force=True, every=True)
        return HX.public_status(base.parent)

    models_cache = {}

    @router.get('/harnesses/{harness}/models')
    def harness_models(harness: str, refresh: bool = False):
        # The engine's OWN model catalog, read from its CLI when it has one (`codex debug models`,
        # `agy models`), cached 10 min. No list is kept in the plugin; no task is run, no quota used.
        if HX is None:
            raise HTTPException(503, 'harness module missing')
        if harness not in HX.KNOWN or harness == HX.NATIVE:
            raise HTTPException(422, 'harness.unknown')
        hit = models_cache.get(harness)
        if refresh:
            models_cache.pop(harness, None)
            hit = None
        if hit and time.time() - hit[0] < 600:
            return hit[1]
        try:
            raw = json.loads((base.parent / SETTINGS_FILE).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            raw = {}
        try:
            out = HX.adapter(harness, raw if isinstance(raw, dict) else {}).list_models()
        except HX.HarnessError as e:
            out = {'source': 'none', 'command': None, 'models': [], 'efforts': None, 'effort_flag': False, 'error': str(e)[:200]}
        out['harness'] = harness
        if out.get('models') and not out.get('error'):
            models_cache[harness] = (time.time(), out)
        return out

    @router.post('/harnesses/check-binary')
    def harnesses_check_binary(body: CheckBinary):
        # A path the person typed for one engine: absolute, exists, executable; ONLY `<path> --version`
        # is run (nothing installed, nothing saved here: the page saves it through PUT /settings).
        if HX is None:
            raise HTTPException(503, 'harness module missing')
        if body.harness not in HX.KNOWN or body.harness == HX.NATIVE:
            raise HTTPException(422, 'harness.unknown')
        return HX.check_binary(body.path)

    @router.post('/kanban/lookup')
    def kanban_cards(body: KanbanLookup):
        # Read-only: the native Kanban cards whose exact ids the thread cited. Never writes.
        return kanban_lookup(body.ids)

    @router.post('/workdir/check')
    def check_folder(body: CheckFolder):
        """Check a candidate working folder on THIS machine (where the sessions run). Read-only."""
        return {**workdir_check(body.path), 'machine': socket.gethostname()}

    def pilot_name():
        cfg = settings()
        if cfg['pilot_name']:
            return cfg['pilot_name']
        try:
            pfd = _open_base(pilot)
            try:
                pj = _read(pfd, 'project.json')
            finally:
                os.close(pfd)
            name = json.loads(pj['text']).get('name') if pj else None
            if isinstance(name, str) and name.strip():
                return name.strip()[:120]
        except (HTTPException, ValueError, OSError):
            pass
        return 'Projet d’origine'

    def _session_of(doc):
        # Stored id of the project's coordinator session (read-only), so the Desktop can pin it in Chats.
        main = doc.get('main') if isinstance(doc, dict) else None
        sid = main.get('session_id') if isinstance(main, dict) else None
        return sid if isinstance(sid, str) and 0 < len(sid) <= 200 else None

    def _doc_of(opener):
        try:
            pfd = opener()
        except (HTTPException, OSError):
            return None
        try:
            pj = _read(pfd, 'project.json')
            doc = json.loads(pj['text']) if pj else None
            return doc if isinstance(doc, dict) else None
        except (HTTPException, ValueError, OSError):
            return None
        finally:
            os.close(pfd)

    def _text(v, cap):
        return v.strip()[:cap] if isinstance(v, str) else ''

    def _card_harness(doc):
        # Project default engine (project.json defaults.harness), shown as a badge when not native.
        d = doc.get('defaults') if isinstance(doc.get('defaults'), dict) else {}
        h = d.get('harness')
        return h if isinstance(h, str) and _ENGINE_ID_RE.fullmatch(h) else ''

    def _card(doc):
        # Read-only gallery summary of a project: what the card shows (goal, folder, repo, coordinator,
        # thread states, last activity). Raw thread states: the Desktop buckets them (one rule, in JS).
        if not isinstance(doc, dict):
            return {}
        threads = doc.get('threads') if isinstance(doc.get('threads'), dict) else {}
        stamps = [doc.get('created_at'), doc.get('context_updated_at')]
        main = doc.get('main') if isinstance(doc.get('main'), dict) else {}
        stamps.append(main.get('updated_at'))
        rows = []
        for rec in list(threads.values())[:200]:
            if not isinstance(rec, dict):
                continue
            stamps.append(rec.get('updated_at'))
            rows.append({'status': _text(rec.get('status'), 40), 'review': _text(rec.get('review'), 40), 'unread': rec.get('unread') is True, 'archived': bool(rec.get('archived'))})
        stamps = [x for x in stamps if isinstance(x, str) and 0 < len(x) <= 40]
        return {'goal': _text(doc.get('goal'), 400), 'icon': _text(doc.get('icon'), 16),
                'workdir': _text(doc.get('workdir'), 400), 'repo_url': _text(doc.get('repo_url'), 300),
                'repo_branch': _text(doc.get('repo_branch'), 120), 'coordinator_bot': _text(doc.get('coordinator_bot'), 64),
                'updated_at': max(stamps) if stamps else '', 'threads': rows, 'paused': doc.get('paused') is True,
                'harness': _card_harness(doc)}

    @router.get('/projects')
    def list_projects():
        with lock:
            fd = open_data()
            coord_name = settings()['coordinator_label'] or 'coordinator'
            try:
                out = []
                if has_pilot():
                    pdoc = _doc_of(lambda: open_project(fd, 'test'))
                    out.append({**_card(pdoc), 'id': 'test', 'name': pilot_name(), 'coordinator': 'default', 'session': _session_of(pdoc)})
                for e in sorted(os.listdir(fd)):
                    if e == 'test' or not PID_RE.fullmatch(e) or not stat.S_ISDIR(os.stat(e, dir_fd=fd, follow_symlinks=False).st_mode):
                        continue
                    name = e
                    try:
                        pfd = _open_project(fd, e)
                        try:
                            pj = _read(pfd, 'project.json')
                        finally:
                            os.close(pfd)
                        if not pj:
                            continue
                        doc = json.loads(pj['text'])
                        name = (doc.get('name') or e)
                    except (HTTPException, ValueError, OSError):
                        continue
                    out.append({**_card(doc), 'id': e, 'name': name, 'coordinator': coord_name, 'session': _session_of(doc),
                                'archived': doc.get('archived') is True})
                return {'projects': out}
            finally:
                os.close(fd)

    @router.post('/projects')
    def create(body: NewProject):
        pid = _pid(body.id)
        name = body.name.strip()
        if pid == 'test' or not name or any(ord(c) < 32 for c in name):
            raise HTTPException(422, 'Reserved or invalid project name or id')
        workdir = workdir_check(body.workdir)['path'] if body.workdir.strip() else ''
        with lock:
            fd = open_data()
            stage = '.new-' + uuid.uuid4().hex
            try:
                try:
                    os.stat(pid, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise HTTPException(409, 'Project already exists')
                os.mkdir(stage, 0o700, dir_fd=fd)
                pfd = _open_project(fd, stage)
                try:
                    # Seed from this install's settings.json; neutral defaults otherwise. An empty
                    # roster is filled by the Desktop with the bots routable on its connection, and
                    # an empty coordinator_bot means the main `default` profile.
                    cfg = settings()
                    coord = cfg['default_coordinator_bot']
                    bots = [b for b in cfg['default_bots'] if b != coord and b not in cfg['hidden_bots']]
                    seed = {'id': pid, 'name': name, 'version': PLUGIN_VERSION,
                            'bots': bots, 'default_bot': bots[0] if bots else '',
                            'coordinator_bot': coord, 'threads': {}, 'main': None,
                            'settings': {'kanban_integration': 'off', 'bot_mode': body.bot_mode}}
                    if workdir:
                        seed['workdir'] = workdir
                    # One engine per project: a new project starts on the install's default engine
                    # (Hermes Native unless changed in Settings ▸ Harnesses). Existing projects are not touched.
                    hs = public_harness_settings(cfg)
                    engine = (hs.get('default') or 'hermes-native')
                    if body.engine:
                        if body.engine != 'hermes-native' and body.engine not in (hs.get('enabled') or []):
                            raise HTTPException(422, 'engine.notEnabled')
                        engine = body.engine
                    if engine and engine != 'hermes-native':
                        seed['defaults'] = {'harness': engine}
                    _write(pfd, 'project.json', json.dumps(seed, indent=2), None)
                    _write(pfd, 'CONTEXT.md', '# ' + name + '\n', None)
                    files = {n: _read(pfd, n) if n != 'MEMORY.md' else None for n in sorted(FILES)}
                    os.rename(stage, pid, src_dir_fd=fd, dst_dir_fd=fd)
                    return {'project': pid, 'files': files}
                finally:
                    try:
                        for file in FILES:
                            try:
                                os.unlink(stage + '/' + file, dir_fd=fd)
                            except FileNotFoundError:
                                pass
                        os.rmdir(stage, dir_fd=fd)
                    except FileNotFoundError:
                        pass
                    os.close(pfd)
            finally:
                os.close(fd)

    @router.get('/projects/{project}')
    def inventory(project: str):
        pid = _pid(project)
        with lock:
            fd = open_data()
            try:
                pfd = open_project(fd, pid)
                try:
                    files = {}
                    for name in sorted(FILES):
                        try:
                            files[name] = _read(pfd, name)
                        except HTTPException as exc:
                            if exc.status_code != 404:
                                raise
                            files[name] = None
                    return {'project': pid, 'files': files}
                finally:
                    os.close(pfd)
            finally:
                os.close(fd)

    @router.get('/projects/{project}/files/{name:path}')
    def get_file(project: str, name: str):
        pid, nm = _pid(project), _name(name)
        with lock:
            fd = open_data()
            try:
                pfd = open_project(fd, pid)
                try:
                    return _read(pfd, nm)
                finally:
                    os.close(pfd)
            finally:
                os.close(fd)

    def guard_workdir(pid, pfd, wanted):
        """A project.json write may only set a working folder this backend accepts. The original
        project (`test`) never gets one. An unchanged value is kept even if the folder vanished."""
        if wanted in (None, ''):
            return
        if pid == 'test':
            raise HTTPException(422, 'workdir.pilot')
        try:
            current = json.loads(_read(pfd, 'project.json')['text']).get('workdir')
        except (HTTPException, ValueError):
            current = None
        if wanted == current:
            return
        if workdir_check(wanted)['path'] != wanted:
            raise HTTPException(422, 'workdir.notCanonical')

    @router.put('/projects/{project}/files/{name:path}')
    def put_file(project: str, name: str, body: WriteFile):
        pid, nm = _pid(project), _name(name)
        _validate(nm, body.text, pid)
        with lock:
            fd = open_data()
            try:
                pfd = open_project(fd, pid)
                try:
                    if nm == 'project.json':
                        doc = json.loads(body.text)
                        guard_workdir(pid, pfd, doc.get('workdir'))
                        if pid == 'test' and doc.get('archived'):
                            raise HTTPException(403, 'project.pilot')
                    text = body.text
                    if nm == 'project.json' and 'settings' in doc:
                        # Keep unknown extension keys; never add settings to a legacy document.
                        raw = doc['settings'] if isinstance(doc['settings'], dict) else {}
                        doc['settings'] = {**raw, **project_settings(doc)}
                        text = json.dumps(doc, ensure_ascii=False, indent=2)
                    return _write(pfd, nm, text, body.expected_sha256)
                finally:
                    os.close(pfd)
            finally:
                os.close(fd)

    @router.post('/projects/{project}/integration/{key}/prepare')
    def integration_prepare(project: str, key: str, body: IntegrationPrepare):
        pid = _pid(project)
        if key != 'main' and not re.fullmatch(r'thread-[a-zA-Z0-9-]{8,80}', key):
            raise HTTPException(422, 'integration.invalid_thread')
        with lock:
            fd = open_data()
            try:
                pfd = open_project(fd, pid)
                try:
                    current = _read(pfd, 'project.json')
                    doc = json.loads(current['text'])
                    rec = doc.get('main') if key == 'main' else (doc.get('threads') or {}).get(key)
                    if not isinstance(rec, dict):
                        raise HTTPException(409, 'integration.missing_session')
                    rec['integration_task'] = body.text
                    mode = project_settings(doc)['kanban_integration']
                    if I.stop_pending(rec):
                        return {'allowed': False, 'kanban': rec.get('kanban'), 'error': rec.get('integration_error')}
                    if mode == 'off' and not rec.get('integration_stop'):
                        return {'allowed': True}
                    try:
                        if mode == 'full' and rec.get('status') == 'idle' and (rec.get('kanban') or {}).get('seen_active'):
                            I.observe(pid, str(base / pid), doc, key, rec)
                        allowed = I.before_start(pid, str(base / pid), doc, key, rec)
                        rec.pop('integration_error', None)
                    except Exception as e:
                        rec['integration_error'] = 'kanban: ' + str(e)[:200]
                        allowed = mode == 'tracking'
                    _write(pfd, 'project.json', json.dumps(doc, ensure_ascii=False, indent=2), current['sha256'])
                    return {'allowed': allowed, 'kanban': rec.get('kanban'), 'error': rec.get('integration_error')}
                finally:
                    os.close(pfd)
            finally:
                os.close(fd)

    # -- Scheduled tasks (hermes cron) ---------------------------------------
    def project_meta(pid):
        """(coordinator bot, project dir) read from the project itself: never trusted from the client."""
        with lock:
            fd = open_data()
            try:
                pfd = open_project(fd, pid)
                try:
                    try:
                        raw = json.loads(_read(pfd, 'project.json')['text'])
                    except (HTTPException, ValueError):
                        raw = {}
                finally:
                    os.close(pfd)
            finally:
                os.close(fd)
        bot = 'default' if pid == 'test' else (_clean_profile(raw.get('coordinator_bot')) or settings()['default_coordinator_bot'] or 'default')
        workdir = str(pilot) if pid == 'test' and has_pilot() else str(base / pid)
        chosen = raw.get('workdir') if pid != 'test' else None
        if isinstance(chosen, str) and chosen:
            try:
                workdir = workdir_check(chosen)['path']
            except HTTPException:
                pass   # folder gone or now refused: the task runs in the managed folder, never elsewhere
        return bot, workdir

    @router.get('/projects/{project}/schedules')
    def list_schedules(project: str):
        pid = _pid(project)
        bot, _ = project_meta(pid)
        caps = cron.capabilities()
        out = {'available': caps['available'], 'reason': caps['reason'], 'deliver': 'bot-chat:' + bot,
               'coordinator_bot': bot, 'tag': cron_tag(pid).strip(), 'jobs': []}
        try:
            out['jobs'] = cron.project_jobs(pid)
        except HTTPException as e:
            out['available'], out['reason'] = False, str(e.detail)
        return out

    @router.post('/projects/{project}/schedules')
    def create_schedule(project: str, body: NewSchedule):
        pid = _pid(project)
        name, schedule, prompt = body.name.strip(), body.schedule.strip(), body.prompt.strip()
        if not name or any(ord(c) < 32 for c in name):
            raise HTTPException(422, 'Invalid task name.')
        if not CRON_SCHEDULE_RE.fullmatch(schedule):
            raise HTTPException(422, 'Invalid schedule (e.g. "0 9 * * 1-5", "every 2h", "30m").')
        if not prompt or '\x00' in prompt:
            raise HTTPException(422, 'Empty instruction.')
        bot, workdir = project_meta(pid)
        with lock:
            return {'job': cron.create(pid, name, schedule, prompt, 'bot-chat:' + bot, workdir)}

    @router.post('/projects/{project}/schedules/{job}/{action}')
    def act_schedule(project: str, job: str, action: str):
        pid = _pid(project)
        project_meta(pid)
        with lock:
            cron.act(pid, job, action)
            return {'jobs': cron.project_jobs(pid)}

    # -- Archive / delete ------------------------------------------------------
    def refuse_pilot(pid):
        # The original project (folder `test`, coordinator `default`) is never archived or deleted.
        if pid == 'test':
            raise HTTPException(403, 'project.pilot')

    def read_doc(pfd):
        cur = _read(pfd, 'project.json')
        try:
            doc = json.loads(cur['text'])
        except ValueError:
            raise HTTPException(422, 'JSON required') from None
        if not isinstance(doc, dict):
            raise HTTPException(422, 'Object required')
        return cur, doc

    @router.post('/projects/{project}/archive')
    def archive(project: str, body: ArchiveBody):
        pid = _pid(project)
        refuse_pilot(pid)
        with lock:
            fd = open_data()
            try:
                pfd = _open_project(fd, pid)
                try:
                    cur, doc = read_doc(pfd)
                    if body.archived:
                        doc['archived'] = True
                        doc['archived_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
                    else:
                        doc.pop('archived', None)
                        doc.pop('archived_at', None)
                    _write(pfd, 'project.json', json.dumps(doc, indent=2), cur['sha256'])
                    return {'project': pid, 'archived': body.archived}
                finally:
                    os.close(pfd)
            finally:
                os.close(fd)

    def trash_root():
        return base.parent / TRASH_DIR

    def delete_plan(pid):
        """Exactly what a delete would do, computed from the project itself (never from the client)."""
        with lock:
            fd = open_data()
            try:
                pfd = _open_project(fd, pid)
                try:
                    try:
                        _, doc = read_doc(pfd)
                    except HTTPException as e:
                        if e.status_code != 404:
                            raise
                        doc = {}
                    files = sorted(e for e in os.listdir(pfd) if not e.startswith('.mp-'))
                finally:
                    os.close(pfd)
            finally:
                os.close(fd)
        try:
            jobs, cron_error = cron.project_jobs(pid), ''
        except HTTPException as e:
            jobs, cron_error = [], str(e.detail)
        sessions = project_sessions(doc)
        workdir = doc.get('workdir') if isinstance(doc.get('workdir'), str) else ''
        return {'project': pid, 'name': str(doc.get('name') or pid)[:120], 'archived': doc.get('archived') is True,
                'managed_dir': str(base / pid), 'files': files, 'trash_dir': str(trash_root()),
                'jobs': [{'id': j['id'], 'name': j['name']} for j in jobs], 'cron_error': cron_error,
                'sessions': sessions, 'running': [x for x in sessions if x['status'] in RUNNING_STATES],
                'workdir': workdir}

    @router.get('/projects/{project}/delete')
    def get_delete_plan(project: str):
        pid = _pid(project)
        refuse_pilot(pid)
        return delete_plan(pid)

    @router.post('/projects/{project}/delete')
    def delete_project(project: str, body: DeleteBody):
        pid = _pid(project)
        refuse_pilot(pid)
        plan = delete_plan(pid)
        if body.confirm_name.strip() != plan['name']:
            raise HTTPException(422, 'project.confirmName')
        if plan['running'] and not body.allow_running:
            raise HTTPException(409, 'project.running')
        if plan['cron_error']:
            # Unknown scheduled tasks would be orphaned: refuse instead of guessing.
            raise HTTPException(503, 'project.cronUnreadable')
        with lock:
            removed = []
            for job in plan['jobs']:
                cron.act(pid, job['id'], 'remove')     # only `[project:<id>] ` jobs (act() re-checks the tag)
                removed.append(job['name'])
            fd = open_data()
            try:
                os.close(_open_project(fd, pid))       # still a plain directory, not a symlink
                root_fd = _open_base(base.parent)
                try:
                    try:
                        os.mkdir(TRASH_DIR, 0o700, dir_fd=root_fd)
                    except FileExistsError:
                        pass
                    try:
                        tfd = os.open(TRASH_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
                    except OSError:
                        raise HTTPException(403, 'project.trashUnsafe') from None
                    try:
                        dest = pid + '-' + time.strftime('%Y%m%d-%H%M%S', time.gmtime())
                        if os.path.lexists(str(trash_root() / dest)):
                            dest += '-' + uuid.uuid4().hex[:6]
                        try:
                            os.rename(pid, dest, src_dir_fd=fd, dst_dir_fd=tfd)
                        except OSError as e:
                            # Never fall back to deleting: the project stays where it was.
                            raise HTTPException(500, 'project.trashFailed: ' + type(e).__name__) from None
                    finally:
                        os.close(tfd)
                finally:
                    os.close(root_fd)
            finally:
                os.close(fd)
        return {'project': pid, 'deleted': True, 'trashed_to': str(trash_root() / dest), 'removed_jobs': removed,
                'sessions_detached': [x['session_id'] for x in plan['sessions'] if x['session_id']],
                'workdir_kept': plan['workdir']}


    # -- Images produced by the bots ---------------------------------------------------------------
    @router.get('/projects/{project}/media')
    def media(project: str, path: str = Query(default='', max_length=WORKDIR_LIMIT)):
        """One image a bot named with MEDIA:<path>, as a data URL. See read_media for the guards."""
        pid = _pid(project)
        root = str(pilot) if pid == 'test' and has_pilot() else str(base / pid)
        with lock:
            fd = open_data()
            try:
                doc = _doc_of(lambda: open_project(fd, pid))
            finally:
                os.close(fd)
        if doc is None:
            raise HTTPException(404, 'Project not found')
        roots = [root, cron.home(), *settings()['media_roots']]
        wd = doc.get('workdir')
        if isinstance(wd, str) and wd.startswith('/'):
            roots.append(wd)
        return read_media(path, roots, home=home)

    # -- Bot inbox -------------------------------------------------------------
    def with_inbox(pid, fn):
        with lock:
            fd = open_data()
            try:
                pfd = open_project(fd, pid)
                try:
                    with _InboxLock(pfd):
                        return fn(pfd)
                finally:
                    os.close(pfd)
            finally:
                os.close(fd)

    @router.post('/projects/{project}/inbox')
    def inbox_post(project: str, body: InboxPost, x_projects_inbox_token: str | None = Header(default=None)):
        tok = inbox_token(base.parent)
        if not tok:
            raise HTTPException(403, 'Bot inbox disabled: set HERMES_PROJECTS_INBOX_TOKEN or create inbox.token.')
        if not x_projects_inbox_token or not hmac.compare_digest(x_projects_inbox_token.encode(), tok.encode()):
            raise HTTPException(401, 'Invalid inbox token.')
        pid = _pid(project)
        sender = body.sender.strip().lower()
        if not INBOX_FROM_RE.fullmatch(sender):
            raise HTTPException(422, 'Invalid sender (lowercase profile id).')
        chantier = (body.chantier or '').strip().lower()
        if chantier and not INBOX_FROM_RE.fullmatch(chantier):
            raise HTTPException(422, 'Invalid chantier (lowercase slug).')
        source = (body.source or '').strip().lower()
        if source and not INBOX_FROM_RE.fullmatch(source):
            raise HTTPException(422, 'Invalid source (lowercase profile id).')
        key = (body.idempotency_key or '').strip()
        if key and not M.clean_key(key):
            raise HTTPException(422, 'Invalid idempotency key.')
        if M.is_mandate_result(body.text):
            raise HTTPException(422, 'A mandate result is never queued again as a new mandate.')
        item = M.new_item(sender, body.text, chantier, key=key or M.derive_key(pid, source or sender, body.text, chantier),
                          source=source, via=sender)

        def add(pfd):
            try:
                res = M.submit(pfd, pid, item)
            except M.QueueFull:
                raise HTTPException(429, 'Project inbox full; retry later.')
            except M.SenderNotAllowed:
                raise HTTPException(403, 'inbox.senderNotAllowed: this project does not accept mandates from "%s" '
                                         '(project settings, bot inbox, allowed bots).' % sender)
            return {'queued': not res['duplicate'], 'id': res['mandate_id'], **res}
        return with_inbox(pid, add)

    @router.get('/projects/{project}/inbox')
    def inbox_list(project: str):
        def ls(pfd):
            inbox = read_inbox(pfd)
            return {'enabled': inbox_token(base.parent) is not None, 'items': inbox['items'], 'pending': len(inbox['items'])}
        return with_inbox(_pid(project), ls)

    @router.post('/projects/{project}/inbox/ack')
    def inbox_ack(project: str, body: InboxAck):
        # Delivered to the coordinator: removed from the queue, mandate record → delivered. With a
        # holder, only items it claimed (or unclaimed legacy items) are acknowledged.
        return with_inbox(_pid(project), lambda pfd: M.ack(pfd, body.ids, body.holder, ref=body.ref or ''))

    @router.post('/projects/{project}/inbox/claim')
    def inbox_claim(project: str, body: InboxClaim):
        # Exactly-once delivery: the oldest deliverable mandate is reserved for `holder` (lease) before
        # it is sent. attempt > 1 = a previous claim expired without acknowledgement: the claimer checks
        # the coordinator conversation for `mandate=<id>` before sending it again.
        if not M.HOLDER.fullmatch(body.holder):
            raise HTTPException(422, 'Invalid holder.')

        def take(pfd):
            item = M.claim(pfd, body.holder)
            return {'item': item, 'pending': len(M.read_queue(pfd)['items'])}
        return with_inbox(_pid(project), take)

    @router.post('/projects/{project}/inbox/release')
    def inbox_release(project: str, body: InboxRelease):
        return with_inbox(_pid(project), lambda pfd: {'released': M.release(pfd, body.id, body.holder, error=body.error or '')})

    # -- External engine runs (written by the supervisor; read-only here, cancel = a marker file) --
    RUN_RE = re.compile(r'^r-[0-9a-f]{12}$')

    def with_runs(pid, fn):
        with lock:
            fd = open_data()
            try:
                pfd = open_project(fd, pid)
                try:
                    try:
                        rfd = os.open('runs', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=pfd)
                    except OSError:
                        raise HTTPException(404, 'Unknown run') from None
                    try:
                        return fn(rfd)
                    finally:
                        os.close(rfd)
                finally:
                    os.close(pfd)
            finally:
                os.close(fd)

    def _read_small(rfd, name, limit=LIMIT * 4):
        try:
            f = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=rfd)
        except OSError:
            return None
        with os.fdopen(f, 'rb') as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                return None
            return fh.read(limit).decode('utf-8', 'replace')

    def _exists(rfd, name):
        try:
            return stat.S_ISREG(os.stat(name, dir_fd=rfd, follow_symlinks=False).st_mode)
        except OSError:
            return False

    @router.get('/projects/{project}/runs/{run}')
    def run_get(project: str, run: str):
        if HX is None or not RUN_RE.fullmatch(run):
            raise HTTPException(404, 'Unknown run')

        def get(rfd):
            raw = _read_small(rfd, run + '.json')
            try:
                rec = json.loads(raw) if raw else None
            except ValueError:
                rec = None
            if not isinstance(rec, dict):
                raise HTTPException(404, 'Unknown run')
            events = []
            for line in (_read_small(rfd, run + '.events.jsonl', 512 * 1024) or '').splitlines()[-40:]:
                try:
                    events.append(json.loads(line))
                except ValueError:
                    pass
            # Between two supervisor passes the record lags: the wrapper's own pid/exit files say
            # whether the engine already runs or already ended (shown, never written back).
            live = getattr(HX, 'live_state', None)
            if live is not None:
                rec = {**rec, 'state': live(rec, _exists(rfd, run + '.pid'), _exists(rfd, run + '.exit'))}
            out = HX.public_run(rec, events)
            out['cancel_marked'] = _read_small(rfd, run + '.cancel') is not None
            return out
        return with_runs(_pid(project), get)

    @router.post('/projects/{project}/runs/{run}/cancel')
    def run_cancel(project: str, run: str):
        # The backend never signals a process: it leaves a marker the supervisor acts on (SIGINT).
        if HX is None or not RUN_RE.fullmatch(run):
            raise HTTPException(404, 'Unknown run')

        def mark(rfd):
            if _read_small(rfd, run + '.json') is None:
                raise HTTPException(404, 'Unknown run')
            try:
                f = os.open(run + '.cancel', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=rfd)
                os.write(f, time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()).encode())
                os.close(f)
            except FileExistsError:
                pass
            return {'run': run, 'cancel': 'requested'}
        return with_runs(_pid(project), mark)


    # -- Live threads (transport "acp", served by the runner) ----------------------------------------
    # The person talks to the thread directly; the backend only goes through scripts/pt_threads.py
    # (same flock as the supervisor) and the runner's Unix socket. It never starts an engine itself.
    def _live(project: str):
        PT = _load_threads()
        if PT is None:
            raise HTTPException(404, 'threads.unsupported')
        pid = _pid(project)
        if pid == 'test':
            raise HTTPException(409, 'thread.notLive')
        pdir = base / pid
        if not (pdir / 'project.json').is_file():
            raise HTTPException(404, 'Unknown project')
        return PT, pdir

    def _thread_rec(PT, pdir, key):
        try:
            proj = json.loads((pdir / 'project.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            raise HTTPException(404, 'Unknown project') from None
        rec = (proj.get('threads') or {}).get(key)
        if not isinstance(rec, dict):
            raise HTTPException(404, 'thread.unknown')
        return rec

    @router.post('/projects/{project}/threads/{key}/messages')
    def thread_message(project: str, key: str, body: ThreadMessage):
        PT, pdir = _live(project)
        try:
            return PT.send(pdir, key, body.text, 'person', body.interrupt, body.ref)
        except PT.ThreadError as e:
            raise HTTPException(e.status, e.code) from None
        except PT.HX.HarnessError as e:
            raise HTTPException(409, str(e)) from None

    # Steer: the instruction joins the turn running now (engine steering), never a queued message.
    @router.post('/projects/{project}/threads/{key}/steer')
    def thread_steer(project: str, key: str, body: ThreadSteer):
        PT, pdir = _live(project)
        try:
            return PT.steer(pdir, key, body.text, body.ref)
        except PT.ThreadError as e:
            raise HTTPException(e.status, e.code) from None

    @router.post('/projects/{project}/threads/{key}/events')
    def thread_events(project: str, key: str, body: ThreadEventsQuery):
        PT, pdir = _live(project)
        rec = _thread_rec(PT, pdir, key)
        since = {k: v for k, v in body.since.items() if RUN_RE.fullmatch(k)}
        out = PT.thread_events(pdir, rec, since)
        out['thread'] = {'transport': rec.get('transport') or 'print', 'harness': rec.get('harness'),
                         'branch': (rec.get('worktree') or {}).get('branch'), 'status': rec.get('status'),
                         'session': rec.get('harness_session')}
        return out

    @router.post('/projects/{project}/threads/{key}/approvals')
    def thread_approval(project: str, key: str, body: ThreadApproval):
        PT, pdir = _live(project)
        rec = _thread_rec(PT, pdir, key)
        if not RUN_RE.fullmatch(body.run) or body.run not in (rec.get('runs') or []):
            raise HTTPException(404, 'Unknown run')
        rc = PT.HX.runner_client()
        try:
            return rc.request('POST', '/approvals', {
                'project_dir': str(pdir), 'run_id': body.run, 'request_id': body.request_id,
                'decision': body.decision, 'by': 'person'}, root=base.parent)
        except rc.RunnerError as e:
            raise HTTPException(e.status or 503, e.error or 'runner.unavailable') from None

    @router.post('/projects/{project}/threads/{key}/interrupt')
    def thread_interrupt(project: str, key: str):
        PT, pdir = _live(project)
        rec = _thread_rec(PT, pdir, key)
        if not rec.get('run'):
            return {'canceled': False, 'why': 'idle'}
        return {'canceled': True, 'result': PT.HX.cancel(pdir, rec['run'])}

    @router.get('/projects/{project}/worktrees')
    def project_worktrees(project: str):
        WT = _load_worktree()
        if WT is None:
            raise HTTPException(404, 'worktree.unsupported')
        pid = _pid(project)
        with lock:
            fd = open_data()
            try:
                pfd = _open_project(fd, pid)
                try:
                    _, doc = read_doc(pfd)
                finally:
                    os.close(pfd)
            finally:
                os.close(fd)
        try:
            data = WT.project_worktrees(base.parent, pid, doc)
        except WT.WorktreeError as e:
            raise HTTPException(409, 'worktree.listFailed: ' + str(e)[:200]) from None
        enabled = ((doc.get('security') or {}).get('worktrees', 'on') != 'off')
        return {'project': pid, 'enabled': enabled, **data}

    @router.post('/projects/{project}/threads/{key}/worktree/remove')
    def remove_thread_worktree(project: str, key: str):
        WT = _load_worktree()
        if WT is None:
            raise HTTPException(404, 'worktree.unsupported')
        pid = _pid(project)
        if not re.fullmatch(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,80}$', key):
            raise HTTPException(422, 'worktree.invalidThread')
        active_states = ('queued', 'starting', 'running', 'waiting_approval')
        with lock:
            fd = open_data()
            try:
                pfd = _open_project(fd, pid)
                try:
                    cur, doc = read_doc(pfd)
                    rec = (doc.get('threads') or {}).get(key)
                    wt = rec.get('worktree') if isinstance(rec, dict) else None
                    if not isinstance(wt, dict) or not wt.get('path'):
                        raise HTTPException(404, 'worktree.none')
                    if rec.get('status') in ('creating', 'active') or rec.get('run_state') in active_states:
                        raise HTTPException(409, 'worktree.running')
                    if rec.get('run') and HX is not None:
                        run = HX.load_run(base / pid, rec['run'])
                        if run and run.get('state') in active_states:
                            raise HTTPException(409, 'worktree.running')
                    try:
                        WT.remove(wt, root=base.parent)
                    except WT.WorktreeError as e:
                        raise HTTPException(409, 'worktree.removeFailed: ' + str(e)[:200]) from None
                    rec.pop('worktree', None)
                    rec['worktree_removed'] = {'branch': wt.get('branch'),
                                               'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
                    _write(pfd, 'project.json', json.dumps(doc, ensure_ascii=False, indent=2), cur['sha256'])
                    return {'removed': True, 'thread': key, 'branch': wt.get('branch'), 'path': wt.get('path')}
                finally:
                    os.close(pfd)
            finally:
                os.close(fd)

    @router.get('/projects/{project}/threads/{key}/worktree/diff')
    def thread_worktree_diff(project: str, key: str):
        WT = _load_worktree()
        if WT is None:
            raise HTTPException(404, 'worktree.unsupported')
        pid = _pid(project)
        if not re.fullmatch(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,80}$', key):
            raise HTTPException(422, 'worktree.invalidThread')
        with lock:
            fd = open_data()
            try:
                pfd = _open_project(fd, pid)
                try:
                    _, doc = read_doc(pfd)
                finally:
                    os.close(pfd)
            finally:
                os.close(fd)
        rec = (doc.get('threads') or {}).get(key)
        wt = rec.get('worktree') if isinstance(rec, dict) else None
        if not isinstance(wt, dict) or not wt.get('path'):
            raise HTTPException(404, 'worktree.none')
        try:
            return WT.diff(wt, root=base.parent)
        except WT.WorktreeError as e:
            raise HTTPException(409, str(e)[:200]) from None

    @router.get('/projects/{project}/threads/{key}/pr')
    def thread_pr_status(project: str, key: str):
        WT = _load_worktree()
        if WT is None:
            raise HTTPException(404, 'worktree.unsupported')
        pid = _pid(project)
        if not re.fullmatch(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,80}$', key):
            raise HTTPException(422, 'worktree.invalidThread')
        with lock:
            fd = open_data()
            try:
                pfd = _open_project(fd, pid)
                try:
                    _, doc = read_doc(pfd)
                finally:
                    os.close(pfd)
            finally:
                os.close(fd)
        rec = (doc.get('threads') or {}).get(key)
        wt = rec.get('worktree') if isinstance(rec, dict) else None
        if not isinstance(wt, dict) or not wt.get('path'):
            raise HTTPException(404, 'worktree.none')
        try:
            return WT.pr_status(wt, root=base.parent)
        except WT.WorktreeError as e:
            raise HTTPException(409, str(e)[:200]) from None

    @router.post('/projects/{project}/threads/{key}/pr')
    def thread_pr_create(project: str, key: str, body: ThreadPrCreate):
        WT = _load_worktree()
        if WT is None:
            raise HTTPException(404, 'worktree.unsupported')
        pid = _pid(project)
        if not re.fullmatch(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,80}$', key):
            raise HTTPException(422, 'worktree.invalidThread')
        active_states = ('queued', 'starting', 'running', 'waiting_approval')
        with lock:
            fd = open_data()
            try:
                pfd = _open_project(fd, pid)
                try:
                    cur, doc = read_doc(pfd)
                    rec = (doc.get('threads') or {}).get(key)
                    wt = rec.get('worktree') if isinstance(rec, dict) else None
                    if not isinstance(wt, dict) or not wt.get('path'):
                        raise HTTPException(404, 'worktree.none')
                    if rec.get('status') in ('creating', 'active') or rec.get('run_state') in active_states:
                        raise HTTPException(409, 'worktree.running')
                    if rec.get('run') and HX is not None:
                        run = HX.load_run(base / pid, rec['run'])
                        if run and run.get('state') in active_states:
                            raise HTTPException(409, 'worktree.running')
                    pr_title = (body.title.strip() or str(rec.get('title') or wt.get('branch') or key))[:200]
                    try:
                        out = WT.push_and_create_pr(wt, title=pr_title, body=body.body, draft=body.draft, root=base.parent)
                    except WT.WorktreeError as e:
                        raise HTTPException(409, str(e)[:200]) from None
                    pr = out.get('pr') if isinstance(out, dict) else None
                    if isinstance(pr, dict) and pr.get('url'):
                        delivs = rec.get('deliverables') if isinstance(rec.get('deliverables'), list) else []
                        if not any(isinstance(x, dict) and x.get('kind') == 'pr' and x.get('ref') == pr['url'] for x in delivs):
                            delivs.append({'kind': 'pr', 'ref': pr['url']})
                        rec['deliverables'] = delivs
                        rec['pr'] = {'number': pr.get('number'), 'url': pr.get('url'), 'state': pr.get('state'),
                                     'draft': bool(pr.get('draft')), 'updated_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
                        _write(pfd, 'project.json', json.dumps(doc, ensure_ascii=False, indent=2), cur['sha256'])
                    return out
                finally:
                    os.close(pfd)
            finally:
                os.close(fd)

    @router.get('/runner')
    def runner_status():
        PT = _load_threads()
        if PT is None:
            return {'available': False, 'why': 'unsupported'}
        h = PT.HX.runner_client().health(base.parent)
        return {'available': bool(h), **(h or {})}

    @router.get('/updates')
    def updates_status():
        """Read-only comparison of backend, live runner and latest GitHub Release."""
        backend = _plugin_version()
        PT = _load_threads()
        rh = None
        if PT is not None:
            try:
                rh = PT.HX.runner_client().health(base.parent, timeout=1.5)
            except Exception:
                rh = None
        runner = {'running': bool(rh), 'version': (rh or {}).get('version')}
        rel = check_latest_release()
        bt = _semver_tuple(backend)
        lt = _semver_tuple(rel.get('latest'))
        rt = _semver_tuple(runner.get('version'))
        update_available = bool(rel.get('ok') and bt and lt and lt > bt)
        runner_outdated = bool(runner['running'] and bt and rt and rt < bt)
        return {
            'checked_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
            'backend': backend,
            'runner': runner,
            'runner_outdated': runner_outdated,
            'latest': rel.get('latest'),
            'tag': rel.get('tag'),
            'url': rel.get('url'),
            'published_at': rel.get('published_at'),
            'update_available': update_available,
            'ok': bool(rel.get('ok')),
            'error': rel.get('error'),
        }


    # -- Claude account (Settings -> Providers -> Claude Code (subscription)) ----------------------------
    def _raw_settings():
        try:
            raw = json.loads((base.parent / SETTINGS_FILE).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            raw = {}
        return raw if isinstance(raw, dict) else {}

    @router.get('/claude-connection')
    def claude_connection():
        """Read installation and runner state, plus the provider's safe identity if supported.
        No turn, account selection or project write."""
        cli = runner = False
        if HX is not None:
            try:
                cli = bool(HX.adapter('claude-code', _raw_settings()).binary())
            except Exception:
                cli = False
            try:
                runner = bool(HX.runner_client().serves('claude-code', base.parent))
            except Exception:
                runner = False
        result = {'cli': cli, 'runner': runner}
        if runner and cli:
            identity = HX.runner_identity(base.parent)
            if identity:
                result['identity'] = identity
        return result

    # Start now instead of waiting for the next supervisor pass (cron every 2-3 minutes): the Desktop asks
    # right after it hands a thread to an external engine, or queues a message for one. It runs the SAME
    # one-shot pass as the cron (scripts/project-retour.py --once-project), detached: the supervisor
    # lease and the delegation registry keep a thread from starting twice; the cron stays the safety net.
    @router.post('/projects/{project}/supervisor/kick')
    def supervisor_kick(project: str):
        pid = _pid(project)
        if not (base / pid / 'project.json').is_file():
            raise HTTPException(404, 'Unknown project')
        script = _supervisor_script()
        if script is None:
            return {'started': False, 'reason': 'no-supervisor'}
        now = time.monotonic()
        with _KICK_LOCK:
            if now - _KICKS.get(pid, -1e9) < KICK_GAP:
                return {'started': False, 'reason': 'recent'}
            _KICKS[pid] = now
        env = {**os.environ, 'HERMES_PROJECTS_HOME': str(base.parent)}
        try:
            # --wait-lease: a kick that lands during another pass (a cron pass, or the one a finished turn
            # started) waits for it instead of being dropped until the next cron pass.
            proc = _spawn([sys.executable, str(script), '--once-project', pid, '--wait-lease', str(KICK_WAIT_LEASE)], env)
        except OSError as e:
            return {'started': False, 'reason': 'spawn-failed', 'error': str(e)[:200]}
        threading.Thread(target=proc.wait, daemon=True).start()     # reaped, never a zombie
        return {'started': True}

    @router.get('/projects/{project}/mandates/{mandate}')
    def mandate_get(project: str, mandate: str):
        def get(pfd):
            rec = M.read_record(pfd, mandate)
            if rec is None:
                raise HTTPException(404, 'Unknown mandate')
            return rec
        return with_inbox(_pid(project), get)

    return router


KICK_GAP = 5.0
KICK_WAIT_LEASE = 180
_KICKS: dict = {}
_KICK_LOCK = threading.Lock()


def _supervisor_script() -> Path | None:
    """The supervisor script installed with the plugin (or the cron's copy)."""
    for c in (Path(__file__).resolve().parent.parent / 'scripts' / 'project-retour.py',
              Path.home() / '.hermes' / 'scripts' / 'project-retour.py'):
        if c.is_file():
            return c
    return None


def _spawn(argv, env):
    return subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True, close_fds=True)


def _data_root() -> tuple[Path, Path]:
    """Data root = $HERMES_PROJECTS_HOME (absolute) or ~/hermes-projects. Returns (root, bootstrap)."""
    env = os.environ.get('HERMES_PROJECTS_HOME', '').strip()
    if env:
        p = Path(env)
        if p.is_absolute() and '..' not in p.parts and len(p.parts) > 1:
            return p, p.parent
    return Path.home() / 'hermes-projects', Path.home()


# Import is inert. First use creates only this plugin's data directories.
_ROOT, _BOOT = _data_root()
router = make_router(_ROOT / 'projects', keep_pilot=True, bootstrap_from=_BOOT)


if __name__ == '__main__':
    import tempfile

    def expect(status, fn):
        try:
            fn()
        except HTTPException as e:
            assert e.status_code == status, f'expected {status}, got {e.status_code}: {e.detail}'
            return
        assert False, f'expected HTTPException {status}, none raised'

    with tempfile.TemporaryDirectory() as d:
        base = Path(d) / 'projects'
        base.mkdir()
        r = make_router(base)
        routes = {(m, rt.path): rt.endpoint for rt in r.routes for m in rt.methods}
        create = routes[('POST', '/projects')]
        inv = routes[('GET', '/projects/{project}')]
        getf = routes[('GET', '/projects/{project}/files/{name:path}')]
        putf = routes[('PUT', '/projects/{project}/files/{name:path}')]
        ls = routes[('GET', '/projects')]
        status = routes[('GET', '/status')]

        # create + seed
        # neutral seed: no bot names baked in
        out = create(NewProject(id='demo', name='demo'))
        seed = json.loads(out['files']['project.json']['text'])
        assert seed['bots'] == [] and seed['default_bot'] == '' and seed['coordinator_bot'] == '', seed
        # seed follows this install's settings.json
        (Path(d) / 'settings.json').write_text(json.dumps({'default_bots': ['alice', 'bob', 'hidden'], 'hidden_bots': ['hidden'],
                                                           'default_coordinator_bot': 'bob', 'labels': {'alice': 'Alice', 'bad/x': 'X'}}))
        out = create(NewProject(id='sample-app', name='sample-app'))
        assert out['project'] == 'sample-app'
        seed = json.loads(out['files']['project.json']['text'])
        assert seed['bots'] == ['alice'] and seed['default_bot'] == 'alice' and seed['coordinator_bot'] == 'bob', seed
        assert status()['settings']['labels'] == {'alice': 'Alice'}
        assert out['files']['CONTEXT.md']['text'] == '# sample-app\n'
        # duplicate create -> 409
        expect(409, lambda: create(NewProject(id='sample-app', name='x')))
        # second project + listing
        create(NewProject(id='atelier', name='Atelier Nord'))
        names = {p['id']: p['name'] for p in ls()['projects']}
        assert names == {'demo': 'demo', 'sample-app': 'sample-app', 'atelier': 'Atelier Nord'}, names
        assert set(status()['projects']) == {'demo', 'sample-app', 'atelier'}
        # read/write CONTEXT.md with compare-and-swap
        cur = getf('atelier', 'CONTEXT.md')
        putf('atelier', 'CONTEXT.md', WriteFile(text='# Atelier Nord\nRègles', expected_sha256=cur['sha256']))
        assert 'Règles' in getf('atelier', 'CONTEXT.md')['text']
        expect(409, lambda: putf('atelier', 'CONTEXT.md', WriteFile(text='stale', expected_sha256=cur['sha256'])))
        # project.json id must match the project
        expect(422, lambda: putf('atelier', 'project.json',
                                 WriteFile(text='{"id":"sample-app"}', expected_sha256=getf('atelier', 'project.json')['sha256'])))
        # path-safety: bad ids, unknown file, missing project
        expect(422, lambda: inv('../etc'))
        expect(422, lambda: inv('Has.Dot'))
        expect(403, lambda: getf('atelier', '.threads.json'))
        expect(404, lambda: inv('ghost'))
        print('plugin_api.multiproject self-check: OK')
