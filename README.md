# Project Threads for Hermes Desktop

A project coordinator, a shared context and real Hermes threads in the same workspace.

Install from Git with `https://github.com/matprovo/project-threads`. Use the default Git
branch rather than pinning an individual commit. The plugin identifier is `hermes-projects`.

Set **Auto-update** in the Hermes profile you use (or run `hermes plugins auto-update on`).
It applies to all tracked plugins in that profile. Hermes checks every update and may
require review if the plugin's capabilities change. While this repository is private,
the computer running Hermes needs a GitHub login with read access.
An existing GitHub CLI login on that computer can provide access; no token belongs in this repository.

`main` is the single branch: the runnable plugin, its tests (`tests/`), developer notes
(`docs/`) and maintenance scripts live together. Hermes only loads the plugin entry points;
the extra folders are inert in an installation. The `source` branch is frozen history.
Every pull request runs the full test suite (`.github/workflows/tests.yml`). To publish an
update, bump `version` in `plugin.yaml` (and the `VERSION` fallback in `desktop/plugin.js`)
and merge into `main`; the release workflow tags `vX.Y.Z` and publishes the GitHub Release.
See [docs/RELEASE.md](docs/RELEASE.md).

Switching the source does not require removing project files or native chat sessions.
See the [Hermes plugin documentation](https://github.com/NousResearch/hermes-agent/blob/main/website/docs/user-guide/features/plugins.md).

[MIT license](LICENSE)
