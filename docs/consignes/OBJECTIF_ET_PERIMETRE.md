# Objectif et périmètre

## Objectif

Préparer une simulation historique réaliste des séjours de l’Hôtel Azur, puis permettre son exploitation dans le dashboard sans altérer les données ou l’agent existants.

## Période

Du 24 novembre 2025 au 23 novembre 2026 inclus, soit 365 jours. Les dates correspondent au périmètre historique convenu dans les conversations.

## Hôtel simulé

- Hôtel fictif 4 étoiles à Carnon, Hérault.
- Capacité : 60 chambres, réparties entre 30 Standard, 20 Supérieure et 10 Suite Vue Mer.
- Les caractéristiques et tarifs connus sont détaillés dans `REGLES_HOTEL.md`.

## Jeu de données souhaité

- Séjours réalisés, annulations et quelques no-shows avec statuts clairement séparés.
- Réservations individuelles, familles, groupes, séminaires et événements.
- Dates de réservation antérieures au séjour, avec durées et montants cohérents.
- Inventaire journalier par catégorie calculé à partir des séjours réellement réalisés.
- Indicateurs d’occupation mensuels et contrôles de capacité.

## Intégration

La piste retenue dans le dernier échange est un générateur Apps Script isolé créant cinq onglets dédiés : `SIM_Reservations`, `SIM_Clients`, `SIM_Inventaire`, `SIM_Occupation` et `SIM_Controles`. Aucun onglet métier existant ne doit être modifié par la génération.

L’intégration éventuelle au dashboard est une étape distincte, après examen du code réel et validation des données. Une simulation ne doit jamais être présentée comme un historique réel.
