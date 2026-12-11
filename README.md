# Project Threads for Hermes Desktop

A project coordinator, a shared context and real Hermes threads in the same workspace.

Install from Git with `https://github.com/matprovo/project-threads`. Use the default Git
branch rather than pinning an individual commit. The plugin identifier is `hermes-projects`.

Set **Auto-update** in the Hermes profile you use (or run `hermes plugins auto-update on`).
It applies to all tracked plugins in that profile. Hermes checks every update and may
require review if the plugin's capabilities change. While this repository is private,
the computer running Hermes needs a GitHub login with read access.
An existing GitHub CLI login on that computer can provide access; no token belongs in this repository.

Only the runnable plugin and optional inbox client are installed from this branch.
For tests, developer notes and maintenance tools, see the [source branch](../../tree/source).
Promote tested runtime files to `main` with a new version in `plugin.yaml` to publish
an update. Tagged GitHub Releases provide the same runtime files for manual verification.

Switching the source does not require removing project files or native chat sessions.
See the [Hermes plugin documentation](https://github.com/NousResearch/hermes-agent/blob/main/website/docs/user-guide/features/plugins.md).

[MIT license](LICENSE)
