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
3. Puis `prompt.submit` sur la **même** session : le tour emporte les images en file.

Règles reprises du natif : une image seule reçoit la question par défaut (« Que vois-tu sur cette
image ? ») ; références `@file:` avant le texte. Si une pièce jointe est refusée, **rien n'est envoyé**,
les images déjà mises en file sont retirées (`image.detach`) et l'aperçu reste dans le composer.
Limites : 20 Mo par pièce (le gateway plafonne à 25 Mo), 10 pièces par message. Pendant un tour en
cours d'un fil (mode « orienter »), les pièces jointes attendent la fin du tour (`session.steer` ne
porte que du texte).

Note : un PDF passe comme fichier (`file.attach`), pas comme pages-images (`pdf.attach`, qui exige
`pdftoppm` sur la machine du gateway).

## Tableau : natif vs plugin

| Fonction du composer natif | Plugin | Voie / limite |
|---|---|---|
| Coller / déposer / joindre une image | ✅ 0.6.19 | `image.attach_bytes` |
| Joindre un fichier (dépôt, trombone) | ✅ 0.6.19 | `file.attach` (data_url) |
| Modèle + réflexion dans le composer | ✅ (0.6.6) | `config.set` même session |
| Dictée micro | ✅ (0.6.9) | `/api/audio/transcribe` |
| Conversation vocale | ↗ ouvre la même session dans le chat natif | composants voix non exportés au SDK |
| Orienter un tour en cours (fil) | ✅ | `session.steer` |
| Commandes slash `/…` avec liste | ❌ pas encore | faisable : `complete.slash` + `slash.exec`/`command.dispatch` (RPC gateway) ; l'éditeur riche natif n'est pas exporté → à refaire en liste simple |
| Mentions `@fichier` / `@dossier` avec liste | ❌ pas encore | faisable : `complete.path` (RPC gateway) |
| Capture d'écran depuis le composer | ❌ | passe par le pont Electron interne, non exposé aux plugins |
| File d'attente de messages pendant un tour | ❌ | logique interne du composer natif |
| Brouillon conservé, annuler/rétablir, composer détachable | ❌ | internes au composer natif |
