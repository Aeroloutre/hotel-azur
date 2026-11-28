# Hôtel Azur V6 — périmètre consolidé

Ce document rassemble les demandes et décisions formulées dans les conversations reprises. Il sert de référence pour la nouvelle version. Les fichiers V5.5 restent des sources de référence et ne sont pas modifiés.

## Direction de la nouvelle version

Construire un véritable agent de gestion hôtelière, entièrement gratuit à construire et à exploiter dans les limites des services retenus, qui tourne sur le PC Windows 11 de l’utilisateur. La cible n’est pas une simple substitution de Gemini dans Apps Script : l’agent doit pouvoir sélectionner des outils métier, vérifier leurs résultats, conserver l’état des dossiers et passer à une validation humaine lorsqu’une règle ou une information manque.

Piste technique discutée : modèle local via Ollama, service métier Python/FastAPI, stockage SQLite, Gmail API pour lire les demandes et créer des brouillons, dashboard dédié et authentification intégrée. Qwen3 4B a été proposé comme premier candidat, sans validation sur la machine. Le modèle exact de la Radeon et sa mémoire vidéo ne sont pas encore connus. Une exécution CPU doit rester possible si l’accélération GPU n’est pas compatible.

Aucun abonnement ou appel API IA payant ne doit être nécessaire. Le coût zéro et la compatibilité matérielle devront être vérifiés avant d’installer les composants.

## Fonctions attendues

### Agent et suivi des demandes

- Surveiller la boîte Gmail et prendre en charge toutes les demandes hôtelières, y compris les demandes inhabituelles.
- Consulter les informations officielles de l’hôtel, les tarifs, les chambres, les offres et les règles configurées.
- Distinguer données certaines, données manquantes et demandes hors référentiel.
- Calculer les montants dans un moteur déterministe; l’IA ne décide jamais des prix.
- Créer les brouillons de réponse dans le fil Gmail d’origine.
- Garder une validation humaine avant toute réponse envoyée ou réservation confirmée.
- Assurer déduplication, journalisation, reprise après erreur, état explicite des dossiers et prévention des doubles brouillons.
- Permettre la gestion des demandes, erreurs, devis, réglages et journaux depuis le dashboard.

### Dashboard et documents

- Accueil orienté réception et gestion quotidienne; navigation latérale claire.
- Demandes prioritaires, état des brouillons, erreurs et dernières opérations visibles dans le dashboard.
- Journal technique consultable et filtrable dans l’interface, sans devoir ouvrir la feuille de calcul.
- Référentiels et réglages accessibles dans un second plan.
- PDF de devis plus propre, visuel et complet, avec identité cohérente, client, séjour, détail par nuit, prestations, taxes, remise, total, conditions et statut indicatif.
- Le devis n’est pas une réservation et ne confirme pas la disponibilité.

### Règles commerciales validées

- Nuit offerte : quatrième nuit gratuite après trois nuits payées, en basse saison uniquement, clientèle individuelle uniquement.
- La remise concerne précisément le prix de la quatrième nuit.
- Un séjour traversant une autre saison ne devient pas automatiquement admissible.
- Surclassement envisageable à partir de quatre nuits consécutives, sous réserve de disponibilité et de validation humaine.
- Nuit offerte et surclassement ne sont pas cumulables. Si les deux sont admissibles, présenter le choix pour arbitrage humain.

Les règles et périodes effectivement configurées dans les sources V5.5 restent à auditer avant toute migration.

### Historique synthétique et dashboard

- Période historique uniquement : du 24/11/2025 au 23/11/2026 inclus.
- Données synthétiques signalées explicitement comme fictives.
- Réservations individuelles, familles et groupes; séjours réalisés, annulations et quelques no-shows; dates de réservation distinctes des dates de séjour.
- Capacité : 30 Standard, 20 Supérieure, 10 Suites Vue Mer; maxima par chambre : 2, 2 et 4 personnes.
- Aucun dépassement de capacité par catégorie et par nuit.
- Seules les nuitées réellement occupées alimentent l’occupation historique. Les annulations ne consomment pas l’inventaire réalisé.
- Cinq ensembles isolés envisagés : `SIM_Reservations`, `SIM_Clients`, `SIM_Inventaire`, `SIM_Occupation`, `SIM_Controles`.
- Afficher taux d’occupation historique, chambres occupées/disponibles, occupation par catégorie, arrivées/départs, groupes et statistiques mensuelles.
- La V1 Excel signalée dans l’historique comportait des dépassements de capacité par chambre : ne pas l’importer.

## Ce que la source V5.5 apporte déjà

- Apps Script V8, Gemini, Gmail avancé, Sheets et dashboard HTML.
- Gestion de demandes, journaux, devis PDF, référentiels et authentification intégrée.
- Création de brouillons sans envoi automatique.
- Inventaire manuel optionnel, désactivé par défaut et considéré comme inconnu si absent ou périmé.
- Données V3/V4 dans les feuilles métier.

La source n’est pas encore une application autonome locale : l’IA dépend de Gemini et le backend de Google Apps Script. Le dashboard V5.5 ne semble pas inclure le registre historique synthétique ni ses vues statistiques.

## Plan de construction

1. Protéger les sources V5.5 et en établir l’inventaire exact.
2. Vérifier les règles d’offres, le calcul de petit-déjeuner, les PDF, les statuts, la reprise de brouillons, les doublons et l’authentification.
3. Créer une base V6 distincte; établir le schéma des chambres, tarifs, demandes, devis, réservations et événements.
4. Construire d’abord le moteur métier et la simulation déterministe avec contrôles de capacité.
5. Construire le service local et l’adaptateur Gmail à privilèges minimaux; aucun envoi automatique.
6. Refaire/adapter le dashboard avec accueil de gestion, journal intégré, dossiers, devis, historique et paramètres.
7. Vérifier l’installation locale, l’authentification, les sauvegardes et la reprise après redémarrage.

## Points à vérifier avant arbitrage technique final

- Modèle Radeon exact, mémoire vidéo et performances CPU disponibles.
- Mode d’accès souhaité au dashboard quand le PC est allumé (local uniquement ou accès à distance).
- Capacité à utiliser les identifiants OAuth Gmail existants pour une application locale.
- Le fichier `appsscript.json` déclare `access: ANYONE_ANONYMOUS`; le nouveau service devra avoir une authentification effective et ne pas exposer de données ou d’actions sans session valide.
- Le code V5.5 et les secrets/paramètres actuels ne sont pas tous fournis. Aucun identifiant ni secret ne doit être copié dans le dépôt.
- Le correctif V5.4 au décodage Base64 Gmail avait été préparé dans un échange, mais son déploiement dans la source fournie n’est pas confirmé.

## Matériel confirmé par les captures (25/11/2026)

- Windows 11.
- AMD Ryzen 5 5600H, 6 cœurs / 12 processeurs logiques.
- 16 Go de RAM installée, environ 15,4 Go utilisables; capture au repos : 8,8–8,9 Go utilisés.
- GPU intégré `AMD Radeon(TM) Graphics`, mémoire dédiée 496 Mo et mémoire partagée jusqu’à 7,7 Go.
- Le dashboard sera présenté localement sur ce PC; un accès distant n’est pas demandé.

Conséquence : application web liée à `127.0.0.1`, sans hébergement payant. Le modèle sera choisi avec une priorité à une taille compacte et un contexte court; l’exécution CPU est la référence, avec accélération Radeon testée en option. Même un modèle 4B annoncé autour de 3,3–4,0 Go peut devenir serré vu la mémoire déjà utilisée au repos; il faudra mesurer le temps de réponse et l’usage RAM avant de le retenir.
