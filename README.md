# Project Threads

**A Claude-like project system for Hermes Desktop.**

Project Threads turns Hermes Desktop into a project workspace inspired by the
[Projects flow in Claude Code](https://code.claude.com/docs/en/claude-projects). It reuses Hermes' own
sessions, events, profiles and approvals: no copied UI or assets, and it never writes to the session
database directly.

> Internal plugin id: `hermes-projects` (API route `/api/plugins/hermes-projects`). Not to be confused
> with the third-party `projects-hub` plugin, which is a separate codebase.

## What it does

- **Projects gallery.** Create and reopen projects. Each one keeps its own coordinator chat, shared
  context (`CONTEXT.md`) and thread index.
- **Coordinator + real threads.** You write a task to the project coordinator in the centre. It delegates
  to one of your existing Hermes agents by emitting a `hermes-delegate` block; the plugin turns it into a
  **real Hermes session** (`session.create` through `host.requestProfile`), opens it on the right with its
  own composer, and links it from the coordinator column. A follow-up on the same work item reuses the
  same thread. Threads are never created by hand, only by the coordinator.
- **Status at a glance.** Running, blocked, waiting on you, ready to review, done. Steer or stop a single
  thread.
- **Agent ≠ model.** Per-project coordinator and default thread models; switch a thread's model live
  with the native model picker. The session id and history are kept, and the native expensive-model
  confirmation is honoured.
- **Extras.** Shared context with drag-and-drop, resizable side panel, saved custom views, optional Git
  repository metadata per project.
- **Archive or delete a project** (Settings → General → Danger zone). Archive hides it from the gallery
  (restore it from « Archived »); nothing is removed. Delete asks for the project name, shows exactly what
  goes, then removes the project's `[project:<id>]` scheduled tasks and **moves** its plugin-managed folder
  to `<data>/.trash/<id>-<date>` (never erased). Its Hermes conversations stay in Chats (only detached),
  your working folder and its repository are never touched, and the original project can be neither
  archived nor deleted.

## Works with any Hermes stack

Nothing about a particular installation is hard-coded: no agent names, home paths or model servers.
By default the coordinator is the main `default` profile and every profile routable on the current
connection can lead a thread. To tailor it, drop an optional `settings.json` in the data folder — see
[docs/INSTALL.md](docs/INSTALL.md).

## Language

The interface is in **English** by default, with **French** available. Pick it in
*Project settings → General → Language* (stored per install). *Automatic* follows the Hermes Desktop
language when the SDK exposes it to plugins, and falls back to English otherwise. Strings live in one
catalogue (`MESSAGES` in `desktop/plugin.js`); a test checks that every language carries exactly the
same keys and placeholders. Adding a language = adding one block to `MESSAGES` and its name to
`LOCALE_NAMES`.

## Install

**From Hermes Desktop:** open the Plugins section, choose **Install from Git** and paste
`https://github.com/matprovo/project-threads`.

**From a terminal** on the machine that runs Hermes:

```sh
hermes plugins install https://github.com/matprovo/project-threads
hermes plugins trust-update-url hermes-projects   # once, enables the native Update button
```

Then reload the dashboard backend that hosts plugin routers (not the agent gateway) and reopen Desktop.
No GitHub account or key is needed. Full details, configuration and rollback:
[docs/INSTALL.md](docs/INSTALL.md).

## Update

Each version bump merged into the release branch publishes a GitHub Release `vX.Y.Z`. Then either:

- click **Update** on the plugin in Hermes' Plugins section (or wait for the 24 h auto-update), or
- run `scripts/update.sh` (`--check` only reports), or `scripts/install-and-restart.sh` to update and
  reload the plugin backend in one step.

See [docs/RELEASE.md](docs/RELEASE.md) for the release flow.

## Tests

```sh
# UI tests resolve React, jsdom and @testing-library via HERMES_DESKTOP_PACKAGE_JSON;
# without it they resolve from the nearest node_modules.
HERMES_DESKTOP_PACKAGE_JSON=/path/to/hermes-agent/apps/desktop/package.json node --test tests/ui.test.mjs
node --test tests/i18n.test.mjs            # English default, catalogue parity, French switch
python -m unittest discover -s tests -v   # a venv with FastAPI and httpx
python dashboard/plugin_api.py            # backend self-check against a throwaway folder
```

## Contributing and security

Issues and pull requests are welcome. Please report vulnerabilities privately: see
[SECURITY.md](SECURITY.md). Some developer notes and code comments are still in French.

## License

[MIT](LICENSE) © matprovo
