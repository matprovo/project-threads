# Install, configure and roll back Project Threads

Project Threads has two halves: a small FastAPI router served by the Hermes **dashboard** backend
(`dashboard/plugin_api.py`, mounted at `/api/plugins/hermes-projects`) and a Desktop plugin
(`desktop/plugin.js`). The router stores only project files; conversations stay native Hermes sessions.

## Install

```sh
hermes plugins install https://github.com/matprovo/project-threads
```

For automatic updates, use a Git install without a pinned ref and see [RELEASE.md](RELEASE.md).

The dashboard router is mounted when the dashboard backend starts and is not hot-reloaded: after an
install or update, reload the backend that hosts plugin routers (not the agent gateway), then check
that `GET /api/plugins/hermes-projects/status` reports `multiproject: true` and the expected `version`.
Publish the Desktop bundle through Hermes' native plugin mechanism and reopen Desktop.

## Data folder

Projects live in `$HERMES_PROJECTS_HOME/projects/<project-id>/` (default `~/hermes-projects`), created on
first use with `0700` permissions. Only `CONTEXT.md` and `project.json` are read or written there (plus `inbox.json` when the optional bot inbox is enabled).
By default each project's threads run with that folder as their working directory.

### Separate workspaces for new Desktop projects

Set `project_workspace_root` in the plugin's `settings.json` to an existing,
writable, canonical absolute directory on the Hermes host, e.g. `/home/alex/Dev/projects`.
With the folder field empty, Desktop previews and creates a child named after
the project ID, verifies it on that host and saves its absolute path as
`workdir`. An existing child must be selected explicitly. If project creation
fails after directory creation, the folder is preserved for explicit reuse.
Leaving this setting unset keeps the managed default. This does not relocate
existing projects, sessions or plugin metadata.

### Working in an existing folder (0.6.10+)

A project can instead work in a folder you already have (e.g. a cloned repository): pick it when
creating the project, or later in Settings → Environment (check, then confirm). The path is checked
by the backend on the machine that runs Hermes: it must exist, be a readable folder, and not be `/`,
your home, a system folder (`/etc`, `/usr`…), a private one (`~/.ssh`, `~/.hermes`…) or this plugin's
data folder. The plugin writes nothing there: `project.json`, `CONTEXT.md` (and `inbox.json`) stay in
the data folder above. Changing the folder moves, copies and deletes nothing; existing sessions keep
their folder and history (Hermes fixes a session's cwd at creation), new threads and scheduled tasks
use the new one. The original project never changes folder.

If a legacy single-project folder `~/hermes-projects/test` exists (older installs), it is shown as the
"original project" and left untouched; its coordinator stays on the main `default` profile.

## Optional `settings.json`

Put `settings.json` next to the `projects/` folder (`$HERMES_PROJECTS_HOME/settings.json`). Every key is
optional; unknown keys are ignored; changes apply the next time a project is opened.

```json
{
  "coordinator_label": "Coordinator",
  "labels": {"default": "Main agent", "research": "Research bot"},
  "default_bots": ["research", "coder"],
  "default_coordinator_bot": "",
  "hidden_bots": ["voice"],
  "pilot_name": "My first project"
}
```

| Key | Effect | Default |
| --- | --- | --- |
| `coordinator_label` | Name shown for the coordinator of a project | `Coordinateur` |
| `labels` | Display names for Hermes profiles (profile id → label) | capitalised profile id; `default` → `Agent principal` |
| `default_bots` | Agents allowed to lead threads in a **new** project | every profile routable on the connection |
| `default_coordinator_bot` | Profile that plays the coordinator in a new project (useful when `default` is not routed on a remote connection) | `default` |
| `hidden_bots` | Profiles never offered as thread leads or coordinator | none |
| `pilot_name` | Name of the legacy `test` project, if any | its `project.json` name |

Per-project choices (agents, default agent, coordinator bot, models) are then edited in the project's
Settings dialog and stored in its `project.json`.

## Bot inbox (optional)

Let your Hermes bots drop tasks into a project, delivered to its coordinator as your message while
the project is open in Desktop: see [BOT-INBOX.md](BOT-INBOX.md). Off until `inbox.token` exists.

## Live threads runner (optional, 0.10.0)

Claude Code threads can run live (streaming, approvals in the thread, direct messages). Install the
runner once with `bash ~/.hermes/plugins/hermes-projects/scripts/install-runner.sh`: a systemd user
service on a Unix socket, no network port, no sudo. See [LIVE-THREADS.md](LIVE-THREADS.md).

## Rollback

Restore the previous plugin folder (the updater keeps `*.bak.<timestamp>` copies), reload the same
dashboard backend and republish the previous Desktop bundle. Project data is never deleted by an
update and Hermes sessions are never removed by the plugin.
