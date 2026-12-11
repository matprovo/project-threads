# Voix dans le composer (0.6.9)

Ce que le plugin fait avec la voix, par quelle voie native, et ce qui manque encore côté Hermes.
Source vérifiée : dépôt public `NousResearch/hermes-agent`, tag **v0.23.6** (`apps/desktop/src/sdk/index.ts`,
`apps/desktop/src/app/chat/composer/*`, `hermes_cli/web_routers/audio.py`), et la branche `main` du
11 décembre 2026 (aucune différence sur la voix).

## Inventaire du SDK Desktop v0.23.6

| Besoin | Exposé aux plugins ? | Détail |
|---|---|---|
| Boutons voix du composer (micro, éventail voix, `StartVoiceButton`) | **Non** | `VoiceFan`, `VoiceMenu`, `StartVoiceButton` restent internes à `app/chat/composer`. Le SDK n'exporte que `GHOST_ICON_BTN` / `PRIMARY_ICON_BTN` (géométrie). |
| Hooks vocaux (`useComposerVoice`, `useVoiceConversation`, `useVoiceLiveConversation`) | **Non** | Internes. |
| Bus « démarrer la dictée / la conversation vocale » (`requestComposerDictation`, `requestComposerVoiceToggle`) | **Non** | Internes à `composer/focus.ts`. `host.composer` n'a que `getDraft`, `setDraft`, `insertText`, `submit`, `focus`. |
| Zones de contribution du composer (`COMPOSER_AREAS`) | Oui | `top`, `bottom`, `leading`, `actions`, `microActions`, `modelPill`… Elles s'appliquent au composer **natif** du chat Hermes, pas au composer du plugin. Aucune zone « voix ». |
| Permission micro | Oui (pont natif) | `window.hermesDesktop.requestMicrophoneAccess()`, la même que celle du composer natif. La doc du SDK précise qu'un plugin a accès au pont `window.hermesDesktop`. |
| Transcription (STT) | Oui (pont natif) | `POST /api/audio/transcribe` `{data_url, mime_type}` → `{transcript}`. C'est la route du composer natif : elle appelle `speech.voice.mode.transcribe_recording` avec le STT configuré du profil. Joignable par `window.hermesDesktop.api({connectionId, profile, path, …})`, comme `hermesApiAs(owner)` dans le cœur. |
| Conversation vocale enchaînée / GPT-Live | Routes seulement | `/api/audio/speak`, `/api/audio/speak-stream`, `/api/audio/voice-live/status`, `/api/audio/voice-live/session` existent, mais le moteur (boucle micro → STT → tour → TTS, WebRTC GPT-Live, coupure de parole) vit dans des hooks internes non exportés. |
| `resolveSiblingWsUrl` | Oui | Ouvre un WebSocket frère de `/api/ws` (ex. flux PCM vocal). Brique bas niveau, pas un moteur vocal. |

### Plugins « live voice » du Market

Le catalogue (`plugin-catalog/`) contient déjà des plugins vocaux tiers : `hermes-live-voice` (Synero,
GPT-Live), `hermes-live` (Gemini/Grok/Qwen/Codex), `hermes-talk`, `gemini-live`. Ce sont des paquets
complets (backend + desktop) qui « soumettent les tâches parlées dans le chat focalisé ». Ils visent le chat
natif de Hermes : ils ne connaissent pas le composer de notre plugin. Aucun n'est intégré au cœur v0.23.6.

## Ce que le plugin fait

**Micro de dictée** (composer du coordinateur ET composer de chaque fil), à gauche du bouton d'envoi :

1. Clic → permission native `requestMicrophoneAccess`, puis enregistrement (`MediaRecorder`). Le bouton
   passe en « Arrêter et transcrire » (icône stop, rouge). Plafond de 2 minutes.
2. Re-clic → le micro est relâché, l'audio part sur `POST /api/audio/transcribe` **sur la connexion et le
   profil qui servent cette session** (le bot du coordinateur, ou le bot du fil).
3. Le texte s'ajoute dans le champ. **Rien n'est envoyé à l'agent** tant que vous ne cliquez pas Envoyer.
4. Micro refusé, aucune parole ou STT non configuré : message clair dans la bannière d'avis du projet.

Le bouton n'apparaît que si le pont natif (`api` + `requestMicrophoneAccess`) et les API micro du
navigateur sont présents (`dictationSupport()`). Pas de pont, pas de bouton.

**Bouton conversation vocale** (icône haut-parleur), sur la même session :

- Si une build de Hermes expose un jour une entrée vocale aux plugins, `liveVoiceEntry()` la détecte
  (`host.voice.startConversation`, `host.voice.start` ou `host.composer.startVoice`) et la démarre en place.
- En v0.23.6 il n'y en a pas : le bouton **ouvre la même session dans le chat Hermes natif** (même
  `session_id`, même historique), où se trouvent le micro et la conversation vocale natifs, et où les plugins
  live voice installés s'accrochent. L'infobulle le dit. Aucune simulation.

## Limites exactes

- Pas de conversation vocale **dans** le panneau du plugin : le moteur vocal du composer n'est pas exporté.
  Le recoder avec les routes `/api/audio/*` serait un second moteur vocal, ce qu'on évite.
- Pas de dictée en flux (texte partiel pendant qu'on parle) : le flux `/api/audio/transcribe-stream` passe par
  un ticket WebSocket interne non exposé. La dictée est « enregistrer puis transcrire », comme le repli du cœur.
- Le mode « client direct » du cœur (`voice.client_direct`, envoi direct au fournisseur STT) n'est pas repris :
  l'audio passe par le backend Hermes, qui applique le STT du profil.
- Les noms d'entrée de `liveVoiceEntry()` sont une hypothèse : à aligner sur l'API réelle quand Hermes la publie.

## À vérifier à l'écran (Desktop sur 0.6.9)

1. Composer du coordinateur : un micro à gauche du bouton d'envoi, à côté du modèle et de la réflexion.
2. Clic sur le micro → demande d'accès au micro (première fois), bouton stop rouge ; parler ; re-clic → spinner,
   puis le texte apparaît dans le champ, sans envoi.
3. Même chose dans le composer d'un fil ouvert à droite.
4. Bouton haut-parleur → la même conversation s'ouvre dans le chat Hermes natif, avec ses boutons voix.
5. Si le STT n'est pas configuré dans le profil : message « La dictée a échoué : … » plutôt qu'un silence.
