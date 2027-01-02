#!/usr/bin/env python3
"""Drop a task into a Project Threads project, as the person, from a Hermes bot.

The task lands in the project's queue (inbox.json). When the project is open in Hermes Desktop, the
plugin writes it into the coordinator conversation as a message from the person (tagged with the
bot's name), and the coordinator delegates it to a thread as usual. Direct deposits from the primary
profile on a standard local Hermes installation also wake the supervisor. Use --no-start to leave
delivery to Desktop or the scheduled pass.

Two ways to deliver:
  * local (default): write the queue on disk. Run on the machine that hosts the Hermes data
    (same user). No network, no dashboard login needed.
  * --http: POST to the plugin endpoint (for a bot on another machine). Needs the inbox token and,
    if the dashboard is behind its own login, HERMES_AUTH (full Authorization header value).

The inbox is opt-in: it is enabled only when a token exists, either HERMES_PROJECTS_INBOX_TOKEN in the
environment of the dashboard backend or the file <data root>/inbox.token (mode 0600).

Each task is a MANDATE with an id (m-…) and an idempotency key: dropping the same mandate twice (same
--idempotency-key, or same project + source + text + chantier within 24 h) returns the existing mandate
instead of queuing a duplicate. The project is found by its exact id, exact name or an exact alias
(project.json "aliases"), case and accents ignored; never by a partial match.

Examples:
  project-inbox.py --list
  project-inbox.py --project "My Project" --from research-bot "Fix the CSV export of the quotes page."
  echo "Long task..." | project-inbox.py --project my-project --from assistant --chantier csv-export
  project-inbox.py --http --project recette --from research-bot "Task"   # remote, see --help
  project-inbox.py --project my-project --from tech-lead --source assistant --idempotency-key dlv-123 --json "Task"
  project-inbox.py --project my-project --status m-0123456789ab --json

Environment: HERMES_PROJECTS_HOME (data root, default ~/hermes-projects), HERMES_PROJECTS_DEFAULT
(default project), HERMES_INBOX_FROM / HERMES_PROFILE (default sender), HERMES_PROJECTS_URL (default
http://127.0.0.1:9122/api/plugins/hermes-projects), HERMES_PROJECTS_INBOX_TOKEN, HERMES_AUTH.
Exit codes: 0 queued (or duplicate), 2 usage/project error (unknown or ambiguous project), 3 inbox disabled,
4 delivery error, 5 sender not in the project's allowed bots (project.json inbox_allowed_from).
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pt_mandates as M  # noqa: E402

SLUG = re.compile(r'^[a-z0-9][a-z0-9_-]{0,62}$')
PID = re.compile(r'^[a-z0-9][a-z0-9-]{0,62}$')
INBOX_MAX, INBOX_TEXT, LIMIT = 50, 8 * 1024, 64 * 1024


JSON_OUT = False


def die(code, msg, **extra):
    if JSON_OUT:
        print(json.dumps({'ok': False, 'code': code, 'error': msg, **extra}, ensure_ascii=False))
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
            doc = json.loads((p['dir'] / 'project.json').read_text(encoding='utf-8'))
            p['name'] = doc.get('name') or p['id']
            p['aliases'] = M.project_aliases(doc)
        except (OSError, ValueError, AttributeError):
            p['name'], p['aliases'] = p['id'], []
        try:
            p['pending'] = len(json.loads((p['dir'] / 'inbox.json').read_text(encoding='utf-8')).get('items') or [])
        except (OSError, ValueError, AttributeError):
            p['pending'] = 0
    return out


def resolve(root: Path, want: str) -> dict:
    rows = projects(root)
    verdict, hit = M.resolve_project(rows, want)
    if verdict == 'ok':
        return hit
    cands = hit if verdict == 'ambiguous' else rows
    names = ', '.join(f"{r['id']} ({r['name']})" for r in cands) or 'none'
    die(2, ('ambiguous' if verdict == 'ambiguous' else 'unknown') + f' project "{want}". '
        + ('Candidates' if verdict == 'ambiguous' else 'Projects') + f': {names}. Use the exact id.',
        verdict=verdict, candidates=[{'id': r['id'], 'name': r['name']} for r in cands])


def queue_local(project: dict, item: dict) -> dict:
    d = M.open_dir(project['dir'])
    try:
        with M.Locked(d):
            try:
                return M.submit(d, project['id'], item)
            except M.SenderNotAllowed:
                die(5, f'project "{project["id"]}" does not accept mandates from "{item["from"]}": '
                       'add it to the allowed bots (project settings, bot inbox)', code_name='sender_not_allowed')
            except M.QueueFull:
                die(4, 'project inbox full; open the project in Desktop (or wait for the scheduled task) so it drains, then retry')
            except ValueError as e:
                die(4, str(e))
    finally:
        os.close(d)


def mandate_status(project: dict, mid: str) -> dict:
    d = M.open_dir(project['dir'])
    try:
        with M.Locked(d):
            rec = M.read_record(d, mid)
    finally:
        os.close(d)
    if not rec:
        die(2, f'unknown mandate {mid} in {project["id"]}')
    return {k: rec.get(k) for k in ('id', 'project', 'status', 'source', 'from', 'chantier', 'created_at', 'updated_at',
                                    'coordinator_ref', 'threads', 'result', 'return', 'returned_to') if k in rec}


def queue_http(pid: str, item: dict, tok: str) -> dict:
    url = os.environ.get('HERMES_PROJECTS_URL', 'http://127.0.0.1:9122/api/plugins/hermes-projects').rstrip('/')
    body = json.dumps({'from': item['from'], 'text': item['text'], 'chantier': item['chantier'] or None,
                       'idempotency_key': item.get('key') or None, 'source': item.get('source') or None}).encode('utf-8')
    req = urllib.request.Request(f'{url}/projects/{pid}/inbox', data=body, method='POST',
                                 headers={'Content-Type': 'application/json', 'X-Projects-Inbox-Token': tok})
    if os.environ.get('HERMES_AUTH'):
        req.add_header('Authorization', os.environ['HERMES_AUTH'])
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            res = json.loads(r.read().decode('utf-8'))
            return {'mandate_id': res.get('id') or res.get('mandate_id') or item['id'], 'duplicate': bool(res.get('duplicate')),
                    'status': res.get('status') or 'queued', 'pending': int(res.get('pending') or 0)}
    except urllib.error.HTTPError as e:
        detail = e.read().decode('utf-8', 'replace')[:300]
        if e.code == 403 and 'inbox.senderNotAllowed' in detail:
            die(5, f'HTTP 403: {detail}', code_name='sender_not_allowed')
        die(3 if e.code == 403 else 4, f'HTTP {e.code}: {detail}')
    except OSError as e:
        die(4, f'cannot reach {url}: {e}')


def local_interpreter(root: Path) -> Path | None:
    """Only recognize the standard install. Do not execute a binary from a project or a custom data root."""
    home = Path.home()
    base = home / '.hermes'
    python = base / 'hermes-agent' / 'venv' / 'bin' / 'python'
    if (root != home / 'hermes-projects' or os.environ.get('HERMES_HOME', '') not in ('', str(base))
            or Path(__file__).resolve().parent != base / 'plugins' / 'hermes-projects' / 'scripts'
            or not python.is_file() or not os.access(python, os.X_OK)):
        return None
    return python


def wake_project(root: Path, pid: str, mid: str, interpreter: Path | None = None) -> bool:
    """Wake only the new local mandate. A durable enqueue never fails because the wake failed."""
    script = Path(__file__).resolve().with_name('project-retour.py')
    if not script.is_file() or not PID.fullmatch(pid) or not M.MANDATE_ID.fullmatch(mid):
        return False
    try:
        subprocess.Popen([str(interpreter or sys.executable), '-I', str(script), '--once-project', pid,
                          '--wake-mandate', mid, '--wait-lease', '180'],
                         env={**os.environ, 'HERMES_PROJECTS_HOME': str(root)},
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True)
    except OSError:
        return False
    return True


def main():
    global JSON_OUT
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('text', nargs='*', help='the task (reads stdin when omitted)')
    ap.add_argument('--project', '-p', default=os.environ.get('HERMES_PROJECTS_DEFAULT', ''), help='exact project id, name or alias')
    ap.add_argument('--from', dest='sender', default=os.environ.get('HERMES_INBOX_FROM') or os.environ.get('HERMES_PROFILE') or 'bot',
                    help='sending bot (Hermes profile id), shown as the relay')
    ap.add_argument('--source', default='', help='profile that asked the sending bot (Bot A), for the return to its Bot Chat')
    ap.add_argument('--idempotency-key', '-k', default='', help='stable key of this request (e.g. the message_agent delivery id)')
    ap.add_argument('--chantier', '-c', default='', help='stable slug to keep follow-ups in the same thread')
    ap.add_argument('--list', action='store_true', help='list projects and their pending tasks')
    ap.add_argument('--status', metavar='MANDATE_ID', help='show the state of a mandate (needs --project)')
    ap.add_argument('--json', action='store_true', help='machine-readable output on stdout')
    ap.add_argument('--http', action='store_true', help='deliver through the plugin endpoint instead of the local queue')
    ap.add_argument('--start', action=argparse.BooleanOptionalAction, help='wake the local supervisor after a new deposit')
    ap.add_argument('--forward', nargs=3, metavar=('ORIGIN', 'THREAD', 'REQUEST'),
                    help='deliver an existing Desktop request from its coordinator Bot Chat')
    a = ap.parse_args()
    if a.start and (a.http or a.list or a.status):
        ap.error('--start requires a local deposit')
    JSON_OUT = a.json
    root = data_root()
    if a.list:
        rows = projects(root)
        if a.json:
            print(json.dumps([{'id': r['id'], 'name': r['name'], 'aliases': r.get('aliases') or [], 'pending': r['pending']} for r in rows],
                             ensure_ascii=False))
            return
        for r in rows:
            print(f"{r['id']}\t{r['name']}\t{r['pending']} pending")
        return
    if a.status:
        if not a.project:
            die(2, '--status needs --project')
        st = mandate_status(resolve(root, a.project), a.status.strip())
        print(json.dumps(st, ensure_ascii=False) if a.json else f"{st['id']}: {st.get('status')} (updated {st.get('updated_at')})")
        return
    tok = token(root)
    if not tok:
        die(3, f'bot inbox disabled: create {root / "inbox.token"} (chmod 600) or set HERMES_PROJECTS_INBOX_TOKEN')
    if a.forward:
        if a.http or a.text or a.source or a.idempotency_key or a.chantier:
            die(2, 'forward takes only a stored request')
        try:
            pid, item = M.handoff_item(root, *a.forward)
        except (OSError, ValueError, M.SenderNotAllowed) as exc:
            die(2, 'handoff unavailable: ' + str(exc))
        if os.environ.get('HERMES_PROFILE', 'default') != item['via']:
            die(2, 'wrong Bot Mode profile')
        res = queue_local({'dir': root / 'projects' / pid, 'id': pid}, item)
        if not res['duplicate']:
            res['wake_requested'] = wake_project(root, pid, res['mandate_id'], local_interpreter(root))
        print(json.dumps({'ok': True, 'project': pid, **res}))
        return
    if not a.project:
        die(2, 'which project? use --project (or HERMES_PROJECTS_DEFAULT); --list shows them')
    text = ' '.join(a.text).strip() or sys.stdin.read().strip()
    if not text:
        die(2, 'empty task')
    if len(text) > INBOX_TEXT:
        die(2, f'task too long ({len(text)} > {INBOX_TEXT} characters)')
    if M.is_mandate_result(text):
        die(2, 'this is a mandate result, not a new mandate: it is never queued again (no loop)')
    sender = a.sender.strip().lower()
    source = a.source.strip().lower()
    chantier = a.chantier.strip().lower()
    if not SLUG.fullmatch(sender):
        die(2, 'invalid --from (lowercase Hermes profile id)')
    if source and not SLUG.fullmatch(source):
        die(2, 'invalid --source (lowercase Hermes profile id)')
    if chantier and not SLUG.fullmatch(chantier):
        die(2, 'invalid --chantier (lowercase slug)')
    key_in = a.idempotency_key.strip()
    if key_in and not M.clean_key(key_in):
        die(2, 'invalid --idempotency-key (1-128 chars: letters, digits, . _ : / -)')
    if a.http:
        pid = a.project if PID.fullmatch(a.project) else die(2, '--http needs the project id (see --list)')
    else:
        p = resolve(root, a.project)
        pid = p['id']
    key = key_in or M.derive_key(pid, source or sender, text, chantier)
    item = M.new_item(sender, text, chantier, key=key, source=source, via=sender)
    res = queue_http(pid, item, tok) if a.http else queue_local(p, item)
    if not a.http and a.start is not False:
        python = local_interpreter(root)
        if a.start or (python and sender == 'default' and not source):
            res['wake_requested'] = not res['duplicate'] and wake_project(root, pid, res['mandate_id'], python)
    if a.json:
        print(json.dumps({'ok': True, 'project': pid, **res}, ensure_ascii=False))
        return
    if res['duplicate']:
        print(f'already queued as {res["mandate_id"]} in {pid} (status {res["status"]}); nothing added.')
    else:
        print(f'queued {res["mandate_id"]} in {pid} ({res["pending"]} pending). It reaches the coordinator when the project '
              'is open in Hermes Desktop, or through the scheduled task while Desktop is closed.')


if __name__ == '__main__':
    main()
