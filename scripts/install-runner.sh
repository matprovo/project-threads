#!/usr/bin/env bash
# Installs the thread runner (runner/pt-runner.mjs) as a systemd USER service: project-threads-runner.
#
#   bash scripts/install-runner.sh            install or update (pinned dependencies: npm ci), then (re)start
#   bash scripts/install-runner.sh --check    show what is installed, change nothing
#   bash scripts/install-runner.sh --remove   stop and remove the service (threads fall back to the old path)
#
# The runner listens on a Unix socket (<data root>/runner.sock, mode 0600), never on a network port.
# It does not touch the Hermes gateway, vLLM or any other service. No sudo.
# Restarting it interrupts turns in progress: they show "interrupted" and resume in the same engine
# session at the next message.
set -euo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
RUNNER_DIR="${RUNNER_DIR:-$HERE/runner}"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT="$UNIT_DIR/project-threads-runner.service"
DATA_ROOT="${HERMES_PROJECTS_HOME:-$HOME/hermes-projects}"
mode="${1:-install}"

node_bin="$(command -v node || true)"
node_ok() {
  [ -n "$node_bin" ] || return 1
  "$node_bin" -e 'const [a,b]=process.versions.node.split(".").map(Number);process.exit(a>22||(a===22&&b>=13)?0:1)'
}

case "$mode" in
  --check)
    echo "runner dir : $RUNNER_DIR"
    echo "node       : ${node_bin:-not found} $([ -n "$node_bin" ] && "$node_bin" --version)"
    node_ok && echo "             (>= 22.13: ok)" || echo "             (needs Node >= 22.13)"
    for p in @agentclientprotocol/sdk @agentclientprotocol/claude-agent-acp; do
      f="$RUNNER_DIR/node_modules/$p/package.json"
      [ -f "$f" ] && echo "$p $(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$f" | head -1)" || echo "$p: not installed"
    done
    [ -f "$UNIT" ] && echo "unit       : $UNIT" || echo "unit       : not installed"
    grep -q 'PT_CLAUDE_PRIMARY_PROFILE=default' "$UNIT" 2>/dev/null && echo "claude     : one sign-in for every bot (PT_CLAUDE_PRIMARY_PROFILE=default)" || echo "claude     : single sign-in off (PT_CLAUDE_PRIMARY_PROFILE unset)"
    systemctl --user is-active project-threads-runner.service 2>/dev/null || true
    [ -S "$DATA_ROOT/runner.sock" ] && echo "socket     : $DATA_ROOT/runner.sock" || echo "socket     : absent"
    exit 0 ;;
  --remove)
    systemctl --user disable --now project-threads-runner.service 2>/dev/null || true
    rm -f "$UNIT"
    systemctl --user daemon-reload
    echo "Runner service removed. New external threads use the previous path (one CLI process per turn)."
    exit 0 ;;
  install|--install) ;;
  *) echo "usage: $0 [--check|--remove]" >&2; exit 2 ;;
esac

node_ok || { echo "Node >= 22.13 is required (found: ${node_bin:-none})." >&2; exit 1; }
[ -f "$RUNNER_DIR/package-lock.json" ] || { echo "Missing $RUNNER_DIR/package-lock.json" >&2; exit 1; }

# Pinned versions only (package-lock.json); dev tools are not installed.
npm ci --prefix "$RUNNER_DIR" --omit=dev --no-audit --no-fund

mkdir -p "$UNIT_DIR" "$DATA_ROOT"
# One Claude Code sign-in for the whole host (every bot): the runner uses the default profile's own
# Claude Code (subscription) login. Opt out with PT_CLAUDE_SINGLE_LOGIN=0 (pooled accounts per profile).
single_login=""
[ "${PT_CLAUDE_SINGLE_LOGIN:-1}" = "0" ] || single_login="Environment=PT_CLAUDE_PRIMARY_PROFILE=default"
# PATH as seen now: the runner must find the same `claude` the person signed in with.
cat > "$UNIT" <<EOF
[Unit]
Description=Project Threads runner (live threads over ACP, Unix socket only)

[Service]
Type=simple
ExecStart=$node_bin $RUNNER_DIR/pt-runner.mjs
Environment=PATH=$PATH
Environment=HERMES_PROJECTS_HOME=$DATA_ROOT
Environment=PT_PYTHON=$(command -v python3)
$single_login
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
PrivateTmp=yes

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable project-threads-runner.service >/dev/null
systemctl --user restart project-threads-runner.service
for _ in $(seq 1 20); do [ -S "$DATA_ROOT/runner.sock" ] && break; sleep 0.5; done
if [ -S "$DATA_ROOT/runner.sock" ]; then
  echo "Runner running: $DATA_ROOT/runner.sock"
else
  echo "Runner did not start: journalctl --user -u project-threads-runner -n 50" >&2; exit 1
fi
if ! loginctl show-user "$USER" -p Linger 2>/dev/null | grep -q yes; then
  echo "Note: without 'loginctl enable-linger $USER', the runner stops when you log out."
fi
