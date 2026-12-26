// Safe local commands the broker allows at once (policy "allow"), after "never" and "gate" said nothing.
//
// A closed list read by a small shell tokenizer. Anything it does not fully understand (`;`, `&&`, `$`,
// backticks, unquoted globs/braces/backslashes, files written with `>`, heredocs, several lines, unknown
// option...) returns null = the usual "ask". Nothing here ever refuses a command: it only decides who answers.
import fs from 'node:fs';
import path from 'node:path';
import {realInside} from './localdev.mjs';

const MAX_COMMAND = 2000;
const FORBIDDEN = /\b(rm|sudo|curl|wget)\b/i;   // even inside a quoted argument: the person looks

// One shell word: single quotes, double quotes without expansion, or plain characters.
// `~` only after a revision (HEAD~1), never where the shell expands it to a home folder.
const WORD = /(?:'[^']*'|"(?:[^"\\$`]|\\[^"\\$`\n])*"|[\w@%+=:,.\/^-]|(?<=[\w^])~)+/y;
// The only redirections: writing a file could plant code that an allowed test run would then execute.
const REDIRECT = /(?:2>&1|1?>&2|[12]?>[ \t]*\/dev\/null)(?=[ \t|]|$)/y;

/** The words of each pipeline stage, or null when in doubt. */
function parse(cmd) {
  const stages = [[]];
  let i = 0;
  const eat = re => { re.lastIndex = i; const m = re.exec(cmd); if (m) i = re.lastIndex; return m?.[0]; };
  while (i < cmd.length) {
    if (eat(/[ \t]+/y) || eat(REDIRECT)) continue;
    if (eat(/\|(?![|&])/y)) { stages.push([]); continue; }
    const word = eat(WORD);
    if (word == null) return null;
    stages.at(-1).push(word.replace(/'([^']*)'|"([^"]*)"/g, (_, a, b) => a ?? b));
  }
  return stages.every(s => s.length) ? stages : null;
}

/** `.git` itself or anything in it, also through a link: its config may hold a token. */
function inGitDir(p, cwd) {
  let real = '';
  try { real = path.relative(fs.realpathSync(cwd), fs.realpathSync(path.resolve(cwd, p))); } catch { /* no such file */ }
  return [p, real].some(x => x.split('/').includes('.git'));
}

/** Every reading of this argument as a path stays in the folder and out of .git: `x`, `--opt=x`, `-ox`, `-abox`. */
function argInside(arg, cwd) {
  if (arg === '--exclude-dir=.git') return true;
  const reads = [arg];
  if (arg.startsWith('-')) for (let i = 2; i < arg.length && !arg.startsWith('--'); i++) reads.push(arg.slice(i));
  if (arg.includes('=')) reads.push(arg.slice(arg.indexOf('=') + 1));
  return reads.every(p => !p.split('/').includes('..') && !p.startsWith('~') && !p.includes('\0') && realInside(p, cwd) && !inGitDir(p, cwd));
}

const flags = args => args.filter(a => a.startsWith('-') && a !== '-');
const only = re => args => flags(args).every(a => re.test(a));
const except = re => args => !flags(args).some(a => re.test(a));
const any = () => true;
const noFlags = args => args.length > 0 && !flags(args).length;

// git accepts abbreviated long options, hence the prefixes: --output (writes), --ext-diff (runs a program).
const gitRead = except(/^--(ou|ext)/);
const newBranch = (create, args) => create.includes(args.find(a => create.includes(a)))
  && only(/^(-c|--create|-b|-q|--quiet|-t|--track|--no-track)$/)(args);

const GIT = {
  status: any, 'rev-parse': any, 'ls-files': any, 'ls-tree': any,
  log: gitRead, diff: gitRead, show: gitRead,
  // List or create; never delete, move or force.
  branch: only(/^(-a|-r|-v|-vv|-l|-q|--all|--remotes|--verbose|--list|--show-current|--(no-)?contains|--(no-)?merged|--points-at|--no-track|--(sort|format)=.*)$/),
  // `origin` and plain branch names: no URL, no --upload-pack, no refspec that rewrites a local branch.
  fetch: args => only(/^(-q|--quiet|-v|--verbose|--no-tags)$/)(args)
    && args.filter(a => !a.startsWith('-')).every((a, i) => i ? /^\w[\w.\/-]*$/.test(a) : a === 'origin'),
  switch: args => newBranch(['-c', '--create'], args),
  checkout: args => newBranch(['-b'], args),
  add: only(/^(-A|--all|-u|--update|-v|--verbose|-n|--dry-run|-N|--intent-to-add|--)$/),
  // No --no-verify and no --amend: hooks stay, history is only added to.
  commit: only(/^(-[aqsv]*[mF]?|--all|--quiet|--signoff|--allow-empty|--(message|file)(=[\s\S]*)?|--)$/),
};
// A recursive search reads .git/config without naming it when .git is a real directory (plain clone, not a worktree).
// shortcut: a clone nested deeper than the searched folder is not seen; walk the tree if threads ever hold some.
const skipsGit = (recursive, args, cwd) => !flags(args).some(a => recursive.test(a)) || args.includes('--exclude-dir=.git')
  || !['.', ...args].some(a => fs.existsSync(path.resolve(cwd, a, '.git', 'config')));
const FIND = /^-(name|iname|path|ipath|type|maxdepth|mindepth|size|mtime|mmin|newer|empty|prune|not|a|o|and|or|print|print0)$/;
const COMMANDS = {
  git: ([sub, ...args]) => Object.hasOwn(GIT, sub ?? '') && GIT[sub](args) && 'git_' + sub.replace('-', '_'),
  ls: any, cat: any, head: any, tail: any,
  grep: (args, cwd) => except(/^--de|^-[^-]*R/)(args)            // -R follows links out of the folder
    && skipsGit(/^--(r|di)|^-[^-]*[rd]/, args, cwd),
  rg: (args, cwd) => except(/^--(pre|hostname-bin|follow|search-zip)|^-[^-]*[Lz]/)(args) // --pre, --hostname-bin, -z run programs
    && skipsGit(/^--(hidden|unrestricted|glob|iglob)|^-[^-]*[.ug]/, args, cwd),  // a glob also shows hidden files
  find: only(FIND),                                              // no -delete, -exec, -ok, -fprint, -L
  wc: except(/^--f/),                                            // --files0-from
  node: args => args[0] === '--check' ? noFlags(args.slice(1)) && 'node_check'
    : args[0] === '--test' && only(/^--test(-only|-(name-pattern|timeout|concurrency)(=.*)?|-reporter=(spec|tap|dot))?$/)(args) && 'node_test',
  python3: args => args[0] === '-m' && args[1] === 'py_compile' && noFlags(args.slice(2)) && 'py_compile',
  npm: args => args[0] === 'test' && only(/^(-s|--silent|--)$/)(args) && 'npm_test',
  pytest: only(/^(-[qvxsl]+|-k|-m|-r\w+|--tb=\w+|--maxfail=\d+|--lf|--ff)$/),
};

/** Name of the ALLOW rule for this tool call inside the thread's folder, or null (= ask). */
// shortcut: relative paths are read from the thread's folder, not from a subfolder the engine's shell may
// have moved to; matters only for a committed link leaving the folder. Pass the real cwd if ACP reports it.
export function allowRule(toolCall, cwd) {
  const cmd = toolCall?.rawInput?.command, meta = toolCall?._meta?.claudeCode || {};
  if (toolCall?.kind !== 'execute' || meta.mcpServer || (meta.toolName && meta.toolName !== 'Bash')) return null;
  if (toolCall.rawInput.dangerouslyDisableSandbox || !cwd || !path.isAbsolute(cwd)) return null;
  if (typeof cmd !== 'string' || cmd.length > MAX_COMMAND || FORBIDDEN.test(cmd)) return null;
  const stages = parse(cmd.trim());
  if (!stages) return null;
  const names = stages.map(([name, ...args]) => {
    if (!Object.hasOwn(COMMANDS, name) || !args.every(a => argInside(a, cwd))) return null;
    const ok = COMMANDS[name](args, cwd);
    return ok === true ? name : ok || null;
  });
  return names.every(Boolean) ? names[0] : null;
}
