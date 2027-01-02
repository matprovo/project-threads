#!/usr/bin/env python3
"""WorktreeService: one git worktree and one branch per thread. Stdlib only.

A thread whose project folder is a git repository works in its own worktree
(<data root>/worktrees/<project>/<thread>), on its own branch `threads/<thread>-<slug>`, created from
the remote default branch (origin/HEAD after a best-effort `git fetch`, else the local HEAD). Two threads
of the same project never write in the same folder. The person's own checkout is never touched.

Worktrees do not isolate ports, databases or containers: the runner gives each thread a THREAD_PORT.

  python3 pt_worktree.py list              worktrees of every project, orphans (no thread) and missing ones
  python3 pt_worktree.py remove --project P --thread K     removes ONE worktree and its branch (explicit)
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

GIT_TIMEOUT = 30
FETCH_TIMEOUT = 20
SLUG = re.compile(r'[^a-z0-9]+')
KEY_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,80}$')
PID_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,63}$')
PR_FIELDS = 'number,url,title,state,isDraft,reviewDecision,mergeStateStatus,autoMergeRequest,statusCheckRollup,headRefName,baseRefName'
SECRET_PATTERNS = [re.compile(p) for p in (
    r'sk-ant-[A-Za-z0-9_-]{8,}', r'sk-[A-Za-z0-9_-]{20,}', r'gh[pousr]_[A-Za-z0-9]{20,}', r'github_pat_[A-Za-z0-9_]{20,}',
    r'AIza[0-9A-Za-z_-]{20,}', r'xox[abposr]-[A-Za-z0-9-]{10,}', r'(?i)bearer\s+[A-Za-z0-9._~+/=-]{16,}',
    r'eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}')]


def _redact(text, limit: int | None = None) -> str:
    s = str(text or '')
    for p in SECRET_PATTERNS:
        s = p.sub('[redacted]', s)
    return s if limit is None or len(s) <= limit else s[:limit] + '…'


def _check_managed(path: str, root) -> str:
    base_real = os.path.realpath(str(Path(root) / 'worktrees'))
    target_real = os.path.realpath(path)
    if not target_real.startswith(base_real + os.sep):
        raise WorktreeError('worktree outside managed root')
    return target_real


def _gh_bin(gh_bin=None) -> str | None:
    return gh_bin or os.environ.get('PT_GH_BIN') or shutil.which('gh')


class WorktreeError(Exception):
    pass


def _env():
    env = dict(os.environ)
    env.update(GIT_TERMINAL_PROMPT='0', GIT_ASKPASS='true', SSH_ASKPASS='true', LC_ALL='C')
    return env


def git(repo, *args, timeout=GIT_TIMEOUT, check=True) -> str:
    try:
        p = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True, timeout=timeout, env=_env())
    except (OSError, subprocess.TimeoutExpired) as e:
        if check:
            raise WorktreeError('git %s: %s' % (args[0], e)) from None
        return ''
    if check and p.returncode != 0:
        raise WorktreeError('git %s: %s' % (args[0], (p.stderr or p.stdout).strip()[:300]))
    return p.stdout.strip() if p.returncode == 0 else ''


def toplevel(path) -> str | None:
    """The repository root containing `path`, or None when it is not a git work tree."""
    if not path or not Path(path).is_dir():
        return None
    out = git(path, 'rev-parse', '--show-toplevel', check=False)
    return out or None


def slug(title: str, n: int = 30) -> str:
    s = SLUG.sub('-', (title or '').lower()).strip('-')
    return (s[:n].rstrip('-') or 'thread')


def base(repo) -> tuple[str, str]:
    """(base_ref, base_sha): origin's default branch after a best-effort fetch, else HEAD."""
    git(repo, 'fetch', '--quiet', 'origin', timeout=FETCH_TIMEOUT, check=False)
    ref = git(repo, 'symbolic-ref', '--quiet', 'refs/remotes/origin/HEAD', check=False)
    ref = ref.replace('refs/remotes/', '', 1) if ref else ''
    if not ref:
        for cand in ('origin/main', 'origin/master'):
            if git(repo, 'rev-parse', '--verify', '--quiet', cand + '^{commit}', check=False):
                ref = cand
                break
    ref = ref or 'HEAD'
    sha = git(repo, 'rev-parse', '--verify', ref + '^{commit}')
    return ref, sha


def create(workdir, root, pid: str, key: str, title: str = '') -> dict | None:
    """Worktree for a new thread. None when `workdir` is not inside a git repository (the thread then
    works in the folder itself, as before). Raises WorktreeError when git refuses."""
    if not PID_RE.match(pid or '') or not KEY_RE.match(key or ''):
        raise WorktreeError('invalid project or thread id')
    top = toplevel(workdir)
    if not top:
        return None
    rel = os.path.relpath(os.path.realpath(str(workdir)), os.path.realpath(top))
    dest = Path(root) / 'worktrees' / pid / key
    if dest.exists():
        raise WorktreeError('worktree folder already exists: %s' % dest)
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    ref, sha = base(top)
    branch = 'threads/%s-%s' % (key, slug(title))
    git(top, 'worktree', 'add', '-b', branch, str(dest), sha)
    cwd = dest if rel in ('', '.') else dest / rel
    return {'path': str(dest), 'cwd': str(cwd), 'branch': branch, 'base_ref': ref, 'base_sha': sha, 'repo': top}


def status(info: dict) -> dict:
    """Read-only git status for one thread worktree: exists, dirty, dirty_files, commits_ahead."""
    path = (info or {}).get('path') or ''
    base_sha = (info or {}).get('base_sha') or ''
    exists = bool(path and Path(path).is_dir())
    if not exists:
        return {'exists': False, 'dirty': False, 'dirty_files': 0, 'commits_ahead': 0}
    dirty_out = git(path, 'status', '--porcelain', check=False)
    dirty_files = len([ln for ln in dirty_out.splitlines() if ln.strip()])
    ahead = 0
    if base_sha:
        raw = git(path, 'rev-list', '--count', '%s..HEAD' % base_sha, check=False)
        try:
            ahead = max(0, int(raw))
        except ValueError:
            ahead = 0
    return {'exists': True, 'dirty': dirty_files > 0, 'dirty_files': dirty_files, 'commits_ahead': ahead}


def diff(info: dict, *, root=None, max_diff_bytes: int = 65536) -> dict:
    """Read-only git diff, commits ahead, and changed/untracked files for one thread worktree."""
    path = (info or {}).get('path') or ''
    base_sha = (info or {}).get('base_sha') or ''
    if not path:
        raise WorktreeError('worktree.none')
    if root is not None:
        _check_managed(path, root)
    st = status(info)
    if not st['exists']:
        return {**st, 'branch': (info or {}).get('branch'), 'base_ref': (info or {}).get('base_ref'),
                'base_sha': base_sha, 'commits': [], 'files': [], 'diff': '', 'truncated': False}
    commits = []
    if base_sha:
        log_out = git(path, 'log', '--format=%H\x1f%h\x1f%s\x1f%cI', '%s..HEAD' % base_sha, '-n', '30', check=False)
        for line in log_out.splitlines():
            parts = line.split('\x1f')
            if len(parts) == 4:
                commits.append({'sha': parts[0], 'short': parts[1], 'subject': parts[2], 'at': parts[3]})
    files = []
    seen_paths = set()
    if base_sha:
        numstat = git(path, 'diff', '--numstat', base_sha, check=False)
        for line in numstat.splitlines():
            parts = line.split('\t', 2)
            if len(parts) != 3:
                continue
            add_s, rem_s, fpath = parts
            added = None if add_s == '-' else (int(add_s) if add_s.isdigit() else 0)
            removed = None if rem_s == '-' else (int(rem_s) if rem_s.isdigit() else 0)
            seen_paths.add(fpath)
            files.append({'path': fpath, 'status': 'modified', 'added': added, 'removed': removed})
    porcelain = git(path, 'status', '--porcelain', check=False)
    for line in porcelain.splitlines():
        if line.startswith('?? '):
            fpath = line[3:].strip()
            if fpath and fpath not in seen_paths:
                seen_paths.add(fpath)
                files.append({'path': fpath, 'status': 'untracked', 'added': None, 'removed': None})
    files = files[:200]
    raw_diff = git(path, 'diff', base_sha, check=False) if base_sha else git(path, 'diff', check=False)
    redacted = _redact(raw_diff)
    encoded = redacted.encode('utf-8')
    truncated = len(encoded) > max_diff_bytes
    if truncated:
        diff_text = encoded[:max_diff_bytes].decode('utf-8', errors='ignore')
    else:
        diff_text = redacted
    return {**st, 'branch': (info or {}).get('branch'), 'base_ref': (info or {}).get('base_ref'),
            'base_sha': base_sha, 'commits': commits, 'files': files, 'diff': diff_text, 'truncated': truncated}


def parse_checks(rollup) -> dict:
    """Summarize GitHub statusCheckRollup entries (both CheckRun and StatusContext shapes)."""
    total = passed = failed = pending = 0
    failed_names = []
    pending_names = []
    fail_conclusions = {'FAILURE', 'TIMED_OUT', 'CANCELLED', 'ACTION_REQUIRED', 'STARTUP_FAILURE'}
    pass_conclusions = {'SUCCESS', 'NEUTRAL', 'SKIPPED'}
    for item in rollup if isinstance(rollup, list) else []:
        if not isinstance(item, dict):
            continue
        total += 1
        name = str(item.get('name') or item.get('context') or 'check')[:80]
        conclusion = str(item.get('conclusion') or '').upper()
        st = str(item.get('state') or '').upper()
        run_status = str(item.get('status') or '').upper()
        if conclusion in fail_conclusions or st in ('FAILURE', 'ERROR'):
            failed += 1
            if name not in failed_names:
                failed_names.append(name)
        elif conclusion in pass_conclusions or st == 'SUCCESS':
            passed += 1
        elif run_status == 'COMPLETED' and not conclusion:
            passed += 1
        else:
            pending += 1
            if name not in pending_names:
                pending_names.append(name)
    return {'total': total, 'passed': passed, 'failed': failed, 'pending': pending,
            'failed_names': failed_names[:20], 'pending_names': pending_names[:20]}


def _run_gh(gh: str, args: list[str], cwd: str, timeout: int = 15):
    env = _env()
    env['GH_PROMPT_DISABLED'] = '1'
    return subprocess.run([gh, *args], cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env)


def pr_status(info: dict, *, root=None, gh_bin: str | None = None) -> dict:
    """Read-only GitHub PR and CI check status for a thread branch via gh."""
    path = (info or {}).get('path') or ''
    branch = (info or {}).get('branch') or ''
    if not path or not branch:
        raise WorktreeError('worktree.none')
    if root is not None:
        _check_managed(path, root)
    if not branch.startswith('threads/'):
        raise WorktreeError('worktree.invalidBranch')
    gh = _gh_bin(gh_bin)
    if not gh:
        return {'available': False, 'reason': 'gh_missing', 'branch': branch, 'pr': None}
    if not Path(path).is_dir():
        return {'available': False, 'reason': 'worktree_missing', 'branch': branch, 'pr': None}
    try:
        p = _run_gh(gh, ['pr', 'list', '--head', branch, '--state', 'all', '--limit', '1', '--json', PR_FIELDS], path, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {'available': False, 'reason': 'gh_error', 'detail': _redact(e, 240), 'branch': branch, 'pr': None}
    if p.returncode != 0:
        err = (p.stderr or p.stdout or '').strip()
        low = err.lower()
        if any(k in low for k in ('not logged', '401', 'authentication', 'gh_token', 'bad credentials')):
            reason = 'gh_auth'
        elif any(k in low for k in ('no git remotes', 'could not resolve', 'not a git repository', 'none of the git remotes')):
            reason = 'no_remote'
        else:
            reason = 'gh_error'
        return {'available': False, 'reason': reason, 'detail': _redact(err, 240), 'branch': branch, 'pr': None}
    try:
        items = json.loads(p.stdout or '[]')
    except ValueError:
        return {'available': False, 'reason': 'gh_error', 'detail': 'unreadable gh output', 'branch': branch, 'pr': None}
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        return {'available': True, 'branch': branch, 'pr': None}
    raw = items[0]
    checks = parse_checks(raw.get('statusCheckRollup'))
    state = str(raw.get('state') or '').upper()
    is_draft = bool(raw.get('isDraft'))
    review = str(raw.get('reviewDecision') or '')
    auto_merge = bool(raw.get('autoMergeRequest'))
    landing = bool(state == 'OPEN' and not is_draft and (auto_merge or review == 'APPROVED'))
    return {'available': True, 'branch': branch, 'pr': {
        'number': raw.get('number'),
        'url': raw.get('url'),
        'title': raw.get('title'),
        'state': state,
        'draft': is_draft,
        'reviewDecision': review,
        'mergeStateStatus': str(raw.get('mergeStateStatus') or ''),
        'autoMerge': auto_merge,
        'landing': landing,
        'headRefName': raw.get('headRefName') or branch,
        'baseRefName': raw.get('baseRefName') or '',
        'checks': checks,
    }}


def push_and_create_pr(info: dict, *, title: str, body: str = '', draft: bool = True, root=None, gh_bin: str | None = None) -> dict:
    """Explicit user action: push the thread branch (never --force) and open (or reuse) a GitHub PR."""
    path = (info or {}).get('path') or ''
    branch = (info or {}).get('branch') or ''
    base_ref = (info or {}).get('base_ref') or ''
    if not path or not branch:
        raise WorktreeError('worktree.none')
    if root is not None:
        _check_managed(path, root)
    if not branch.startswith('threads/'):
        raise WorktreeError('worktree.invalidBranch')
    st = status(info)
    if not st['exists']:
        raise WorktreeError('worktree.missing')
    if st['dirty']:
        raise WorktreeError('pr.dirty')
    if st['commits_ahead'] <= 0:
        raise WorktreeError('pr.noCommits')
    gh = _gh_bin(gh_bin)
    if not gh:
        raise WorktreeError('gh_missing')
    git(path, 'push', '-u', 'origin', branch, timeout=45)
    existing = pr_status(info, root=root, gh_bin=gh)
    if existing.get('pr') and existing['pr'].get('state') == 'OPEN':
        return {'pushed': True, 'created': False, 'pr': existing['pr']}
    clean_title = (title or branch).strip()[:200] or branch
    cmd = [gh, 'pr', 'create', '--head', branch, '--title', clean_title, '--body', body or '']
    if draft:
        cmd.append('--draft')
    if base_ref.startswith('origin/') and base_ref != 'origin/HEAD':
        cmd += ['--base', base_ref[len('origin/'):]]
    try:
        p = _run_gh(gh, cmd[1:], path, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise WorktreeError('pr.createFailed: ' + _redact(e, 240)) from None
    if p.returncode != 0:
        raise WorktreeError('pr.createFailed: ' + _redact((p.stderr or p.stdout or '').strip(), 240))
    after = pr_status(info, root=root, gh_bin=gh)
    if after.get('pr'):
        return {'pushed': True, 'created': True, 'pr': after['pr']}
    m = re.search(r'https://\S+/pull/\d+', p.stdout or '')
    url = m.group(0) if m else ''
    return {'pushed': True, 'created': True, 'pr': {'url': url, 'state': 'OPEN', 'draft': bool(draft), 'title': clean_title}}


def remove(info: dict, *, root=None) -> None:
    """Removes the worktree and deletes its branch (explicit action only; never automatic)."""
    repo, path, branch = (info or {}).get('repo'), (info or {}).get('path'), (info or {}).get('branch')
    if not repo or not path:
        raise WorktreeError('nothing to remove')
    if root is not None:
        _check_managed(path, root)
    if Path(path).exists():
        git(repo, 'worktree', 'remove', '--force', path)
    else:
        git(repo, 'worktree', 'prune', check=False)
    if branch and branch.startswith('threads/'):
        git(repo, 'branch', '-D', branch, check=False)
    if root is not None:
        parent = Path(path).parent
        base_real = os.path.realpath(str(Path(root) / 'worktrees'))
        try:
            if parent.is_dir() and os.path.realpath(str(parent)).startswith(base_real + os.sep):
                parent.rmdir()
        except OSError:
            pass


def project_worktrees(root, pid: str, doc: dict) -> dict:
    """List worktrees belonging to one project, enriched with git status, plus unowned folders."""
    root = Path(root)
    if not PID_RE.match(pid or ''):
        raise WorktreeError('invalid project id')
    rows = []
    owned = set()
    for key, rec in sorted((doc.get('threads') or {}).items()):
        wt = rec.get('worktree') if isinstance(rec, dict) else None
        if not isinstance(wt, dict) or not wt.get('path'):
            continue
        st = status(wt)
        owned.add(os.path.realpath(wt['path']))
        rows.append({
            'thread': key,
            'title': str(rec.get('title') or key)[:120],
            'harness': str(rec.get('harness') or ''),
            'status': str(rec.get('status') or ''),
            'review': str(rec.get('review') or ''),
            'archived': bool(rec.get('archived')),
            'path': wt.get('path'),
            'branch': wt.get('branch'),
            'base_ref': wt.get('base_ref'),
            'base_sha': wt.get('base_sha'),
            'repo': wt.get('repo'),
            **st,
        })
    orphans = []
    pdir = root / 'worktrees' / pid
    if pdir.is_dir():
        for child in sorted(pdir.iterdir()):
            rp = os.path.realpath(str(child))
            if child.is_dir() and rp not in owned:
                orphans.append({'thread': child.name, 'path': str(child)})
    return {'worktrees': rows, 'orphans': orphans}


def listing(root) -> dict:
    """Every thread worktree known to git versus the threads that own one: orphans and missing."""
    root = Path(root)
    out = {'worktrees': [], 'orphans': [], 'missing': []}
    base_dir = root / 'projects'
    repos = {}
    for pj in sorted(base_dir.glob('*/project.json')) if base_dir.is_dir() else []:
        try:
            proj = json.loads(pj.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        pid = pj.parent.name
        for key, rec in (proj.get('threads') or {}).items():
            wt = rec.get('worktree') if isinstance(rec, dict) else None
            if isinstance(wt, dict) and wt.get('path'):
                out['worktrees'].append({'project': pid, 'thread': key, **{k: wt.get(k) for k in ('path', 'branch', 'base_sha')}})
                repos.setdefault(wt.get('repo'), set()).add(os.path.realpath(wt['path']))
                if not Path(wt['path']).is_dir():
                    out['missing'].append({'project': pid, 'thread': key, 'path': wt['path']})
    mine = os.path.realpath(str(root / 'worktrees'))
    for repo, owned in repos.items():
        if not repo:
            continue
        for line in git(repo, 'worktree', 'list', '--porcelain', check=False).splitlines():
            if line.startswith('worktree '):
                p = os.path.realpath(line[9:])
                if p.startswith(mine + os.sep) and p not in owned:
                    out['orphans'].append({'repo': repo, 'path': p})
    return out


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description='Thread worktrees')
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('list')
    r = sub.add_parser('remove')
    r.add_argument('--project', required=True)
    r.add_argument('--thread', required=True)
    a = ap.parse_args(argv)
    root = Path(os.environ.get('HERMES_PROJECTS_HOME') or (Path.home() / 'hermes-projects'))
    if a.cmd == 'list':
        print(json.dumps(listing(root), indent=1))
        return 0
    if not PID_RE.match(a.project) or not KEY_RE.match(a.thread):
        print('invalid ids', file=sys.stderr)
        return 2
    proj = json.loads((root / 'projects' / a.project / 'project.json').read_text(encoding='utf-8'))
    wt = ((proj.get('threads') or {}).get(a.thread) or {}).get('worktree')
    if not isinstance(wt, dict):
        print('no worktree for this thread', file=sys.stderr)
        return 1
    remove(wt)
    print('removed %s (%s)' % (wt.get('path'), wt.get('branch')))
    return 0


if __name__ == '__main__':
    sys.exit(main())
