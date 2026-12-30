# Retour des fils au coordinateur (0.6.21, Desktop fermé : 0.6.22)

Comme dans Claude Projects : quand un fil que le coordinateur a délégué termine (ou échoue), le
coordinateur en est prévenu et résume le résultat dans le chat principal, avec un lien vers le fil.

## Constat avant 0.6.21 (sessions réelles de la machine des bots, lues en lecture seule, 2026-12-12)
- Projet de recette : le coordinateur délègue à un bot à 02:32:17Z (bloc `hermes-delegate`), le fil reçoit
  la consigne à 02:32:19Z et donne sa réponse finale à 02:45:48Z. **Aucun message** n'arrive ensuite
  dans la session du coordinateur, et `project.json` garde le fil en `active`, résumé vide.
- Autre projet : le fil échoue (« usage limit reached ») ; le coordinateur n'en sait rien.

## Fonctionnement
1. Un tour **demandé par le coordinateur** (délégation, nouveau fil ou suite sur le même chantier) est
   marqué `report_pending: true` dans `project.json`. Un tour tapé par la personne dans le fil ne l'est pas.
2. À la fin de ce tour (`message.complete`), le plugin met à jour l'état du fil (statut, résumé) et
   met en file un **retour** : la réponse finale (4000 caractères max) ou l'erreur.
3. Le retour part dans la **vraie session du coordinateur** (`prompt.submit`, même voie qu'un message
   tapé) quand celui-ci est inactif, **un à la fois** : plusieurs fils qui finissent ensemble ne relancent
   pas le coordinateur en boucle. File gardée dans le stockage du plugin (`reports:<projet>`).
4. Le message est enveloppé `[THREAD REPORT thread=… bot=… status=done|error title=…] … [/THREAD REPORT]`
   avec la consigne « résume en 2 à 4 phrases, nomme le fil, ne redélègue pas sans raison ».
   Le chat principal ne l'affiche pas comme une bulle : il montre une ligne
   « ↩ Retour du fil « titre » (bot) · terminé » avec un bouton **Ouvrir le fil**, puis la réponse du coordinateur.
5. **Rattrapage** : à l'ouverture du projet, chaque fil encore `active`/`creating` (ou `report_pending`)
   est relu ; s'il a fini pendant que Desktop était fermé, son état réel est enregistré et, si c'était un
   fil délégué (marqué, ou rattaché à un chantier), le retour est envoyé.

## Desktop fermé (0.6.22) : `scripts/project-retour.py` en tâche planifiée native
Vérifié en lecture seule dans le cœur installé sur la machine des bots (hermes-agent 750c82d8c6) :
- Le gateway est le seul propriétaire des sessions. `hermes chat --resume <session> --query-file f --oneshot`
  passe par le gateway canonique (`hermes_cli/gateway_chat.py`) : session.resume puis prompt.submit, le tour
  tourne DANS le gateway (pas de second écrivain). Auth = socket unix `~/.hermes/gateway.sock` (même utilisateur),
  ticket à usage unique ; les sessions Desktop et CLI portent le même propriétaire (uid), la garde passe.
- `hermes cron --deliver` ne sait pas viser une session (`session:<id>` n'existe pas) ; mais un job
  `--no-agent --script` exécute un script de `~/.hermes/scripts/` dans le gateway, Desktop ouvert ou fermé.
- Fin de tour fiable, lisible en sqlite `mode=ro` : `session_admissions` (status `terminal`, outcome
  completed/failed/interrupted…) dans `~/.hermes/profiles/<bot>/state.db` ; texte = dernier message
  assistant `finish_reason='stop'`.

Ce que fait le script à chaque passage (rien sur stdout, journal `~/hermes-projects/retour.log`) :
1. fils délégués (`report_pending`, ou rattachés à un chantier et encore `active`) dont le dernier tour est
   terminé (ou échoué) depuis plus de 90 s (Desktop ouvert le rapporte lui-même en direct) ;
2. saute si la session du coordinateur contient déjà ce retour (même fil, même `ref` = hash FNV-1a de la
   réponse, calculé pareil dans plugin.js) et saute si le coordinateur est en plein tour ;
3. sinon `hermes [-p bot] chat --resume <session coordinateur> --query-file … --oneshot -Q` ;
4. un seul retour par passage.
Desktop, à la réouverture, ne reposte pas un retour déjà présent (même `ref`).

### Mise en place sur la machine Hermes (une fois, par la personne)
```bash
mkdir -p ~/.hermes/scripts
cp ~/.hermes/plugins/hermes-projects/scripts/project-retour.py ~/.hermes/scripts/
python3 ~/.hermes/scripts/project-retour.py --dry-run; tail -n 5 ~/hermes-projects/retour.log   # n'envoie rien
hermes cron create "every 2m" --no-agent --script project-retour.py --deliver local --name hermes-projects-retour
hermes cron list            # noter l'id ; `hermes cron pause <id>` / `hermes cron remove <id>` pour arrêter
```
Aucun redémarrage (ni gateway, ni :9122/:9135), aucune permission ni config de profil modifiée.
`scripts/update.sh` rafraîchit la copie de `~/.hermes/scripts/` si elle existe ; il ne crée jamais la tâche.

## Limites
- Sans la tâche planifiée, un fil qui finit Desktop fermé est rattrapé à la réouverture, pas en direct.
- Avec `display.busy_input_mode: steer`, un retour soumis pendant un tour du coordinateur pourrait être
  glissé dans ce tour : le script attend donc que le coordinateur soit inactif (à confirmer en recette).
- « Attend ta réponse » n'est pas détecté automatiquement : le gateway n'expose pas d'événement
  d'attente fiable au plugin ; l'état reste réglable à la main dans le fil.
- Un tour arrêté par la personne (interruption) n'est pas rapporté.

## Coordinateur autonome (0.6.23)
Constat (session réelle du coordinateur, projet de recette, 2026-12-12) : la délégation marchait (2 blocs → 2 fils
ouverts en 1–2 s), mais le coordinateur attendait un « go » à chaque étape et faisait lui-même des vérifications
(terminal) au lieu de déléguer ; à « qu'est-ce que t'en penses ? » il proposait sans lancer. La consigne
n'était envoyée qu'au premier message (150 messages plus tôt), et le retour de fil disait « ne redélègue pas ».
- Consigne coordinateur : déléguer d'office toute demande de faire/corriger/vérifier/enquêter/installer/préparer,
  sans attendre de « go » ni lancer ses propres outils ; à une demande d'avis, répondre en 2–3 phrases et lancer
  l'étape sûre et réversible ; enchaîner l'étape suivante quand un fil rend compte ; ne demander qu'avant
  une action irréversible, la production, une dépense ou un changement d'objectif, par UNE question oui/non.
- Retour de fil : « ne refais pas le travail du fil » + « enchaîne l'étape suivante sans redemander ».
- Le contexte (avec ces règles) repart quand les règles ou la liste de bots changent (une nouvelle version les
  renvoie donc une fois) et toutes les 12 réponses du coordinateur.

## Aller-retour automatique coordinateur ↔ fil (0.6.24)
Le retour remontait, mais la relance du coordinateur vers le fil n'était exécutée que par Desktop ouvert : Desktop
fermé, la boucle s'arrêtait après le premier retour.
- **Desktop fermé** : à chaque passage, `project-retour.py` lit les 3 dernières réponses du coordinateur ; une
  consigne `hermes-delegate` vers un chantier qui a DÉJÀ son fil (même bot, fil non clos, fil au repos,
  réponse vieille de plus de 60 s) est envoyée à ce fil (`hermes -p <bot> chat --resume <fil> --oneshot`,
  détaché : le passage n'attend pas). Le fil est marqué `report_pending`, donc son retour remonte au
  coordinateur au passage suivant → la boucle se ferme toute seule. Un NOUVEAU chantier reste pour Desktop.
- **Desktop ouvert / à l'ouverture** : les consignes écrites pendant la fermeture sont exécutées une fois.
- **Une seule exécution** : registre `main.delegated_refs` (hash de bot+chantier+tâche, même calcul JS/Python).
  Au premier passage, l'historique existant est seulement enregistré, jamais rejoué.
- **Garde-fou** : au plus 6 relances automatiques d'affilée par fil (`threads[k].auto_rounds`) ; au-delà, la
  relance n'est pas envoyée et Desktop affiche pourquoi.
- **Tu reprends la main** : un message de ta part au coordinateur ou dans le fil remet le compteur à zéro, et
  un tour que tu tapes dans le fil n'est pas renvoyé au coordinateur.

## Aucun nom figé (0.6.25)
Le plugin ne fixe aucun nom de bot, de profil ni de modèle. Le coordinateur d'un projet vient de
`main.bot`, puis `coordinator_bot` du projet, puis `default_coordinator_bot` de `settings.json`, et
seulement en dernier du profil racine de Hermes (`default`, celui de `~/.hermes`). Même ordre dans le
Desktop, le backend et `scripts/project-retour.py`. Les modèles sont toujours lus dans le catalogue
Hermes de l'installation.

## Superviseur unique, Desktop fermé (Project Threads NG, lot 2b)

`scripts/project-retour.py` devient le superviseur des projets quand aucun Desktop ne les affiche.

- **Bail** : une seule passe à la fois (`<racine>/supervisor.lease`, PID + échéance 300 s). Une passe qui trouve le bail tenu par un processus vivant s'arrête (« passe précédente encore en cours »). Le résumé de la dernière passe est écrit dans `supervisor.status.json` et exposé par `/status` → `supervisor`.
- **Nouveaux fils Desktop fermé** : une consigne `hermes-delegate` du coordinateur qui vise un chantier sans fil, vieille d'au moins 180 s (`--new-thread-settle`), crée le fil avec `hermes -p <bot> chat -c "<Projet> · <titre>" --create-if-missing --source desktop --in <dossier>`. Le fil est inscrit dans `project.json` (`created_by: supervisor`, `report_pending`) et son retour suit le chemin habituel. Un fil par projet et par passe, 32 fils au plus par projet ; un bot non autorisé n'est jamais lancé.
- **Réservations, jamais deux exécutions** : chaque consigne est réservée dans `main.delegations_inflight[ref] = {by, until}` (10 min) avant d'être exécutée, par le Desktop comme par le superviseur ; elle est marquée faite dans `delegated_refs` puis libérée. Un Desktop qui échoue libère sa réservation. Les écritures de `project.json` (backend et script) passent par le même verrou `.project.lock`.
- Un fil que le Desktop est en train de créer (même titre, même bot, état `creating`) n'est pas recréé ; le superviseur rattache la session une fois le `Session:` lu.

## Le coordinateur gère tout le projet (0.8.20)
Comme dans Claude Projects, où chaque fil dit lui-même s'il travaille, attend la personne, est bloqué
ou est prêt pour revue, et où le coordinateur garde la vue d'ensemble :
- **État déclaré par le fil** : chaque fil reçoit dans son contexte la consigne de terminer une réponse qui
  rend la main par ```` ```hermes-status {"state":"done|waiting|blocked|review","note":"…"} ``` ````.
  Le dernier bloc valide l'emporte. Effet sur `project.json` → `review` : `waiting` → `awaiting_input`
  (« Attend ta réponse »), `blocked` → `blocked` (« Bloqués »), `review` → `ready_review` (« Prêts pour revue »),
  `done` efface une marque d'attente ou de blocage. Un nouveau tour envoyé au fil efface aussi la marque.
  Le bloc est masqué à l'affichage. Même règle dans `scripts/project-retour.py` (cas partagés
  `tests/thread_status_cases.json`).
- **Retour adapté** : l'enveloppe porte `status=waiting|blocked|review` et la consigne de la suite :
  *waiting* → répondre au fil soi-même si c'est déjà tranché et que la politique d'autonomie le permet,
  sinon relayer la question à la personne puis transmettre sa réponse (même chantier) ; *blocked* →
  débloquer (information, autre approche, autre bot) ou dire à la personne exactement quoi faire ;
  *review* → appliquer la politique d'autonomie (ex. fusionner si `merge` et CI verte), sinon dire quoi réviser.
- **Vue d'ensemble dans chaque retour** : la liste des autres fils ouverts et leur état, et la consigne
  de conclure par un bilan du projet quand plus rien ne travaille ni n'attend.
- **Clore ou arrêter un fil** : le coordinateur écrit ```` ```hermes-thread {"chantier":"…","action":"resolve|stop"} ``` ````.
  Chantier exact seulement (aucune correspondance par titre). `resolve` = « Clos » ; `stop` = interruption
  native du tour en cours (`session.interrupt`). Desktop ouvert seulement pour ces deux actions ; Desktop
  fermé, l'état déclaré et la vue d'ensemble passent par `project-retour.py`.

## Retour Hermes natif dû tant qu'il n'est pas livré (0.10.13)

Constat (Académie Sophie, 2026-12-29, lu en lecture seule sur la machine des bots) : un fil Hermes natif
délégué qui finit pendant que la fenêtre Desktop est ouverte voyait son `report_pending` effacé tout de
suite ; le retour ne vivait plus que dans la file locale de CETTE fenêtre (`reports:<projet>`, stockage
du plugin, 10 entrées). Si le coordinateur était occupé puis que la fenêtre se fermait, se rechargeait
ou tournait sur un autre poste, le retour ne partait jamais, et `project-retour.py` ne pouvait plus le
voir. Les moteurs externes (Claude Code, Codex, Antigravity) n'avaient pas ce trou : leur
`report_pending` reste dans project.json jusqu'à l'envoi par le superviseur.

Correctif : à la fin d'un tour délégué, Desktop écrit aussi le retour dans project.json, sous
`threads.<clé>.reports_owed` (`{ref, turn, status, text, at}`, 3 au plus par fil, texte borné à
1 200 caractères ; `ref` = celui de l'enveloppe complète). Desktop l'envoie d'abord ; il le retire de
`reports_owed` une fois livré. Après `--settle` (90 s), le superviseur envoie un retour encore dû
(réponse complète relue dans la session si c'est toujours ce tour, sinon l'extrait) puis le retire. Le
même `ref=` dans l'enveloppe empêche tout doublon des deux côtés. Une autre fenêtre qui ouvre le projet
reprend aussi les retours dus.

Inchangé, et voulu : un tour que la personne tape directement dans un fil (Desktop, CLI ou mobile) reste
privé et n'est pas rapporté au coordinateur, pour les deux familles de moteurs.
