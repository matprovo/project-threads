// Safe local commands: allowed at once by policy. Everything else keeps its previous answer.
import {test} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {ApprovalBroker, classify} from '../lib/broker.mjs';

const base = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'pt-allow-')));
const cwd = path.join(base, 'w');
fs.mkdirSync(path.join(cwd, 'src'), {recursive: true});
fs.writeFileSync(path.join(base, 'secret'), 's');
fs.symlinkSync(path.join(base, 'secret'), path.join(cwd, 'link'));
process.on('exit', () => fs.rmSync(base, {recursive: true, force: true}));

const cmd = (command, extra) => ({kind: 'execute', title: command, rawInput: {command}, ...extra});

const ALLOW = {
  git_status: ['git status', 'git status -sb 2>&1'],
  git_log: ['git log --oneline -5', 'git log main..HEAD --format="%h %s"', 'git log -3 | head -20'],
  git_diff: ['git diff HEAD~1 -- src/a.js', 'git diff --stat 2>/dev/null'],
  git_show: ['git show HEAD:src/a.js | grep -n "a\\|b" | wc -l'],
  git_branch: ['git branch', 'git branch -a', 'git branch --show-current', 'git branch x origin/main'],
  git_fetch: ['git fetch', 'git fetch origin', 'git fetch origin claude/project-thread-49uuio'],
  git_rev_parse: ['git rev-parse HEAD'],
  git_ls_files: ['git ls-files src'],
  git_ls_tree: ['git ls-tree -r HEAD'],
  git_switch: ['git switch -c julien/x origin/main'],
  git_checkout: ['git checkout -b x'],
  git_add: ['git add .', 'git add -A', 'git add src/a.js'],
  git_commit: ["git commit -m 'fix: a; b && c'", 'git commit -am "deux\nlignes"', 'git commit -F msg.txt'],
  ls: ['ls', 'ls -la src', `ls ${cwd}/src`], cat: ['cat src/a.js'], head: ['head -n 5 a'], tail: ['tail -5 a'],
  grep: ['grep -rn "x|y" src'], rg: ["rg -n 'a.*b' src"], wc: ['wc -l a'],
  find: ["find . -name '*.js' -not -path './node_modules/*'"],
  node_check: ['node --check src/a.js'], py_compile: ['python3 -m py_compile a.py'],
  npm_test: ['npm test', 'npm test 2>&1 | tail -20'], node_test: ['node --test src/a.test.mjs', 'node --test --test-name-pattern=x'],
  pytest: ['pytest -q tests', 'pytest -k "a and b"'],
};
const ASK = [
  // chaining, expansion, several lines, anything not understood
  'git status; ls', 'git fetch origin && git switch -c x', 'git status || ls', 'ls & ls', 'ls\nls', 'ls |& cat',
  'cat $(ls)', 'cat `ls`', 'cat "$HOME/x"', 'cat $HOME', 'cat {/etc/passwd,a}', 'cat l*', 'cat \\/etc/passwd', "cat $'a'",
  'cat <<E\nx\nE', 'cat < a', 'A=1 git status', 'cat "a', 'ls |', '',
  // off the list
  'ls | xargs cat', 'git log | sh', 'python3 -c "1"', 'python3 a.py', 'node a.js', 'npm install', 'npm run test', 'make', 'cd src',
  'rm -rf src', 'sudo ls', 'curl http://x', 'wget http://x', 'git log | sudo tee a', 'grep rm a', 'gh pr view 3', 'constructor', 'git constructor',
  // outside the folder
  'cat /etc/passwd', 'cat ../secret', 'cat ~/.ssh/id', 'cat link', 'cat src/../../secret', 'grep -f/etc/passwd a', 'grep -rf/etc/passwd a',
  'rg --file=/etc/passwd a', 'git diff --no-index a /etc/passwd', 'git log > /tmp/x', 'git log >../x', 'git log > link', 'git log > /dev/nullx',
  // written then run by an allowed test = any code: a file redirect always asks
  "git log --format='code' > src/x.test.mjs", 'git log > .git/hooks/pre-commit', 'git log 2>>a', 'git log >& a', 'git log >| a', 'git add ../x', 'ls "/etc"',
  // options that write, delete or run a program
  'git diff --output=a', 'git diff --outp=a', 'git log --ext-diff', 'git -c core.pager=x log', 'git -C /tmp status',
  'git branch -D x', 'git branch -d x', 'git branch -m x', 'git branch -f x', 'git switch main', 'git switch -C x', 'git switch -f -c x',
  'git checkout main', 'git checkout -- a', 'git checkout -B x', 'git checkout -b x -f', 'git commit --amend', 'git commit -n -m x', 'git commit --no-verify -m x',
  'git add -f .env', 'git fetch --upload-pack=x origin', 'git fetch https://x/y', 'git fetch ext::sh', 'git fetch origin +a:main', 'git fetch origin a:b',
  'git fetch --prune', 'git fetch src', 'git reset --hard', 'git stash', 'git rebase x', 'git merge x', 'git pull', 'git tag x',
  'find . -delete', 'find . -exec ls {} +', "find . -execdir ls '{}' +", 'find . -fprint a', 'find -L . -name a', 'rg --pre sh a', 'rg --follow a', 'rg -nL a', 'rg -z a',
  'grep -R a .', 'grep --deref a .', 'wc --files0-from=a', 'node --check --require ./a.js b.js', 'node --test --import=data:x',
  'node --test --test-reporter=./a.mjs', 'python3 -m py_compile', 'python3 -m pip install x', 'npm test --script-shell=./a', 'pytest -p a', 'pytest --basetemp=src',
];
const GATE = ['git push', 'git push origin x', 'git switch -c x && git push', 'git status; git push', 'git log | ssh h', 'ssh h ls', 'npm publish',
  'systemctl --user restart x', 'psql -c "delete from a"', 'git commit -m x && vercel --prod'];
const NEVER = ['gh pr merge 3', 'git status && gh pr merge 3', 'gh api repos/a/b/pulls/3/merge'];

test('table: allow, ask, gate, never', () => {
  for (const [rule, list] of Object.entries(ALLOW)) for (const c of list) assert.deepEqual(classify(cmd(c), cwd), {policy: 'allow', rule}, c);
  for (const [policy, list] of [['ask', ASK], ['gate', GATE], ['never', NEVER]]) for (const c of list) assert.equal(classify(cmd(c), cwd).policy, policy, c);
});

test('.git is never read: named, through a link, or by a recursive search of a plain clone', () => {
  const clone = path.join(base, 'clone'), policy = (c, dir) => classify(cmd(c), dir).policy;
  fs.mkdirSync(path.join(clone, '.git'), {recursive: true});
  fs.mkdirSync(path.join(clone, 'src'));
  fs.writeFileSync(path.join(clone, '.git', 'config'), 'token');
  fs.symlinkSync('.git/config', path.join(clone, 'conf'));
  for (const c of ['cat .git/config', 'ls .git', 'ls ./.git/', 'grep -r token .git', 'find .git -name config', 'wc -l .git/config', 'grep -f.git/config a',
    'rg --file=.git/config a', 'git diff --no-index a .git/config']) for (const dir of [cwd, clone]) assert.equal(policy(c, dir), 'ask', c);
  for (const c of ['cat conf', `cat ${clone}/.git/config`, 'grep -r token', 'grep -rn token .', 'grep --recursive token', 'grep -d recurse token .',
    'grep --directories=recurse token .', 'rg --hidden token', 'rg -. token', 'rg -uu token', "rg -g '*' token", "rg --glob='*' token"]) assert.equal(policy(c, clone), 'ask', c);
  for (const c of ['grep -rn token --exclude-dir=.git .', 'grep -n token src/a.js', 'rg -n token src', 'cat .gitignore', 'git status', 'git add -A']) assert.equal(policy(c, clone), 'allow', c);
  assert.equal(policy(`grep -rn ${'a'.repeat(400)} src`, cwd), 'allow', 'a pattern too long for a file name');
  fs.writeFileSync(path.join(cwd, '.git'), 'gitdir: /x');   // worktree: .git is a file
  for (const c of ['grep -rn token .', 'rg --hidden token']) assert.equal(policy(c, cwd), 'allow', c);
});

test('only a Bash command, with the folder known', () => {
  assert.equal(classify(cmd('ls')).policy, 'ask', 'no folder');
  assert.equal(classify(cmd('ls', {kind: 'edit'}), cwd).policy, 'ask');
  assert.equal(classify(cmd('ls', {_meta: {claudeCode: {toolName: 'mcp__x__run'}}}), cwd).policy, 'ask');
  assert.equal(classify(cmd('ls', {rawInput: {command: 'ls', dangerouslyDisableSandbox: true}}), cwd).policy, 'ask');
});

test('broker: answered at once and logged by policy; a read-only thread still asks', async () => {
  const log = [], ev = [], options = [{optionId: 'a1', kind: 'allow_once'}, {optionId: 'r1', kind: 'reject_once'}];
  const b = new ApprovalBroker({timeoutMs: 50, store: {logApproval: x => (log.push(x.policy_hit), 1), decideApproval: (_, d, by) => log.push([d, by])}});
  const ctx = permission => ({runId: 'r', thread: 't', cwd, permission, emit: (k, d) => ev.push([k, d]), setState() {}});
  const out = await b.request({toolCall: cmd('git switch -c x'), options}, ctx('workspace-write'));
  assert.deepEqual(out, {outcome: {outcome: 'selected', optionId: 'a1'}});
  assert.deepEqual(log, ['allow:git_switch', ['allow_once', 'policy']]);
  assert.deepEqual(ev.map(([k, d]) => [k, d.by, d.rule]), [['permission.resolved', 'policy', 'allow:git_switch']]);
  const asked = b.request({toolCall: cmd('git switch -c x'), options}, ctx('read-only'));
  assert.equal(ev.at(-1)[0], 'permission.request');
  b.decide(ev.at(-1)[1].request_id, 'deny');
  assert.equal((await asked).outcome.optionId, 'r1');
});
