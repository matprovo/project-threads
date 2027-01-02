# Versionnage, Release et mise à jour

## Une seule branche (depuis 0.7.13)
`main` porte à la fois le paquet, les tests (`tests/`), la doc (`docs/`) et les scripts de
maintenance. La branche `source` et les piles `*-source` sont de l'historique figé : on n'y
pousse plus rien. Chaque PR lance la suite complète (`.github/workflows/tests.yml`) :

```bash
# dépendances de test hors dépôt
mkdir -p /tmp/deps && (cd /tmp/deps && npm init -y >/dev/null && npm i jsdom react react-dom @testing-library/react)
python3 -m pip install fastapi httpx
export HERMES_DESKTOP_PACKAGE_JSON=/tmp/deps/package.json
node --test tests/ui.test.mjs                # kit natif
SDK_MOCK=min node --test tests/ui.test.mjs   # build sans kit
node --test tests/i18n.test.mjs
python3 -m unittest discover -s tests
```

## Source de vérité unique
La version du plugin vit dans **`plugin.yaml`** (`version:`). Elle est :
- lue par le backend (`dashboard/plugin_api.py`, `_plugin_version()`) et exposée par **`GET /status`** (`"version"`), et utilisée comme `version` de seed des nouveaux `project.json` ;
- relayée au frontend par `/status` (`state.backend.version`) ; la constante `VERSION` de `desktop/plugin.js` n'est qu'un **repli**.

Il n'y a donc plus qu'un seul endroit à bumper.

## En un geste (recommandé)
1. Dans la PR, bumper `version:` de `plugin.yaml` **et** la constante de repli `VERSION` de `desktop/plugin.js` (le workflow refuse si elles diffèrent) ; au merge sur `main`, `release.yml` crée seul le tag `vX.Y.Z` et publie la Release (rien à tagger à la main).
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

## Mises à jour automatiques natives

Installe Project Threads une fois depuis `https://github.com/matprovo/project-threads`,
sans `--ref`. Le gestionnaire Hermes suit alors la branche par défaut du dépôt (`main`).
Les installations par copie de fichiers et les installations épinglées à un SHA ne
suivent pas ce canal.

Dans Hermès, **Plugins → Auto-update** (ou `hermes plugins auto-update on`) active la
vérification du profil. Ce réglage s’applique aux plugins suivis de ce profil, pas à un
plugin isolé. Hermès peut encore demander une confirmation de sécurité pour un changement
qui en a besoin. Sur un dépôt privé, le compte qui exécute Hermès doit pouvoir lire le
dépôt, par exemple via sa connexion GitHub CLI existante. Aucun jeton n’est fourni par ce plugin.

Pour publier une version, mettre à jour `version` dans `plugin.yaml` et fusionner dans
`main`. Le workflow produit aussi une Release GitHub pour l’installation manuelle.
L’URL JSON de cette Release n’est pas un flux de mise à jour Hermes.

- **Vérification intégrée** : **Réglages ▸ Project Threads ▸ Diagnostics ▸ Vérifier**
  effectue une lecture seule (`GET /updates`) qui compare les versions Desktop, backend,
  runner et la dernière Release GitHub, sans jamais télécharger ni installer de code.
- **Bouton Update bloqué sur un ancien commit** : si l'installation venait d'une autre branche
  ou d'un commit de prévisualisation figé, `git pull --ff-only` répond déjà à jour sans avancer
  vers `main`. Réattache l'installation une fois à `main` (les données dans `~/hermes-projects`
  restent intactes) :
  ```sh
  hermes plugins install https://github.com/matprovo/project-threads --force
  bash ~/.hermes/plugins/hermes-projects/scripts/install-runner.sh
  hermes plugins check-updates
  systemctl --user restart hermes-desktop-backend hermes-remote-access
  ```
- **Backend distant (`unavailable (remote backend)`)** : un client Desktop connecté à un backend
  distant ne synchronise pas automatiquement sa copie locale de `plugin.js`. Mets à jour la
  moitié Desktop sur la machine cliente (ou ouvre la Webapp servie par l'hôte Hermes).

Ne désinstalle pas le plugin pour changer de dépôt : sauvegarde les données projet et
préserve les sessions. Après un changement de version, compare la version sur disque
et celle que présente réellement Desktop; voir [INSTALL.md](INSTALL.md).
