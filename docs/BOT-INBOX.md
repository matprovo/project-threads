# Bot inbox: let your Hermes bots write into a project

A Hermes bot (your always-on main agent, a coding bot…) can drop a task into a project. The task shows
up in the project's coordinator conversation **as a message from you**, tagged with the bot that relayed
it ("Sent by Alice on your behalf"). The coordinator then handles it like anything you type: it answers
and delegates it to a real thread. Work ends up inside the project instead of scattered across bots.

## Ask another project from a native thread

In an idle Hermes Native thread, choose **Ask another project**, select the project, verify
the coordinator and working folder, then send a self-contained question. Only this question
is shared. The source coordinator's Bot Chat gets an opaque request reference and runs
`project-inbox.py --forward`. The scheduled supervisor can process the request even with Desktop
closed. It checks the target project's allowed senders, stored session and real workspace before
resuming the coordinator. A legacy session in the plugin metadata directory is aligned to the
displayed folder via Hermes on submission. A different custom workspace is refused.

Requires an active Bot Chat, inbox, scheduled supervisor, returns enabled, and an existing
destination coordinator with a configured working folder. Results are quoted in the originating
thread only. A changed identity, ambiguous send or unavailable session never redirects the
answer to a generic chat. Check the history before retrying an unconfirmed delivery.

**Allow once** and **Deny** answer a shared question via the coordinator. A private question returns directly to the same thread.
Native tool approval requests still use their own controls. Closing the dialog sends nothing.

## 1. Enable it (once, on the machine that hosts the Hermes data)

The inbox is off until a token exists. Pick one:

```sh
# Option A (recommended, no service restart): a token file next to projects/
umask 077
python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > ~/hermes-projects/inbox.token
chmod 600 ~/hermes-projects/inbox.token
```

Option B: set `HERMES_PROJECTS_INBOX_TOKEN` in the environment of the dashboard backend that serves
`/api/plugins/hermes-projects` (needs a reload of that backend, never of the agent gateway).

If you use `HERMES_PROJECTS_HOME`, the file goes in `$HERMES_PROJECTS_HOME/inbox.token`. Reopen the
project in Desktop: Settings → Environment → *Bot inbox* now says "Enabled" and shows the exact command.

## 2. How a bot drops a task (local, recommended)

Any bot that can run a shell command on that machine, as the same user, uses the bundled script.
It writes the project's queue directly (same lock as the backend), so it needs no network and no
dashboard login:

```sh
python3 ~/.hermes/plugins/hermes-projects/scripts/project-inbox.py \
  --project "My Project" --from research-bot "Fix the CSV export of the quotes page."
```

- `--project`: project **id** (`my-project`) or **name** (exact, case-insensitive, or a unique
  part of it). `--list` prints every project with its id, name and waiting tasks. A default can be set
  with `HERMES_PROJECTS_DEFAULT`.
- `--from`: the bot's Hermes profile id, shown as the relay. Defaults to `HERMES_INBOX_FROM`, then
  `HERMES_PROFILE`, then `bot`.
- `--chantier`: optional stable slug (`csv-export`). It is passed to the coordinator so follow-ups on
  the same work reuse the same thread.
- The task text comes from the arguments or from stdin (8 KB max). The queue holds 50 tasks.
- Exit codes: `0` queued, `2` unknown/ambiguous project or bad arguments, `3` inbox disabled,
  `4` delivery error (e.g. queue full).

Example instruction to give a bot (in its system prompt or a skill):

> When I ask you to build or fix something that belongs to one of my projects, do not do the work
> yourself. Run `python3 ~/.hermes/plugins/hermes-projects/scripts/project-inbox.py --list` to find the
> project, then `… --project <id> --from <your profile id> "<the full task>"`, and tell me it is queued
> for the project's coordinator (it is delivered when the project is open in Desktop).

## 3. Remote bots (HTTP)

A bot on another machine can call the plugin endpoint instead:

```sh
curl -sS -X POST "http://127.0.0.1:9122/api/plugins/hermes-projects/projects/my-project/inbox" \
  -H "Content-Type: application/json" \
  -H "X-Projects-Inbox-Token: $(cat ~/hermes-projects/inbox.token)" \
  ${HERMES_AUTH:+-H "Authorization: $HERMES_AUTH"} \
  -d '{"from": "research-bot", "text": "Fix the CSV export.", "chantier": "csv-export"}'
```

or `project-inbox.py --http --project <id> …` with `HERMES_PROJECTS_URL` (default
`http://127.0.0.1:9122/api/plugins/hermes-projects`), `HERMES_PROJECTS_INBOX_TOKEN` and, when the
dashboard is behind its own login, `HERMES_AUTH` (the full `Authorization` header value, as for
`scripts/update.sh`). The endpoint answers `403` when the inbox is disabled, `401` on a wrong token,
`422` on a bad sender/text, `429` when the queue is full. Use the project **id** here.

## Allowed bots per project (0.8.12)

The token is install-wide. To decide WHICH bots may drop tasks into a given project, list them in the
project settings (Environment ▸ Bot inbox ▸ Allowed bots), stored as `inbox_allowed_from` in
`project.json`:

- empty or absent = every sender is accepted (previous behaviour); the settings show a warning;
- otherwise only those Hermes profile ids are accepted; the others get `403 inbox.senderNotAllowed`
  (HTTP) or exit code `5` (`project-inbox.py`, local or `--http`);
- a value present but malformed refuses everyone (a broken list never opens the door), and the API
  refuses to write one (`422`).

The name is the one the bot declares (`--from`): the list scopes a project, it does not authenticate a
bot. Keep the token secret.

## What it does not do

- It does not wake the coordinator while Desktop is closed (see the limit above). An always-on relay
  would need a persistent service holding a gateway connection; not part of this release.
- It does not change any permission: the coordinator still delegates only to the bots allowed in the
  project, and the inter-agent `messageagent` capability is not used.
- Anyone who can run the script as your user, or who holds the token, can write in your name: keep
  `inbox.token` at mode 600 and delete it to turn the inbox off.

## API summary

| Route | Auth | Effect |
| --- | --- | --- |
| `POST /projects/{id}/inbox` | `X-Projects-Inbox-Token` | queue `{from, text, chantier?}` |
| `GET /projects/{id}/inbox` | dashboard | list waiting tasks (used by Desktop) |
| `POST /projects/{id}/inbox/ack` | dashboard | delivered: remove `{ids, holder?, ref?}`, mandate record → `delivered` |
| `POST /projects/{id}/inbox/claim` | dashboard | reserve the oldest mandate `{holder}` (lease 180 s) → `{item: {…, attempt}}` |
| `POST /projects/{id}/inbox/release` | dashboard | send failed: drop the claim `{id, holder, error?}` |
| `GET /projects/{id}/mandates/{mid}` | dashboard | the mandate record (state, source, history) |

`GET /status` reports `inbox_enabled`. The queue is `projects/<id>/inbox.json` (never served by the
file routes; `project.json` is untouched).

## Mandates: exactly once (0.8 line)

Every task a bot drops is a **mandate** (`m-` + 12 hex). Shared logic: `scripts/pt_mandates.py`,
used by `project-inbox.py`, the plugin backend and `project-retour.py`.

- **Strict project lookup.** `--project` matches the exact id, the exact name or an exact alias
  (`"aliases": [...]` in `project.json`), case and accents ignored. A partial name is refused (exit 2)
  with the candidates; nothing is dropped. There is no fuzzy search.
- **Idempotent drop.** `--idempotency-key` (for example the `message_agent` delivery id the bot was
  given), or a key derived from project + source + text + chantier. The same key within 24 h returns the
  existing mandate (`duplicate: true`) and adds nothing. `--source <profile>` records who asked the
  dropping bot (the result is relayed to it, see below). `--json` prints
  `{ok, project, mandate_id, duplicate, status, pending}`; `--status <mandate_id>` prints its state.
- **Claimed before sent.** Desktop (backend reporting `inbox_claim: true`) and the Desktop-closed task
  claim the oldest mandate under the shared lock with a lease; nobody else can take it while the lease
  runs. Acknowledged after the send, released after a failure. A claim that expired without an
  acknowledgement (crash, timeout) gives the next claimer `attempt > 1`: it first looks for
  `[OUT-OF-BAND USER MESSAGE … mandate=<id>]` in the coordinator conversation and only acknowledges if
  it is already there. Two open Desktops can no longer deliver the same task twice.
- **No loop.** A text starting with `[MANDATE RESULT` is never queued as a new mandate.
- **Record.** `projects/<id>/mandates/<mid>.json`: source, key, status (`queued → claimed → delivered`),
  history. Older Desktops keep working (list + ack); older items (`in-…`) are still delivered.

Example, from a bot's Bot Chat after a teammate asked it through `message_agent`:

```bash
python3 ~/.hermes/plugins/hermes-projects/scripts/project-inbox.py --json \
  --project "<exact project name>" --from "$HERMES_PROFILE" --source <asking-profile> \
  --idempotency-key <delivery-id-or-stable-ref> "Task for the project coordinator"
```

## Result back to the source Bot Chat

When every thread working for a mandate is finished, the Desktop-closed task (`project-retour.py`)
sends **one** result to the Bot Chat of the bot that dropped it (B):

```
[MANDATE RESULT id=m-… project=<id> status=done|failed source=<A>]
Result of mandate m-… …
<last answer of each thread, plugin blocks removed>
Instruction: relay this result to <A> with message_agent (expects_reply=false), once …
[/MANDATE RESULT]
```

- **Which threads.** The coordinator copies the id into its blocks (`"mandate": "m-…"` in
  `hermes-delegate`, asked by its instructions); the thread record gets `mandates: [...]`. If it forgot,
  the chantiers it delegated in its first answer after the mandate are attached. If it answered without
  delegating, that answer is the result (after 20 min).
- **When.** No thread creating, active, waiting to report or holding queued instructions, and the last
  one idle for 5 minutes. A thread in error makes the result `failed`.
- **Transport (Hermes ≥ v0.23.6).** The gateway's own Bot Chat door, the one `hermes cron --deliver
  bot-chat:<B>` uses: `bots.live_delivery.deliver_to_live_owner` → RPC `bot_relay.deliver` to B's profile
  authority. The **delivery id** (64 hex) is derived from the mandate id and pinned, with the exact
  message, in the mandate record **before** the first dial; every later pass re-drives that same
  identity and the owner answers with its receipt, never a second admission. No author on the turn
  (trusted producer, like cron): B's relay to A starts its chain at hop 1, so the native hop limit
  (`gateway.bot_loop_guard.max_hops`) and the reply rule apply unchanged. B with no Bot Chat (not a
  Bot Mode install) gets no return (`failed`), never a new conversation. B relays to A with the native
  `message_agent`, `expects_reply=false`; this plugin never messages A itself.
- **Fallback, explicit and visible** (`return.transport`, `return.pending`, `return.fallback`, log
  `retour.log`):
  - core without `bots.live_delivery` (Hermes < v0.23.6): the CLI lane
    `hermes -p <B> chat --in ~ -c "Bot Chat" -Q --query-file …` (without `--create-if-missing`);
  - B's authority not reachable or its Bot Chat held by another writer, nothing admitted:
    `return.state = waiting` (`pending = down | held`), retried every pass under the **same** id;
  - optional: `"mandates": {"cli_fallback_after": 900}` sends through the CLI once after that many
    seconds of `down`, only when no dial under the id could have admitted it and B's store does not
    already hold it. Default `0` = never;
  - answer lost after the dial: `uncertain`, re-inspected 10 min later under the same id, never via the CLI;
  - admitted but B's turn ended failed: `uncertain` with the receipt shown, never resent;
  - `"mandates": {"return_transport": "cli" | "gateway"}` forces one lane (`auto` by default).
- **Once.** `return.state` goes `sending → sent | waiting | failed | uncertain` under the inbox lock.
  `failed` (nothing admitted) is retried at most 3 times, 10 min apart. A CLI `uncertain` (timeout, it
  may have gone through) is never resent. Without `source`, B is told to inform the person and not to
  call `message_agent`.
- **Off switch.** `"mandates": {"return_to_bot_chat": false}` in `settings.json`.
- `--status <mandate_id>` shows `return` and `returned_to`.

**Skill.** `skills/project-threads-mandate/SKILL.md` teaches a bot the whole loop (find the project,
drop the mandate, relay the result). It is provided, not imposed: copy the folder into the `skills/`
folder of the Hermes profiles that should use it. Nothing in SOUL.md or Bot Mode changes.
