#!/usr/bin/env python3
"""Drop a task into a Project Threads project, as the person, from a Hermes bot.

The task lands in the project's queue (inbox.json). When the project is open in Hermes Desktop, the
plugin writes it into the coordinator conversation as a message from the person (tagged with the
bot's name), and the coordinator delegates it to a thread as usual. While the project is NOT open in
Desktop, the task simply waits in the queue.

Two ways to deliver:
  * local (default): write the queue on disk. Run on the machine that hosts the Hermes data
    (same user). No network, no dashboard login needed.
  * --http: POST to the plugin endpoint (for a bot on another machine). Needs the inbox token and,
    if the dashboard is behind its own login, HERMES_AUTH (full Authorization header value).

The inbox is opt-in: it is enabled only when a token exists, either HERMES_PROJECTS_INBOX_TOKEN in the
environment of the dashboard backend or the file <data root>/inbox.token (mode 0600).

Examples:
  project-inbox.py --list
  project-inbox.py --project "My Project" --from research-bot "Fix the CSV export of the quotes page."
  echo "Long task..." | project-inbox.py --project my-project --from assistant --chantier csv-export
  project-inbox.py --http --project recette --from research-bot "Task"   # remote, see --help

Environment: HERMES_PROJECTS_HOME (data root, default ~/hermes-projects), HERMES_PROJECTS_DEFAULT
(default project), HERMES_INBOX_FROM / HERMES_PROFILE (default sender), HERMES_PROJECTS_URL (default
http://127.0.0.1:9122/api/plugins/hermes-projects), HERMES_PROJECTS_INBOX_TOKEN, HERMES_AUTH.
Exit codes: 0 queued, 2 usage/project error, 3 inbox disabled, 4 delivery error.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
import urllib.error
import urllib.request
import uuid

SLUG = re.compile(r'^[a-z0-9][a-z0-9_-]{0,62}$')
PID = re.compile(r'^[a-z0-9][a-z0-9-]{0,62}$')
INBOX_MAX, INBOX_TEXT, LIMIT = 50, 8 * 1024, 64 * 1024


def die(code, msg):
    print('project-inbox: ' + msg, file=sys.stderr)
    sys.exit(code)


def data_root() -> Path:
    env = os.environ.get('HERMES_PROJECTS_HOME', '').strip()
    if env and Path(env).is_absolute() and '..' not in Path(env).parts:
        return Path(env)
    return Path.home() / 'hermes-projects'


def token(root: Path) -> str | None:
    env = os.environ.get('HERMES_PROJECTS_INBOX_TOKEN', '').strip()
    if env:
        return env
    p = root / 'inbox.token'
    try:
        if p.is_symlink() or not p.is_file():
            return None
        return p.read_text(encoding='utf-8').strip() or None
    except OSError:
        return None


def projects(root: Path) -> list[dict]:
    out = []
    legacy = root / 'test'
    if legacy.is_dir() and not legacy.is_symlink():
        out.append({'id': 'test', 'dir': legacy})
    base = root / 'projects'
    if base.is_dir() and not base.is_symlink():
        for e in sorted(base.iterdir()):
            if e.name != 'test' and PID.fullmatch(e.name) and e.is_dir() and not e.is_symlink():
                out.append({'id': e.name, 'dir': e})
    for p in out:
        try:
            p['name'] = json.loads((p['dir'] / 'project.json').read_text(encoding='utf-8')).get('name') or p['id']
        except (OSError, ValueError, AttributeError):
            p['name'] = p['id']
        try:
            p['pending'] = len(json.loads((p['dir'] / 'inbox.json').read_text(encoding='utf-8')).get('items') or [])
        except (OSError, ValueError, AttributeError):
            p['pending'] = 0
    return out


def resolve(root: Path, want: str) -> dict:
    rows = projects(root)
    w = want.strip()
    for r in rows:
        if r['id'] == w:
            return r
    exact = [r for r in rows if str(r['name']).strip().lower() == w.lower()]
    if len(exact) == 1:
        return exact[0]
    part = [r for r in rows if w.lower() in str(r['name']).lower() or w.lower() in r['id']]
    if len(part) == 1:
        return part[0]
    names = ', '.join(f"{r['id']} ({r['name']})" for r in rows) or 'none'
    die(2, ('ambiguous' if part else 'unknown') + f' project "{want}". Projects: {names}')


def queue_local(project: dict, item: dict) -> int:
    d = os.open(str(project['dir']), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        lk = os.open('.inbox.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=d)
        try:
            fcntl.flock(lk, fcntl.LOCK_EX)
            try:
                f = os.open('inbox.json', os.O_RDONLY | os.O_NOFOLLOW, dir_fd=d)
                with os.fdopen(f, 'rb') as s:
                    if not stat.S_ISREG(os.fstat(s.fileno()).st_mode):
                        die(4, 'inbox.json is not a plain file')
                    data = json.loads(s.read(LIMIT + 1).decode('utf-8') or '{}')
            except FileNotFoundError:
                data = {}
            except ValueError:
                data = {}
            data = data if isinstance(data, dict) else {}
            items = [i for i in data.get('items') or [] if isinstance(i, dict)]
            if len(items) >= INBOX_MAX:
                die(4, 'project inbox full; open the project in Desktop so it drains, then retry')
            items.append(item)
            seq = data.get('seq') if isinstance(data.get('seq'), int) else 0
            payload = json.dumps({'items': items, 'seq': seq + 1}, ensure_ascii=False, indent=1).encode('utf-8')
            if len(payload) > LIMIT:
                die(4, 'project inbox too large')
            tmp = '.mp-' + uuid.uuid4().hex + '.tmp'
            t = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=d)
            with os.fdopen(t, 'wb') as s:
                s.write(payload)
                s.flush()
                os.fsync(s.fileno())
            os.replace(tmp, 'inbox.json', src_dir_fd=d, dst_dir_fd=d)
            os.fsync(d)
            return len(items)
        finally:
            os.close(lk)
    finally:
        os.close(d)


def queue_http(pid: str, item: dict, tok: str) -> int:
    url = os.environ.get('HERMES_PROJECTS_URL', 'http://127.0.0.1:9122/api/plugins/hermes-projects').rstrip('/')
    body = json.dumps({'from': item['from'], 'text': item['text'], 'chantier': item['chantier'] or None}).encode('utf-8')
    req = urllib.request.Request(f'{url}/projects/{pid}/inbox', data=body, method='POST',
                                 headers={'Content-Type': 'application/json', 'X-Projects-Inbox-Token': tok})
    if os.environ.get('HERMES_AUTH'):
        req.add_header('Authorization', os.environ['HERMES_AUTH'])
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return int(json.loads(r.read().decode('utf-8')).get('pending') or 0)
    except urllib.error.HTTPError as e:
        die(3 if e.code == 403 else 4, f'HTTP {e.code}: {e.read().decode("utf-8", "replace")[:300]}')
    except OSError as e:
        die(4, f'cannot reach {url}: {e}')


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('text', nargs='*', help='the task (reads stdin when omitted)')
    ap.add_argument('--project', '-p', default=os.environ.get('HERMES_PROJECTS_DEFAULT', ''), help='project id or name')
    ap.add_argument('--from', dest='sender', default=os.environ.get('HERMES_INBOX_FROM') or os.environ.get('HERMES_PROFILE') or 'bot',
                    help='sending bot (Hermes profile id), shown as the relay')
    ap.add_argument('--chantier', '-c', default='', help='stable slug to keep follow-ups in the same thread')
    ap.add_argument('--list', action='store_true', help='list projects and their pending tasks')
    ap.add_argument('--http', action='store_true', help='deliver through the plugin endpoint instead of the local queue')
    a = ap.parse_args()
    root = data_root()
    if a.list:
        for r in projects(root):
            print(f"{r['id']}\t{r['name']}\t{r['pending']} pending")
        return
    tok = token(root)
    if not tok:
        die(3, f'bot inbox disabled: create {root / "inbox.token"} (chmod 600) or set HERMES_PROJECTS_INBOX_TOKEN')
    if not a.project:
        die(2, 'which project? use --project (or HERMES_PROJECTS_DEFAULT); --list shows them')
    text = ' '.join(a.text).strip() or sys.stdin.read().strip()
    if not text:
        die(2, 'empty task')
    if len(text) > INBOX_TEXT:
        die(2, f'task too long ({len(text)} > {INBOX_TEXT} characters)')
    sender = a.sender.strip().lower()
    chantier = a.chantier.strip().lower()
    if not SLUG.fullmatch(sender):
        die(2, 'invalid --from (lowercase Hermes profile id)')
    if chantier and not SLUG.fullmatch(chantier):
        die(2, 'invalid --chantier (lowercase slug)')
    item = {'id': 'in-' + uuid.uuid4().hex[:12], 'from': sender, 'text': text, 'chantier': chantier,
            'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
    if a.http:
        pid = a.project if PID.fullmatch(a.project) else die(2, '--http needs the project id (see --list)')
        pending = queue_http(pid, item, tok)
    else:
        p = resolve(root, a.project)
        pid = p['id']
        pending = queue_local(p, item)
    print(f'queued {item["id"]} in {pid} ({pending} pending). It reaches the coordinator when the project is open in Hermes Desktop.')


if __name__ == '__main__':
    main()
