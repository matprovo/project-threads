# Live threads (runner, ACP) — 0.10.0

> **0.10.15** : les worktrees Git isolés s'appliquent désormais aussi aux moteurs hors runner
> (Codex, Antigravity, `direct_chat`) avec suivi et suppression depuis l'UI (Réglages ▸
> Environnement et vue du fil). Voir [HARNESSES.md](HARNESSES.md).
>
> **0.10.16** : les fils `print` (Codex, Antigravity) exposent un historique multi-tours et le
> streaming en direct via `thread_events` ; les fils avec worktree affichent le diff, le statut
> PR/CI GitHub et les actions explicites (pousser/ouvrir une PR, demander une correction CI,
> résoudre et nettoyer après fusion). Voir [HARNESSES.md](HARNESSES.md).
>
> **0.10.17** : le runner prend désormais en charge **Antigravity (`agy acp`)** et **Codex
> (`codex-acp`)** en mode ACP **opt-in** (`print` reste le défaut) et le superviseur propose la
> surveillance / auto-fix borné PR/CI (`security.pr_watch` : `off` | `watch` | `autofix`, max 2,
> jamais de fusion automatique). Voir [HARNESSES.md](HARNESSES.md).

## Claude Code on Hermes stable 1.0.4

**Claude Code is blocked by default.** A host can explicitly opt into the primary
subscription bridge below. Installing Project Threads leaves the provider, sign-in and
Jarvis's Hermes model unchanged.

Project settings → Claude Code → **Test connection** reads three independent signals. It never
selects an account, updates the project, starts an ACP session or sends a prompt.

- CLI detected means the executable exists on the host.
- For managed accounts, the account comes from the [Hermes CLI login API](https://github.com/NousResearch/hermes-agent/pull/169055/files)
  for the focused Desktop connection and profile. Only one active row is acceptable.
  To reconnect, use Settings → Providers → Claude Code (subscription).
- Runner ready means the service answered and its adapter is installed. This alone does not
  establish an identity. A missing or ambiguous profile, missing bridge or mismatched account
  prevents linking.

### Explicit primary subscription on stable Hermes

On stable 1.0.4 with the single-login DirectSDK provider 0.5.3, a host operator can start
the runner with `PT_CLAUDE_PRIMARY_PROFILE=default` to select the default profile's existing
**Claude Code (subscription)** login. This opt-in uses the same local Claude Code login as
the CLI when Hermes uses its default directory. It does not transfer the separate **Anthropic
Account** OAuth grant. Without this opt-in a missing account list still blocks linking.

This compatibility bridge depends on the installed provider's setup helpers, outside the
Desktop SDK. It refuses other profiles, pooled logins and environment overrides. Desktop
offers a fingerprint only for the selected profile with the legacy accounts route. Linking
remains explicit. The runner compares the subscription identity to ACP `auth/status` before
session creation or resume and before each prompt. A missing identity, API billing or an
account change blocks the turn. No email is sent to Desktop. To stop using this mode,
omit the flag on the next runner start. Existing threads retain their original binding.

### One sign-in for every bot (2026-12-19)

Claude Code is signed in **once per host**. The runner is one service per machine and resolves the
login in its own Hermes home, so every bot (Hermes profile) of the host uses the same subscription
and the same binding fingerprint. `scripts/install-runner.sh` now writes
`PT_CLAUDE_PRIMARY_PROFILE=default` in the unit (opt out: `PT_CLAUDE_SINGLE_LOGIN=0`).

- Provider 0.5.5 always declares `login_dir_env_var` (it *can* add pooled accounts). That alone no
  longer closes the single-login path; only real pooled rows, or a login folder actually forced in
  the runner's environment, still block. API billing, another owner and an environment change still block.
- Desktop reads the runner identity on the **same connection**, whatever the active profile. When
  the active bot's backend does not mount the plugin, it asks the host's `default` profile on that
  same connection, never another host. The bot profile's account list is not required.
- Settings shows the real reason instead of "Unknown": backend not answering (with HTTP status),
  `claude` not found, runner not answering, single sign-in off, or sign-in refused.

### Proposed provider extension for isolated tests

On our stable 1.0.4 host the installed provider 0.5.3 returns HTTP 400 for the accounts route.
[Provider 0.5.5](https://github.com/NousResearch/hermes-official-plugins/pull/845) adds account
management but no public handoff of a particular login to an external adapter.
`external_process_pool_key` can rotate accounts or return credentials and is unsuitable here.

`integrations/claude-subscription-directsdk-0.5.5.patch` targets the provider at
`a42a3b2208a9ea3ab20e9a48b9878ed18a51f9d2`. It proposes `resolve_cli_account()` on the registered
provider. Only the provider resolves the active Settings-managed directory and checks the
subscription there with its own CLI. Setup tokens, terminal logins and API billing are excluded.
The runner requests this capability in its host Hermes interpreter, using its own profile.
The local CLI status is an offline check. It cannot guarantee server acceptance.

The adapter receives the resolved executable and CLAUDE_CONFIG_DIR in an allowlisted environment.
The socket and GET /claude-connection expose only profile, account ID and a fingerprint,
or an error, alongside the two health signals. No path or credential is accepted from Desktop.
After saving the project engine, **Use this account for new threads** is available only when
both sides agree. It saves the fingerprint in defaults. New threads pin their own copy.
Changing defaults never rebinds existing threads. Legacy threads with no binding stay blocked.

Before sending, the supervisor and runner check the binding. The runner rechecks after waiting
for capacity and compares the recorded session and first run on resume. An absent capability
(`claude_account.unsupported`), unavailable login, different identity or unverifiable session
stops the request. A failed resume never falls back to creating a session.

Run the optional offline integration test with the stable Hermes source checkout’s interpreter,
runner dependencies installed and a pristine copy of the provider directory. The test applies
the patch to a temporary copy only.

```sh
PT_TEST_CLAUDE_PROVIDER=/path/to/claude-subscription-directsdk \
  /path/to/hermes-agent/.venv/bin/python -B tests/test_claude_bridge.py -v
```

This test uses the real provider, supervisor, socket and runner with synthetic CLI, ACP and
coordinator responses. It exercises one report across repeated passes, a runner restart,
same-session follow-up and account change or sign-out. Desktop acceptance still requires an
authorized test account and isolated project. Delegate from Jarvis, send a follow-up, reopen
Desktop and verify the same account, ACP session ID, history and exactly one result per turn
in the main chat. Confirm an unavailable account leaves the thread unchanged.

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
- **Safe local commands** are allowed at once, without asking anyone (logged `by: policy`, rule `allow:<name>`):
  `git status|log|diff|show|branch|fetch origin|rev-parse|ls-files|ls-tree|switch -c|checkout -b|add|commit`,
  `ls`, `cat`, `head`, `tail`, `grep`, `rg`, `find`, `wc`, `node --check`, `python3 -m py_compile`, `npm test`,
  `node --test`, `pytest`, alone or piped into each other. Every path must stay in the thread's folder,
  outside `.git/` (in a plain clone, a recursive `grep` needs `--exclude-dir=.git`). `;`, `&&`,
  `$(`, `>` to a file, unquoted globs, `rm`, `sudo`, `curl`, `wget` or an unknown option = asked as before. Not for a read-only
  thread. Closed list: `runner/lib/allow.mjs`, read after the merge and push/SSH/deploy rules.
- **Coordinator · local development** (Approvals = `coordinator_local`, Claude Code only): requests
  the broker classes "ask" may be answered once by the coordinator: a file edit whose every path is inside
  the thread folder (not `.git/`, no symlink escape), or a local command. Network, installs, `sudo`, `gh`,
  `docker`, `systemctl`, `..` and absolute-path writes stay with the person (`runner/lib/localdev.mjs`);
  push/SSH/deploys stay gated and merge refused (broker). The coordinator gets the request between markers
  in its own chat (`project-retour.py --review-local`) and must reply exactly `AUTORISER UNE FOIS <ref>`;
  busy, any other reply or a timeout = the person. Same live-turn conditions as the diagnostics delegation.
- **Engine policy** (Project settings ▸ Approvals = *Engine policy*, set explicitly, with workspace-write):
  the Claude Code session is kept in `acceptEdits` instead of `default`, so file edits in the thread's
  working folder go through by Claude Code's own rule. Commands still reach the broker (push/SSH/deploy
  gated, merge refused). Read from `project.json` when the session opens; never `bypassPermissions`.
- Always gated (allowed once at most, never "always"): `git push`, remote shell (`ssh`, `scp`, `rsync`
  to a host), SQL that changes data, deploy commands, service restarts, publishing a release.
  `gh pr merge` is refused by policy (and also blocked in the engine's own tool rules).
- The thread starts in the engine's asking mode (`default`; `plan` for a read-only thread). If the engine
  switches to an unsafe mode by itself, the runner sets it back and says so in the thread.
- **Writing to the thread**: sent right away when the thread is idle, in the same engine session.
  While a turn runs, you choose (0.10.9):
  - **Steer**: the instruction joins the turn **running now** (ACP extension `_session/steering`,
    announced by the engine in `InitializeResponse._meta.steering.supported`; Claude Code's adapter
    `@agentclientprotocol/claude-agent-acp` 0.117.1 does). Claude Code takes it in at its next tool
    step; while an approval is open, after that approval. No new turn, no queue: the runner sends it with
    `idleBehavior: promptRequired`, so if the turn has already ended the engine starts nothing and the
    thread says "the turn has already ended". The message shows in the chat tagged *Instruction during the
    turn*. When the engine does not announce steering (`run.steering === false`), the button stays,
    disabled, and the thread says so: nothing is sent behind your back.
  - **Queue**: the message waits (up to 5) and is sent when the turn ends.
  - **Interrupt and send**: stops the current turn and sends your message first.
  - **Stop** (thread bar): stops the turn.
  Route: `POST /projects/{id}/threads/{key}/steer` → `pt_threads.steer()` → runner `POST /steer`.
  Errors: `steer.unsupported` (engine or print turn), `steer.idle` (no turn running),
  `steer.notStarted` (session not open yet), `steer.stopping` (stop requested).
- **Coordinator**: the thread can call three tools of the `project-threads` MCP server the runner gives
  it: `report_progress`, `ask_coordinator` (the question reaches the coordinator with the thread's
  report; the answer comes back through the same workstream), `submit_result` (summary, files changed,
  tests run, risks, open questions). Direct messages and their replies stay in the thread.
  Each delegated turn has its own report identity, even when two answers are identical.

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

## Limits (0.10.17)

- Claude Code uses ACP by default when the runner is installed. Antigravity (`agy acp`) and Codex
  (`codex-acp`) remain on `print` by default and support ACP as an explicit opt-in in
  Settings ▸ Engines (`harnesses.engines.<id>.transport: "acp"`).
- Desktop requests a project supervisor pass on delegation. The runner requests a pass at the end
  of a turn before draining queued messages. A scheduled pass covers a busy coordinator or a missed wake-up.
- The coordinator is not notified while a thread waits for an approval; the thread shows it.
- A queued message waits for the preceding delegated result to be acknowledged by the supervisor.
