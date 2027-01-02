# Design natif Hermes (0.6.2)

Objectif : que Project Threads ait l'air d'une page de Hermes Desktop, pas d'un style maison.

## Ce que le SDK offre à un plugin (vérifié dans la source Hermes Desktop v0.23.6)

- **Kit UI réel** exporté par `@hermes/plugin-sdk` : `Button`, `Input`, `Textarea`, `Checkbox`,
  `Badge`, `StatusDot`, `Tabs*`, `Dialog*`, `SearchField`, `Separator`, `GlyphSpinner`,
  les briques de panneau `Panel*` (`PanelSectionLabel`, `PanelEmpty`…), et les classes du composer
  (`composerSurfaceRing`, `PRIMARY_ICON_BTN`), plus `cn`.
- **Variables de thème** `--ui-*` (texte, traits, fonds, accent, rouge/jaune), seul contrat stable
  pour les plugins, valable dans les coques classique et redesign. Elles suivent le thème clair/sombre.
- **Pas de Tailwind pour les plugins sur disque** : l'app ne compile que les classes présentes dans
  sa propre source. Le plugin n'invente donc aucune classe utilitaire : il utilise les composants
  natifs (leurs classes sont compilées) et des styles en ligne qui ne lisent que des `var(--ui-*)`.

## Ce qui est natif maintenant

| Surface | Avant | Maintenant |
|---|---|---|
| Composer (coordinateur + fil) | boîte maison | surface du composer Hermes (`composerSurfaceRing`, `--composer-fill`, largeur `--composer-width`), bouton d'envoi rond `PRIMARY_ICON_BTN` |
| Réglages | fenêtre maison | `Dialog` natif (portail, fond, Échap, clic extérieur, focus piégé) + `Tabs` natifs |
| Onglets Threads / Context / vues | boutons maison | `Tabs` natifs |
| Boutons | `<button>` stylés à la main | `Button` (ghost, link, icon-xs) |
| Champs, cases | `<input>` bruts | `Input`, `Checkbox` |
| Liste des fils | icônes de couleur maison | `StatusDot` (même code couleur que les pastilles de session), `Badge` pour le bot, `PanelSectionLabel` pour les groupes, `PanelEmpty` pour l'état vide, `SearchField` |
| Galerie | cartes maison | cartes aux jetons Hermes (`--ui-bg-card`, survol `--ui-row-hover-background`) |

Aucune couleur codée en dur (`#hex`, `rgb()`) : un test le vérifie.

## Compatibilité : détection à l'exécution

Le plugin importe le SDK par espace de noms (`import * as sdk`, motif documenté) et prend chaque
composant **s'il existe** dans la build Desktop installée. Sinon il retombe sur un équivalent aux
couleurs du thème. Réglages → Général affiche exactement lesquels sont natifs (`13/13` sur un
Desktop récent) et lesquels sont remplacés. Aucun plantage de chargement sur une build plus ancienne.

## Limites assumées

- **Listes déroulantes** (`Suivi du fil`, bot du coordinateur, bot par défaut) : restent des
  `<select>` habillés aux variables de thème. Le `Select` natif (Radix, en portail) n'a pas l'API
  `value/onChange` d'un formulaire ; migration à faire si on le juge utile.
- **Champ du composer** : `Textarea` natif, pas l'éditeur riche du composer (chips `@`/`/`), qui
  n'est pas exporté aux plugins.
- **Lignes de fil** : deux lignes (titre + résumé). `PanelListRow` natif n'a qu'une ligne ; la
  ligne reprend sa géométrie et ses variables de survol à la main.
- Les jetons `--portal-*` (rayons, ombres du redesign) sont lus **avec repli** : ils n'existent que
  dans la coque redesign et ne font pas partie du contrat public.

## Tests

- `node --test tests/ui.test.mjs` : chemin natif (doublures du kit dans `tests/sdk-mock-native.mjs`).
- `SDK_MOCK=min node --test tests/ui.test.mjs` : build sans kit → replis.

## Barre « modèle + réflexion » du composer (0.6.6)

- Le composer du coordinateur et celui des fils affichent, à droite avant l'envoi, le **modèle** de la
  session et son **niveau de réflexion** (`GPT-x · Med ⌄`), comme le composer natif.
- Modèle → le `ModelCatalogMenu` natif du SDK (même menu que le vrai chat). Le choix passe par
  `config.set key=model` sur la session en cours : **même session_id**, historique conservé, garde
  « modèle coûteux » via `surfaceModelSwitchConfirm`.
- Réflexion → liste des niveaux Hermes (`REASONING_EFFORTS` du SDK + Off), libellés courts
  `reasoningEffortLabel` ; écrit via `config.set key=reasoning` sur la même session.
- Valeurs lues dans `session.info` (`model`, `provider`, `reasoning_effort`, `reasoning_effort_wire`).
- **Limite exacte** : les composants natifs `ModelPill` / `ReasoningPill` ne sont pas exportés par le
  SDK v0.23.6 (ils lisent la SessionView du chat principal). La barre reprend leur géométrie
  (`--composer-control-size`, texte tertiaire) avec le menu natif. Le menu de réflexion natif
  (Thinking / Fast) n'est pas exporté non plus : pas de bascule « Fast » (aucune voie d'écriture plugin).

## Chat aligné sur le chat natif de Hermes (0.10.18)

Référence : le chat natif redessiné de Hermes Desktop (dépôt public `NousResearch/hermes-agent`,
`apps/desktop/src/components/assistant-ui/thread/redesign.css` et `app/redesign/tokens/shape.css`,
lus le 2027-01-02). Rien n'est copié : le plugin reprend la géométrie et les jetons CSS.

- **Ta question** : bulle ajustée au texte, collée à droite, largeur max `min(100%, max(23.75rem, 60%))`,
  sans bordure, coins `--portal-radius-surface` (6 px), fond `--dt-user-bubble` /
  `--portal-conversation-fill` (encre 5 % en sombre). Même style pour les consignes longues repliées et
  les bulles des fils à moteur externe.
- **Réponse du bot** : texte libre pleine colonne, **sans étiquette de nom** au-dessus (ni pour le texte
  en direct). Le nom reste dans l'en-tête, l'indicateur « travaille » et les cartes.
- **Rythme** : 30 px entre deux tours (`--portal-conversation-turn-gap`), 20 px entre la question et
  sa réponse (`--turn-block-gap`) ; texte 14 px, interligne 1,6 ; colonne `--portal-column-conversation`
  (60rem) partagée avec le composer, marge `--portal-conversation-inset`.
- **Crochets hôte** : le fil porte `data-room-transcript` / `data-room-transcript-column` et chaque
  message `data-room-message="user|member"`. Sur un Desktop au shell « portal », la feuille de style de
  Hermes applique alors ses propres règles de prose (listes, titres, code, tableaux) à nos réponses ;
  ailleurs les replis en ligne gardent le même rendu.

Limites exactes (SDK) : les composants du fil natif (`UserMessage`, `AssistantMessage`, barre d'actions,
horodatage au survol, épingle de question, édition de la question) ne sont **pas exportés** par
`@hermes/plugin-sdk` ; seul `MessageTextContent` l'est (utilisé pour la prose). Le plugin garde donc ses
propres lignes, avec la même géométrie.
