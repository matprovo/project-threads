"""Per-project integration. Native Kanban API only; no SQL or CLI subprocess here.

Tracking cards are deliberately parked (blocked): state/results live in comments,
so a native dispatcher can never turn visibility into execution. Full cards start
parked too; an operator promotes them in Kanban. The native atomic claim is the
execution gate and native review/completion remains authoritative.
"""
import hashlib
import json


def project_settings(project):
    raw = project.get('settings')
    raw = raw if isinstance(raw, dict) else {}
    return {key: raw.get(key) if raw.get(key) in values else default
            for key, values, default in (
                ('kanban_integration', ('off', 'tracking', 'full'), 'off'),
                ('bot_mode', ('off', 'thin', 'full'), 'full'))}


def _module():
    from hermes_cli import kanban_db
    return kanban_db


def _owner(root, pid, key):
    return 'project-threads:' + hashlib.sha256(f'{root}/{pid}/{key}'.encode()).hexdigest()[:24]


def _card(kb, conn, pid, root, key, rec):
    link = rec.get('kanban')
    if not isinstance(link, dict) or not link.get('id'):
        tid = kb.create_task(conn, title=str(rec.get('title') or key)[:200],
                             body=f'Project Threads: {pid} / {key}.\n' + str(rec.get('integration_task') or ((rec.get('pending_followups') or [{}])[0].get('task')) or ''),
                             created_by='project-threads', assignee=None, initial_status='blocked',
                             workspace_kind='dir', workspace_path=str(rec.get('cwd') or root),
                             project_id='', board=kb.DEFAULT_BOARD,
                             idempotency_key=_owner(root, pid, key))
        rec['kanban'] = {'id': tid, 'board': kb.DEFAULT_BOARD}
    task = kb.get_task(conn, rec['kanban']['id'])
    if task is None:
        raise ValueError('kanban.card_missing')
    if task.idempotency_key != _owner(root, pid, key):
        raise ValueError('kanban.foreign_card')
    return task


def _comment(kb, conn, rec):
    # Only shared results, never a private follow-up's summary or a transcript.
    summary = rec.get('delegated_summary', '') if rec.get('summary_private') else rec.get('summary', '')
    payload = {'title': rec.get('title'), 'status': rec.get('status'),
               'run_state': rec.get('run_state'), 'review': rec.get('review'), 'summary': str(summary or '')[:4000]}
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(body.encode()).hexdigest()
    link = rec['kanban']
    if link.get('sync') == digest:
        return
    text = '[Project Threads ' + digest + ']\n' + body
    # Survive a crash after the native write but before project.json is saved.
    if not any(c.body == text for c in kb.list_comments(conn, link['id'])):
        kb.add_comment(conn, link['id'], 'project-threads', text)
    link['sync'] = digest


def _owns_claim(task, owner, expected):
    return (task is not None and expected is not None and task.status == 'running'
            and task.claim_lock == owner and task.current_run_id == expected)


def _heartbeat(kb, conn, task, owner, expected):
    # Native heartbeat has no expected_run_id and disallows an enclosing write_txn.
    # Fence before the call, then re-read to stop if ownership changed during it.
    # This cannot make the native heartbeat atomic with the generation check.
    current = kb.get_task(conn, task.id)
    if not _owns_claim(current, owner, expected):
        return False
    return (bool(kb.heartbeat_claim(conn, task.id, claimer=owner))
            and _owns_claim(kb.get_task(conn, task.id), owner, expected))


def before_start(pid, root, project, key, rec, *, kb=None):
    mode = project_settings(project)['kanban_integration']
    if mode == 'off':
        return True
    kb = kb or _module()
    board = (rec.get('kanban') or {}).get('board') or kb.DEFAULT_BOARD
    with kb.connect_closing(board=board) as conn:
        task = _card(kb, conn, pid, root, key, rec)
        _comment(kb, conn, rec)
        if mode == 'tracking':
            return True
        owner = _owner(root, pid, key)
        expected = rec['kanban'].get('claim')
        # An active run must never acquire a replacement for the claim it lost.
        if rec.get('status') == 'active' and not _owns_claim(task, owner, expected):
            return False
        if task.status == 'ready':
            task = kb.claim_task(conn, task.id, claimer=owner)
            if task is None:
                return False
            expected = task.current_run_id
            rec['kanban']['claim'] = expected
        rec['kanban']['status'] = task.status
        return _heartbeat(kb, conn, task, owner, expected)


def observe(pid, root, project, key, rec, *, kb=None):
    mode = project_settings(project)['kanban_integration']
    if mode == 'off':
        return
    kb = kb or _module()
    board = (rec.get('kanban') or {}).get('board') or kb.DEFAULT_BOARD
    with kb.connect_closing(board=board) as conn:
        task = _card(kb, conn, pid, root, key, rec)
        if mode == 'full':
            owner = _owner(root, pid, key)
            if task.status == 'done':
                rec['review'] = 'resolved'
            elif task.status == 'review':
                rec['review'] = 'ready_review'
            elif task.status in ('blocked', 'todo', 'triage', 'scheduled', 'archived'):
                rec['review'] = 'blocked'
            expected = rec['kanban'].get('claim')
            valid = _heartbeat(kb, conn, task, owner, expected)
            if valid:
                if rec.get('status') == 'active':
                    rec['kanban']['seen_active'] = True
                summary = rec.get('delegated_summary', '') if rec.get('summary_private') else rec.get('summary', '')
                if rec.get('status') == 'error':
                    kb.block_task(conn, task.id, reason=str(summary or 'Engine failed')[:4000], expected_run_id=expected)
                elif rec.get('status') == 'idle' and (rec.get('run_state') == 'completed' or (rec.get('session_id') and rec['kanban'].get('seen_active'))):
                    kb.request_review(conn, task.id, summary=str(summary or 'Project Threads result ready')[:4000], expected_run_id=expected)
            current = kb.get_task(conn, task.id)
            rec['kanban']['status'] = current.status if current else 'missing'
            valid = valid and _owns_claim(current, owner, expected)
        _comment(kb, conn, rec)
        return (mode == 'full' and rec.get('status') == 'active'
                and not valid)
