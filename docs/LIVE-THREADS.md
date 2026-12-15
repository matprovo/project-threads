# Live threads (runner, ACP) — 0.10.0

A thread of a project whose engine is **Claude Code** can run *live*: the engine stays connected
through the [Agent Client Protocol](https://agentclientprotocol.com) (ACP), its answer streams into the
thread, and you can write to the thread directly. Other engines keep the previous path (one CLI process
per turn) until they are wired to the runner. Hermes Native threads are not affected.

The rule does not change: **one engine per project**, chosen in the project settings. A thread keeps the
engine and the session it was created with.

## How it works

```
Desktop ──HTTP──> plugin backend ──Unix socket──> runner (pt-runner.mjs, user service)
                                                    │  one ACP connection per live thread
                                                    └─> claude-agent-acp ─> your `claude` (your sign-in)
```

- **Runner**: `runner/pt-runner.mjs`, a Node process installed as the systemd *user* service
  `project-threads-runner`. It listens on `<data root>/runner.sock` (mode 0600) and **never on a network
  port**. It writes each turn to `runs/<run>.json` + `runs/<run>.events.jsonl` (normalized events, never
  the engine's own transcript) and keeps its own state in `<data root>/runner.db` (SQLite, single writer).
- **Engine**: the pinned adapter `@agentclientprotocol/claude-agent-acp`, pointed at *your* `claude`
  binary (`CLAUDE_CODE_EXECUTABLE`), so it uses the sign-in you already have. The plugin never reads,
  stores or passes an OAuth token and offers no "Sign in with …".
- **Folder**: each new thread of a git project gets its own worktree and branch
  (`<data root>/worktrees/<project>/<thread>`, branch `threads/<thread>-<title>`), created from the
  remote default branch. Worktrees are never deleted automatically (`scripts/pt_worktree.py list|remove`).
- **Settings of the engine**: only your user settings are loaded (`settingSources: ["user"]`): hooks and
  MCP servers declared inside the project folder are not run.

## In the thread

- The answer streams (refreshed every second while the thread works), with reasoning folded, tool calls,
  file diffs, the plan, and the cost when the engine reports it.
- **Approvals** appear in the thread: *Allow once*, *Always for this thread*, *Deny*. No answer within
  15 minutes = deny. Every decision is logged (`runner.db`, table `approvals`).
- Always gated (allowed once at most, never "always"): `git push`, remote shell (`ssh`, `scp`, `rsync`
  to a host), SQL that changes data, deploy commands, service restarts, publishing a release.
  `gh pr merge` is refused by policy (and also blocked in the engine's own tool rules).
- The thread starts in the engine's asking mode (`default`; `plan` for a read-only thread). If the engine
  switches to an unsafe mode by itself, the runner sets it back and says so in the thread.
- **Writing to the thread**: sent right away when the thread is idle, in the same engine session.
  While a turn runs, the message is queued (up to 5) and sent when the turn ends. *Interrupt and send*
  stops the current turn and sends your message first.
- **Coordinator**: the thread can call three tools of the `project-threads` MCP server the runner gives
  it: `report_progress`, `ask_coordinator` (the question reaches the coordinator with the thread's
  report; the answer comes back through the same workstream), `submit_result` (summary, files changed,
  tests run, risks, open questions). What you write directly reaches the coordinator as a one-line note,
  never as a transcript.

## Restarts

- Restarting the Hermes gateway or the Desktop does not touch the runner: threads keep working.
- If the runner itself restarts, a turn in progress shows **interrupted**; your next message resumes the
  **same engine session** (`session/resume`, or `session/load` when the engine only offers that).
  Nothing is relaunched by itself.

## Install

Requires Node ≥ 22.13 and Claude Code signed in for the same user.

```bash
bash ~/.hermes/plugins/hermes-projects/scripts/install-runner.sh          # install / update, then start
bash ~/.hermes/plugins/hermes-projects/scripts/install-runner.sh --check  # what is installed
bash ~/.hermes/plugins/hermes-projects/scripts/install-runner.sh --remove # back to the previous path
```

Without the runner (or with `engines.claude-code.transport: "print"` in `settings.json`), new Claude
Code threads use the previous path. Existing threads keep the transport they started with.

### Checking a machine first (spike)

```bash
cd ~/.hermes/plugins/hermes-projects/runner && npm ci --omit=dev && node spike.mjs
```

It works in a new temporary git folder only and checks: versions, ACP protocol v1, session in asking
mode, an answer with your existing sign-in, an approval request for a command, project hooks not run,
`git push` asking first, and resuming the session by id. Report: `~/hermes-projects/spike-<time>.json`.

## Limits (0.10.0)

- Claude Code only. Codex and Antigravity are not on the runner yet.
- A new thread starts at the supervisor's next pass (up to 2 minutes); after that, messages are immediate.
- The coordinator is not notified while a thread waits for an approval; the thread shows it.
- Several queued messages sent during one turn are reported to the coordinator together at the end.

## Claude account (Hermes 1.0.4): Claude Code threads are refused

A Claude Code thread may run only on the account chosen in Hermes, Settings → Providers → **Claude Code
(subscription)** (`claude-subscription-directsdk-experimental`), and keeps it for life. Hermes stable 1.0.4
(even with the provider plugin 0.5.5) has no public interface that runs another program on a chosen account
id, so `scripts/pt_claude_account.py` refuses every Claude Code turn with `claude_account.unsupported`,
before anything is written: supervisor (new thread → `harness_block.state = blocked_auth`, follow-up), thread
chat (`POST …/threads/{k}/messages` → 409, queue, session and runs unchanged, no interrupt), drain, harness
start (print or acp, new or resumed) and the runner socket. No API key, no other login, no folder passed by
hand, no fallback to the print transport. `GET /claude-connection` returns only `{cli, runner}` (Claude
executable present, runner up with its adapter): no identity, no secret, nothing started.
