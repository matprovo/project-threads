# Composer du coordinateur et des fils : ce qu'il fait vs le chat Hermes natif

Source vérifiée : `NousResearch/hermes-agent` au tag **v0.23.6** (`apps/desktop/src/app/chat/composer/`,
`apps/desktop/src/app/session/hooks/use-prompt-actions/`, `tui_gateway/methods_prompt.py`).

## Pièces jointes (0.6.19)

Même voie que le composer natif (`use-prompt-actions/index.ts`, mode « distant ») :

1. **Image** (collée avec Ctrl+V, déposée, ou choisie avec le trombone) → RPC gateway
   `image.attach_bytes {session_id, content_base64, filename}` sur la session du coordinateur
   (ou du fil). Le gateway range l'image dans le dossier d'images de la session et la met en file.
2. **Autre fichier** (texte, PDF, etc.) → `file.attach {session_id, name, data_url}` : le fichier est
   déposé dans l'espace de la session ; la référence `@file:` renvoyée est placée avant le texte.
3. Puis `prompt.submit` sur la **même** session, avec `attachments: [{path, mime}]` = les images
   renvoyées par `image.attach_bytes`. **Obligatoire depuis le gateway Hermes 1.0** : pour un client
   « desktop », `image.attach_bytes` stocke l'image (`~/.hermes/cache/images/`) SANS la mettre en file ;
   sans `attachments`, le tour part avec le texte seul (bug de la 0.6.19, corrigé en 0.6.20). Un gateway
   plus ancien qui refuse ce paramètre reçoit le même tour sans lui (il consomme sa file d'images).

Règles reprises du natif : une image seule reçoit la question par défaut (« Que vois-tu sur cette
image ? ») ; références `@file:` avant le texte. Si une pièce jointe est refusée, **rien n'est envoyé**,
les images déjà mises en file sont retirées (`image.detach`) et l'aperçu reste dans le composer.
Limites : 20 Mo par pièce (le gateway plafonne à 25 Mo), 10 pièces par message. Pendant un tour en
cours d'un fil (mode « orienter »), les pièces jointes attendent la fin du tour (`session.steer` ne
porte que du texte).

Note : un PDF passe comme fichier (`file.attach`), pas comme pages-images (`pdf.attach`, qui exige
`pdftoppm` sur la machine du gateway).

## Détails du chat (0.6.20)

- **Séparateur « Nouveau »** avant le premier message pas encore vu (compte de messages vus par
  session, gardé dans le stockage du plugin).
- **Réactions emoji** au survol d'un message (❤️ 👍 👎 😂 ‼️ ❓, comme le chat Hermes) → RPC natif
  `message.react {session_id, row_id | newest_role, emoji, author:'user'}` ; re-taper retire. Elles sont
  enregistrées dans la base de la session et relues dans `display_metadata.reactions` ; si
  `display.message_reactions` est actif, Hermes les annonce au modèle au tour suivant.
- **Répondre à un message plus haut** (flèche au survol) :
  - *Dans la conversation* : le message part avec la citation « > … » en tête, réaffichée en citation.
  - *Question à côté* : RPC natif `prompt.btw` (side question du cœur) — réponse sur un instantané de la
    conversation, rendue par l'événement `btw.complete` dans une carte « Question à côté » ; ni la
    question ni la réponse n'entrent dans l'historique. Les cartes sont gardées localement (20 max).
- **Ctrl+V hors du champ** (sur la conversation) : l'image va au composer du coordinateur, plus au chat
  natif de Hermes (qui l'aurait prise par paste-to-focus).
- Copier un message (au survol).

## Commandes « / » et mentions « @ » (0.7.1)

Même voie que le composer natif (`use-slash-completions.ts`, `use-at-completions.ts`,
`use-prompt-actions/slash.ts`), sur la session du coordinateur ou du fil (même route que ses tours) :

- **« / » en tête du message** → liste au-dessus du champ. `/` seul : `commands.catalog {session_id}`
  (catégories Session, Configuration…, puis compétences et commandes rapides) ; `/xyz` :
  `complete.slash {session_id, text}` (y compris les arguments, p.ex. `/personality pi`).
  Flèches ↑↓, Entrée ou Tab pour prendre, Échap pour fermer, clic à la souris ; la description de
  la ligne active s'affiche en bas (aperçu). Entrée sur une commande déjà tapée en entier l'envoie.
- **Rien de codé en dur** : la liste, les descriptions, les compétences (`skills`), les
  `quick_commands` et les commandes de plugins viennent du catalogue en direct du profil. Une
  commande du registre n'est proposée que si le catalogue dit que le gateway sait l'exécuter
  (`slash_exec`) et qu'elle n'est pas réservée au terminal, à la messagerie ou aux réglages
  (`desktop`, défini dans `hermes_cli/commands.py`).
- **Exécution** : `slash.exec {session_id, command}` ; s'il ne la prend pas, `command.dispatch
  {session_id, name, arg}`. Sortie (`exec`/`plugin`) → carte « /commande » dans la conversation
  (locale, hors historique). Compétence / `send` → vrai tour `prompt.submit` sur la même session (la
  bulle montre l'appel tapé, pas le corps de la compétence). `prefill` (`/undo`) → le texte revient
  dans le champ. `alias` → suivi. Commande retirée → la notice du cœur.
- **« @ »** dans le texte → `complete.path {session_id, word}` (fichiers/dossiers du dossier de la
  session). Un dossier garde la liste ouverte sur son contenu ; un fichier insère `@file:chemin `.
  Sans réponse (backend distant ou sandbox), les débuts de référence `@file:`, `@folder:`, `@url:`,
  `@image:`, `@git:` comme le natif.

## Tableau : natif vs plugin

| Fonction du composer natif | Plugin | Voie / limite |
|---|---|---|
| Coller / déposer / joindre une image | ✅ 0.6.19 | `image.attach_bytes` |
| Joindre un fichier (dépôt, trombone) | ✅ 0.6.19 | `file.attach` (data_url) |
| Modèle + réflexion dans le composer | ✅ (0.6.6) | `config.set` même session |
| Dictée micro | ✅ (0.6.9) | `/api/audio/transcribe` |
| Conversation vocale | ↗ ouvre la même session dans le chat natif | composants voix non exportés au SDK |
| Orienter un tour en cours (fil Hermes natif) | ✅ | `session.steer` : la consigne entre dans le tour en cours après l'étape d'outil en cours ; si le tour finit avant, Hermes la traite juste après (comportement natif) |
| Mettre en file pour le prochain tour (fil Hermes natif) | ✅ 0.10.9 | `prompt.submit` avec `queued: true` : le tour en cours n'est pas modifié |
| Orienter un tour en cours (fil Claude Code en direct) | ✅ 0.10.9 | runner → ACP `_session/steering` (voir LIVE-THREADS.md) ; Codex/Antigravity en mode « print » : non disponible, dit tel quel |
| Réactions emoji | ✅ 0.6.20 (coordinateur + fils) | `message.react` ; sélecteur complet d'emoji non exporté → 6 rapides |
| Séparateur « Nouveau » | ✅ 0.6.20 | local au plugin |
| Répondre / question à côté | ✅ 0.6.20 (coordinateur) | citation `>` ; `prompt.btw` |
| Commandes slash `/…` avec liste | ✅ 0.7.1 (coordinateur + fils) | `commands.catalog` + `complete.slash` ; exécution `slash.exec` → `command.dispatch` ; liste simple (l'éditeur riche à « chips » n'est pas exporté) |
| Mentions `@fichier` / `@dossier` avec liste | ✅ 0.7.1 (coordinateur + fils) | `complete.path` ; la référence est insérée en texte (`@file:…`) |
| Commande ou compétence `/…` au milieu d'une phrase | ❌ | le natif le fait avec son éditeur riche ; ici, seulement en tête du message |
| Commandes de l'app (`/new`, `/resume`, `/model`, `/skin`…) | ❌ expliqué | le catalogue les marque non exécutables par le gateway (`slash_exec: false`) : le natif les gère lui-même ; ici une carte le dit, rien n'est envoyé |
| Capture d'écran depuis le composer | ❌ | passe par le pont Electron interne, non exposé aux plugins |
| File d'attente de messages pendant un tour | ❌ | logique interne du composer natif |
| Brouillon conservé, annuler/rétablir, composer détachable | ❌ | internes au composer natif |
