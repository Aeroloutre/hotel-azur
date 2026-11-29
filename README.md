# Hôtel Azur — réception & brouillons d’emails assistés par IA

Dashboard de réception d’un hôtel 4★ fictif (Carnon, Hérault) et agent qui lit les demandes clients dans Gmail et prépare des **brouillons de réponse** dans le fil d’origine, avec un devis PDF quand c’est possible. **Aucun email n’est jamais envoyé automatiquement** : tout reste en brouillon, à relire par un humain.

Tout est gratuit : API IA en offre gratuite (Gemini, Groq), Vercel Hobby, Turso Free.

## Comment l’agent rédige un brouillon

```
Gmail ──► 1. Analyse (IA, JSON)      intention, langue, dates, voyageurs, TOUTES les questions posées
          2. Faits (code, sans IA)   référentiel de l’hôtel, dispo nuit par nuit, prix exacts, devis PDF
          3. Rédaction (IA)          email naturel, dans la langue du client, limité aux faits fournis
          4. Contrôle (code)         chaque question couverte, faits sourcés,
                                     montants/dates/offres/pièces jointes vérifiés → sinon 1 réécriture,
                                     puis signalé pour validation humaine
      ──► brouillon Gmail dans le fil + dossier dans le dashboard (« À valider » / « À qualifier »)
```

L’IA ne fixe jamais un prix : les montants viennent du moteur de tarifs (`app/pricing.py`). Les prompts sont dans [`app/prompts.py`](app/prompts.py) : c’est là qu’on ajuste le ton.

**Fournisseurs IA** : Gemini et Groq sont essayés selon l’ordre défini par `AZUR_LLM_PROVIDERS` (ou les réglages distincts `AZUR_LLM_ANALYZER` et `AZUR_LLM_WRITER`). Si un fournisseur échoue ou atteint son quota, le suivant configuré prend le relais. L’application utilise les API distantes et ne prend pas en charge de modèle local.

## Démarrer en local

Il faut une clé gratuite : [Gemini](https://aistudio.google.com/apikey) et/ou [Groq](https://console.groq.com/keys).

```bash
cp .env.example .env          # puis renseigner GEMINI_API_KEY et/ou GROQ_API_KEY
```

**Avec Docker** (le plus simple) :

```bash
docker compose up -d --build
```

Le dashboard est sur http://127.0.0.1:8765. Les données sont dans `data/`, montées dans le conteneur.

**Sans Docker** (Python 3.12) :

```bash
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/uvicorn app.main:app --port 8765
```

Au premier lancement sur une base vide, un code de configuration s’affiche dans le terminal pour créer le compte.

### Connecter Gmail

Il faut un client OAuth « Application de bureau » (Google Cloud, API Gmail activée), enregistré sous `credentials.json`. Ensuite :

```bash
.venv/bin/python scripts/gmail_auth.py
```

Cette commande crée `token.json`. Droits demandés : lecture + brouillons, jamais l’envoi.

**Quels emails sont traités ?** Tous ceux dont l’objet contient « hotel azur », quelles que soient les majuscules, les accents ou le séparateur (« Hôtel Azur », « HOTEL-AZUR », « hotelazur »…), hors spam, corbeille et emails envoyés par la boîte. Hors mode test, seuls les 30 derniers jours sont regardés. En mode test (`AZUR_TEST_MODE_ONLY=TRUE`), l’objet doit en plus contenir `AZUR_TEST_BATCH_MARKER`. Le traitement se lance avec le bouton **Analyser les nouveaux emails**.

## Déployer sur Vercel

1. **Base de données (Turso, gratuit)** : la base SQLite locale y est copiée telle quelle, avec le compte, les réservations et l’historique.
   ```bash
   brew install tursodatabase/tap/turso && turso auth signup
   ```
   ```bash
   sqlite3 data/hotel_azur.sqlite3 "PRAGMA wal_checkpoint(TRUNCATE);"
   ```
   ```bash
   cp data/hotel_azur.sqlite3 /tmp/hotel-azur.db && turso db import /tmp/hotel-azur.db
   ```
   ```bash
   turso db show --url hotel-azur && turso db tokens create hotel-azur
   ```
2. **Identifiants Gmail pour Vercel** :
   ```bash
   .venv/bin/python scripts/gmail_auth.py --print-env
   ```
3. Sur [vercel.com/new](https://vercel.com/new), importer le dépôt GitHub (FastAPI est détecté tout seul via `app/main.py`), puis ajouter ces variables d’environnement :

   | Variable | Valeur |
   |---|---|
   | `GEMINI_API_KEY`, `GROQ_API_KEY` | clés gratuites (au moins une) |
   | `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN` | sortie de l’étape 2 |
   | `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN` | sortie de l’étape 1 |
   | `AZUR_SESSION_SECRET` | une longue chaîne aléatoire |
   | `AZUR_TEST_MODE_ONLY`, `AZUR_TEST_BATCH_MARKER` | comme dans `.env` |
   | `AZUR_SETUP_CODE` | seulement si la base Turso est vide (création du premier compte) |

4. Deploy. On se connecte avec le même compte qu’en local.

## Tester la qualité des réponses

```bash
.venv/bin/python -m pytest -q
```

Ces tests ne font aucun appel réseau : le LLM est simulé.

```bash
.venv/bin/python scripts/eval_drafts.py --limit 10
```

Cette évaluation utilise de vrais appels IA, sans Gmail. `--fixtures tests/fixtures/realistic_emails.json` lance 12 emails réalistes, avec l’ancienne réponse en regard pour comparer. Elle passe sur les scénarios de `tests/fixtures/agent_email_eval.json` (réservation, famille, groupe, spa, réclamation, langues étrangères…) et écrit dans `data/evals/` un rapport avec chaque réponse complète, le taux de couverture des questions, les formulations interdites détectées et les contrôles qualité. Les quotas peuvent être limités : avancer par petits lots.

## Structure

```
app/
  main.py        API du dashboard (FastAPI) — point d’entrée Vercel
  agent.py       pipeline analyse → faits → rédaction → contrôle
  prompts.py     consignes de style et de fiabilité données à l’IA
  llm.py         client IA Gemini / Groq avec bascule
  inbox.py       relève Gmail → dossiers → brouillons (anti-doublon en base)
  gmail.py       lecture des fils et création des brouillons (jamais d’envoi)
  quoting.py     disponibilité + prix + devis PDF (chemin unique)
  pricing.py     moteur de tarifs déterministe (saisons, offres, taxes)
  inventory.py   stock nuit par nuit
  database.py    SQLite local ou Turso (même SQL)
  simulation.py, forecast.py   historique et prévisionnel fictifs du dashboard
  pdf.py, documents/           devis et cartes spa / restaurant
web/             dashboard (HTML/CSS/JS sans build)
docs/            cahier des charges, règles de l’hôtel, objectifs de l’agent
scripts/         connexion Gmail, évaluation de l’agent
```

Les données de l’hôtel (clients, réservations, historique) sont **fictives**.
