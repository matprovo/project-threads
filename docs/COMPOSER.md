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

## Tableau : natif vs plugin

| Fonction du composer natif | Plugin | Voie / limite |
|---|---|---|
| Coller / déposer / joindre une image | ✅ 0.6.19 | `image.attach_bytes` |
| Joindre un fichier (dépôt, trombone) | ✅ 0.6.19 | `file.attach` (data_url) |
| Modèle + réflexion dans le composer | ✅ (0.6.6) | `config.set` même session |
| Dictée micro | ✅ (0.6.9) | `/api/audio/transcribe` |
| Conversation vocale | ↗ ouvre la même session dans le chat natif | composants voix non exportés au SDK |
| Orienter un tour en cours (fil) | ✅ | `session.steer` |
| Réactions emoji | ✅ 0.6.20 (coordinateur + fils) | `message.react` ; sélecteur complet d'emoji non exporté → 6 rapides |
| Séparateur « Nouveau » | ✅ 0.6.20 | local au plugin |
| Répondre / question à côté | ✅ 0.6.20 (coordinateur) | citation `>` ; `prompt.btw` |
| Commandes slash `/…` avec liste | ❌ pas encore | faisable : `complete.slash` + `slash.exec`/`command.dispatch` (RPC gateway) ; l'éditeur riche natif n'est pas exporté → à refaire en liste simple |
| Mentions `@fichier` / `@dossier` avec liste | ❌ pas encore | faisable : `complete.path` (RPC gateway) |
| Capture d'écran depuis le composer | ❌ | passe par le pont Electron interne, non exposé aux plugins |
| File d'attente de messages pendant un tour | ❌ | logique interne du composer natif |
| Brouillon conservé, annuler/rétablir, composer détachable | ❌ | internes au composer natif |
