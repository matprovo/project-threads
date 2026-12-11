# Versionnage, Release et mise à jour

## Source de vérité unique
La version du plugin vit dans **`plugin.yaml`** (`version:`). Elle est :
- lue par le backend (`dashboard/plugin_api.py`, `_plugin_version()`) et exposée par **`GET /status`** (`"version"`), et utilisée comme `version` de seed des nouveaux `project.json` ;
- relayée au frontend par `/status` (`state.backend.version`) ; la constante `VERSION` de `desktop/plugin.js` n'est qu'un **repli**.

Il n'y a donc plus qu'un seul endroit à bumper.

## En un geste (recommandé)
1. Dans la PR, bumper `version:` de `plugin.yaml` ; au merge sur `preview/claude-projects-0.1`, `release.yml` crée seul le tag `vX.Y.Z` et publie la Release (rien à tagger à la main).
2. Sur la machine Hermes, une seule commande : `scripts/install-and-restart.sh` (update.sh avec sauvegarde, `settings.json` gardé).
3. Il demande `[o/N]` puis redémarre **uniquement** `hermes-desktop-backend.service` et `hermes-remote-access.service` (jamais `hermes-gateway.service`, jamais vLLM).
4. Il vérifie que `GET /status` sert la nouvelle version (`HERMES_AUTH='Bearer …'` si `/status` répond 401).
5. Bouton **Update** natif de Hermes : à faire une fois, `hermes plugins trust-update-url hermes-projects` (le cœur tire alors la Release ; l'étape 2 reste le moyen d'activer).

Le tag manuel (`git tag vX.Y.Z && git push origin vX.Y.Z`) marche toujours ; s'il diverge de `plugin.yaml`, le job échoue et rien n'est publié.

## Mettre à jour une installation
`scripts/update.sh` compare la version installée (via `/status`, repli `plugin.yaml` du dossier installé) à la dernière Release GitHub.

> **Dépôt public** : aucune clé GitHub n'est nécessaire. Si `gh` est connecté ou si `GH_TOKEN` est défini, le script l'utilise quand même (limite d'API plus haute, ou fork privé).
- `scripts/update.sh --check` : affiche l'écart, n'écrit rien.
- `scripts/update.sh` : sauvegarde l'installé, télécharge les livrables de la Release et les met en place (`~/.hermes/plugins/hermes-projects` + `~/.hermes/desktop-plugins/hermes-projects`).

Le script **ne redémarre rien** et ne touche pas au gateway. Pour activer la version posée sur disque, suivre `docs/INSTALL.md` : publier le JS Desktop via le mécanisme natif Hermes puis recharger le backend du plugin dans une fenêtre autorisée. Retour arrière : les dossiers `*.bak.<horodatage>`.

Variables : `HERMES_STATUS_URL`, `HERMES_AUTH` (si `/status` est derrière l'auth), `REPO`, `PLUGIN_DIR`, `DESKTOP_PLUGIN_DIR`.

## Canal natif Hermes (bouton « Update » de la section Plugins)
Confirmé dans le cœur (`~/.hermes/hermes-agent/hermes_cli`, cf. `docs/hermes-core-channels.md`) : Hermes a un
gestionnaire de plugins natif — `hermes plugins check-updates` / `update`, auto-update 24 h via
`plugins.auto_apply` (ON) — qui lit un **`update_url` par plugin**, confirmé par **`trust-update-url`**.

Le plugin déclare donc le canal dans `plugin.yaml` (et le miroir `dashboard/manifest.json`, relayé par `/status`) :

```yaml
update_url: https://api.github.com/repos/matprovo/project-threads/releases/latest
update_channel: github-release   # on tire la Release taguée vX.Y.Z, pas le tip de branche
```

Pour qu'une install consomme ce canal (à faire une seule fois, côté Hermes, sans toucher au gateway) :

1. Côté dépôt (cloud) : merger le travail, puis publier la Release — bump `plugin.yaml` déjà fait, il reste
   le tag : `git tag vX.Y.Z && git push origin vX.Y.Z` (le workflow publie la Release et ses livrables).
2. Côté install, une fois : `hermes plugins trust-update-url hermes-projects` — approuve l'URL (sinon le
   cœur refuse de tirer d'une source non confiée).
3. Ensuite le bouton **Update** de la section Plugins (et l'auto-update 24 h) détecte la nouvelle Release et
   la pose. Reste à **activer** la version posée (publier le JS Desktop + recharger le backend du plugin,
   cf. `docs/INSTALL.md`) — jamais le gateway partagé.

`scripts/update.sh` reste le filet pour les installs non adoptées en provenance `git`/non confiées : même
Release, pose les mêmes fichiers.
