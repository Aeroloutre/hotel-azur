# Prompt de reprise — Hôtel Azur

Inspecte d’abord les fichiers réellement présents dans ce projet et identifie le code Apps Script, le dashboard, les schémas de feuilles et les règles déjà implémentées. Le dossier de reprise décrit un instantané de conversation; il ne remplace jamais les sources actuelles.

## Objectif

Construire une simulation clairement fictive du 24/11/2025 au 23/11/2026, puis préparer une intégration réversible au dashboard. Le dernier choix de mise en œuvre exprimé est un générateur Apps Script qui crée cinq onglets isolés : `SIM_Reservations`, `SIM_Clients`, `SIM_Inventaire`, `SIM_Occupation`, `SIM_Controles`.

## Règles

- Préserver les feuilles existantes et leurs données; ne pas toucher aux demandes, devis, journaux, configuration ou brouillons Gmail.
- Ne pas appeler Gmail ou Gemini depuis le générateur; ne créer aucun déclencheur.
- Ne confirmer aucune réservation et n’envoyer aucun email.
- Respecter les stocks (30 Standard, 20 Supérieure, 10 Suites), les capacités (2, 2, 4) et les règles tarifaires réelles découvertes dans le projet.
- Traiter les séjours réalisés, annulations et no-shows séparément. N’inclure dans l’occupation réalisée que les nuitées effectivement occupées.
- Utiliser des dates de réservation antérieures au séjour et vérifier les relations entre clients, réservations et inventaire.
- Décisions commerciales validées : quatrième nuit offerte en basse saison; clientèle individuelle; non-cumul avec surclassement. Confirmer les conditions détaillées à partir du référentiel avant application.
- Les données synthétiques doivent porter une marque explicite de simulation.

## Procédure

1. Présenter un diagnostic précis des sources et du schéma actuel.
2. Repérer toute simulation déjà importée ou tout onglet `SIM_*` existant; ne rien écraser.
3. Proposer le schéma et expliquer les hypothèses qui ne sont pas confirmées.
4. Produire un générateur déterministe et réexécutable sans doublons, ou qui s’arrête clairement si ses onglets de sortie existent déjà.
5. Vérifier les capacités chaque nuit, les occupants/chambre, les dates, les montants, les statuts, l’inventaire et les totaux mensuels.
6. Préparer l’intégration dashboard séparément et réversiblement, seulement après compatibilité vérifiée.
7. Rapporter exactement les fichiers modifiés et les contrôles effectués.

Commence par l’inspection; ne prétends pas écrire dans Google Sheets si aucun accès direct n’est disponible. Ne lance pas de traitement Gmail.
