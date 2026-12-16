# agent_immo_gblx

Veille immobilière OM-IMMO pour Gembloux et les villages dans un rayon de 8 km
(Chastre, Walhain-Saint-Paul, Tongrinne, Thorembais-Saint-Trond, Onoz…) : un workflow Mistral
Studio qui vérifie plusieurs fois par jour (6:00 puis 9:13, 12:13, 15:13,
18:13, heure de Bruxelles) les biens à vendre chez deux agences, OM-IMMO
(om-immo.be) et Immo Villages (immovillages.com), (maisons, appartements, immeubles de rapport, terrains,
commerces/bureaux, entrepôts/garages) sur
[om-immo.be](https://om-immo.be) et signale les nouveautés.

## Fonctionnement

1. Un schedule (cron `0 6 * * *` et `13 9-18/3 * * *`, Europe/Brussels)
   démarre le workflow `om-immo-gembloux-watch`.
2. Il télécharge les 6 catégories « Ventes » du site (maisons, appartements,
   immeubles de rapport, terrains, commerces/bureaux, entrepôts/garages).
3. Il garde les biens situés dans Gembloux et les villages dans un rayon de 8 km
(Chastre, Walhain-Saint-Paul, Tongrinne, Thorembais-Saint-Trond, Onoz…) : Gembloux, Lonzée,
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
