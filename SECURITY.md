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
