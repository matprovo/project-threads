#!/usr/bin/env python3
"""Direct conversation with a thread that runs on the runner (transport "acp"). Stdlib only.

One logic for every writer, under the same flock as the plugin backend and the supervisor
(<project>/.project.lock):

  send()   a message from the person (thread chat) or from the coordinator: started at once in the SAME
           engine session when the thread is idle; queued (pending_followups) while a turn runs. With
           interrupt=True it goes to the head of the queue and the current turn is cancelled
           (session/cancel): the runner sends it as soon as the turn has stopped.
  steer()  a message from the person that joins the turn RUNNING now (ACP `_session/steering`, only when
           the engine announces it). Never queued, never a new turn: refused with the exact reason
           otherwise (steer.unsupported, steer.idle, ...), so the person picks queue or interrupt.
  drain()  called by the runner at the end of every turn (`pt_threads.py drain --pdir P --thread K`):
           the next queued message, if any. Desktop open or closed, nothing waits for the 2-minute pass.

Only delegated turns are sent back to the coordinator. Direct messages stay in the thread.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import sys
import subprocess
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pt_harness as HX  # noqa: E402

QUEUE_MAX = 5
TEXT_MAX = 20000
NATIVE = HX.NATIVE


class ThreadError(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status, self.code = status, code


def now_iso() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def _settings(root: Path) -> dict:
    try:
        d = json.loads((root / 'settings.json').read_text(encoding='utf-8'))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


class _Locked:
    """flock on .project.lock + read; write() replaces project.json atomically (same as the backend)."""

    def __init__(self, pdir: Path):
        self.pdir = Path(pdir)
        self.path = self.pdir / 'project.json'

    def __enter__(self):
        self.fd = os.open(str(self.pdir / '.project.lock'), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        self.proj = json.loads(self.path.read_text(encoding='utf-8'))
        return self

    def write(self):
        tmp = self.pdir / ('.project.json.%s.tmp' % uuid.uuid4().hex[:8])
        tmp.write_text(json.dumps(self.proj, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(tmp, self.path)

    def __exit__(self, *exc):
        os.close(self.fd)


def _thread(proj: dict, key: str) -> dict:
    rec = (proj.get('threads') or {}).get(key)
    if not isinstance(rec, dict):
        raise ThreadError(404, 'thread.unknown')
    if rec.get('harness') in (None, NATIVE):
        raise ThreadError(409, 'thread.notExternal')
    if rec.get('transport') != 'acp':
        raise ThreadError(409, 'thread.notLive')
    if 'resolved' in (rec.get('review'), rec.get('status')):
        raise ThreadError(409, 'thread.resolved')
    return rec


def _account(pdir: Path, key: str, rec: dict) -> None:
    # Checked before ANY write (queue, interrupt, run): a thread whose engine may run only on a Hermes-chosen
    # account it cannot get is refused as it stands, its queue and session unchanged.
    try:
        HX.check_account(rec.get('harness'), pdir, key)
    except HX.AccountRefused as e:
        raise ThreadError(409, e.code) from None


def _account_first(pdir: Path, key: str) -> None:
    # Same rule, read without the lock: a refused thread does not even create the lock file. The check is
    # made again under the lock (the thread record may change in between).
    try:
        rec = (json.loads((pdir / 'project.json').read_text(encoding='utf-8')).get('threads') or {}).get(key)
    except (OSError, ValueError, AttributeError):
        return
    if isinstance(rec, dict):
        _account(pdir, key, rec)


def _owes_report(proj, rec):
    # Do not replace the delegated run id with a follow-up before the report is durable.
    return bool((proj.get('main') or {}).get('session_id') and rec.get('report_pending')
                and rec.get('report_mode') != 'summary')


def _busy(pdir: Path, rec: dict) -> dict | None:
    run = HX.load_run(pdir, rec['run']) if rec.get('run') else None
    return run if run and run.get('state') not in HX.TERMINAL else None


def _start(pdir: Path, proj: dict, key: str, rec: dict, text: str, sender: str, ref: str, conf: dict) -> dict:
    sid = (rec.get('harness_session') or {}).get('session_id')
    if not sid and rec.get('run'):
        # The first turn gave the session id to its run before the supervisor copied it to the thread.
        sid = (HX.load_run(pdir, rec['run']) or {}).get('session_id')
        if sid:
            rec.setdefault('harness_session', {'harness': rec.get('harness')})['session_id'] = sid
    if not sid:
        raise ThreadError(409, 'thread.noSessionYet')
    root = Path(pdir).resolve().parent.parent
    try:
        ad = HX.adapter(rec['harness'], conf)
    except HX.HarnessError as e:
        raise ThreadError(409, 'engine.unavailable: %s' % e) from None
    st = HX.availability(conf, root).get(rec['harness']) or {}
    perm = rec.get('permission') or HX.effective_permission(conf, proj, rec.get('bot'))
    run = HX.start(pdir, ad, st.get('manifest') or {}, thread=key, bot=rec.get('bot') or '', prompt=text, cwd=rec.get('cwd') or str(pdir),
                   permission=perm, session_id=sid, model=rec.get('harness_model'), git=HX.project_git(proj), transport='acp',
                   user_text=text, sender=sender, ref=ref)
    rec['run'] = run['id']
    rec['runs'] = ((rec.get('runs') or []) + [run['id']])[-50:]
    rec['status'] = 'error' if run.get('state') in HX.TERMINAL else 'active'
    rec['report_pending'] = sender == 'coordinator'
    rec['report_turn'] = run['id']
    rec['updated_at'] = now_iso()
    if rec.get('review') in ('awaiting_input', 'blocked'):
        rec.pop('review')                                 # the thread got its answer
    rec.pop('report_mode', None)
    rec.pop('person_notes', None)
    return run


def send(pdir: Path, key: str, text: str, sender: str = 'person', interrupt: bool = False, ref: str | None = None,
         conf: dict | None = None) -> dict:
    text = str(text or '').strip()
    if not text:
        raise ThreadError(422, 'message.empty')
    if len(text) > TEXT_MAX:
        raise ThreadError(413, 'message.tooLong')
    if sender not in ('person', 'coordinator'):
        raise ThreadError(422, 'message.sender')
    pdir = Path(pdir)
    conf = conf if conf is not None else _settings(pdir.resolve().parent.parent)
    ref = ref or 'm-' + uuid.uuid4().hex[:12]
    cancel_run, idle_queue = None, False
    _account_first(pdir, key)
    with _Locked(pdir) as lk:
        rec = _thread(lk.proj, key)
        _account(pdir, key, rec)
        busy = _busy(pdir, rec)
        q = rec.get('pending_followups') if isinstance(rec.get('pending_followups'), list) else []
        if busy or q or _owes_report(lk.proj, rec):
            if any(isinstance(x, dict) and x.get('ref') == ref for x in q):
                return {'queued': True, 'duplicate': True, 'position': [x.get('ref') for x in q].index(ref) + 1}
            if len(q) >= QUEUE_MAX:
                raise ThreadError(409, 'queue.full')
            item = {'ref': ref, 'task': text, 'from': sender, 'at': now_iso()}
            q = [item] + q if interrupt else q + [item]
            rec['pending_followups'] = q
            lk.write()
            if interrupt and busy:
                cancel_run = busy['id']
            out = {'queued': True, 'position': q.index(item) + 1, 'interrupt': bool(interrupt and busy)}
            idle_queue = not busy
        else:
            run = _start(pdir, lk.proj, key, rec, text, sender, ref, conf)
            lk.write()
            out = {'queued': False, 'run': run['id'], 'state': run.get('state')}
    if cancel_run:
        out['cancel'] = HX.cancel(pdir, cancel_run)
    elif idle_queue:                                      # older messages were waiting (e.g. runner was down)
        out['drain'] = drain(pdir, key, conf)
    return out


def steer(pdir: Path, key: str, text: str, ref: str | None = None) -> dict:
    """The person's instruction joins the turn in progress (no queue, no new turn, no fallback)."""
    text = str(text or '').strip()
    if not text:
        raise ThreadError(422, 'message.empty')
    if len(text) > TEXT_MAX:
        raise ThreadError(413, 'message.tooLong')
    pdir = Path(pdir)
    try:
        proj = json.loads((pdir / 'project.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raise ThreadError(404, 'project.unknown') from None
    rec = _thread(proj, key)
    run = _busy(pdir, rec)
    if not run:
        raise ThreadError(409, 'steer.idle')
    if run.get('transport') != 'acp':
        raise ThreadError(409, 'steer.unsupported')
    rc = HX.runner_client()
    try:
        out = rc.request('POST', '/steer', {'project_dir': str(pdir.resolve()), 'run_id': run['id'], 'text': text,
                                            'ref': ref or 'p-' + uuid.uuid4().hex[:12], 'from': 'person'},
                         root=pdir.resolve().parent.parent)
    except rc.RunnerError as e:
        if e.status == 404:
            raise ThreadError(409, 'steer.idle') from None
        if e.status == 409 and str(e.error).startswith('steer.'):
            raise ThreadError(409, str(e.error)) from None
        raise ThreadError(e.status or 503, 'runner.unavailable' if not e.status else str(e.error)) from None
    return {'steered': True, 'run': run['id'], 'deferred': bool(out.get('deferred'))}


def drain(pdir: Path, key: str, conf: dict | None = None) -> dict:
    """The next queued message of this thread, when no turn is running. Safe to call any time."""
    pdir = Path(pdir)
    conf = conf if conf is not None else _settings(pdir.resolve().parent.parent)
    try:
        _account_first(pdir, key)
    except ThreadError as e:
        return {'sent': False, 'why': e.code}
    with _Locked(pdir) as lk:
        try:
            rec = _thread(lk.proj, key)
            _account(pdir, key, rec)
        except ThreadError as e:
            return {'sent': False, 'why': e.code}
        if _busy(pdir, rec):
            return {'sent': False, 'why': 'busy'}
        if _owes_report(lk.proj, rec):
            return {'sent': False, 'why': 'report_pending'}
        q = [x for x in (rec.get('pending_followups') or []) if isinstance(x, dict) and isinstance(x.get('task'), str)]
        if not q:
            return {'sent': False, 'why': 'empty'}
        item = q[0]
        try:
            run = _start(pdir, lk.proj, key, rec, item['task'], item.get('from') or 'coordinator', item.get('ref'), conf)
        except (ThreadError, HX.HarnessError) as e:
            return {'sent': False, 'why': str(e)}
        if run.get('state') == 'harness_unavailable':
            rec['status'] = 'error'
            lk.write()                                    # the message stays queued: nothing is lost
            return {'sent': False, 'why': 'runner_unavailable'}
        rest = q[1:]
        if rest:
            rec['pending_followups'] = rest
        else:
            rec.pop('pending_followups', None)
        rec['auto_rounds'] = int(rec.get('auto_rounds') or 0) + (0 if item.get('from') == 'person' else 1)
        lk.write()
        return {'sent': True, 'run': run['id']}


def print_events_to_live(run: dict, raw_events: list[dict]) -> list[dict]:
    """Convert print-mode run events (Codex / Antigravity / Claude print) into the unified liveRows schema."""
    out = []
    has_user = any(isinstance(e, dict) and e.get('kind') == 'user.message' for e in (raw_events or []))
    if not has_user and isinstance(run.get('user_text'), str) and run['user_text']:
        out.append({'seq': 0, 'at': run.get('started_at') or '', 'kind': 'user.message',
                    'data': {'text': run['user_text'], 'from': run.get('sender') or 'coordinator'}})
    emitted_text = False
    emitted_errors = set()
    acc = ''
    acc_step = None
    last_seq = 0
    for e in raw_events or []:
        if not isinstance(e, dict):
            continue
        seq = int(e.get('seq') or 0)
        last_seq = max(last_seq, seq)
        at = e.get('at') or ''
        kind = e.get('kind')
        d = e.get('data') if isinstance(e.get('data'), dict) else {}
        if kind == 'user.message':
            out.append({'seq': seq, 'at': at, 'kind': 'user.message', 'data': d})
        elif kind == 'tool.started':
            tid = str(d.get('id') or f'p-{seq}')
            tool_name = str(d.get('tool') or 'tool')
            out.append({'seq': seq, 'at': at, 'kind': 'tool',
                        'data': {'id': tid, 'title': tool_name, 'kind': tool_name, 'status': 'in_progress'}})
        elif kind == 'tool.completed':
            tid = str(d.get('id') or f'p-{seq}')
            out.append({'seq': seq, 'at': at, 'kind': 'tool',
                        'data': {'id': tid, 'status': 'failed' if d.get('error') else 'completed'}})
        elif kind == 'message':
            text = str(d.get('text') or '')
            if not text:
                continue
            if d.get('delta'):
                step = d.get('step')
                if acc_step != step:
                    acc = ''
                    acc_step = step
                if acc and text.startswith(acc):
                    chunk = text[len(acc):]
                    acc = text
                else:
                    chunk = text
                    acc = acc + text
                if chunk:
                    emitted_text = True
                    out.append({'seq': seq, 'at': at, 'kind': 'message.delta', 'data': {'text': chunk}})
            else:
                if text == acc:
                    continue
                chunk = ('\n\n' + text) if emitted_text else text
                acc = text
                acc_step = None
                emitted_text = True
                out.append({'seq': seq, 'at': at, 'kind': 'message.delta', 'data': {'text': chunk}})
        elif kind == 'error':
            msg = str(d.get('message') or '')
            if msg.strip():
                emitted_errors.add(msg.strip())
            out.append({'seq': seq, 'at': at, 'kind': 'error', 'data': {'message': msg}})
        elif kind == 'approval.denied':
            out.append({'seq': seq, 'at': at, 'kind': 'error',
                        'data': {'message': 'Permission denied: ' + str(d.get('tool') or ''), 'category': 'permission'}})
        elif kind == 'usage':
            out.append({'seq': seq, 'at': at, 'kind': 'usage', 'data': d})
        elif kind == 'turn.completed':
            res_text = str(d.get('result') or '')
            if res_text and not emitted_text and not (d.get('is_error') and res_text.strip() in emitted_errors):
                emitted_text = True
                out.append({'seq': seq, 'at': at, 'kind': 'message.delta', 'data': {'text': res_text}})
    final_res = str((run.get('result') or {}).get('result') or '') if isinstance(run.get('result'), dict) else ''
    if (not emitted_text and run.get('state') in HX.TERMINAL and final_res
            and not (run.get('state') == 'failed' and final_res.strip() in emitted_errors)):
        out.append({'seq': last_seq + 1, 'at': run.get('ended_at') or run.get('updated_at') or '',
                    'kind': 'message.delta', 'data': {'text': final_res}})
    return out


def thread_events(pdir: Path, rec: dict, since: dict | None = None, limit_runs: int = 50) -> dict:
    """The thread's chat: normalized events of its runs, oldest first. `since` = {run_id: last seq seen}
    returns only what is new (the Desktop polls it while the thread is open)."""
    since = since or {}
    out = []
    rids = (rec.get('runs') or ([rec['run']] if rec.get('run') else []))[-limit_runs:]
    for rid in rids:
        run = HX.load_run(pdir, rid)
        if not run:
            continue
        seen = int(since.get(rid) or 0)
        if run.get('transport') != 'acp':
            is_term = run.get('state') in HX.TERMINAL
            durable = max(int(run.get('last_event_seq') or 0), 1)
            if is_term and seen >= durable:
                continue
            raw, live_st = HX.live_events(pdir, run)
            evs = print_events_to_live(run, raw)
            pub = HX.public_run({**run, 'state': live_st or run.get('state')})
            out.append({'run': pub, 'events': evs[-3000:], 'replace': True,
                        'durable_seq': durable if is_term else 0})
            continue
        if seen and seen >= int(run.get('last_event_seq') or 0) and run.get('state') in HX.TERMINAL:
            continue
        evs = []
        try:
            with open(HX.runs_dir(pdir) / ('%s.events.jsonl' % rid), encoding='utf-8') as f:
                for line in f:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(e, dict) and int(e.get('seq') or 0) > seen:
                        evs.append(e)
        except OSError:
            pass
        out.append({'run': HX.public_run(run), 'events': evs[-3000:]})
    return {'runs': out, 'queue': [{'ref': x.get('ref'), 'task': x.get('task'), 'from': x.get('from')}
                                   for x in (rec.get('pending_followups') or []) if isinstance(x, dict)]}


def _settle_finished(pdir, key):
    """Runner completion hook only. Never wait for a supervisor while holding the project lock."""
    try:
        with _Locked(pdir) as lk:
            project = lk.proj
            rec = (project.get('threads') or {}).get(key) or {}
            # A fast first turn can finish before the supervisor saves the run id.
            # Its lease protects that write. Never hold the file lock waiting for the lease.
            if (not (project.get('main') or {}).get('session_id') or project.get('paused')
                    or rec.get('transport') != 'acp' or _busy(pdir, rec)):
                return
        # Use the same lease, delivery checks and native chat path as a scheduled pass.
        # No executable or argument list from the engine, socket client or run record.
        subprocess.run([sys.executable, '-I', str(Path(__file__).with_name('project-retour.py')),
                        '--once-project', pdir.name, '--no-inbox', '--wait-lease', '600'],
                       stdin=subprocess.DEVNULL, check=False)
    except (OSError, ValueError):
        return  # The scheduled supervisor remains the fallback.


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    d = sub.add_parser('drain')
    d.add_argument('--pdir', required=True)
    d.add_argument('--thread', required=True)
    a = ap.parse_args(argv)
    if a.cmd == 'drain':
        pdir = Path(a.pdir).resolve()
        root = Path(os.environ.get('HERMES_PROJECTS_HOME') or (Path.home() / 'hermes-projects')).resolve()
        if pdir.parent != root / 'projects':
            return 2
        _settle_finished(pdir, a.thread)
        res = drain(pdir, a.thread)
        try:
            with open(root / 'runner.log', 'a', encoding='utf-8') as f:
                f.write('%s drain %s/%s: %s\n' % (now_iso(), pdir.name, a.thread, json.dumps(res)))
        except OSError:
            pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
