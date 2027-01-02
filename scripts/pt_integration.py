"""Per-project integration using native Kanban operations only.

Cards belong to a non-profile control-plane assignee: native dispatch skips it;
Project Threads alone executes the linked thread. Full claims gate execution.
Tracking mirrors its lifecycle without gating execution. The native heartbeat
still has a non-atomic generation-check window.
"""
import hashlib
import json
import types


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


def _connect(kb, board):
    if isinstance(kb, types.ModuleType):  # native Hermes keeps connect_closing in kanban_db_connect
        from hermes_cli.kanban_db_connect import connect_closing
        return connect_closing(board=board)
    return kb.connect_closing(board=board)  # injected in-memory Kanban (tests)


def _owner(root, pid, key):
    return 'project-threads:' + hashlib.sha256(f'{root}/{pid}/{key}'.encode()).hexdigest()[:24]


def _card(kb, conn, pid, root, key, rec, mode, *, new_turn=False):
    owner = _owner(root, pid, key)
    generation = rec.get('kanban_generation', 0)
    identity = owner + (':' + str(generation) if generation else '')
    link = rec.get('kanban')
    if not isinstance(link, dict) or not link.get('id'):
        # Native create_task calls its unblocked option 'running'; without
        # unfinished parents it actually creates a ready card for claim_task.
        tid = kb.create_task(conn, title=str(rec.get('title') or key)[:200],
                             body=f'Project Threads: {pid} / {key}.\n' + (f"Previous card: {rec['kanban_history'][-1]['id']}\n" if rec.get('kanban_history') else '') + str(rec.get('integration_task') or ((rec.get('pending_followups') or [{}])[0].get('task')) or ''),
                             created_by='project-threads', assignee=_owner(root, pid, key), initial_status='running',
                             workspace_kind='dir', workspace_path=str(rec.get('cwd') or root),
                             project_id='', board=kb.DEFAULT_BOARD,
                             idempotency_key=identity)
        if rec.get('kanban_history'):
            previous = 'Continues Project Threads card ' + rec['kanban_history'][-1]['id']
            if not any(c.body == previous for c in kb.list_comments(conn, tid)):
                kb.add_comment(conn, tid, 'project-threads', previous)
        rec['kanban'] = {'id': tid, 'board': kb.DEFAULT_BOARD}
    task = kb.get_task(conn, rec['kanban']['id'])
    if task is None:
        raise ValueError('kanban.card_missing')
    if task.idempotency_key != identity:
        raise ValueError('kanban.foreign_card')
    if task.status in ('done', 'archived') and (
            (mode == 'tracking' and (new_turn or rec.get('status') == 'active'))
            or (mode == 'full' and new_turn and rec.get('status') != 'active')):
        # Native API has no done -> ready operation. Keep the closed card and
        # its link; a new chat turn gets a new card through the normal claim gate.
        rec.setdefault('kanban_history', []).append(dict(rec['kanban']))
        rec.pop('kanban')
        rec['kanban_generation'] = generation + 1
        return _card(kb, conn, pid, root, key, rec, mode)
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


def _tracking(kb, conn, task, owner, rec, *, start=False):
    # A colon cannot name a Hermes profile. The native dispatcher's nonspawnable
    # assignee guard excludes this control-plane lane, even with default_assignee.
    summary = rec.get('delegated_summary', '') if rec.get('summary_private') else rec.get('summary', '')
    if task.assignee != owner:
        kb.assign_task(conn, task.id, owner)
    title = str(rec.get('title') or task.title)[:200]
    if title != task.title:
        kb.edit_task(conn, task.id, title=title)
    if start or rec.get('status') == 'active':
        if task.status == 'review':
            kb.reopen_review_task(conn, task.id)
        elif task.status in ('blocked', 'todo'):
            kb.promote_task(conn, task.id, actor='project-threads', reason='Chat resumes the thread')
        task = kb.get_task(conn, task.id)
        if task.status == 'ready':
            task = kb.claim_task(conn, task.id, claimer=owner)
            if task is not None:
                rec['kanban']['claim'] = task.current_run_id
    task = kb.get_task(conn, rec['kanban']['id'])
    expected = rec['kanban'].get('claim')
    if _owns_claim(task, owner, expected):
        if not _heartbeat(kb, conn, task, owner, expected):
            return
        if rec.get('status') == 'active' or start:
            rec['kanban']['seen_active'] = True
        if not start:
            summary = rec.get('delegated_summary', '') if rec.get('summary_private') else rec.get('summary', '')
            if rec.get('status') == 'error':
                kb.block_task(conn, task.id, reason=str(summary or 'Engine failed')[:4000], expected_run_id=expected)
            elif rec.get('status') == 'idle' and rec['kanban'].get('seen_active'):
                kb.request_review(conn, task.id, summary=str(summary or 'Thread result ready')[:4000], reviewer=owner, expected_run_id=expected)
    task = kb.get_task(conn, rec['kanban']['id'])
    if rec.get('review') == 'resolved' and task.status == 'review':
        kb.complete_task(conn, task.id, summary=str(summary or '')[:4000])
        task = kb.get_task(conn, task.id)
    rec['kanban']['status'] = task.status
    _comment(kb, conn, rec)


def stop_pending(rec):
    return (rec.get('integration_stop') or {}).get('state') == 'pending'


def before_start(pid, root, project, key, rec, *, kb=None, task=None):
    mode = project_settings(project)['kanban_integration']
    if task and mode != 'off':
        rec['integration_task'] = task  # a new turn's card shows the instruction actually launched
    # A previously requested native stop survives integration setting changes.
    if stop_pending(rec):
        return False
    if mode == 'off':
        rec.pop('integration_stop', None)
        return True
    kb = kb or _module()
    board = (rec.get('kanban') or {}).get('board') or kb.DEFAULT_BOARD
    with _connect(kb, board) as conn:
        task = _card(kb, conn, pid, root, key, rec, mode, new_turn=True)
        if mode == 'tracking':
            _tracking(kb, conn, task, _owner(root, pid, key), rec, start=True)
            rec.pop('integration_stop', None)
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
            rec['kanban'].pop('seen_active', None)
        rec['kanban']['status'] = task.status
        valid = _heartbeat(kb, conn, task, owner, expected)
        if valid:
            rec.pop('review', None)
            rec.pop('integration_stop', None)
        if valid or (rec.get('status') != 'active' and expected is None):
            _comment(kb, conn, rec)
        return valid


def observe(pid, root, project, key, rec, *, kb=None):
    mode = project_settings(project)['kanban_integration']
    if mode == 'off':
        return
    if rec.get('integration_stop'):
        return False  # Never publish or settle the fenced native turn.
    kb = kb or _module()
    board = (rec.get('kanban') or {}).get('board') or kb.DEFAULT_BOARD
    with _connect(kb, board) as conn:
        task = _card(kb, conn, pid, root, key, rec, mode)
        if mode == 'tracking':
            _tracking(kb, conn, task, _owner(root, pid, key), rec)
            return False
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
                _comment(kb, conn, rec)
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
            if current:
                if current.status == 'done': rec['review'] = 'resolved'
                elif current.status == 'review': rec['review'] = 'ready_review'
                elif current.status in ('blocked', 'todo', 'triage', 'scheduled', 'archived'): rec['review'] = 'blocked'
                else: rec.pop('review', None)
        return (mode == 'full' and rec.get('status') == 'active'
                and not valid)
