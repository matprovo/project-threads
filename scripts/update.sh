#!/usr/bin/env bash
# Mise à jour du plugin Project Threads (id interne hermes-projects).
#
# Compare la version INSTALLÉE (rapportée par /status du dashboard) à la dernière Release GitHub.
# Si une version plus récente existe : sauvegarde l'installé, télécharge les livrables de la Release
# et les met en place sur disque. Il NE redémarre RIEN et ne touche PAS au gateway : la publication
# du JS Desktop et le rechargement du backend du plugin restent une action manuelle que tu confirmes
# (voir docs/INSTALL.md). « --check » n'écrit rien, il affiche juste l'écart.
#
# Dépôt public : aucune clé GitHub n'est nécessaire (API anonyme). Si `gh` est connecté, ou si
# GH_TOKEN/GITHUB_TOKEN est défini, il est utilisé (limites d'API plus hautes, fork privé).
#
# Autres variables (optionnelles) :
#   HERMES_STATUS_URL    défaut http://127.0.0.1:9122/api/plugins/hermes-projects/status
#   HERMES_AUTH          en-tête Authorization pour le dashboard si /status est derrière l'auth
#   REPO                 défaut matprovo/project-threads
#   PLUGIN_DIR           défaut ~/.hermes/plugins/hermes-projects
#   DESKTOP_PLUGIN_DIR   défaut ~/.hermes/desktop-plugins/hermes-projects
#
# Usage : scripts/update.sh [--check]
set -euo pipefail

REPO="${REPO:-matprovo/project-threads}"
PLUGIN_DIR="${PLUGIN_DIR:-$HOME/.hermes/plugins/hermes-projects}"
DESKTOP_PLUGIN_DIR="${DESKTOP_PLUGIN_DIR:-$HOME/.hermes/desktop-plugins/hermes-projects}"
STATUS_URL="${HERMES_STATUS_URL:-http://127.0.0.1:9122/api/plugins/hermes-projects/status}"
# Importé sans condition par le backend et project-retour : requis même en mode off.
# Une ancienne Release sans ce module est refusée avant la sauvegarde et toute copie.
ASSETS="plugin_api.py plugin.js manifest.json plugin.yaml pt_integration.py"
OPTIONAL_ASSETS="project-inbox.py project-retour.py pt_mandates.py pt_harness.py pt_claude_account.py pt_harness_claude.py pt_harness_codex.py pt_harness_antigravity.py pt_runner_client.py pt_threads.py pt_worktree.py install-runner.sh pt-runner.tar.gz SKILL.md"   # absents des Releases antérieures à 0.6.11 / 0.6.22
CHECK_ONLY=0
[ "${1:-}" = "--check" ] && CHECK_ONLY=1

# --- authentification GitHub (optionnelle : dépôt public) ----------------------------------------
HAVE_GH=0
if command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then HAVE_GH=1; fi
TOKEN="${GH_TOKEN:-${GITHUB_TOKEN:-}}"
if [ -z "$TOKEN" ] && [ "$HAVE_GH" = 1 ]; then TOKEN="$(gh auth token 2>/dev/null || true)"; fi
gh_auth=(); [ -n "$TOKEN" ] && gh_auth=(-H "Authorization: Bearer $TOKEN")
api() { curl -fsSL ${gh_auth[@]+"${gh_auth[@]}"} -H "Accept: application/vnd.github+json" "$@"; }

semver() { printf '%s' "${1#v}" | sed 's/[^0-9.].*$//'; }

# --- version installée : /status, sinon plugin.yaml du dossier installé ---------------------------
auth_args=(); [ -n "${HERMES_AUTH:-}" ] && auth_args=(-H "Authorization: ${HERMES_AUTH}")
installed="$(curl -fsS "${auth_args[@]}" "$STATUS_URL" 2>/dev/null \
  | sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -1 || true)"
if [ -z "$installed" ] && [ -f "$PLUGIN_DIR/plugin.yaml" ]; then
  installed="$(sed -n 's/^version:[[:space:]]*//p' "$PLUGIN_DIR/plugin.yaml" | tr -d '"'"'"' ' | head -1)"
fi
installed="$(semver "${installed:-0.0.0}")"

# --- dernière Release -----------------------------------------------------------------------------
rel_json=""
if [ "$HAVE_GH" = 1 ]; then
  latest_tag="$(gh release view -R "$REPO" --json tagName -q .tagName 2>/dev/null || true)"
else
  rel_json="$(api "https://api.github.com/repos/$REPO/releases/latest" || true)"
  [ -n "$rel_json" ] || { echo "Impossible de lire la dernière Release de $REPO (réseau ? limite d'API anonyme ? Release en brouillon/prerelease ?)." >&2; exit 1; }
  latest_tag="$(printf '%s' "$rel_json" | python3 -c 'import sys,json;print(json.load(sys.stdin).get("tag_name",""))' 2>/dev/null || true)"
fi
[ -n "$latest_tag" ] || { echo "Aucune Release publiée trouvée pour $REPO." >&2; exit 1; }
latest="$(semver "$latest_tag")"

echo "Installée : $installed   —   Dernière Release : $latest ($latest_tag)"
highest="$(printf '%s\n%s\n' "$installed" "$latest" | sort -V | tail -1)"
if [ "$installed" = "$latest" ]; then echo "À jour."; exit 0; fi
if [ "$highest" = "$installed" ]; then echo "L'installé est plus récent que la dernière Release — rien à faire."; exit 0; fi

echo "Mise à jour disponible : $installed → $latest"
if [ "$CHECK_ONLY" = 1 ]; then echo "(--check : aucune écriture.)"; exit 0; fi

# --- téléchargement des livrables ----------------------------------------------------------------
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
if [ "$HAVE_GH" = 1 ]; then
  # shellcheck disable=SC2086
  gh release download "$latest_tag" -R "$REPO" -D "$tmp" $(printf -- '-p %s ' $ASSETS) --clobber
  # shellcheck disable=SC2086
  for name in $OPTIONAL_ASSETS; do gh release download "$latest_tag" -R "$REPO" -D "$tmp" -p "$name" --clobber 2>/dev/null || true; done
else
  for name in $ASSETS; do
    id="$(printf '%s' "$rel_json" | python3 -c 'import sys,json;n=sys.argv[1];print(next((str(a["id"]) for a in json.load(sys.stdin).get("assets",[]) if a["name"]==n),""))' "$name")"
    [ -n "$id" ] || { echo "Asset manquant dans la Release : $name" >&2; exit 1; }
    echo "Téléchargement $name…"
    curl -fsSL ${gh_auth[@]+"${gh_auth[@]}"} -H "Accept: application/octet-stream" \
      -o "$tmp/$name" "https://api.github.com/repos/$REPO/releases/assets/$id"
  done
  for name in $OPTIONAL_ASSETS; do
    id="$(printf '%s' "$rel_json" | python3 -c 'import sys,json;n=sys.argv[1];print(next((str(a["id"]) for a in json.load(sys.stdin).get("assets",[]) if a["name"]==n),""))' "$name")"
    [ -n "$id" ] && curl -fsSL ${gh_auth[@]+"${gh_auth[@]}"} -H "Accept: application/octet-stream" \
      -o "$tmp/$name" "https://api.github.com/repos/$REPO/releases/assets/$id" || true
  done
fi
for name in $ASSETS; do test -s "$tmp/$name" || { echo "Téléchargement incomplet : $name" >&2; exit 1; }; done

# Les anciennes versions ne contiennent pas le contrôle du compte. Si le moteur en dépend,
# interrompre une mise à jour incomplète avant toute écriture dans les dossiers du plugin.
if [ -f "$tmp/pt_harness.py" ] && grep -Fq 'pt_claude_account.py' "$tmp/pt_harness.py" && [ ! -s "$tmp/pt_claude_account.py" ]; then
  echo "Le module pt_claude_account.py manque au téléchargement. Installation inchangée." >&2
  exit 1
fi

# --- mise en place avec sauvegarde ----------------------------------------------------------------
stamp="$(date +%Y%m%d-%H%M%S)"
# Sauvegarder HORS des dossiers scannés : une copie *.bak dans ~/.hermes/plugins (ou desktop-plugins)
# porte le même `name:` dans plugin.yaml et serait découverte comme un plugin fantôme (doublon
# « self-cloned / unknown » dans `hermes plugins check-updates`). On range les sauvegardes à côté.
BACKUP_DIR="${HERMES_PLUGIN_BACKUP_DIR:-$HOME/.hermes/plugin-backups}"
mkdir -p "$BACKUP_DIR"
[ -d "$PLUGIN_DIR" ] && cp -a "$PLUGIN_DIR" "$BACKUP_DIR/backend.$stamp" && echo "Sauvegarde backend : $BACKUP_DIR/backend.$stamp"
[ -d "$DESKTOP_PLUGIN_DIR" ] && cp -a "$DESKTOP_PLUGIN_DIR" "$BACKUP_DIR/desktop.$stamp" && echo "Sauvegarde Desktop : $BACKUP_DIR/desktop.$stamp"
mkdir -p "$PLUGIN_DIR/dashboard" "$PLUGIN_DIR/desktop" "$DESKTOP_PLUGIN_DIR"
# Le backend (moitié agent) est chargé depuis dashboard/ — PAS depuis la racine (cf. plugins_cmd_inspect
# du cœur : « a manifest-only package with a dashboard/plugin_api.py backend »). plugin.yaml reste à la
# racine : c'est la source de vérité de version, lue par _plugin_version() qui remonte depuis dashboard/.
cp "$tmp/plugin_api.py" "$PLUGIN_DIR/dashboard/plugin_api.py"
cp "$tmp/manifest.json" "$PLUGIN_DIR/dashboard/manifest.json"
cp "$tmp/plugin.yaml"  "$PLUGIN_DIR/plugin.yaml"
mkdir -p "$PLUGIN_DIR/scripts"
cp "$tmp/pt_integration.py" "$PLUGIN_DIR/scripts/pt_integration.py"
# Outil des bots (boîte d'entrée) : posé s'il fait partie de la Release.
if [ -f "$tmp/pt_mandates.py" ]; then mkdir -p "$PLUGIN_DIR/scripts"; cp "$tmp/pt_mandates.py" "$PLUGIN_DIR/scripts/pt_mandates.py"; fi   # module commun (0.8) : backend + scripts
if [ -f "$tmp/pt_harness.py" ]; then mkdir -p "$PLUGIN_DIR/scripts"; cp "$tmp/pt_harness.py" "$PLUGIN_DIR/scripts/pt_harness.py"; fi   # contrat des moteurs (0.8.1)
if [ -f "$tmp/pt_harness_claude.py" ]; then mkdir -p "$PLUGIN_DIR/scripts"; cp "$tmp/pt_harness_claude.py" "$PLUGIN_DIR/scripts/pt_harness_claude.py"; fi   # moteur Claude Code (0.8.2)
if [ -f "$tmp/pt_harness_codex.py" ]; then mkdir -p "$PLUGIN_DIR/scripts"; cp "$tmp/pt_harness_codex.py" "$PLUGIN_DIR/scripts/pt_harness_codex.py"; fi   # moteur Codex CLI (0.8.4)
if [ -f "$tmp/pt_harness_antigravity.py" ]; then mkdir -p "$PLUGIN_DIR/scripts"; cp "$tmp/pt_harness_antigravity.py" "$PLUGIN_DIR/scripts/pt_harness_antigravity.py"; fi   # moteur Antigravity CLI (0.8.4)
for f in pt_claude_account.py pt_runner_client.py pt_threads.py pt_worktree.py install-runner.sh; do   # fils en direct (0.10.0)
  if [ -f "$tmp/$f" ]; then mkdir -p "$PLUGIN_DIR/scripts"; cp "$tmp/$f" "$PLUGIN_DIR/scripts/$f"; fi; done
[ -f "$PLUGIN_DIR/scripts/install-runner.sh" ] && chmod 755 "$PLUGIN_DIR/scripts/install-runner.sh"
# Sources du runner (sans node_modules) ; ses dépendances épinglées s'installent par install-runner.sh.
if [ -f "$tmp/pt-runner.tar.gz" ]; then tar -xzf "$tmp/pt-runner.tar.gz" -C "$PLUGIN_DIR"; RUNNER_UPDATED=1; fi
if [ -f "$tmp/SKILL.md" ]; then mkdir -p "$PLUGIN_DIR/skills/project-threads-mandate"; cp "$tmp/SKILL.md" "$PLUGIN_DIR/skills/project-threads-mandate/SKILL.md"; fi   # compétence des bots (0.9.0)
if [ -f "$tmp/project-inbox.py" ]; then mkdir -p "$PLUGIN_DIR/scripts"; cp "$tmp/project-inbox.py" "$PLUGIN_DIR/scripts/project-inbox.py"; chmod 755 "$PLUGIN_DIR/scripts/project-inbox.py"; fi
# Retour des fils Desktop fermé : posé avec le plugin ; si la tâche planifiée l'utilise déjà
# (~/.hermes/scripts/project-retour.py existe), la copie y est rafraîchie. La tâche elle-même n'est
# JAMAIS créée ici (réglage permanent : cf. docs/RETOUR-FILS.md).
if [ -f "$tmp/project-retour.py" ]; then mkdir -p "$PLUGIN_DIR/scripts"; cp "$tmp/project-retour.py" "$PLUGIN_DIR/scripts/project-retour.py"; chmod 755 "$PLUGIN_DIR/scripts/project-retour.py"
  if [ -f "$HOME/.hermes/scripts/project-retour.py" ]; then cp "$tmp/project-retour.py" "$HOME/.hermes/scripts/project-retour.py"; fi; fi
# JS Desktop : écrire la SOURCE (moitié desktop/ de l'agent), que le reconcile natif republie vers
# desktop-plugins ; sinon une source périmée écraserait la copie posée au prochain lancement de Desktop.
# Et poser aussi la copie app-level pour que ce soit actif immédiatement.
cp "$tmp/plugin.js"    "$PLUGIN_DIR/desktop/plugin.js"
cp "$tmp/plugin.js"    "$DESKTOP_PLUGIN_DIR/plugin.js"
# Nettoyer les copies racine qu'une ancienne version buguée de ce script posait (jamais chargées).
rm -f "$PLUGIN_DIR/plugin_api.py" "$PLUGIN_DIR/manifest.json"

cat <<EOF

Fichiers mis en place sur disque (backend + JS Desktop), version $latest.
Ce script ne redémarre rien. Pour ACTIVER la nouvelle version, sans toucher au gateway partagé :
  1. Publie le JS Desktop via le mécanisme natif de Hermes (cf. docs/INSTALL.md).
  2. Recharge le backend du plugin (hermes dashboard) dans une fenêtre autorisée.
  3. Vérifie : GET $STATUS_URL doit renvoyer "version":"$latest" (ajoute l'en-tête de session
     si /status est protégé — 401 sinon ; depuis Desktop, le panneau Projects l'appelle déjà).
${RUNNER_UPDATED:+Runner (fils en direct) : pour l'installer ou l'activer, une fois :
  bash $PLUGIN_DIR/scripts/install-runner.sh
  (service utilisateur, socket Unix seulement ; le relancer interrompt les tours en cours.)
}Retour arrière : restaure depuis $BACKUP_DIR/backend.$stamp et $BACKUP_DIR/desktop.$stamp.
EOF
