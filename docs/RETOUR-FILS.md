# Retour des fils au coordinateur (0.6.21)

Comme dans Claude Projects : quand un fil que le coordinateur a délégué termine (ou échoue), le
coordinateur en est prévenu et résume le résultat dans le chat principal, avec un lien vers le fil.

## Constat avant 0.6.21 (sessions réelles du GX10, lues en lecture seule, 2026-12-12)
- Projet « Hermes Dev » : Jarvis délègue à Julien à 02:32:17Z (bloc `hermes-delegate`), le fil reçoit
  la consigne à 02:32:19Z et donne sa réponse finale à 02:45:48Z. **Aucun message** n'arrive ensuite
  dans la session de Jarvis, et `project.json` garde le fil en `active`, résumé vide.
- Projet « claude-project-plugin » : le fil échoue (« usage limit reached ») ; Jarvis n'en sait rien.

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

## Limites
- Le plugin ne tourne que Desktop ouvert : un fil qui finit Desktop fermé est rattrapé à la réouverture,
  pas en direct (même limite que la boîte d'entrée des bots, option A).
- « Attend ta réponse » n'est pas détecté automatiquement : le gateway n'expose pas d'événement
  d'attente fiable au plugin ; l'état reste réglable à la main dans le fil.
- Un tour arrêté par la personne (interruption) n'est pas rapporté.
