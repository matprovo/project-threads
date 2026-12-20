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
import subprocess
import sys
from pathlib import Path

GIT_TIMEOUT = 30
FETCH_TIMEOUT = 20
SLUG = re.compile(r'[^a-z0-9]+')
KEY_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,80}$')
PID_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,63}$')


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


def remove(info: dict) -> None:
    """Removes the worktree and deletes its branch (explicit action only; never automatic)."""
    repo, path, branch = info.get('repo'), info.get('path'), info.get('branch')
    if not repo or not path:
        raise WorktreeError('nothing to remove')
    git(repo, 'worktree', 'remove', '--force', path)
    if branch and branch.startswith('threads/'):
        git(repo, 'branch', '-D', branch, check=False)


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
