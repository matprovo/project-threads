# Images renvoyées par les bots (0.7.4)

Un bot Hermes livre un fichier par une ligne `MEDIA:<chemin absolu>` (convention du gateway, la même que le chat natif : `apps/desktop/src/lib/chat-messages/parts.ts` de hermes-agent). Le plugin affichait ce chemin en texte brut. Il affiche maintenant l'image.

## Ce que voit la personne
- Dans le chat du coordinateur, dans un fil et dans une carte « Retour du fil » dépliée : une vignette (480 × 300 max).
- Clic sur la vignette ou « Agrandir » : l'image en grand dans une fenêtre, avec le chemin, « Copier le chemin » et « Télécharger ».
- Le résumé d'une carte de retour montre `[nom.png]` au lieu du chemin.
- Image illisible : nom du fichier, raison en clair, chemin et « Copier le chemin ». Jamais une image inventée.
- `![légende](/chemin/local.png)` est traité de la même façon. Un `MEDIA:` dans un bloc de code reste du texte.
- Fichier non image (`MEDIA:/…/rapport.pdf`) : nom + chemin + copier (pas d'aperçu).

## Où l'image est lue
Le fichier est sur la machine des bots, pas forcément sur celle qui affiche le chat (un autre poste relié à distance). Le Desktop demande l'image au backend du plugin, qui tourne sur la machine des bots :

`GET /projects/<id>/media?path=<chemin>` → `{path, name, mime, bytes, data_url}`

Garde-fous (backend `read_media`) :
- chemin absolu, sans `..` ; extension `.png .jpg .jpeg .gif .webp .bmp` ET signature binaire d'image (un `.png` qui contient du texte est refusé) ;
- 10 Mo au plus ;
- chemin réel (liens symboliques résolus) dans un de ces dossiers seulement : le dossier du projet, son dossier de travail (`workdir`), le dossier Hermes (`HERMES_HOME`, ex. `~/.hermes`), et les dossiers listés dans `settings.json` → `"media_roots": ["/chemin/absolu", …]` ;
- `/`, `/home`, `/tmp`, `/etc`, `/usr`… ne peuvent pas être des racines permises.
Erreurs : `media.invalid` (422), `media.notImage` (415), `media.outside` (403), `media.notFound` (404), `media.noAccess` (403), `media.tooLarge` (413).

## Backend pas encore à jour
Si le backend ne connaît pas encore la route (404/405 génériques), le plugin passe la ligne `MEDIA:` au rendu natif du SDK (`MessageTextContent` avec `media`), qui lit le fichier par la connexion active du Desktop (le pont fichiers authentifié du gateway). C'est la même machine que le backend du projet, car le plugin refuse déjà de travailler si la connexion active n'est pas celle du projet.

## Limites
- Pas d'aperçu des PDF ni des vidéos.
- Une image hors des dossiers permis n'est pas affichée : ajouter son dossier à `media_roots` dans `settings.json` (sans redémarrage, lu à chaque requête).
