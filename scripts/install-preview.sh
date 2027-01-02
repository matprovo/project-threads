#!/usr/bin/env bash
# Installs Project Threads from a git ref (branch, tag or commit) for a recette, plugin + runner,
# with a backup and a rollback script. Usage: bash install-preview.sh <ref>   (default: main)
# Never restarts the gateway or vLLM: only hermes-desktop-backend + hermes-remote-access, then the
# project-threads-runner user service (Unix socket, no network port).
set -euo pipefail
COMMIT=${1:-main}
P=~/.hermes/plugins/hermes-projects; D=~/.hermes/desktop-plugins/hermes-projects
node -e 'const [a,b]=process.versions.node.split(".").map(Number);process.exit(a>22||(a===22&&b>=13)?0:1)' \
  || { echo "Node >= 22.13 requis (trouvé : $(node --version 2>/dev/null || echo aucun)). Rien n'a été changé."; exit 1; }
B=~/.hermes/plugin-backups/avant-preview-$(date +%Y%m%d-%H%M%S)
echo "Version actuelle : $(sed -n 's/^version: *//p' $P/plugin.yaml)"
mkdir -p "$B"; cp -a "$P" "$B/backend"; cp -a "$D" "$B/desktop"
[ -f ~/.hermes/scripts/project-retour.py ] && cp -a ~/.hermes/scripts/project-retour.py "$B/"
sha256sum ~/hermes-projects/projects/*/project.json ~/hermes-projects/settings.json > "$B/empreintes-avant.txt" 2>/dev/null || true
echo "Sauvegarde : $B"
S=$(mktemp -d); git clone -q https://github.com/matprovo/project-threads "$S" && git -C "$S" checkout -q "$COMMIT"
cp $S/dashboard/plugin_api.py $S/dashboard/manifest.json $P/dashboard/
cp $S/plugin.yaml $P/plugin.yaml
mkdir -p $P/scripts $P/desktop $P/runner
cp $S/scripts/pt_mandates.py $S/scripts/pt_integration.py $S/scripts/pt_harness*.py $S/scripts/pt_claude_account.py $S/scripts/pt_runner_client.py $S/scripts/pt_threads.py \
   $S/scripts/pt_worktree.py $S/scripts/install-runner.sh $S/scripts/project-inbox.py $S/scripts/project-retour.py $P/scripts/
chmod 755 $P/scripts/install-runner.sh
(cd $S/runner && tar -cf - --exclude=node_modules --exclude=test .) | (cd $P/runner && tar -xf -)
cp $S/desktop/plugin.js $P/desktop/plugin.js; cp $S/desktop/plugin.js $D/plugin.js
mkdir -p $P/skills/project-threads-mandate; cp $S/skills/project-threads-mandate/SKILL.md $P/skills/project-threads-mandate/SKILL.md
[ -f ~/.hermes/scripts/project-retour.py ] && cp $S/scripts/project-retour.py ~/.hermes/scripts/project-retour.py
systemctl --user restart hermes-desktop-backend hermes-remote-access
sleep 3
echo "Installée : $(sed -n 's/^version: *//p' $P/plugin.yaml)"
sha256sum ~/hermes-projects/projects/*/project.json ~/hermes-projects/settings.json 2>/dev/null | diff - "$B/empreintes-avant.txt" && echo "Projets existants : inchangés"
cat > ~/revenir-avant-preview.sh <<RB
#!/usr/bin/env bash
set -e
bash $P/scripts/install-runner.sh --remove || true
rm -rf $P $D; cp -a $B/backend $P; cp -a $B/desktop $D
[ -f $B/project-retour.py ] && cp -a $B/project-retour.py ~/.hermes/scripts/project-retour.py
systemctl --user restart hermes-desktop-backend hermes-remote-access
echo "Revenu à la version d'avant (runner retiré)."
RB
chmod +x ~/revenir-avant-preview.sh
echo "Retour arrière : bash ~/revenir-avant-preview.sh"
echo "--- Runner ---"
bash $P/scripts/install-runner.sh
bash $P/scripts/install-runner.sh --check
