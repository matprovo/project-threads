#!/usr/bin/env bash
# Installation + activation du plugin hermes-projects en UN geste, sur la machine qui fait tourner Hermes.
#
#   1. scripts/update.sh : valide les assets requis (dont pt_integration.py), puis sauvegarde
#      l'installé et pose les fichiers. Un asset manquant interrompt ici avant tout redémarrage.
#   2. settings.json ($HERMES_PROJECTS_HOME ou ~/hermes-projects) : copié avant, vérifié après,
#      restauré s'il a bougé. Les données des projets ne sont jamais touchées.
#   3. Redémarre UNIQUEMENT hermes-desktop-backend.service et hermes-remote-access.service,
#      après confirmation (o/N). Jamais hermes-gateway.service, jamais vLLM : la liste est figée ici.
#   4. Vérifie que GET /status renvoie la nouvelle version.
#
# Usage : scripts/install-and-restart.sh [--yes]     (--yes = pas de question, pour un usage scripté)
# Variables : celles de update.sh (HERMES_STATUS_URL, HERMES_AUTH, PLUGIN_DIR, GH_TOKEN…), plus
#   HERMES_PROJECTS_HOME   dossier de données (défaut ~/hermes-projects)
#   STATUS_TIMEOUT         secondes d'attente de /status après redémarrage (défaut 60)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
UPDATE_SH="${UPDATE_SH:-$HERE/update.sh}"          # surchargeable pour les tests
SYSTEMCTL="${SYSTEMCTL:-systemctl}"                # idem
PLUGIN_DIR="${PLUGIN_DIR:-$HOME/.hermes/plugins/hermes-projects}"
STATUS_URL="${HERMES_STATUS_URL:-http://127.0.0.1:9122/api/plugins/hermes-projects/status}"
DATA_DIR="${HERMES_PROJECTS_HOME:-$HOME/hermes-projects}"
STATUS_TIMEOUT="${STATUS_TIMEOUT:-60}"
# Liste FIGÉE (aucune variable ne l'étend) : jamais le gateway partagé, jamais vLLM.
SERVICES=(hermes-desktop-backend.service hermes-remote-access.service)
ASSUME_YES=0
[ "${1:-}" = "--yes" ] && ASSUME_YES=1

say() { printf '\n== %s\n' "$*"; }
yaml_version() { [ -f "$1" ] && sed -n 's/^version:[[:space:]]*//p' "$1" | tr -d '"'"'"' ' | head -1 || true; }
auth_args=(); [ -n "${HERMES_AUTH:-}" ] && auth_args=(-H "Authorization: ${HERMES_AUTH}")
# Affiche la version servie par /status, ou "HTTP <code>" si l'appel échoue.
status_version() {
  local body code
  body="$(curl -sS -m 5 "${auth_args[@]}" -w '\n%{http_code}' "$STATUS_URL" 2>/dev/null || printf '\n000')"
  code="${body##*$'\n'}"; body="${body%$'\n'*}"
  if [ "$code" = "200" ]; then
    printf '%s' "$body" | sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -1
  else
    printf 'HTTP %s' "$code"
  fi
}

# --- 1. settings.json : photo avant ------------------------------------------------------------
SETTINGS="$DATA_DIR/settings.json"
SETTINGS_COPY=""
if [ -f "$SETTINGS" ]; then
  SETTINGS_COPY="$(mktemp)"; cp -p "$SETTINGS" "$SETTINGS_COPY"
  echo "settings.json gardé : $SETTINGS"
fi
trap '[ -n "$SETTINGS_COPY" ] && rm -f "$SETTINGS_COPY"' EXIT

# --- 2. mise à jour des fichiers (sauvegarde incluse) -------------------------------------------
say "Mise à jour des fichiers (update.sh)"
"$UPDATE_SH"

if [ -n "$SETTINGS_COPY" ] && ! cmp -s "$SETTINGS_COPY" "$SETTINGS" 2>/dev/null; then
  cp -p "$SETTINGS_COPY" "$SETTINGS"
  echo "settings.json avait changé pendant la mise à jour : restauré."
fi

target="$(yaml_version "$PLUGIN_DIR/plugin.yaml")"
[ -n "$target" ] || { echo "Version installée introuvable dans $PLUGIN_DIR/plugin.yaml." >&2; exit 1; }
served="$(status_version)"
echo "Sur disque : $target   —   servie par /status : $served"
if [ "$served" = "$target" ]; then
  echo "Déjà active : aucun redémarrage nécessaire."
  exit 0
fi

# --- 3. redémarrage limité, avec confirmation ---------------------------------------------------
# Unités utilisateur (systemctl --user) seulement. Ce script ne prend jamais de droits : pour des
# unités système, il donne la commande à lancer soi-même et s'arrête.
if ! "$SYSTEMCTL" --user cat "${SERVICES[0]}" >/dev/null 2>&1; then
  echo "Fichiers posés. ${SERVICES[0]} n'est pas une unité utilisateur : redémarre toi-même ces services"
  echo "(ex. : systemctl restart ${SERVICES[*]}), puis rouvre le Desktop."
  exit 3
fi
say "Activation de la version $target"
echo "Je vais redémarrer UNIQUEMENT : ${SERVICES[*]}"
echo "Effet : le Desktop et l'accès distant se reconnectent (quelques secondes)."
echo "NON touchés : hermes-gateway.service (bots, sessions en cours), vLLM."
if [ "$ASSUME_YES" != 1 ]; then
  read -r -p "Redémarrer ces 2 services maintenant ? [o/N] " answer || answer=""
  case "$answer" in
    o|O|oui|Oui|y|Y|yes) ;;
    *) echo "Annulé : fichiers posés, rien redémarré. Relance ce script quand tu veux activer."; exit 0 ;;
  esac
fi
for svc in "${SERVICES[@]}"; do
  echo "Redémarrage $svc…"
  "$SYSTEMCTL" --user restart "$svc"
done

# --- 4. vérification /status --------------------------------------------------------------------
say "Vérification /status"
deadline=$(( $(date +%s) + STATUS_TIMEOUT ))
while :; do
  served="$(status_version)"
  [ "$served" = "$target" ] && { echo "OK : /status sert la version $target."; exit 0; }
  [ "$(date +%s)" -ge "$deadline" ] && break
  sleep 2
done
if [ "$served" = "HTTP 401" ] || [ "$served" = "HTTP 403" ]; then
  echo "/status est protégé ($served) : fichiers $target posés et services redémarrés, mais version non lue." >&2
  echo "Relance avec HERMES_AUTH='Bearer <jeton de session>' pour la vérifier, ou regarde le panneau Projects." >&2
  exit 2
fi
echo "ÉCHEC : /status renvoie « $served », attendu $target." >&2
echo "Retour arrière : sauvegardes dans ~/.hermes/plugin-backups (voir la sortie de update.sh)." >&2
exit 1
