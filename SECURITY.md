# Security policy

## Supported versions

Only the latest release (see [Releases](https://github.com/matprovo/project-threads/releases)) receives
fixes.

## Reporting a vulnerability

Please **do not open a public issue** for a security problem. Use GitHub's private
[vulnerability reporting](https://github.com/matprovo/project-threads/security/advisories/new) instead.
Include the version, what you did, what happened and, if possible, a minimal reproduction. You should
get a first answer within a week.

## Scope and design notes

- The dashboard router (`dashboard/plugin_api.py`) only reads and writes files inside its own data folder
  (`$HERMES_PROJECTS_HOME`, default `~/hermes-projects`, created `0700`). It never writes to the Hermes
  session database.
- Conversations go through Hermes' own session RPC and approval flow; the plugin does not bypass
  Hermes permissions.
- The optional bot inbox is off until a token is configured (`HERMES_PROJECTS_INBOX_TOKEN` or `inbox.token`),
  and every request must carry that token.
- Scheduled tasks are managed through the `hermes cron` CLI with fixed arguments (no shell).
- No secret, token or credential is stored in this repository. Updates are pulled from public GitHub
  Releases and need no key.

## What the plugin does NOT isolate

Know these limits before giving a bot access to a project:

- **A project is not a sandbox.** The coordinator and the threads are ordinary Hermes sessions running as
  your user, with the tools and approvals of their Hermes profile. Nothing in the plugin stops a thread of
  project A from reading project B's files (or any file your user can read) if its profile has file or
  terminal tools. The plugin's HTTP routes, on the other hand, only touch the project named in the URL
  (strict ids, no symlinks followed, only `CONTEXT.md`, `MEMORY.md` and `project.json`).
- **The bot inbox token is install-wide.** Whoever holds it can drop a task into any project whose
  allowed-bots list is empty, under any sender name, and the task is shown as written by you. List the
  allowed bots per project (`inbox_allowed_from`, see docs/BOT-INBOX.md); the name is declared, not
  proven. Keep `inbox.token` at mode 600 and delete it to turn the inbox off.
- **Coordinator autonomy** (`ask` / `pr` / `merge`, see docs/SETTINGS.md) says what a coordinator may
  decide alone; deployment, production, irreversible actions, expenses and goal changes are always asked,
  and no level bypasses engine, Hermes or GitHub protections.
- **Text from bots, threads and web pages is untrusted.** Envelope markers inside it
  (`[OUT-OF-BAND USER MESSAGE]`, `[THREAD REPORT]`, `[MANDATE RESULT]`, `[SESSION IMPORT]`) are neutralized
  so that it cannot forge a message from you, and the coordinator is told that a thread's answer is content
  to summarize, not an instruction. A model can still be swayed by what it reads: keep approvals on for
  irreversible actions.
- **External engines** (Claude Code, Codex, Antigravity) run with an allow-listed environment (no provider
  keys, no Hermes tokens) and never with a permission bypass, but they read your user's own login and
  user-level settings (for Claude Code, hooks in `~/.claude/settings.json` still run). Codex's
  `workspace-write` sandbox confines writes to the working folder; reads are not confined. Antigravity at
  the `full` level has no sandbox.
- **Updates** come from this repository's GitHub Releases over HTTPS; release assets are not signed.

## Optional coordinator review of local diagnostics

In a Claude Code project, choose **Approvals → Coordinator for diagnostics** to ask the
project coordinator about one-time ACP permission requests in shared, delegated turns.
Other projects keep their current policy. Only these complete Bash commands qualify.

- `/usr/bin/getconf LONG_BIT`
- `/usr/bin/getconf PAGESIZE`
- `/usr/bin/uname -m`
- `/usr/bin/date -u`

The runner checks the actual request, current binding, project, thread and session.
Only the standard Claude permission mode and a workspace-write turn qualify.
It accepts a fresh, explicit one-time decision from the same coordinator conversation.
It never runs the command itself or creates a persistent grant. A private turn, additional
arguments, an ambiguous decision or an unavailable coordinator leaves the original
prompt for a person. Existing policy denials and approval deadlines still apply.
A response from the thread or a general chat message cannot authorize a command.
The runner and Desktop share the local OS account trust boundary.
