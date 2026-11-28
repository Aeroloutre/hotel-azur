# Diagnostic du classeur — 25/11/2026

Les informations ci-dessous proviennent d’un diagnostic partagé dans la conversation, pas d’un accès direct au Google Sheet.

## Onglets et volumes observés

- `Demandes`: 9 lignes, 21 colonnes.
- `Demandes_V3`: 5 lignes, 36 colonnes.
- `Journal_V3`: 74 lignes, 8 colonnes.
- `Parametres_V3`: 25 lignes, 3 colonnes.
- `Hotel_V3`: 21 lignes, 5 colonnes.
- `Chambres_V3`: 4 lignes, 5 colonnes.
- `Tarifs_V3`: 28 lignes, 10 colonnes.
- `Periodes_V3`: 548 lignes, 11 colonnes.
- `Prestations_V3`: 4 lignes, 9 colonnes.
- `Taxes_V3`: une ligne d’en-têtes, 7 colonnes.
- `Inventaire_V3`: une ligne d’en-têtes, 6 colonnes; décrit comme vide.
- `FAQ_V3`: une ligne d’en-têtes, 6 colonnes.
- `Offres_V3`: 3 lignes, 17 colonnes.
- `Devis_V4`: 3 lignes, 32 colonnes.
- `Demandes_speciales_V5`: 11 lignes, 6 colonnes.

Le résumé partagé indique que `Demandes_V3` et `Devis_V4` ont des données à préserver, et que les onglets de configuration, journaux et brouillons doivent rester intacts. Vérifier ces éléments dans les sources à jour avant toute écriture.

## Blocage technique du traitement Gmail partagé

Dans un journal du 24/11/2026, deux emails ont été analysés avec Gemini (HTTP 200) et une demande enregistrée, puis la création/vérification du brouillon a échoué avec `Corps Gmail invalide : caractères non autorisés dans le contenu encodé`, dans `decodeBase64UrlV3_`.

Un correctif V5.4 avait été préparé dans la conversation (lecture du corps décodé via GmailApp et tolérance aux valeurs déjà décodées), mais sa présence dans le projet et son déploiement effectif ne sont pas établis ici. Ne pas écraser ni remplacer le code de production sans inspection et sauvegarde.

## Limite de ce relevé

Le dossier ne contient ni export récent du classeur, ni source `Code.gs`, ni dashboard. Les noms et volumes sont un instantané daté; les vérifier contre les fichiers et le Sheet actuels.

## Sources V5.5 fournies ensuite

Des copies de travail des trois fichiers fournis sont conservées dans `../Sources/`; les originaux n’ont pas été modifiés.

- `hotel_azur_Code_V5_5_devis_automatique_petit_dejeuner.gs` annonce la version 5.5.0. Il référence les onglets métier V3/V4, dont `Demandes_V3`, `Inventaire_V3` et `Devis_V4`. Le schéma de l’inventaire est `Date`, `Type chambre`, `Nombre total`, `Nombre réservé`, `Stop vente`, `Mis à jour le`.
- `Dashboard_Hotel_Azur_V5_5.html` expose le suivi des demandes, les devis et les paramètres; aucune vue de registre historique des réservations simulées n’a été repérée dans les zones examinées.
- `appsscript.json` déclare le runtime V8, le service Gmail avancé et les scopes Gmail, Sheets, Apps Script, documents et Drive. La web app est configurée `executeAs: USER_DEPLOYING`, `access: ANYONE_ANONYMOUS`; l’application implémente aussi son propre écran/session d’authentification. Cette configuration doit être comprise et validée avant toute modification de déploiement ou de sécurité.

Le script inclut un contrôle de disponibilité optionnel fondé sur l’inventaire manuel (`USE_MANUAL_INVENTORY`, désactivé par défaut). Les lignes de l’inventaire sont considérées inconnues si elles manquent ou sont trop anciennes. Le générateur de simulation doit rester isolé et ne pas activer automatiquement cette option.
