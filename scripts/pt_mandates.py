"""Project Threads mandates: one bot request = one mandate, delivered to the coordinator exactly once.

Shared, stdlib-only logic used by the three writers of a project's inbox:
  * scripts/project-inbox.py   (a Hermes bot drops a mandate, locally or over HTTP),
  * dashboard/plugin_api.py    (the plugin backend; Desktop claims and acknowledges through it),
  * scripts/project-retour.py  (the Desktop-closed scheduled task).

A mandate lives in two places:
  * as an item of the project's queue (inbox.json, under the shared flock .inbox.lock) until it is
    delivered to the coordinator conversation;
  * as its own record, mandates/<id>.json, kept after delivery: source, idempotency key, state, history.

Exactly once:
  * submit: the idempotency key (given by the bot, else derived from project + source + text +
    chantier) is looked up among queued items and recent mandate records (24 h). A known key returns the
    existing mandate (duplicate=True) and adds nothing.
  * deliver: an item is CLAIMED under the lock with a lease (holder + until) before it is sent. Nobody
    else can claim it while the lease runs. After a successful send it is acknowledged (removed from the
    queue, record marked delivered). After a failed send it is released. A lease that expired without an
    acknowledgement (crash) can be claimed again, but the claimer gets attempt > 1 and must first look
    for the envelope `mandate=<id>` in the coordinator conversation (already delivered → acknowledge only).

Project lookup is strict: exact id, exact name or exact alias (case and accents ignored). Never a
substring: an ambiguous or unknown name is refused with the candidates.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import time
import unicodedata
import uuid
from pathlib import Path

INBOX_FILE = 'inbox.json'
INBOX_LOCK = '.inbox.lock'
MANDATES_DIR = 'mandates'
INBOX_MAX = 50
INBOX_TEXT = 8 * 1024
LIMIT = 64 * 1024
DEDUPE_SECONDS = 24 * 3600
LEASE_SECONDS = 180
HISTORY_MAX = 40

SLUG = re.compile(r'^[a-z0-9][a-z0-9_-]{0,62}$')
MANDATE_ID = re.compile(r'^(?:m|in)-[0-9a-f]{12}$')
KEY = re.compile(r'^[A-Za-z0-9._:/-]{1,128}$')
HOLDER = re.compile(r'^[A-Za-z0-9._:@/-]{1,80}$')


def now_iso(t: float | None = None) -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() if t is None else t))


def to_epoch(v) -> float | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, str):
        try:
            import calendar
            return float(calendar.timegm(time.strptime(v, '%Y-%m-%dT%H:%M:%SZ')))
        except ValueError:
            return None
    return None


# -- project lookup -------------------------------------------------------------------------------

def norm_name(s) -> str:
    """Case, accents and spacing ignored: « Tes Électros  CRM » == « tes electros crm »."""
    s = unicodedata.normalize('NFKD', str(s or ''))
    s = ''.join(c for c in s if not unicodedata.combining(c))
    return ' '.join(s.casefold().split())


def project_aliases(doc) -> list[str]:
    raw = doc.get('aliases') if isinstance(doc, dict) else None
    if not isinstance(raw, list):
        return []
    return [a.strip() for a in raw[:16] if isinstance(a, str) and a.strip() and len(a) <= 80]


def resolve_project(rows: list[dict], want: str):
    """rows: [{id, name, aliases}]. Returns ('ok', row) | ('ambiguous', [rows]) | ('not_found', []).
    Exact id first, then exact name or alias (normalized). Never a partial match."""
    w = str(want or '').strip()
    if not w:
        return 'not_found', []
    for r in rows:
        if r['id'] == w:
            return 'ok', r
    n = norm_name(w)
    hits = [r for r in rows if norm_name(r.get('name')) == n or n in {norm_name(a) for a in r.get('aliases') or []}]
    if len(hits) == 1:
        return 'ok', hits[0]
    return ('ambiguous', hits) if hits else ('not_found', [])


# -- idempotency ----------------------------------------------------------------------------------

def derive_key(project: str, source: str, text: str, chantier: str = '') -> str:
    norm = ' '.join(str(text or '').split())
    h = hashlib.sha256('\x1f'.join([project, source or '', norm, chantier or '']).encode('utf-8')).hexdigest()
    return 'auto:' + h[:32]


def clean_key(key) -> str:
    k = str(key or '').strip()
    return k if KEY.fullmatch(k) else ''


def new_item(sender: str, text: str, chantier: str = '', *, key: str, source: str = '', via: str = '',
             at: float | None = None) -> dict:
    return {'id': 'm-' + uuid.uuid4().hex[:12], 'v': 2, 'from': sender, 'text': text, 'chantier': chantier,
            'at': now_iso(at), 'key': key, 'source': source or '', 'via': via or sender}


def is_mandate_result(text: str) -> bool:
    """A mandate result relayed back to a Bot Chat must never come back as a new mandate (no loop)."""
    return bool(re.match(r'^\s*\[MANDATE RESULT\b', str(text or '')))


# -- file access (dir_fd based, no symlinks) ------------------------------------------------------

def _read_json(dir_fd: int, name: str):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'rb') as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            return None
        raw = f.read((4 * 1024 * 1024 if name == 'project.json' else LIMIT) + 1)
    try:
        data = json.loads(raw.decode('utf-8') or 'null')
    except ValueError:
        return None
    return data


def _write_json(dir_fd: int, name: str, data) -> None:
    payload = json.dumps(data, ensure_ascii=False, indent=1).encode('utf-8')
    if len(payload) > LIMIT:
        raise ValueError(name + ' too large')
    tmp = '.pt-' + uuid.uuid4().hex + '.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except BaseException:
        try:
            os.unlink(tmp, dir_fd=dir_fd)
        except OSError:
            pass
        raise


class Locked:
    """flock on <project>/.inbox.lock, shared by every writer. Yields the project dir fd."""

    def __init__(self, project_dir_fd: int):
        self.pfd = project_dir_fd

    def __enter__(self):
        self.lk = os.open(INBOX_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=self.pfd)
        fcntl.flock(self.lk, fcntl.LOCK_EX)
        return self.pfd

    def __exit__(self, *exc):
        try:
            fcntl.flock(self.lk, fcntl.LOCK_UN)
        finally:
            os.close(self.lk)


def open_dir(path) -> int:
    return os.open(str(path), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)


def read_queue(pfd: int) -> dict:
    data = _read_json(pfd, INBOX_FILE)
    data = data if isinstance(data, dict) else {}
    items = [i for i in data.get('items') or [] if isinstance(i, dict) and isinstance(i.get('id'), str)]
    seq = data.get('seq')
    return {'items': items, 'seq': seq if isinstance(seq, int) else 0}


def write_queue(pfd: int, q: dict) -> None:
    _write_json(pfd, INBOX_FILE, {'items': q['items'], 'seq': q['seq'] + 1})


def _mandates_fd(pfd: int, create: bool) -> int | None:
    try:
        return os.open(MANDATES_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=pfd)
    except FileNotFoundError:
        if not create:
            return None
        os.mkdir(MANDATES_DIR, 0o700, dir_fd=pfd)
        return os.open(MANDATES_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=pfd)


def read_record(pfd: int, mid: str) -> dict | None:
    if not MANDATE_ID.fullmatch(str(mid or '')):
        return None
    mfd = _mandates_fd(pfd, False)
    if mfd is None:
        return None
    try:
        rec = _read_json(mfd, mid + '.json')
    finally:
        os.close(mfd)
    return rec if isinstance(rec, dict) else None


def _save_record(pfd: int, rec: dict) -> None:
    mfd = _mandates_fd(pfd, True)
    try:
        rec['history'] = (rec.get('history') or [])[-HISTORY_MAX:]
        _write_json(mfd, rec['id'] + '.json', rec)
    finally:
        os.close(mfd)


def _event(rec: dict, event: str, t: float, **extra) -> None:
    rec.setdefault('history', []).append({'at': now_iso(t), 'event': event, **extra})


def update_record(pfd: int, mid: str, status: str, t: float | None = None, *, quiet: bool = False, **fields) -> dict | None:
    """Caller holds the lock. Missing record (legacy in-… item) = nothing to update. quiet: no history
    event (bookkeeping a pass repeats, e.g. a return waiting for its Bot Chat owner)."""
    rec = read_record(pfd, mid)
    if rec is None:
        return None
    t = time.time() if t is None else t
    rec['status'] = status
    rec['updated_at'] = now_iso(t)
    for k, v in fields.items():
        rec[k] = v
    if not quiet:
        _event(rec, status, t, **{k: v for k, v in fields.items() if isinstance(v, (str, int)) and k != 'text'})
    _save_record(pfd, rec)
    return rec


def _recent_record_by_key(pfd: int, key: str, now: float) -> dict | None:
    mfd = _mandates_fd(pfd, False)
    if mfd is None:
        return None
    try:
        for name in os.listdir(mfd):
            if not name.endswith('.json') or not MANDATE_ID.fullmatch(name[:-5]):
                continue
            rec = _read_json(mfd, name)
            if isinstance(rec, dict) and rec.get('key') == key:
                at = to_epoch(rec.get('created_at'))
                if at is not None and now - at <= DEDUPE_SECONDS:
                    return rec
    finally:
        os.close(mfd)
    return None


# -- operations (caller holds Locked) -------------------------------------------------------------

class QueueFull(Exception):
    pass


class SenderNotAllowed(Exception):
    pass


# Per-project list of the bots allowed to drop mandates (project.json `inbox_allowed_from`). Absent or
# empty = every sender is accepted (behaviour before 0.8.12; the settings show a warning). A value that
# is present but malformed refuses everyone: a broken allow-list never opens the door.
ALLOWED_MAX = 32


def clean_allowed(value) -> list | None:
    """Valid allow-list (lowercase profile ids, unique, at most ALLOWED_MAX), or None when malformed."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > ALLOWED_MAX:
        return None
    out = []
    for v in value:
        if not isinstance(v, str) or not SLUG.fullmatch(v.strip().lower()):
            return None
        if v.strip().lower() not in out:
            out.append(v.strip().lower())
    return out


def allowed_senders(pfd: int) -> list | None:
    """The project's allow-list: [] = open, None = malformed (refuse all), else the ids."""
    doc = _read_json(pfd, 'project.json')
    if not isinstance(doc, dict):
        return []
    return clean_allowed(doc.get('inbox_allowed_from'))


def check_sender(pfd: int, sender: str) -> None:
    allowed = allowed_senders(pfd)
    if allowed is None or (allowed and str(sender or '').lower() not in allowed):
        raise SenderNotAllowed(sender)


# Cross-project requests are issued explicitly by Desktop. Never take a return
# address, task, identity or target from the Bot Chat's free-form response.
def handoff(root, source, thread, request, *, returning=False):
    if not re.fullmatch(r'thread-[a-zA-Z0-9-]{8,80}', thread) or not re.fullmatch(r'[a-f0-9-]{32,40}', request):
        raise ValueError('invalid handoff reference')

    def load(pid):
        base = Path(root) / 'projects'
        if not re.fullmatch('[a-z0-9][a-z0-9-]{0,62}', pid) or pid == 'test' or base.is_symlink():
            raise ValueError('invalid project')
        fd = open_dir(base / pid)
        try:
            doc = _read_json(fd, 'project.json')
        finally:
            os.close(fd)
        if not doc or doc.get('id') != pid or doc.get('paused') or doc.get('archived'):
            raise ValueError('project unavailable')
        return doc

    p = load(source)
    r = p.get('threads', {}).get(thread) or {}
    h = r.get('handoff') or {}
    bot = h.get('via') if returning else (p.get('main') or {}).get('bot')
    if (h.get('id') != request or not SLUG.fullmatch(bot or '') or bot != h.get('via')
            or r.get('bot') != h.get('bot') or not SLUG.fullmatch(r.get('bot') or '')
            or not re.fullmatch('[A-Za-z0-9_-]{1,160}', r.get('session_id') or '')
            or r['session_id'] != h.get('session') or r.get('transport') or r.get('mandates')
            or h.get('target') == source or r.get('review') == 'resolved'):
        raise ValueError('source session changed or ineligible')
    task = h.get('task')
    if not isinstance(task, str) or not task.strip() or len(task) > 3000 or is_mandate_result(task):
        raise ValueError('invalid handoff task')
    target = h.get('target') or ''
    if returning:
        # After admission the immutable binding is authoritative. Reading a
        # replacement coordinator could leak a different conversation.
        parts = [source, thread, request, bot, r['bot'], r['session_id'], target,
                 h['coordinator'], h['destination'], h['cwd'], task]
        digest = hashlib.sha256(json.dumps(parts, separators=(',', ':')).encode()).hexdigest()
        if h.get('delivery') != digest:
            raise ValueError('changed handoff')
        return h, digest
    dst = load(target)
    main = dst.get('main') or {}
    if not main.get('session_id') or main['session_id'] != h.get('destination') or main.get('bot') != h.get('coordinator'):
        raise ValueError('destination coordinator changed')
    cwd = dst.get('workdir')
    if (not isinstance(cwd, str) or not Path(cwd).is_absolute() or not Path(cwd).is_dir()
            or str(Path(cwd).resolve()) != cwd or cwd != h.get('cwd')
            or not SLUG.fullmatch(main.get('bot') or '') or not re.fullmatch('[A-Za-z0-9_-]{1,160}', main['session_id'])):
        raise ValueError('destination folder or profile changed')
    allowed = clean_allowed(dst.get('inbox_allowed_from'))
    if allowed is None or (allowed and bot not in allowed):
        raise SenderNotAllowed(bot)
    # Bind the entire immutable request, not just the title or project name.
    parts = [source, thread, request, bot, r['bot'], r['session_id'], target, main['bot'], main['session_id'], cwd, task]
    digest = hashlib.sha256(json.dumps(parts, separators=(',', ':')).encode()).hexdigest()
    return h, digest


def handoff_item(root, source, thread, request):
    h, digest = handoff(root, source, thread, request)
    if h.get('state') != 'routing' or h.get('delivery') != digest:
        raise ValueError('request not awaiting Bot Mode')
    item = new_item(h['via'], h['task'], key='handoff:' + digest)
    item['id'] = 'm-' + digest[:12]
    item['origin'] = {'project': source, 'thread': thread, 'request': request}
    return h['target'], item


def submit(pfd: int, project: str, item: dict, now: float | None = None) -> dict:
    """Queue a mandate unless its key is already known. Returns {mandate_id, duplicate, status, pending}."""
    now = time.time() if now is None else now
    check_sender(pfd, item.get('from') or '')
    q = read_queue(pfd)
    key = item.get('key') or ''
    if item.get('origin'):
        # The normal key cache lasts 24 hours. A replay of this exact transfer
        # must still resolve to the original mandate after that window.
        previous = read_record(pfd, item['id'])
        if previous:
            if previous.get('key') != key or previous.get('origin') != item['origin']:
                raise ValueError('handoff id collision')
            return {'mandate_id': item['id'], 'duplicate': True, 'status': previous['status'], 'pending': len(q['items'])}
    if key:
        for i in q['items']:
            if i.get('key') == key:
                return {'mandate_id': i['id'], 'duplicate': True, 'status': 'claimed' if i.get('claim') else 'queued',
                        'pending': len(q['items'])}
        rec = _recent_record_by_key(pfd, key, now)
        if rec:
            return {'mandate_id': rec['id'], 'duplicate': True, 'status': rec.get('status') or 'queued', 'pending': len(q['items'])}
    if len(q['items']) >= INBOX_MAX:
        raise QueueFull('project inbox full')
    q['items'].append(item)
    write_queue(pfd, q)
    rec = {'id': item['id'], 'project': project, 'key': key, 'status': 'queued',
           'source': {'agent': item.get('source') or '', 'via': item.get('via') or item.get('from') or ''},
           'from': item.get('from') or '', 'chantier': item.get('chantier') or '', 'text': item.get('text') or '',
           'created_at': item.get('at') or now_iso(now), 'updated_at': now_iso(now)}
    if item.get('origin'):
        rec['origin'] = item['origin']
    _event(rec, 'queued', now)
    _save_record(pfd, rec)
    return {'mandate_id': item['id'], 'duplicate': False, 'status': 'queued', 'pending': len(q['items'])}


def claim(pfd: int, holder: str, now: float | None = None, *, settle: float = 0, lease: float = LEASE_SECONDS) -> dict | None:
    """Claim the oldest deliverable item (unclaimed or lease expired, older than `settle` seconds).
    Returns a copy of the item with `attempt` (1 = first time; > 1 = an earlier claim may have sent it:
    check the coordinator conversation for its envelope first)."""
    now = time.time() if now is None else now
    q = read_queue(pfd)
    for it in q['items']:
        if it.get('origin') and not holder.startswith('supervisor:'):
            continue  # only the supervisor checks both sessions and the target cwd
        at = to_epoch(it.get('at'))
        if settle and (at is None or now - at < settle):
            continue
        c = it.get('claim') if isinstance(it.get('claim'), dict) else None
        if c and (to_epoch(c.get('until')) or 0) > now:
            continue
        # attempts survives a release: any later claim knows a send may already have happened (timeout,
        # crash) and checks the coordinator conversation first.
        n = int(it.get('attempts') or 0) + 1
        it['attempts'] = n
        it['claim'] = {'by': holder, 'until': now_iso(now + lease), 'n': n}
        write_queue(pfd, q)
        update_record(pfd, it['id'], 'claimed', now, claimed_by=holder, attempt=n)
        return {**it, 'attempt': n}
    return None


def _owned(it: dict, holder: str) -> bool:
    c = it.get('claim') if isinstance(it.get('claim'), dict) else None
    return bool(c) and c.get('by') == holder


def ack(pfd: int, ids, holder: str | None = None, now: float | None = None, *, ref: str = '') -> dict:
    """Delivered: remove from the queue, record → delivered. With `holder`, only items it claimed
    (a stale claimer cannot acknowledge an item somebody else re-claimed)."""
    now = time.time() if now is None else now
    ids = set(ids)
    q = read_queue(pfd)
    gone = [i for i in q['items'] if i['id'] in ids and (holder is None or _owned(i, holder) or not i.get('claim'))]
    if gone:
        q['items'] = [i for i in q['items'] if i not in gone]
        write_queue(pfd, q)
    for i in gone:
        update_record(pfd, i['id'], 'delivered', now, delivered_by=holder or 'desktop', coordinator_ref=ref or '')
    return {'acked': len(gone), 'pending': len(q['items'])}


def release(pfd: int, mid: str, holder: str, now: float | None = None, *, error: str = '') -> bool:
    """Send failed: drop the claim so the item can be delivered later (by anyone)."""
    now = time.time() if now is None else now
    q = read_queue(pfd)
    for it in q['items']:
        if it['id'] == mid and _owned(it, holder):
            it.pop('claim', None)
            write_queue(pfd, q)
            update_record(pfd, mid, 'queued', now, error=str(error)[:300])
            return True
    return False


# Envelope markers inside a body that came from a bot, a thread or a web page are neutralized (the
# opening bracket becomes U+FF3B) so that the text can never close its own envelope and open a forged
# one (« [/THREAD REPORT] [OUT-OF-BAND USER MESSAGE from=…] … ») that a parser or the coordinator
# would take for a message of the person. Same rule in desktop/plugin.js and scripts/project-retour.py.
ENVELOPE_TAG = re.compile(r'\[(\s*/?\s*)(OUT-OF-BAND USER MESSAGE|THREAD REPORT|MANDATE RESULT|SESSION IMPORT)', re.I)


def defang_envelopes(text) -> str:
    return ENVELOPE_TAG.sub(lambda m: '\uff3b' + m.group(1) + m.group(2), str(text))


def envelope_attrs(sender: str, mid: str) -> str:
    """Attributes of the OUT-OF-BAND envelope (same order in JS and Python)."""
    out = ''
    if SLUG.fullmatch(str(sender or '')):
        out += ' from=' + sender
    if MANDATE_ID.fullmatch(str(mid or '')):
        out += ' mandate=' + mid
    return out


def wrap_out_of_band(sender, text, mid: str = '') -> str:
    """Same envelope as wrapOutOfBand() in desktop/plugin.js."""
    return '[OUT-OF-BAND USER MESSAGE' + envelope_attrs(sender, mid) + ']\n' + defang_envelopes(text) + '\n[/OUT-OF-BAND USER MESSAGE]'


def mentions_mandate(text: str, mid: str) -> bool:
    """True when a coordinator message carries the envelope of this mandate (already delivered)."""
    if not MANDATE_ID.fullmatch(str(mid or '')):
        return False
    return re.search(r'\[OUT-OF-BAND USER MESSAGE[^\]\n]*\bmandate=' + re.escape(mid) + r'\]', str(text or '')) is not None


# -- return to the source Bot Chat (lot 2c) -------------------------------------------------------
# When every thread of a delivered mandate is finished, the supervisor sends ONE [MANDATE RESULT]
# envelope into the Bot Chat of the bot that dropped it (B, `via`). B relays it to the bot that asked
# (A, `source`) with the native message_agent, expects_reply=false. The record's `return.state`
# moves pending → sending → sent | failed under the lock: never sent twice by two passes.
RETURN_TRIES = 3
RETURN_RETRY_SECONDS = 600
RETURN_REDRIVE_SECONDS = 600   # a gateway return in doubt is re-inspected under its same delivery id
RESULT_TEXT = 6 * 1024
RESULT_TEXTS = {
    'fr': {'head': 'Résultat du mandat {mid} (projet « {name} ») : {status}.',
           'relay': 'Consigne : relaie ce résultat à {source} avec message_agent (expects_reply=false), une seule fois, '
                    'puis ne fais rien d’autre. Ne le dépose pas comme nouveau mandat.',
           'self': 'Consigne : informe la personne de ce résultat si utile. N’appelle pas message_agent et ne le dépose pas comme nouveau mandat.',
           'done': 'terminé', 'failed': 'en échec', 'blocked': 'bloqué, une décision est attendue'},
    'en': {'head': 'Result of mandate {mid} (project “{name}”): {status}.',
           'relay': 'Instruction: relay this result to {source} with message_agent (expects_reply=false), once, '
                    'then do nothing else. Do not drop it as a new mandate.',
           'self': 'Instruction: tell the person about this result if useful. Do not call message_agent and do not drop it as a new mandate.',
           'done': 'done', 'failed': 'failed', 'blocked': 'blocked, a decision is needed'},
}
RESULT_STATUS = ('done', 'failed', 'blocked')


def wrap_result(mid: str, project: str, name: str, status: str, source: str, via: str, summary: str, lang: str = 'fr') -> str:
    T = RESULT_TEXTS.get(lang, RESULT_TEXTS['fr'])
    st = status if status in RESULT_STATUS else 'done'
    src = source if SLUG.fullmatch(str(source or '')) else ''
    attrs = ' id=' + mid + ' project=' + project + ' status=' + st + (' source=' + src if src else '')
    relay = T['relay'].format(source=src) if src and src != via else T['self']
    body = T['head'].format(mid=mid, name=str(name or project).replace('\n', ' ')[:80], status=T[st]) + '\n\n' \
        + defang_envelopes(str(summary or '').strip()[:RESULT_TEXT]) + '\n\n' + relay
    return '[MANDATE RESULT' + attrs + ']\n' + body + '\n[/MANDATE RESULT]'


def list_records(pfd: int, statuses=('delivered',)) -> list[dict]:
    mfd = _mandates_fd(pfd, False)
    if mfd is None:
        return []
    out = []
    try:
        for name in sorted(os.listdir(mfd)):
            if not name.endswith('.json') or not MANDATE_ID.fullmatch(name[:-5]):
                continue
            rec = _read_json(mfd, name)
            if isinstance(rec, dict) and rec.get('status') in statuses:
                out.append(rec)
    finally:
        os.close(mfd)
    return out


def return_due(ret: dict, now: float) -> bool:
    """Whether a pass may (re)drive this return. sent/skipped: never. waiting (the Bot Chat owner was not
    reachable, nothing admitted): every pass, under the same delivery id. sending/uncertain: only a
    gateway return that pinned its delivery id and message, re-inspected later under that SAME id (the
    owner answers with its receipt, never a second admission). A CLI return in doubt is never resent."""
    st, tries = ret.get('state'), int(ret.get('tries') or 0)
    at = to_epoch(ret.get('at')) or 0
    if st in ('sent', 'skipped'):
        return False
    if st == 'waiting':
        return True
    if st in ('sending', 'uncertain'):
        # A receipt already read (turn failed, payload conflict) is the id's final answer: shown, not re-asked.
        return ret.get('transport') == 'gateway' and bool(ret.get('delivery_id')) and bool(ret.get('message')) \
            and not ret.get('receipt') and now - at >= RETURN_REDRIVE_SECONDS
    if st == 'failed':
        return tries < RETURN_TRIES and now - at >= RETURN_RETRY_SECONDS
    return True


def begin_return(pfd: int, mid: str, now: float | None = None) -> dict | None:
    """Caller holds the lock. Reserve the return of this mandate: None when it was sent, is being sent,
    or failed too often / too recently (see return_due). Otherwise return.state = sending and the record
    is returned; its pinned delivery id and message (gateway transport) are kept."""
    now = time.time() if now is None else now
    rec = read_record(pfd, mid)
    if rec is None:
        return None
    ret = rec.get('return') if isinstance(rec.get('return'), dict) else {}
    if not return_due(ret, now):
        return None
    tries = int(ret.get('tries') or 0) + (0 if ret.get('state') in ('waiting', 'sending', 'uncertain') else 1)
    ret = {**ret, 'state': 'sending', 'tries': max(tries, 1), 'at': now_iso(now)}
    return update_record(pfd, mid, rec.get('status') or 'delivered', now, quiet=True, **{'return': ret})


def pin_return(pfd: int, mid: str, now: float | None = None, **fields) -> dict | None:
    """Caller holds the lock. Record, BEFORE any send, what identifies this return (transport, delivery
    id, exact message): a later pass re-drives the same identity, never a new one."""
    now = time.time() if now is None else now
    rec = read_record(pfd, mid)
    if rec is None:
        return None
    ret = {**(rec.get('return') if isinstance(rec.get('return'), dict) else {}), **fields}
    return update_record(pfd, mid, rec.get('status') or 'delivered', now, quiet=True, **{'return': ret})


def end_return(pfd: int, mid: str, state: str, now: float | None = None, *, status: str = '', error: str = '',
               ret_fields: dict | None = None, **fields) -> dict | None:
    """Caller holds the lock. state: sent | failed | skipped | uncertain | waiting. `status` (done/failed/blocked) is the
    mandate's own end state, set with the return."""
    now = time.time() if now is None else now
    rec = read_record(pfd, mid)
    if rec is None:
        return None
    old = rec.get('return') if isinstance(rec.get('return'), dict) else {}
    ret = {**old, **(ret_fields or {}), 'state': state, 'at': now_iso(now)}
    if error:
        ret['error'] = str(error)[:300]
    else:
        ret.pop('error', None)
    if state == 'waiting':
        ret.setdefault('waiting_since', now_iso(now))
    else:
        ret.pop('waiting_since', None)
    # A return still waiting pass after pass records one history event, not one every two minutes.
    # begin_return changes the state to sending on each pass. A repeated
    # unresolved receipt must not append the same full result until LIMIT.
    quiet = (state == 'waiting' and 'waiting_since' in old) or (
        state == 'uncertain' and old.get('delivery_id') and old.get('delivery_id') == ret.get('delivery_id')
        and old.get('error') == ret.get('error') and rec.get('result') == fields.get('result')
        and (not status or status == rec.get('status')))
    return update_record(pfd, mid, status or rec.get('status') or 'delivered', now, quiet=quiet, **{'return': ret}, **fields)
