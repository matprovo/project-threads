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

## Résolution (sécurité d'abord)

1. **Autorisés** = global (`harnesses.enabled`) ∩ projet (`access.harnesses`) ∩ agent (`agents.<profil>.harnesses`)
   ∩ moteurs détectés, connectés, et capables d'appliquer les exigences de sécurité du projet
   (`security.network: none`, `security.data: local-only`, `security.approvals: human`).
2. **Préféré** = fil (`"harness"` dans le bloc `hermes-delegate`) > agent dans le projet (`agent_prefs`) >
   agent global (`agents.<profil>.harness`) > projet (`defaults.harness`) > global (`harnesses.default`) > Hermes Native.
3. Choix explicite du fil hors autorisés : **refus motivé**, jamais remplacé. Préférence héritée
   indisponible : `on_unavailable` = `ask` (défaut : le fil attend la personne), `next` (niveau suivant,
   tracé), `fail`.
4. Niveau de permission = **minimum** des plafonds global, projet, agent et de la demande
   (`read-only` < `workspace-write` < `full`). Une préférence ne peut jamais l'élever.
5. Le moteur est **figé** à la création du fil. Changer de moteur ouvre un **nouveau fil** lié
   (`continues_from`) : chaque fournisseur garde ses propres sessions.

## Réglages (`settings.json`, tous facultatifs)

```json
{
  "harnesses": {
    "enabled": ["hermes-native", "claude-code"],
    "default": "hermes-native",
    "on_unavailable": "ask",
    "permission": "workspace-write",
    "engines": {"claude-code": {"auth_mode": "subscription", "model": "sonnet", "max_turns": 40}}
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

## Claude Code CLI (`claude-code`)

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
