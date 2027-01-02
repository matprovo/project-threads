# Moteurs d'exécution (harnesses) — contrat commun

Project Threads garde **un seul moteur de coordination** (coordinateur, fils, mandats, retours) et
branche des **moteurs d'exécution** interchangeables derrière un contrat unique :
`scripts/pt_harness.py` (stdlib, contrat n° 1).

- **Hermes Native** est l'adaptateur de référence et le **défaut**, pour toute installation existante.
  Ses fils continuent de passer par la voie native (Desktop : `session.create` / `prompt.submit` ;
  superviseur : `hermes chat`). Le contrat le décrit, il ne le reroute jamais.
- Un moteur externe = un module `scripts/pt_harness_<nom>.py` qui appelle `register()`.
  La coordination ne change pas.

## Ce que chaque adaptateur fournit

| Méthode | Rôle |
|---|---|
| `detect()` | binaire + version, sans installation implicite |
| `auth_status()` | commande officielle d'état de connexion du fournisseur → `ok`, `missing`, `expired`, `blocked`, `unknown` + nom de la méthode. **Aucun secret lu, copié ni écrit par le plugin.** |
| `probe()` | manifeste de capacités **sondées** (version, `--help`) ; ce qui n'est pas prouvé vaut `false` / `none` / `unknown` et l'UI n'offre pas l'action |
| `env()` | environnement de l'enfant = liste blanche (`PATH`, `HOME`, langue, proxy…), jamais l'environnement Hermes |
| `command()` | argv d'un tour (niveau « run » : un processus par tour) ; la consigne passe sur stdin depuis un fichier 0600 |
| `normalize()` | une ligne JSON du moteur → événements normalisés |
| `final_state()` | état final d'après les événements du moteur, jamais deviné |

Le cœur fournit `start()`, `poll()`, `cancel()`, `result_text()` :

- le run (`projects/<id>/runs/<rid>.json`) est écrit **avant** le lancement (`starting`) ; un processus
  disparu sans trace devient `unknown` et **n'est jamais relancé** ;
- événements dans `runs/<rid>.events.jsonl` (plafonnés, secrets expurgés) ;
- états : `queued starting running waiting_approval waiting_input completed failed canceled interrupted
  blocked_auth blocked_quota harness_unavailable unknown` ;
- une limite d'usage met le run en `blocked_quota` ; rien n'est relancé automatiquement.

## Résolution (0.9.0 : UN moteur par projet)

1. **Moteur du projet** = `project.json` → `defaults.harness` ; absent = Hermes Native (cas de tous les
   projets existants). Il se règle dans les réglages du projet. Pas de choix par fil, par message ni par
   agent : un champ `"harness"` dans un bloc `hermes-delegate` est ignoré, `agent_prefs` et
   `agents.<profil>.harness` ne sont plus lus (gardés pour un retour arrière).
2. Ce moteur doit être activé dans l'installation (`harnesses.enabled`), détecté, connecté et capable
   d'appliquer les exigences de sécurité du projet. Sinon : **aucun repli** ; le fil attend la personne
   (`ask`) ou échoue (`fail`). L'ancienne valeur `next` est traitée comme `ask`.
3. Niveau de permission = **minimum** des plafonds global, projet, agent et de la demande
   (`read-only` < `workspace-write` < `full`). Un moteur peut avoir son propre plafond
   (`harnesses.engines.<id>.permission`, Réglages ▸ Moteurs) qui remplace le plafond global pour lui
   seul ; le projet et l'agent s'appliquent toujours. Le niveau est recalculé à **chaque tour** : une
   suite dans un fil existant prend le réglage du moment, pas celui de la création du fil.
   Ce que « Complet » (`full`) veut dire, par moteur, sans aucun clic humain :
   - **Claude Code** (runner ACP) : le mode reste `default`, mais le broker approuve d'office chaque
     demande ordinaire (édition, commande locale, installation) ; push, SSH, SQL, déploiements,
     redémarrages et releases (`gate`) restent à la personne, la fusion reste refusée (`never`).
   - **Codex** : `--sandbox danger-full-access` (réseau ouvert), offert **seulement** si
     `harnesses.engines.codex.permission = full` ; un plafond global seul ne l'ouvre pas. Jamais le
     contournement d'approbation. Un projet « sans réseau » refuse alors Codex.
   - **Antigravity** : `agy --mode auto` sans bac à sable.
4. Le moteur est **figé** à la création du fil. Changer le moteur du projet ne vaut que pour les
   nouveaux fils ; un fil ouvert garde son moteur et sa session.
5. `harnesses.default` (installation) ne sert qu'à initialiser un **nouveau** projet.

### Modèle et niveau de raisonnement (par projet)

`defaults.harness_options.<moteur> = {"model": "...", "effort": "..."}`, appliqué aux nouveaux fils
(`--model`, puis `--effort` pour Claude Code, `--config model_reasoning_effort=` pour Codex ; pour
Antigravity le niveau fait partie de l'identifiant du modèle). Catalogue lu auprès du moteur :
`GET /harnesses/<moteur>/models` (`codex debug models`, `agy models`, choix de `--effort` dans
`claude --help` ; Claude Code ne fournit pas de catalogue. Le menu propose alors des versions de
Claude sans présumer de leur disponibilité sur le compte. Le défaut du CLI et la saisie libre
restent disponibles).
Les modèles Orchestrator d'Antigravity n'exposent pas de niveau de raisonnement côté CLI. Le modèle
Hermes du coordinateur n'est jamais modifié.

**Changer le modèle d'un fil Antigravity ouvert (0.10.14).** Vue du fil ▸ « Modèle de ce fil » écrit
`threads.<clé>.harness_model` ; le **prochain** tour lance `agy --model <nouveau> --conversation <même id>`
(même session, même historique, aucun nouveau fil). Vérifié sur le GX10 (agy 1.6.5, 30 déc.) : la
conversation garde son identifiant et se souvient du tour précédent. Offert seulement pour Antigravity
(voie un processus par tour) : la reprise avec un autre modèle n'est pas vérifiée pour Codex, et Claude
Code passe par le runner.

**Mode lecture seule (`--mode plan`).** agy 1.6.5 écrit son plan dans
`~/.gemini/antigravity-cli/brain/<conversation>/*.md` et répond seulement par un lien `file://` : l'adaptateur
recopie ces fichiers (dossier de CETTE conversation, pas de lien symbolique, plafonnés) dans le résultat,
pour que le coordinateur lise le plan.

**Consigne écrite directement dans un fil externe.** Rien n'est envoyé au coordinateur (inchangé), mais la
carte du fil montre maintenant le résultat de ce tour au lieu de celui du tour précédent.

## Réglages (`settings.json`, tous facultatifs)

```json
{
  "harnesses": {
    "enabled": ["hermes-native", "claude-code"],
    "default": "hermes-native",
    "on_unavailable": "ask",
    "permission": "workspace-write",
    "engines": {"claude-code": {"auth_mode": "subscription", "model": "sonnet", "max_turns": 40},
                "antigravity": {"permission": "full"}}
  },
  "agents": {"<profil>": {"harness": "claude-code", "harnesses": ["hermes-native", "claude-code"], "permission": "workspace-write"}}
}
```

`project.json` : `access.harnesses`, `defaults.harness`, `agent_prefs.<profil>.harness`,
`security.{permission, network, data, approvals, on_unavailable}`. Aucun nom d'agent n'est prévu par le plugin.

## Diagnostics

- `python3 scripts/pt_harness.py probe` : détecte, vérifie la connexion et écrit `harnesses.status.json`.
- Backend : `GET /api/plugins/hermes-projects/harnesses` (lecture du cache), `POST …/harnesses/probe`
  (sondage forcé, aucune tâche lancée).

## Délai entre la délégation et le résultat (0.9.5)

Mesuré sur le GX10 (0.9.4, projet de recette, 7 tours Claude Code le 14 déc.) : le moteur lui-même
répondait en **2 à 12 s**, mais un tour attendait jusqu'à ~3 min avant d'être lancé (passe cron) puis
~3 min de plus, déjà fini, avant d'être réglé et rapporté (passe cron suivante).

- **Lancement** : le Desktop demande une passe tout de suite (`POST …/supervisor/kick`, relancée à 6, 15
  et 40 s tant que le fil attend). Une passe déjà en cours ne fait plus perdre la demande : `--wait-lease`
  attend sa fin au lieu d'abandonner jusqu'au cron. Sans la route (backend pas rechargé), le fil le dit.
- **Fin du tour** : le wrapper (`pt_harness.py exec`) lance lui-même la passe du projet dès que le moteur
  sort (`on_exit`, jamais montré au Desktop) : réglage + rapport au coordinateur sans attendre le cron.
- **Pendant le tour** : la route du run lit les fichiers du wrapper (`.pid`, `.exit`) et montre « en
  cours » puis « terminé, envoi du résultat » au lieu de « démarrage » ; rien n'est réécrit.
- **Desktop** : relit `project.json` (seul) toutes les 3 s tant qu'un fil externe démarre ou tourne, et
  affiche le temps écoulé.
- **Détection des moteurs** (`--version`, `auth status`, `--help`, ~4-5 s mesurés) : refaite par la passe
  cron avant que le cache n'expire, donc plus sur le chemin d'une délégation. Mêmes garde-fous
  (abonnement, connexion), cache toujours ≤ 10 min.
- Le cron reste le filet de sécurité ; un seul passage à la fois (bail du superviseur).

## Claude Code CLI (`claude-code`)

> 0.10.0 : quand le runner est installé, les nouveaux fils Claude Code tournent **en direct** sur ACP (réponse en continu, approbations dans le fil, écriture directe, file d'attente, interruption, worktree par fil). Voir [LIVE-THREADS.md](LIVE-THREADS.md). Sans runner, le chemin ci-dessous (un processus `claude -p` par tour) reste celui utilisé.

Module `scripts/pt_harness_claude.py`. Niveau « run » : un processus `claude -p --output-format stream-json --verbose`
par tour, lancé par la tâche de fond (superviseur), jamais par le Desktop.

- **Abonnement, sans frais API** (`auth_mode: "subscription"`, défaut) : la connexion est celle de Claude Code
  sur la machine (`claude auth login`). Le plugin lit seulement `claude auth status`. Si la méthode
  annoncée est une clé API (`api_key`, `api_key_helper`, …), le moteur est **bloqué** (`not_subscription`) au
  lieu de facturer l'API. `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` et `CLAUDE_CODE_OAUTH_TOKEN` ne sont pas
  transmis au processus.
- **Garde-fou du dossier** : sans `--bare`, `claude -p` exécuterait les hooks de `.claude/settings.json` et les
  serveurs de `.mcp.json` du dossier sans dialogue de confiance. Or `--bare` ignore la connexion claude.ai.
  En mode abonnement, l'adaptateur charge donc seulement les réglages **utilisateur**
  (`--setting-sources user`) et seulement les serveurs MCP listés dans `engines.claude-code.mcp_servers`
  (`--strict-mcp-config --mcp-config …`). En mode `api`, il utilise `--bare`. Une version qui n'offre pas ces
  options n'est pas éligible (`run.headless: false`).
- **Permissions** : `read-only` → `plan`, `workspace-write` → `acceptEdits`, `full` → `auto` ; toujours
  `--permission-prompts none` (personne ne répond à un tour de fond : refus, visibles dans le résultat).
  Jamais `bypassPermissions`.
- **Session** : identifiant imposé à l'avance (`--session-id`), suite du même chantier = `--resume` de la
  même session. Changer de moteur ouvre un nouveau fil lié (`continues_from`).
- **Annulation** : bouton « Arrêter ce fil » → marqueur `runs/<rid>.cancel` → SIGINT par le superviseur
  (fin propre du tour).
- **Erreurs** : `authentication_failed` → `blocked_auth` ; limite d'usage / `rate_limit` → `blocked_quota`
  (pas de relance automatique) ; `error_max_turns` → `failed (max_turns)`.

### À vérifier sur une vraie machine avec abonnement

1. `claude auth status` après `claude auth login` (Claude Max) renvoie `authMethod: "claude.ai"`.
2. Un hook placé dans `.claude/settings.json` du dossier de travail ne s'exécute pas avec `--setting-sources user`.
3. Le message exact d'une limite d'usage Max dans le `result` (détection `blocked_quota`).
4. Un SIGINT pendant un outil long termine le tour proprement.

## Codex CLI (`codex`)

Module `scripts/pt_harness_codex.py`. Niveau « run » : un processus `codex exec --json --sandbox … -` par tour
(prompt sur l'entrée standard), lancé par la tâche de fond, jamais par le Desktop.

- **Abonnement ChatGPT, sans frais API** (`auth_mode: "subscription"`, défaut) : la connexion est celle de
  Codex sur la machine (`codex login`). Le plugin lit seulement `codex login status`. Une connexion par clé
  API est **bloquée** (`not_subscription`). `OPENAI_API_KEY` et `CODEX_API_KEY` ne sont pas transmis ;
  `CODEX_HOME` l'est (pour retrouver la connexion).
- **Garde-fou du dossier** : Codex ne charge la configuration d'un projet que pour un dossier déclaré de
  confiance par la personne ; l'adaptateur ne passe jamais d'option de confiance et ajoute
  `--skip-git-repo-check` seulement pour lancer hors dépôt Git.
- **Permissions** : `read-only` → `--sandbox read-only`, `workspace-write` → `--sandbox workspace-write`
  (réseau coupé par le bac à sable). Le niveau `full` n'est pas proposé : un plafond `full` fait tourner
  Codex en `workspace-write`. Jamais `danger-full-access` ni contournement des approbations.
- **Session** : l'identifiant de fil Codex vient de l'événement `thread.started` ; la suite du même chantier
  = `codex exec resume <id>`. Changer de moteur ouvre un nouveau fil lié (`continues_from`).
- **Annulation** : comme Claude Code (marqueur puis SIGINT).
- **Erreurs** : non connecté / 401 → `blocked_auth` ; limite d'usage → `blocked_quota` ; `turn.failed` → `failed`.

### À vérifier sur une vraie machine avec abonnement

1. Le format exact de `codex login status` (texte « Logged in using ChatGPT », code de sortie 1 si déconnecté).
2. `codex exec resume <id> -` lit bien le prompt sur l'entrée standard.
3. Le message exact d'une limite d'usage ChatGPT (détection `blocked_quota`).
4. Un SIGINT pendant `codex exec` termine le tour proprement et garde la session reprenable.

## Antigravity CLI (`antigravity`)

Module `scripts/pt_harness_antigravity.py`. Niveau « run » : un processus
`agy -p "" --input-format stream-json --output-format stream-json --mode … [--sandbox]` par tour. Le prompt
est envoyé sur l'entrée standard en **une** ligne stream-json, puis l'entrée est fermée (fin après ce tour) :
il n'apparaît jamais sur la ligne de commande.

- **Compte Google, sans frais API** (`auth_mode: "subscription"`, défaut) : la connexion est celle d'`agy`
  sur la machine (gardée par agy dans le trousseau du système). agy ne documente pas de commande de statut ;
  le plugin lit `agy usage --json` (demande une connexion, ne lance aucune tâche). Si les réglages d'agy
  choisissent un fournisseur facturé à l'API (`modelProvider: "gemini"`, plateforme Google Cloud), le moteur
  est **bloqué** (`not_subscription`). `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `AGY_ADC_AUTH`,
  `GOOGLE_APPLICATION_CREDENTIALS` ne sont pas transmis.
- **Permissions** : `read-only` → `--mode plan --sandbox`, `workspace-write` → `--mode accept-edits --sandbox`,
  `full` → `--mode auto`. Jamais `--dangerously-skip-permissions`. Sans `--sandbox`, seul `full` est proposé.
  Le réseau n'est pas restreint de façon prouvée : un projet « sans réseau » ne choisit jamais Antigravity.
- **Refus silencieux** : en mode sans interface, agy refuse ce qu'il ne peut pas demander mais finit en
  succès (code 0) avec une notice sur stderr. L'adaptateur compte ces notices (`denials` du run) pour qu'un
  tour « réussi » ne cache pas un travail non fait.
- **Session** : `conversation_id` lu dans le premier événement ; suite du même chantier = `--conversation <id>`.
  Les conversations de l'app/IDE Antigravity ne sont pas reprenables depuis le CLI.
- **Annulation** : marqueur puis SIGINT (`INTERRUPTED`, affiché comme annulé quand c'est la personne qui arrête).
- **Erreurs** : `authentication required` → `blocked_auth` ; quota → `blocked_quota` ; modèle inconnu →
  `failed (model_not_found)`.
- **Passer à Antigravity par défaut** : `harnesses.default: "antigravity"` dans les réglages (et l'ajouter à
  `enabled`). Projets, fils et historiques restent ; un chantier commencé avec un autre moteur continue dans un
  nouveau fil lié (`continues_from`).

### À vérifier sur une vraie machine avec abonnement

1. `agy -p ""` avec `--input-format stream-json` : la valeur de `-p` est bien ignorée et le prompt lu sur stdin.
2. `agy usage --json` sans connexion : message exact (`authentication required` attendu) ; version minimale 1.5.22.
3. `agy --version` (non documenté) ; sinon la détection passe par `agy --help`.
4. Le texte exact des notices de refus sur stderr et du message de quota épuisé.
5. SIGINT pendant un outil : statut `INTERRUPTED` et conversation reprenable.

## Worktrees multi-moteurs et parité des fils externes (0.10.15)

- **Worktrees Git pour tous les moteurs externes** : la création d'un worktree isolé
  (`<data>/worktrees/<projet>/<fil>`, branche `threads/<fil>-<slug>`) n'est plus réservée au
  runner ACP (`claude-code`). **Codex** et **Antigravity** (mode un processus par tour), ainsi que
  le premier tour d'un fil `direct_chat`, reçoivent chacun leur propre worktree lorsque le dossier
  du projet est un dépôt Git et que `security.worktrees` vaut `'on'` (défaut).
- **Nettoyage dans l'UI** :
  - `GET /projects/<projet>/worktrees` expose l'état Git (`exists`, `dirty`, `dirty_files`,
    `commits_ahead`) et les dossiers orphelins.
  - `POST /projects/<projet>/threads/<clé>/worktree/remove` refuse `409 worktree.running` sur un
    fil actif, vérifie que le chemin reste sous `<data>/worktrees/`, supprime worktree et branche
    `threads/...`, retire `worktree` de `project.json` en gardant `cwd` intact et trace
    `worktree_removed`.
  - Section **Worktrees des fils** dans Réglages ▸ Environnement (toggle `security.worktrees`,
    badges d'état, suppression en deux clics) et bouton de suppression dans l'en-tête de
    `ExternalThreadView` et `LiveThreadView`.
- **Parité des fils externes / ACP** : `threadsOverview`, `threads_overview`, `threadsSnapshot`,
  `setPaused`, `runThreadActions` (`stop`), `threadMeta` et `project_sessions` incluent désormais
  les fils externes (sans `session_id` racine).

## Streaming multi-tours et boucle PR/CI GitHub (0.10.16)

- **Streaming en direct et historique multi-tours (`Codex`, `Antigravity`, mode `print`)** :
  - `pt_harness.live_events()` relit en lecture seule les lignes JSONL déjà écrites dans
    `runs/<rid>.out` avant même la passe `poll()`, sans muter `run.json` ni `.events.jsonl`.
  - `pt_threads.print_events_to_live()` et `pt_threads.thread_events()` convertissent les tours
    `print` (consigne utilisateur synthétisée depuis `run.user_text`, outils `in_progress`/`completed`,
    deltas dédupliqués par `step`, erreurs, refus) vers le schéma unifié `liveRows` avec
    `replace: true`.
  - `ExternalThreadView` affiche l'historique multi-tours et le flux en cours dans `ext-stream`
    lorsque le backend renvoie des événements, tout en gardant le repli `run-result`.
- **Diff worktree, statut PR/CI GitHub et actions explicites** :
  - `GET /projects/<projet>/threads/<clé>/worktree/diff` : commits locaux, `--numstat`, fichiers
    non suivis et diff unifié masqué (secrets expurgés, plafond 64 Ko).
  - `GET /projects/<projet>/threads/<clé>/pr` : état GitHub via `gh` (lecture seule : PR
    `DRAFT`/`OPEN`/`MERGED`/`CLOSED`, `reviewDecision`, `CheckRun` + `StatusContext`, `landing`).
  - `POST /projects/<projet>/threads/<clé>/pr` : action explicite qui pousse la branche
    (`git push -u origin <branch>`, jamais `--force`) et ouvre une PR (brouillon par défaut),
    puis enregistre la PR dans `deliverables` et `rec.pr`.
  - Barre `WorktreePrBar` montée dans `ExternalThreadView` et `LiveThreadView` : diff repliable,
    badges PR/CI/Landing, « Demander au fil de corriger » (en cas d'échec CI ou `CHANGES_REQUESTED`),
    et « Résoudre et supprimer le worktree » en deux clics après fusion.

## Adaptateurs ACP opt-in (Antigravity, Codex) et surveillance PR/CI (0.10.17)

- **Transport ACP optionnel pour Antigravity et Codex** (`print` reste le défaut) :
  - `harnesses.engines.antigravity.transport: "acp"` ou `harnesses.engines.codex.transport: "acp"`
    (configurable dans Réglages ▸ Moteurs, validé côté API `dashboard/plugin_api.py`).
  - `runner/pt-runner.mjs` résout les exécutables via `PATH` ou chemin absolu (`resolveExecutable`) :
    - **Antigravity** : `PT_AGY_BIN` ou `agy` avec `agy acp --process-per-session [--sandbox]`
      (jamais `--dangerously-skip-permissions`, mode `accept-edits` / `auto` / `plan` selon le plafond).
      `pt_harness_antigravity.probe()` détecte `transport.acp` via `agy --help`.
    - **Codex** : `PT_CODEX_ACP_BIN`, binaire local ou `codex-acp` (`@agentclientprotocol/codex-acp`),
      avec `NO_BROWSER=1`, `CODEX_PATH` et `INITIAL_AGENT_MODE=read-only` (modes `read-only`,
      `workspace-write`, `agent`, `agent-full-access`).
  - `runner/lib/acp.mjs` transmet `model` et `effort` en meilleur effort lors de `AcpSession.open()`
    (`session/set_config_option` ou `session/set_model` pour les agents hors Claude Code).
- **Surveillance PR/CI et auto-fix borné** (`security.pr_watch` : `'off'` | `'watch'` | `'autofix'`) :
  - Réglable dans Réglages ▸ Environnement ▸ **Worktrees des fils**.
  - En mode `watch`, `pr_watch_pass()` (`scripts/project-retour.py`) synchronise périodiquement
    (120 s) `rec.pr`, `deliverables` et `review` (`ready_review`, `awaiting_input`, `resolved` si fusionnée).
  - En mode `autofix`, un fil inactif sur projet non mis en pause reçoit une demande de correction
    en cas d'échec CI ou `CHANGES_REQUESTED`, dédupliquée par signature `(PR, HEAD, checks, review)` et
    plafonnée à 2 tentatives (`PR_AUTOFIX_MAX = 2`). **Aucune fusion automatique.**
  - `threadWork` et `threadMeta` exposent l'URL de `rec.pr` ainsi que les puces `landing` et `ci` en échec.

## Découverte complète des modèles moteurs et erreurs Codex lisibles (0.10.19)

- **Codex** (`scripts/pt_harness_codex.py`) :
  - `list_models()` fusionne en lecture seule le catalogue live du compte (`$CODEX_HOME/models_cache.json`,
    prioritaire, jamais `auth.json`) avec `codex debug models`, trié par `priority` et tolérant aux
    lignes d'avertissement précédant le JSON (`_extract_json`).
  - `_format_codex_error()` convertit les enveloppes JSON d'erreur en message lisible (et `final_state()`
    reconnaît les formes lisibles et JSON de `model_not_found` / `model_not_in_accessible_catalog`).
- **Antigravity** (`scripts/pt_harness_antigravity.py`) :
  - `parse_agy_models()` nettoie les séquences ANSI, accepte JSON, marqueurs actifs (`*`, `•`, `▸`, `>`, `✓`)
    et identifiants en majuscules, déduplique et expose `--effort` en option s'il figure dans `agy --help`.
- **Claude Code** : suggestions élargies dans `desktop/plugin.js` (`opus`, `sonnet`, `haiku`, `opusplan`,
  `fable`, `opus[1m]`, `sonnet[1m]`, et versions 5.5/5.6/5.2).
- **UI & cache** :
  - Sélecteur de modèle alimenté par le catalogue dans **Réglages ▸ Moteurs** (`EngineCardModel`) avec
    rafraîchissement et saisie libre.
  - `GET /harnesses/<id>/models` ne met plus en cache (10 min) les catalogues vides ou en erreur.
  - `print_events_to_live()` ne duplique plus un événement `error` en bulle assistant sur un tour en échec.
  - `externalModelEditable` permet aussi de corriger le modèle d'un fil externe non démarré / échoué sans session.
