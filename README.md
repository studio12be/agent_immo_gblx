# agent_immo_gblx

Veille immobilière OM-IMMO pour l'entité de Gembloux : un workflow Mistral
Studio qui vérifie chaque heure les biens à vendre sur
[om-immo.be](https://om-immo.be) et signale les nouveautés.

## Fonctionnement

1. Un schedule horaire démarre le workflow `om-immo-gembloux-watch`.
2. Il télécharge les 6 catégories « Ventes » du site (maisons, appartements,
   immeubles de rapport, terrains, commerces/bureaux, entrepôts/garages).
3. Il garde les biens situés dans l'entité de Gembloux : Gembloux, Lonzée,
   Beuzet, Ernage, Sauvenière, Grand-Leez, Bothey, Mazy, Corroy-le-Château
   (codes postaux 5030–5032).
4. Il compare avec l'état connu (stocké dans l'input du schedule, mis à jour
   via l'API Workflows) et retourne les nouveaux biens en sortie d'exécution —
   consultable dans l'historique du workflow dans Studio.
5. À chaque exécution, il envoie une notification Slack (via l'incoming
   webhook du secret workspace `SLACK_WEBHOOK_URL`) : résumé du tour, liste
   des nouveautés le cas échéant, et lien vers l'exécution dans Studio.
6. Les biens marqués « Vendu » ou « Loué » sont enregistrés mais pas signalés.

Le premier run sert de référence (baseline) : il n'annonce rien.

## Exécution manuelle

Input par défaut `{}`. Avec `{"force_baseline": true}`, l'état connu est
écrasé sans rien annoncer (utile après un changement de périmètre). Avec
`{"test_notification": true}`, un message de test est envoyé sur Slack.

## Structure

- `worker/entrypoints/worker.py` : démarre le worker et enregistre les workflows.
- `worker/workflows/om_immo.py` : workflow, activités (fetch, état), parsing.
- `tests/test_om_immo.py` : tests du parsing et de la logique de diff.
- `Dockerfile` : image du worker pour le déploiement managé Mistral.
