# Hermes update channels

Use the stock plugin manager and an unpinned Git install from
`https://github.com/matprovo/project-threads`. The update checker follows the recorded Git
origin and the repository's default branch. No manifest `update_url` is declared because
GitHub's release response is not the Hermes YAML feed format.

GitHub Releases provide the manual installation artifacts. They are created after the
version in `plugin.yaml` changes on the distribution branch. To avoid unnecessary exposure,
a private Git origin can be tracked by a Hermes installation with an existing GitHub login.
See [RELEASE.md](RELEASE.md) for the profile-level auto-update setting.
