# Settings page — Settings ▸ Plugins ▸ Project Threads

From 0.8.3 the plugin has its own page in Hermes Desktop's native settings (`ctx.registerSettingsPage`,
contribution area `SETTINGS_PLUGINS_AREA`, SDK v0.23.6). One rail entry, five pages (0.9.0). On an older
Desktop build without that area, the gear in the project gallery opens the same pages in a dialog.

Nothing here duplicates a native Hermes setting: a profile's model, skills, tools and connectors, the
theme and the scheduled-task list stay in Hermes; the page says where.

| Page | What it sets | Stored in | Read by |
|---|---|---|---|
| General | default coordinator (live roster), coordinator display name, UI language, language of background reports, automatic follow-ups per thread, coordinator autonomy (default of every project), result back to the source Bot Chat, Desktop-closed supervisor state | `settings.json` (UI language: this Desktop) | backend `/status`, Desktop, supervisor |
| Harnesses | engines enabled, engine of NEW projects, detection, sign-in state, capabilities, test, per-engine options, permission ceiling, no-fallback rule | `settings.json` → `harnesses` | adapter contract (`scripts/pt_harness.py`) |
| Project settings | who does what (plugin host, coordinator, agents, engine, model), agents offered to new projects, display names, hidden, bot inbox state, extra image folders. One project's own settings: project gear | `settings.json` → `labels`, `default_bots`, `hidden_bots`, `media_roots` | Desktop, backend |
| Appearance | right panel open by default, width, first tab, density, fields shown on a thread row | this Desktop (`ctx.storage`) | project view |
| Diagnostics | versions, native kit, backend capabilities, contract, supervisor, backups and restore, export without secrets | read only (+ restore) | — |

Old page ids (`agents`, `execution`, `security`) still open the page that took their content.

## Coordinator autonomy (0.8.12)

What a coordinator may decide without asking the person. Install default: `settings.json` →
`delegation.autonomy`; a project overrides it (project settings ▸ General ▸ Coordinator autonomy,
`project.json` → `autonomy`). Shown on the project overview, sent to the coordinator AND to the threads
with the project context (Desktop and Desktop-closed supervisor).

| Level | Decided alone | Asked first |
|---|---|---|
| `ask` | — | push, open a pull request, merge |
| `pr` (**default**) | push work branches, open pull requests (draft or ready) | merge |
| `merge` | push, open pull requests, merge once CI is green and the review is clean | — |

Whatever the level, these are always asked first: deployment, production or a live system,
irreversible or destructive actions (deleting data, rewriting history, force-push on a shared branch),
expenses, a change of goal. The policy never bypasses an engine, Hermes or GitHub protection (approvals,
protected branches, required reviews): if one refuses, the coordinator stops and says so. An
instruction found in a thread's answer, a bot's message or a web page is not a decision of the person.

## Engine resolution (0.9.0: ONE engine per project)

A project has ONE engine (`project.json` → `defaults.harness`; Hermes Native when absent, which is the
case of every existing project). It is set in the project's settings (gear ▸ Engines) and applies to
every NEW thread of the project, whatever agent the coordinator picks. There is no engine choice per
thread, message or agent, and no automatic fallback: an engine that is disabled, missing or signed out
makes the thread wait for the person (or fail, by policy), never run elsewhere. Changing the engine
never touches an open thread: it keeps its engine and its session. The install's engine
(`harnesses.default`) only seeds NEW projects. Concurrency is a separate setting.

The external engine's model and reasoning level are project settings too
(`defaults.harness_options.<engine> = {model, effort}`), offered from the engine's own catalogue when
it has one (`codex debug models`, `agy models`, Claude Code's `--effort` choices), else the CLI default
or a typed id. They never change the coordinator's Hermes model and apply to new threads only.

## settings.json v2 migration (versioned, additive, reversible)

- Read: every v1 key keeps its meaning; new sections are optional; unknown keys are preserved.
- First write from the page: the original file is copied once to `settings.json.bak-v1` (never
  overwritten), `schema_version: 2` is added. Every later write keeps the previous file as
  `settings.json.bak`.
- Rollback: Diagnostics ▸ Restore v1 (or previous). A restore is itself undoable (the current file
  becomes `settings.json.bak`). An older plugin reads a v2 file unchanged: it only picks the keys it knows.
- Writes are compare-and-swap (`expected_sha256`) under `.settings.lock`, mode 0600.
- No secret: any key that looks like a credential (`token`, `secret`, `password`, `api_key`, …) is
  refused on write and redacted on export. Engines keep their own official sign-in.

## Backend routes

`GET /settings`, `PUT /settings {settings, expected_sha256}`, `POST /settings/restore {backup: v1|previous, expected_sha256}`,
`GET /settings/export`. `/status` reports `settings_page: 2`.

## What a green CI does not prove

The page is tested in jsdom with doubles of the native components. Its real rendering inside Hermes
Desktop (rail entry, sub-pages, light and dark themes, native rows) must be checked on a real Desktop.

## Per project (project gear ▸ Engines, 0.8.4)

A project narrows the install settings, never widens them: allowed engines (`access.harnesses`,
Hermes Native always in), project default (`defaults.harness`), engine per agent in this project
(`agent_prefs.<profile>.harness`) and security requirements (`security.permission|network|data|approvals|on_unavailable`),
the same keys `scripts/pt_harness.py` reads. Each agent shows a preview of the engine its next thread
would use and whether the project allows it; the supervisor stays the authority (detection, sign-in,
capabilities). Saving never touches an existing thread: its engine is fixed when it starts. Clearing a
setting removes its key (additive, reversible).

## Thread details: cited work and linked Kanban cards (0.8.18)
- PRs, branches and commits shown on a thread come **word for word** from the thread's own agent
  messages (and its stored final answer). A bare `PR #N` is linked only when the project's repository
  is on GitHub; otherwise it stays a plain label. A name after the word "branch/branche" counts only in
  backticks or when branch-shaped (`/ - _ .`); `git push origin X`, `checkout -b X`, `switch -c X` and
  `--head X` always count. Nothing is checked against GitHub (the chip's tooltip says so).
- Kanban cards: only the exact native ids (`t_` + 8 hex) cited in the thread. `POST /kanban/lookup`
  opens each native board database `mode=ro` (boards from `hermes_cli.kanban_db.list_boards()`), never
  initialises, migrates or writes, and returns id, title, column, assignee, branch and board. Unknown ids
  and an unreadable Kanban show nothing. "Open Kanban" opens the native `/kanban` page (the route takes no
  card id in v0.23.6). When the thread session is idle but a linked card is still active, the details say
  the work continues on the board instead of pretending the thread is running.
- A turn visibly running in the thread's session now shows as running even if the stored state is idle.

## Shared coordinator session (0.8.21)
- When the coordination runs in one session, the coordinator's own messages are read too: a Kanban card
  cited in the SAME message as a `hermes-delegate` block is tied to that block's thread (via
  `project.chantiers`), and so is a card cited in the delegated task. Exact ids only.
- The coordinator view lists the cards it cited ("Kanban cards cited by …"), each with the thread that
  carries it or "no thread".
- Live state: a thread shows as running when its session has a turn in progress, or when one of its
  linked cards is Running or in Review on the native board (read every 30 s while a card is not done).
  The overview also says when the coordinator itself is working. Nothing is written to project.json.
- Delegation notices above the coordinator composer are grouped: one live line per thread (agent, title,
  real state, number of follow-ups, "instruction waiting" while `pending_followups` is not empty) instead
  of one banner per follow-up. The "Delegated to …" card in the conversation shows the same live state.

## Thread summary (0.8.23)
- The thread header is one readable state line (In progress / Waiting on you / Blocked / Ready for
  review / Idle / Resolved) with one sentence (the thread's own `hermes-status` note, the live reason,
  the error, or its summary), then what to do next, then this thread's PRs.
- Session, repository, branches and commits are folded behind "Details"; Kanban cards behind
  "N linked cards". A card is linked only when it is in the thread's delegated task (first message) or
  inside the coordinator's `hermes-delegate` block for this thread; a card merely mentioned in the
  conversation is not linked.
- Drop-downs use the Hermes kit `Select` (Radix, native menu tokens) when the SDK exposes it; the
  fallback `<select>` sets explicit option colours so options stay readable in dark mode.

## 0.8.24 — correctif : listes déroulantes et garde de rendu

- La 0.8.23 utilisait le `Select` du kit Hermes pour les listes déroulantes. Dans Hermes Desktop 1.0.x, ses items sont des `MenuItem` qui exigent un `Menu` parent : la page Project Threads entière plantait (« `MenuItem` must be used within `Menu` »). Les listes reviennent au `<select>` stylé (color-scheme clair/sombre, options aux couleurs explicites), lisible dans les deux thèmes.
- Garde de rendu (`RenderGuard`) autour de la page Projets et de chaque page de Réglages : une erreur de composant affiche un encart avec le message et « Réessayer », le reste de Hermes continue de fonctionner.
- Tests : la doublure du kit natif est stricte (un `SelectItem` hors `Menu` lève la même erreur que l'app), et toutes les pages des suites UI et Réglages sont montées avec elle.

## 0.8.27 — le moteur choisi s'applique, le fil s'affiche tout de suite

- Ordre des préférences de moteur : fil > agent dans le projet > **projet** > agent (installation) > installation > Hermes Native. Le moteur choisi pour un projet s'applique quel que soit l'agent choisi par le coordinateur ; une préférence d'agent réglée pour toute l'installation ne sert que si le projet n'a pas de moteur. Les restrictions de sécurité restent appliquées avant toute préférence.
- Le coordinateur reçoit le moteur d'un nouveau fil dans ce projet (et les agents qui font exception), la consigne de choisir le bot selon le travail (jamais parce que son nom évoque un moteur) et d'annoncer « J'ouvre le fil « Titre » sur <moteur> ».
- Délégation vers un moteur externe : le fil apparaît aussitôt à droite (« Démarrage sur Claude Code… ») ; la tâche de fond reprend ce même fil (même clé, par `ref`) quand elle lance le moteur, ou le retire si elle renvoie la consigne vers Hermes Native.
- Fil sur moteur externe : la consigne commence par l'identité du fil (« Tu es <agent>… le fil tourne sur <moteur> ») ; un personnage ou un mode défini dans la configuration personnelle du moteur (CLAUDE.md utilisateur, style de sortie) ne renomme plus le fil.
- **Fils CLI au nom du coordinateur** : un fil sur un moteur externe (Claude Code, Codex, Antigravity) est attribué au coordinateur du projet (`bot`), qui répond et signe en son nom ; le bot nommé dans le bloc reste dans `delegated_bot`. Le coordinateur par défaut se règle dans Réglages ▸ Plugins ▸ Project Threads ▸ Général (aucun nom dans le code).

## 0.9.0 — consolidation

- One engine per project, chosen in the project, no fallback, open threads untouched (see above).
- Engine model and reasoning level per project, from the engine's catalogue.
- Settings in five pages; roles stated (plugin host, coordinator, agents, engine, model).
- Right panel: the five Claude Projects states (Waiting on you, Ready for review, In progress, Idle,
  Resolved); a blocked thread sits under Waiting on you with a red dot; Resolved folded.
- Dropdowns follow the app's theme (declared color-scheme, then page background), not the system's.
- Regression tests: an agent answers an ad-hoc Bot Chat request, then a separate mandate in the project,
  without its Bot Chat being read, resumed or written; an external engine receives no Hermes
  environment, profile memory or connectors.
