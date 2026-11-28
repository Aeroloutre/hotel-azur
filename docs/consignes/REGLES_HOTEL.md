# Règles Hôtel Azur connues

## Capacités et tarifs de base

| Catégorie | Stock | Capacité par chambre | Basse saison | Haute saison |
|---|---:|---:|---:|---:|
| Standard | 30 | 2 personnes | 120 €/nuit | 180 €/nuit |
| Supérieure | 20 | 2 personnes | 160 €/nuit | 230 €/nuit |
| Suite Vue Mer | 10 | 4 personnes | 240 €/nuit | 320 €/nuit |

Le calendrier exact des saisons et les tarifs officiels doivent être repris des onglets de configuration réels; ces valeurs sont des éléments de contexte provenant du brief, pas un remplacement du référentiel opérationnel.

## Décisions commerciales explicitement validées

- Quatrième nuit offerte : basse saison (`low`).
- Clientèle admissible : individuelle (`individual`).
- Nuit offerte et surclassement ne se cumulent pas (`no`).

Appliquer une offre uniquement si les dates, la durée, le type de chambre et les conditions sont tous conformes au référentiel officiel. Ne pas inventer de conditions manquantes.

## Simulation

- Ne jamais dépasser 30 Standard, 20 Supérieure et 10 Suites pour une même nuit.
- Respecter la capacité maximale d’occupants par chambre.
- Les séjours réalisés seuls alimentent l’occupation historique. Les annulations ne consomment pas l’inventaire réalisé. Le traitement financier des no-shows doit être explicite et ne doit pas les compter comme chambres occupées, sauf règle métier confirmée.
- Garder date de réservation, dates de séjour et statut distincts.
- Toutes les lignes générées doivent porter une marque claire de simulation/fictivité.

## Sécurité de l’agent

Aucun envoi automatique de Gmail, aucune confirmation automatique de réservation et aucun déclencheur automatique. Les réponses clients restent des brouillons dans les conversations d’origine. Le générateur de simulation ne doit pas appeler Gmail ni Gemini.
