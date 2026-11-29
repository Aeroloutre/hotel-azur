# Hôtel Azur — contexte projet et règles de travail

## Mission

Hôtel Azur est un hôtel **fictif 4 étoiles à Carnon (Hérault)**, créé pour un projet de cours et une démonstration sur PC Windows. Le dépôt combine dashboard de réception et agent Gmail : analyser le message et son fil, consulter les données métier, calculer un devis PDF et préparer un brouillon dans le fil d’origine. Toutes les réservations, clients et statistiques sont fictifs ; ne pas les présenter comme réels.

Le résultat visé est un outil simple et crédible, avec des réponses naturelles, chaleureuses et professionnelles. L’agent doit comprendre l’ensemble de la demande, répondre à chaque question dans la langue du client, ne pas répéter et demander seulement les informations manquantes.

## Référentiel Hôtel Azur

- **60 chambres** : 30 Standard (maximum 2 personnes), 20 Supérieures (2), 10 Suites Vue Mer (4).
- **Standard** : 20 m², lit double 160 cm, douche privative, bureau, climatisation, Wi-Fi, coffre-fort.
- **Supérieure** : 26 m², lit king size 180 cm, coin lecture, douche privative, plateau de courtoisie, climatisation, Wi-Fi, coffre-fort.
- **Suite Vue Mer** : 40 m², lit king size 180 cm et canapé-lit double, chambre séparée, salon distinct, balcon avec vue mer garantie, salle de bain, climatisation, Wi-Fi. La vue mer est garantie uniquement dans cette catégorie.
- Tarifs configurés par chambre et par nuit : Standard 120/180 €, Supérieure 160/230 €, Suite Vue Mer 240/320 € en basse/haute saison. Le calendrier actif détermine la saison ; vérifier la base avant tout calcul.
- Petit-déjeuner : 15 € adulte, 8 € enfant. Taxe de séjour : 2,50 € par adulte et par nuit, plafonnée à 7 nuits ; enfants exonérés. Parking : 15 € par place et par nuit dans le scénario, disponibilité physique à confirmer.
- Lit bébé gratuit sur demande en Standard ou Supérieure ; le bébé ne compte pas dans la capacité de la chambre.
- Réception 24 h/24 ; arrivée à partir de 15 h, départ avant 11 h. Quatrième nuit offerte pour un séjour individuel d’au moins 4 nuits toutes en basse saison. Surclassement possible à partir de 4 nuits, sous réserve de stock et de validation humaine. Les deux offres ne se cumulent pas.
- Restaurant à la carte, sans formule déjeuner/dîner ni menu enfant ; réservation de table recommandée. Spa : réservation recommandée pour les soins, accès bien-être sur réservation, âge minimum 16 ans, annulation gratuite jusqu’à 24 h avant puis 50 % facturés.
- L’annulation de chambre configurée (gratuite jusqu’à 48 h avant, puis première nuit facturée ; première nuit en cas de no-show) est une **hypothèse fictive**.

La base active fait foi pour tarifs, saisons, stock, offres et prestations. Ne pas ajouter de caractéristiques ni transformer une hypothèse fictive en règle réelle.

## Architecture et règles impératives

Flux : Gmail → analyse structurée (intention, langue, dates, personnes, questions, historique) → faits et stock vérifiés par nuit → devis si complet → rédaction et contrôles → brouillon dans le fil → suivi « À valider »/« À qualifier ».

Fichiers clés : `app/prompts.py` (style), `app/agent.py` (analyse/orchestration), `app/llm.py` (modèles), `app/inbox.py` (traitement/dédoublonnage), `app/gmail.py` (Gmail/brouillons), `app/quoting.py`, `app/pricing.py`, `app/inventory.py` (faits, prix, stock), `app/pdf.py` (PDF), `app/database.py` (SQLite/Turso), `app/main.py` (FastAPI), `web/` (dashboard).
- **Jamais d’envoi automatique**, de réservation confirmée automatiquement ou d’affirmation commerciale sans vérification. Le modèle ne fixe ni prix ni stock. Les incertitudes passent en validation humaine. Aucun montant nuit par nuit dans le mail quand il figure déjà dans le devis joint ; aucune pièce jointe annoncée si elle n’existe pas.

## Dashboard, modèle et qualité

Le dashboard suit demandes, arrivées/départs, réservations, clients, devis, réglages, cartes, statuts et erreurs. Préserver authentification, limites de capacité, historique et anti-doublons.

Le dépôt prévoit Gemini/Groq et Ollama comme option locale ; consulter la configuration effective avant d’annoncer quel modèle fonctionne. Les quotas gratuits varient. PC cible connu : Windows 11, Ryzen 5 5600H, 16 Go RAM, Radeon intégrée ; mesurer temps de réponse et mémoire. Le fonctionnement principal visé est local ; Vercel/Turso sont des options.

Les tests unitaires sont hors ligne avec IA simulée ; `scripts/eval_drafts.py` évalue avec l’IA sans Gmail. Pour un test Gmail réel, utiliser un expéditeur différent du compte connecté, puis vérifier Cas 2, le premier brouillon, le fil, les faits et les pièces jointes. Un jeu utilisé pour corriger le code n’est plus indépendant. Évaluer exactitude, couverture des questions, naturel, personnalisation et engagements sûrs.

## Travail dans ce dépôt

Ce clone `hotel-azur` sur `main` est le dépôt de travail. L’ancien dossier `Hotel_Azur_V6` est séparé et non synchronisé : comparer et migrer explicitement avant de considérer leurs codes équivalents. Lire les documents métier dans `docs/consignes/` avant tout changement. Préserver les modifications existantes et vérifier Git avant édition.

Quand du code doit être publié, faire un commit clair et le pousser sur `main`, comme demandé par l’utilisateur. Ne jamais versionner `.env`, `credentials.json`, `token.json`, clés API, jetons OAuth, courriels ou base locale (`data/`). Vérifier `.gitignore` et le diff avant chaque commit. Ne pas envoyer de courriels, déployer ou toucher aux données réelles sans demande explicite.
