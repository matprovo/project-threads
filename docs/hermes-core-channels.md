# Cœur Hermes : canal de mise à jour, attache de dépôt, sélecteur de modèle

Inspection du cœur Hermes (`~/.hermes/hermes-agent/hermes_cli`) et d'une install
(`~/.hermes/plugins/hermes-projects`). Ce qui existe nativement, et ce qu'il reste à câbler.

## 1. Canal d'auto-update / registre de plugins natif — EXISTE

Hermes a déjà un gestionnaire de plugins complet (`hermes plugins …`) :

- **Classes de provenance** : `catalog` (catalogue curé), `git` (dépôt), `self-cloned` (clone local non adopté).
- **Mise à jour** : `hermes plugins update [nom]`, `check-updates` (lecture seule), et
  **auto-update** via `plugins.auto_apply` (actuellement **ON**, vérifié toutes les 24 h par le
  gateway, chargé dans les nouvelles sessions).
- **URL d'update + confiance** : `update_url` par plugin, confirmé par `trust-update-url`.
- **Adoption** : `hermes plugins adopt` pour tracer un clone local dans la provenance.
- Le marqueur `~/.hermes/desktop-plugins/hermes-projects/.hermes-package.json` enregistre déjà
  `repo: https://github.com/matprovo/project-threads.git`.

**État de l'install** : classe `git`, HEAD `66e94ad` (merge PR #1). J'ai déployé 0.4.0 par **copie
de fichiers** (le modèle Release+`update.sh` de la PR #3), donc les fichiers de travail sont
« sales » par rapport à `66e94ad`. `check-updates` affiche `Latest: -` → **aucune mise à jour
disponible** (la branche `cody/project-workspaces` n'est pas fusionnée dans `main`), donc
l'auto-update ne tire rien et **ne réécrase pas** le 0.4.0 posé. Mais la provenance git et le modèle
Release divergent.

**À câbler / décider** :
- Option A (natif git) : fusionner le travail dans `main`, puis l'install se met à jour par
  `hermes plugins update` (git). Simple, mais tire le tip de branche, pas une version taguée.
- Option B (Release, ce que construit la PR #3) : publier un tag `vX.Y.Z` → Release, déclarer un
  `update_url` pointant la Release, `trust-update-url`, et laisser `hermes plugins update` /
  auto-update consommer la Release. `update.sh` reste le filet pour les installs non-git.
  → **Recommandé** : c'est versionné.

  **✅ FAIT (0.4.2)** : l'Option B est câblée. `plugin.yaml` (et `dashboard/manifest.json`, relayé par
  `/status`) déclarent `update_url` (Release `latest`), `update_channel: github-release`,
  Le dépôt étant public, aucune authentification n'est requise. Une fois par install :
  `hermes plugins trust-update-url hermes-projects`. Détail dans `docs/RELEASE.md`.

## 2. Attache d'un dépôt à un projet + ciblage d'un fichier de travail — PARTIEL

Primitives présentes dans le cœur :
- **Worktrees git** : `hermes worktree` (new/list/prune), `_setup_worktree`, détection `repo_root`
  (`cli_commands_worktree.py`, `cli_commands_mixin.py`).
- **Lien projet↔dépôt** côté kanban : `kanban_db_project_link.py` (un projet pointe un `project_repo`).
- **Routage de tickets de fichiers** : `web_routers`/`web_server_file_tickets.py`.

Mais le modèle de projet du plugin Projects stocke un **contexte** (CONTEXT.md, dossier de fichiers),
**pas** un dépôt git attaché ni un fichier de travail ciblé façon Claude Code.

**À câbler** pour la parité : ajouter à `project.json` un chemin de dépôt (+ branche) et un fichier
de travail, et brancher dessus les primitives worktree du cœur (ouvrir/créer un worktree pour le
projet, cibler le fichier). Les briques existent ; c'est du câblage plugin, pas un manque du cœur.

## 3. Raffinement : sélecteur de modèle restreint au profil — DÉJÀ VRAI côté switch live

- Le **switch d'un fil en cours** passe par le **sélecteur natif Hermes** (`auth_model_picker.py`,
  `models_profile_cache.py` = vue par profil du catalogue) : il n'offre déjà que ce que le profil /
  le compte peut utiliser (tiers, modèles indisponibles grisés). Le raffinement est donc **déjà
  satisfait sur la voie live**.
- Le seul endroit non filtré est le champ **libre** des modèles par défaut du projet (réglages) :
  on y tape un slug. Pour le restreindre au bot choisi, exposer le catalogue par profil
  (`models_profile_cache`) via le RPC plugin et rendre une liste déroulante filtrée par bot.
  → **Proposition** (non bloquant pour le parcours principal).

## 4. Tâches planifiées = `hermes cron` — CÂBLÉ (0.6.4)

Primitive native (Hermes v0.23.6, lu dans le code du cœur) : `hermes cron`, tâches dans
`~/.hermes/cron/jobs.json`, exécutées par le ticker du **gateway** (tournent Desktop fermé).
Aucune API HTTP/RPC cron n'est offerte aux plugins : le backend du plugin (`CronBridge`,
`dashboard/plugin_api.py`) **lit** `jobs.json` et **modifie** uniquement via la CLI
(`create`/`pause`/`resume`/`remove`, argv sans shell, timeout 20 s). Il lit d'abord
`hermes cron create --help` et ne passe que les options annoncées (`--name`, `--deliver`,
`--workdir` si présente) ; sinon il refuse et l'UI affiche la raison.

- Étiquette : nom préfixé `[project:<id>] ` ; les autres tâches cron de l'utilisateur ne sont
  jamais listées ni modifiées (contrôle côté backend avant toute action).
- Livraison : `--deliver bot-chat:<bot coordinateur du projet>` (lu dans project.json, jamais
  envoyé par le client).
- **Limite** : pas de cible `session:<id>` dans hermes cron → le résultat arrive dans le **Bot Chat**
  du coordinateur, pas dans la conversation de projet. Affiché tel quel dans la vue.
- Coupe-circuit : `HERMES_PROJECTS_CRON=0`. CLI : `HERMES_CLI` (sinon `hermes` du PATH, sinon
  `~/.hermes/hermes-agent/venv/bin/hermes`) ; données : `HERMES_HOME` (sinon `~/.hermes`).
