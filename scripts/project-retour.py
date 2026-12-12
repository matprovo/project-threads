#!/usr/bin/env python3
"""Thread reports back to the coordinator, even while Hermes Desktop is closed.

Run by a native Hermes scheduled task without an agent (runs inside the gateway, Desktop open or not):

  hermes cron create "every 2m" --no-agent --script project-retour.py --deliver local \
      --name hermes-projects-retour --paused        # created paused; resume after checking

Each pass, read-only on the Hermes databases:
  * for every project, threads the coordinator delegated (report_pending in project.json, or a
    thread attached to a « chantier » still marked running) are looked up in the bot's state.db;
  * when the thread's latest turn is terminal (completed or failed) and ended more than
    --settle seconds ago, the report is composed from its last final answer;
  * it is skipped if the coordinator conversation already holds the same report (same thread and
    ref hash: the Desktop plugin uses the same envelope and hash, so nothing is posted twice);
  * it is skipped while the coordinator is in the middle of a turn (sent on a later pass);
  * otherwise it is written into the coordinator's REAL session through the canonical gateway path:
    `hermes [-p bot] chat --resume <session> --query-file <file> --oneshot -Q`. The coordinator then
    answers (its summary) like for a message the person typed.
At most ONE report per pass, so several threads ending together do not wake the coordinator in a loop.
Prints nothing on stdout (a no-agent cron job delivers its stdout): a log goes to <data root>/retour.log.

Environment: HERMES_PROJECTS_HOME (data root, default ~/hermes-projects), HERMES_HOME (default ~/.hermes),
HERMES_CLI (hermes command, default: hermes_cli.chat_launch.hermes_command() or `hermes` in PATH),
HERMES_PROJECTS_LANG (fr|en, default from settings.json `language`, else fr).
Options: --dry-run (log what would be sent, send nothing), --settle N (default 90), --once-project ID.
Exit code 0 even when nothing is sent; 4 when a send failed (logged).
"""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

THREAD_KEY = re.compile(r'^thread-[a-zA-Z0-9-]{8,80}$')
BOT = re.compile(r'^[a-z0-9][a-z0-9_-]{0,62}$')
PID = re.compile(r'^[a-z0-9][a-z0-9-]{0,62}$')
REPORT_MAX = 4000
DONE, FAILED = {'completed', 'complete', 'done', 'success', 'ok'}, {'failed', 'error'}

TEXT = {
    'fr': {
        'done': 'terminé', 'error': 'échoué', 'untitled': 'Nouveau fil',
        'prompt': ('Le fil « {title} » ({bot}) que tu as délégué a {status}. Sa réponse finale est ci-dessous. '
                   'Dis à la personne en 2 à 4 phrases courtes ce qui a été fait, ce qui reste ou ce qu’elle doit décider, '
                   'et nomme le fil « {title} » pour qu’elle puisse l’ouvrir. Ne recopie pas toute la réponse et ne refais pas ni ne revérifie le travail du fil avec tes propres outils. '
                   'Si ce résultat débloque l’étape suivante du chantier, délègue-la tout de suite dans la même réponse (même « chantier ») sans redemander ; ne demande que pour une action irréversible, la production, une dépense ou un changement d’objectif, avec une question oui/non.'),
        'answer': 'Réponse finale du fil :', 'empty': '(aucun texte dans la réponse finale)',
    },
    'en': {
        'done': 'finished', 'error': 'failed', 'untitled': 'New thread',
        'prompt': ('The thread “{title}” ({bot}) you delegated has {status}. Its final answer is below. '
                   'Tell the person in 2 to 4 short sentences what was done, what is left or what they need to decide, '
                   'and name the thread “{title}” so they can open it. Do not repeat the whole answer and do not redo or re-check the thread’s work with your own tools. '
                   'If this result unlocks the next step of the workstream, delegate it now in the same reply (same “chantier”) without asking; ask only for an irreversible action, production, an expense or a change of goal, with one yes/no question.'),
        'answer': 'Final answer of the thread:', 'empty': '(no text in the final answer)',
    },
}


# ---------- shared with desktop/plugin.js (same envelope, same hash) ----------
def report_ref(text: str) -> str:
    """FNV-1a 32-bit over the UTF-8 bytes of the trimmed final answer (CRLF → LF), 8 hex chars."""
    h = 0x811c9dc5
    for b in str(text or '').replace('\r\n', '\n').strip().encode('utf-8'):
        h ^= b
        h = (h * 0x01000193) & 0xffffffff
    return '%08x' % h


DELEG = re.compile(r'```hermes-delegate[ \t]*\r?\n[\s\S]*?```')


def wrap_report(lang, key, bot, label, title, status, text):
    T = TEXT.get(lang, TEXT['fr'])
    st = status if status in ('done', 'error') else 'done'
    k = key if THREAD_KEY.match(key or '') else ''
    b = bot if BOT.match(bot or '') else ''
    name = re.sub(r'[\]\r\n]', ' ', str(title or '')).strip()[:80] or T['untitled']
    answer = DELEG.sub('', str(text or '')).strip()
    if len(answer) > REPORT_MAX:
        answer = answer[:REPORT_MAX] + '…'
    body = T['prompt'].format(title=name, bot=label, status=T[st]) + '\n\n' + T['answer'] + '\n' + (answer or T['empty'])
    return ('[THREAD REPORT thread=%s bot=%s status=%s ref=%s title=%s]\n%s\n[/THREAD REPORT]'
            % (k, b, st, report_ref(text), name, body))


# ---------- sqlite helpers (read-only) ----------
def ro(path: Path):
    return sqlite3.connect('file:%s?mode=ro' % path, uri=True, timeout=5)


def cols(db, table):
    try:
        return [r[1] for r in db.execute('PRAGMA table_info(%s)' % table)]
    except sqlite3.Error:
        return []


def pick(names, *wanted):
    for w in wanted:
        if w in names:
            return w
    return None


def to_epoch(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return v / 1000.0 if v > 1e12 else float(v)
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(v).replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def latest_turn(db, session_id):
    """Latest admission row of a session: (state, ended_at). state ∈ running|done|error|stopped|None."""
    c = cols(db, 'session_admissions')
    if not c or 'target_session_id' not in c:
        return None, None
    order = pick(c, 'seq', 'id', 'rowid') or 'rowid'
    tcol = pick(c, 'completed_at', 'finished_at', 'ended_at', 'updated_at', 'created_at')
    sel = ', '.join(x for x in ('status', 'outcome', tcol) if x and (x in c))
    row = db.execute('SELECT %s FROM session_admissions WHERE target_session_id=? ORDER BY %s DESC LIMIT 1' % (sel, order),
                     (session_id,)).fetchone()
    if not row:
        return None, None
    d = dict(zip([x for x in ('status', 'outcome', tcol) if x and (x in c)], row))
    status, outcome = str(d.get('status') or ''), str(d.get('outcome') or '')
    ended = to_epoch(d.get(tcol)) if tcol else None
    if status != 'terminal':
        return 'running', ended
    if outcome in DONE:
        return 'done', ended
    if outcome in FAILED:
        return 'error', ended
    return 'stopped', ended


def last_answer(db, session_id):
    c = cols(db, 'messages')
    if not c:
        return ''
    order = pick(c, 'id', 'timestamp') or 'rowid'
    fin = 'finish_reason' in c
    q = ('SELECT content%s FROM messages WHERE session_id=? AND role=\'assistant\' ORDER BY %s DESC LIMIT 40'
         % (', finish_reason' if fin else '', order))
    for row in db.execute(q, (session_id,)):
        content = row[0]
        if fin and row[1] not in (None, 'stop', 'end_turn'):
            continue
        if isinstance(content, str) and content.strip():
            return content
    return ''


def already_reported(db, session_id, key, ref):
    c = cols(db, 'messages')
    if not c:
        return False
    pat = '%[THREAD REPORT thread=' + key + ' %ref=' + ref + '%'
    return db.execute("SELECT 1 FROM messages WHERE session_id=? AND role='user' AND content LIKE ? LIMIT 1",
                      (session_id, pat)).fetchone() is not None


# ---------- hermes data ----------
def data_root() -> Path:
    env = os.environ.get('HERMES_PROJECTS_HOME', '').strip()
    return Path(env) if env and Path(env).is_absolute() else Path.home() / 'hermes-projects'


def hermes_home() -> Path:
    env = os.environ.get('HERMES_HOME', '').strip()
    return Path(env) if env and Path(env).is_absolute() else Path.home() / '.hermes'


def state_db(bot: str) -> Path:
    home = hermes_home()
    return home / 'state.db' if bot in ('', 'default') else home / 'profiles' / bot / 'state.db'


def hermes_cmd():
    env = os.environ.get('HERMES_CLI', '').strip()
    if env:
        return shlex.split(env)
    try:
        from hermes_cli.chat_launch import hermes_command  # public API of the core, when importable
        cmd = hermes_command()
        if cmd:
            return list(cmd) if isinstance(cmd, (list, tuple)) else shlex.split(str(cmd))
    except Exception:
        pass
    found = shutil.which('hermes') or str(Path.home() / '.local' / 'bin' / 'hermes')
    return [found]


def projects(root: Path):
    base = root / 'projects'
    out = []
    if base.is_dir():
        for d in sorted(base.iterdir()):
            if d.is_dir() and PID.match(d.name) and (d / 'project.json').is_file():
                out.append((d.name, d / 'project.json'))
    return out


def settings(root: Path):
    try:
        return json.loads((root / 'settings.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def label(bot, conf):
    labels = conf.get('labels') if isinstance(conf.get('labels'), dict) else {}
    if bot in labels:
        return str(labels[bot])
    return bot[:1].upper() + bot[1:] if bot else ''


def candidates(pid, proj, conf, lang, settle, now):
    """Reports ready to send for one project: list of (main_bot, main_session, envelope)."""
    main = proj.get('main') or {}
    msid = main.get('session_id')
    mbot = main.get('bot') or proj.get('coordinator_bot') or 'default'
    if not msid or not BOT.match(mbot):
        return []
    chantiers = set(v for v in (proj.get('chantiers') or {}).values() if isinstance(v, str))
    found = []
    for key, rec in (proj.get('threads') or {}).items():
        if not isinstance(rec, dict) or not THREAD_KEY.match(key) or not rec.get('session_id'):
            continue
        pending = rec.get('report_pending') is True or (key in chantiers and rec.get('status') in ('creating', 'active'))
        bot = rec.get('bot') or ''
        if not pending or not BOT.match(bot) or rec.get('review') == 'resolved':
            continue
        path = state_db(bot)
        if not path.is_file():
            continue
        try:
            with ro(path) as db:
                state, ended = latest_turn(db, rec['session_id'])
                if state not in ('done', 'error') or (ended is not None and now - ended < settle):
                    continue
                # A failed turn has no final answer of its own: report the failure (ref = its end time,
                # so a later failure of the same thread is reported again).
                text = last_answer(db, rec['session_id']) if state == 'done' else ''
        except sqlite3.Error as e:
            log('%s/%s: lecture impossible (%s)' % (pid, key, e))
            continue
        if state == 'done' and not text.strip():
            continue
        if state == 'error':
            text = ('Le tour du fil a échoué' if lang == 'fr' else 'The thread turn failed') + ' (%s).' % time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(ended or now))
        env = wrap_report(lang, key, bot, label(bot, conf), rec.get('title'), state, text)
        ref = report_ref(text)
        found.append((mbot, msid, key, ref, env))
    return found


LOG = None


def log(msg):
    if LOG is None:
        return
    try:
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write(time.strftime('%Y-%m-%dT%H:%M:%S ') + msg + '\n')
    except OSError:
        pass


def main(argv=None):
    global LOG
    ap = argparse.ArgumentParser(description='Thread reports to the coordinator (Project Threads).')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--settle', type=float, default=90.0)
    ap.add_argument('--once-project')
    a = ap.parse_args(argv)
    root = data_root()
    LOG = root / 'retour.log'
    conf = settings(root)
    lang = os.environ.get('HERMES_PROJECTS_LANG') or conf.get('language') or 'fr'
    lang = 'en' if str(lang).lower().startswith('en') else 'fr'
    now = time.time()
    for pid, pj in projects(root):
        if a.once_project and pid != a.once_project:
            continue
        try:
            proj = json.loads(pj.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        for mbot, msid, key, ref, env in candidates(pid, proj, conf, lang, a.settle, now):
            cpath = state_db(mbot)
            try:
                with ro(cpath) as cdb:
                    if already_reported(cdb, msid, key, ref):
                        continue
                    cstate, _ = latest_turn(cdb, msid)
            except sqlite3.Error as e:
                log('%s: session coordinateur illisible (%s)' % (pid, e))
                continue
            if cstate == 'running':
                log('%s/%s: coordinateur occupé, retour remis au prochain passage' % (pid, key))
                return 0
            if a.dry_run:
                log('%s/%s: [dry-run] retour prêt (ref=%s)' % (pid, key, ref))
                return 0
            with tempfile.NamedTemporaryFile('w', encoding='utf-8', suffix='.txt', delete=False) as f:
                f.write(env)
                qpath = f.name
            cmd = hermes_cmd() + ([] if mbot == 'default' else ['-p', mbot]) + ['chat', '--resume', msid, '--query-file', qpath, '--oneshot', '-Q']
            try:
                r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=900, text=True)
                code, err = r.returncode, (r.stderr or '')[-400:]
            except (OSError, subprocess.TimeoutExpired) as e:
                code, err = -1, str(e)
            finally:
                try:
                    os.unlink(qpath)
                except OSError:
                    pass
            # 3 = the coordinator's turn waits for an approval in Desktop: the report itself was submitted.
            if code in (0, 3):
                log('%s/%s: retour envoyé au coordinateur (ref=%s, code %s)' % (pid, key, ref, code))
                return 0
            log('%s/%s: échec d’envoi (code %s) %s' % (pid, key, code, err.strip()))
            return 4
    return 0


if __name__ == '__main__':
    sys.exit(main())
