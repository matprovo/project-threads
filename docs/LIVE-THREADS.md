# Live threads (runner, ACP) — 0.10.0

## Claude Code on Hermes stable 1.0.4

**Claude Code launches and resumes are blocked in this build.** Project Threads keeps the existing
thread, its session and history. Jarvis stays on its Hermes model. The project has one engine for
new threads. No other engine or terminal account takes over.

In project settings select Claude Code and use **Test connection**. It only reads the following signals.

- **CLI detected** checks the executable on the host.
- **Connected Hermes account** shows the single active account reported by the focused session’s
  connection and profile. Open **Settings → Providers → Claude Code (subscription)** to reconnect.
  A missing or ambiguous owner prevents lookup. A standby account is never selected.
- **ACP runner ready** means the service answered and reported the adapter installed. This check
  does not start a turn or verify a session. An unavailable diagnostic endpoint gives an unknown result.

The plugin’s `GET /claude-connection` returns only `{cli, runner}`. The Desktop reads the account list
through [Hermes' CLI login API](https://github.com/NousResearch/hermes-agent/pull/169055/files)
at `GET /api/providers/oauth/claude-subscription-directsdk-experimental/accounts`. The Claude provider
0.5.3 on the test host returns 400. [Provider 0.5.5](https://github.com/NousResearch/hermes-official-plugins/pull/845)
adds account management. Neither the list nor `external_process_pool_key(provider)` provides a supported
way to launch a third-party ACP adapter on a chosen account ID. The latter may rotate accounts and
return a credential. Project Threads uses neither token files nor private sign-in directories.

Until Hermes supports binding a runner to a chosen account, `scripts/pt_claude_account.py` and the runner
reject Claude turns with `claude_account.unsupported`. A supervisor directive can record a refusal
(`harness_block.state = blocked_auth`). Sending to the thread via HTTP returns 409 before altering its
queue, interrupting work or creating a run. The runner checks its own socket too.

Before enabling this path, use a test project in Desktop. Start a thread from Jarvis, send a follow-up,
close and reopen Desktop, verify the exact same account, ACP session ID and history, and count one
result in the main chat. An unavailable account must leave the thread unchanged.

## ACP design

The following describes the transport when an engine is allowed to launch.

```
Desktop ──HTTP──> plugin backend ──Unix socket──> runner (pt-runner.mjs, user service)
                                                    │  one ACP connection per live thread
                                                    └─> claude-agent-acp ─> Claude Code (requires account binding)
```

- **Runner**: `runner/pt-runner.mjs`, a Node process installed as the systemd *user* service
  `project-threads-runner`. It listens on `<data root>/runner.sock` (mode 0600) and **never on a network
  port**. It writes each turn to `runs/<run>.json` + `runs/<run>.events.jsonl` (normalized events, never
  the engine's own transcript) and keeps its own state in `<data root>/runner.db` (SQLite, single writer).
- **Engine** uses the pinned `@agentclientprotocol/claude-agent-acp` adapter. Finding the binary
  does not establish account ownership.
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

Requires Node ≥ 22.13. Installing the runner does not enable Claude account binding.

```bash
bash ~/.hermes/plugins/hermes-projects/scripts/install-runner.sh          # install / update, then start
bash ~/.hermes/plugins/hermes-projects/scripts/install-runner.sh --check  # what is installed
bash ~/.hermes/plugins/hermes-projects/scripts/install-runner.sh --remove # back to the previous path
```

A stopped runner never switches Claude to print mode. An explicit legacy print configuration
is subject to the same account check. Existing threads keep their transport.

The standalone developer spike exercises a terminal login outside Project Threads. Do not use it
for connection diagnostics or as evidence of a Hermes-bound identity.

## Limits (0.10.0)

- Claude Code only. Codex and Antigravity are not on the runner yet.
- A new thread starts at the supervisor's next pass (up to 2 minutes); after that, messages are immediate.
- The coordinator is not notified while a thread waits for an approval; the thread shows it.
- Several queued messages sent during one turn are reported to the coordinator together at the end.
