# L'Armoire Commune — Backend API

API REST pour la gestion du partage d'objets communautaires à Dijon.

## Installation et déploiement

### Docker (recommandé)

```bash
cp .env.example .env        # configurer SECRET_KEY et superUserPassword
docker-compose up -d --build
```

L'API est exposée sur le port **80** : `http://localhost`

Les données sont persistées dans `./data` (bind mount — survit à un `docker-compose up -d --build`, seule l'image applicative est reconstruite).

Au démarrage, `entrypoint.sh` exécute dans l'ordre :
1. **Restauration automatique** — si `./data/database.db` est absent ou vide et qu'un backup existe dans `../db_backups`, le plus récent est restauré avant tout.
2. **Migration additive** (`migrate.py`) — ajoute les tables/colonnes manquantes déclarées dans les modèles, sans jamais supprimer ni renommer de données. Évite qu'un changement de modèle (ex: nouveau champ) fasse planter le démarrage sur une base déjà peuplée.
3. **Seed** (`seed.py`) — no-op si un admin existe déjà.

### Sauvegardes automatiques (hors docker)

Un script de sauvegarde à chaud (`scripts/backup_db.py`, via `sqlite3.Connection.backup()`, cohérent même en écriture concurrente) écrit des snapshots horodatés dans `../db_backups` — **en dehors** du dossier `./data` et du repo git, pour survivre à une suppression accidentelle de l'un ou l'autre. Rétention par défaut : 7 jours.

À configurer une fois sur le serveur via `crontab -e` :

```cron
0 * * * * cd /home/ubuntu/armoire_commune/armoire_commune_backend && /usr/bin/python3 scripts/backup_db.py >> ../db_backups/backup.log 2>&1
```

Coût négligeable pour une base de cette taille (quelques ms, quelques Ko/backup).

### Purges RGPD (conservation 3 ans)

`scripts/purge_rgpd.py` supprime les données de plus de 3 ans (durée annoncée dans la politique de confidentialité de l'app). Deux tâches, une ligne de crontab chacune :

- `reservations` : réservations **terminées ou annulées** dont la date de fin a plus de 3 ans.
- `users` : membres dont `adhesion_fin` a plus de 3 ans. Épargnés : admins, comptes sans `adhesion_fin`, membres avec une réservation en cours. Favoris, historique, lieux, notifications et inscriptions sont supprimés ; leurs réservations restantes sont détachées (`user_id` NULL), comme pour `super-delete`.

- `prevenir` : mail de préavis aux membres que la prochaine purge `users` supprimera (7 jours plus tard avec des crons hebdomadaires). Même connexion SMTP que le script d'inscription (`MAIL_USER`, `MAIL_PASS` : charger `/home/ubuntu/.inscriptions.env`). Se réadhérer avant la date suffit à garder son compte. `--rattrapage` (une seule fois) prévient aussi ceux déjà au-delà de 3 ans.

Test sans rien supprimer ni envoyer : `python3 scripts/purge_rgpd.py users --dry-run` (idem `prevenir`). Les statistiques sont calculées depuis les réservations : elles ne couvrent donc plus que les 3 dernières années. Les sauvegardes gardent 7 jours : les données purgées y disparaissent ensuite.

```cron
0 3 * * 0 cd /home/ubuntu/armoire_commune/armoire_commune_backend && set -a && . /home/ubuntu/.inscriptions.env && set +a && /usr/bin/python3 scripts/purge_rgpd.py prevenir >> ../db_backups/purge.log 2>&1
0 4 * * 0 cd /home/ubuntu/armoire_commune/armoire_commune_backend && /usr/bin/python3 scripts/purge_rgpd.py reservations >> ../db_backups/purge.log 2>&1
5 4 * * 0 cd /home/ubuntu/armoire_commune/armoire_commune_backend && /usr/bin/python3 scripts/purge_rgpd.py users >> ../db_backups/purge.log 2>&1
```

### Rapport de santé quotidien (mail)

`scripts/health_report.sh` vérifie le démon Docker, le conteneur, la réponse HTTP, que `DATABASE_URL` pointe bien dans `/data`, le contenu de la base, la fraîcheur des backups, disque/RAM et les erreurs applicatives des dernières 24h. Le sujet du mail passe en `ALERTE` dès qu'un point est KO.

Prérequis : `msmtp` configuré dans `/etc/msmtprc`. Test sans envoi : `sudo bash scripts/health_report.sh --dry-run`.

À ajouter dans la crontab **root** (`sudo crontab -e`, accès docker nécessaire) :

```cron
0 7 * * * cd /home/ubuntu/armoire_commune/armoire_commune_backend && bash scripts/health_report.sh destinataire@exemple.fr >> ../db_backups/health.log 2>&1
```

### Inscription automatique des adhérents (mails Yapla)

`scripts/inscriptions_mail.py` lit les mails « InfosAdhesionApp » de la boîte contact (dossier Gmail `Numérique/Adhésion`) et appelle `POST /integrations/adhesion` pour chacun :

| Situation | Effet |
|---|---|
| Adresse inconnue | **Création du compte** (prénom, nom, email, téléphone, type d'adhésion), mot de passe temporaire `prénomJourMois` en minuscules, sans accent ni tiret (ex. `clement0412` pour une adhésion un 4 décembre) |
| Adresse déjà connue (réadhésion) | **Recrédit** : crédits remis à 60 (0 pour Ateliers / Soutien), type et téléphone mis à jour, mot de passe inchangé |

Le mail doit contenir, une valeur par ligne : prénom, nom (**obligatoires** : sans eux le mail reste en place et est signalé), email, téléphone, date de fin, type d'adhésion, date d'adhésion. Le « mot de passe temporaire » du mail Yapla n'est pas lu : le script génère un mot de passe aléatoire (8 caractères lisibles) et l'envoie par mail à l'adhérent à la création du compte (variables `MAIL_SMTP_HOST`, `MAIL_FROM_NAME`, `SEND_WELCOME`).

| Type Yapla | Droits | Crédits |
|---|---|---|
| 1 - Solidaire | complets | 60 |
| 2 - Standard | complets | 60 |
| 3 - Bienfaiteur·ice / Structure | complets | 60 |
| 4 - Ateliers / Soutien | application accessible, pas d'emprunt | 0 |

Configuration : `ADHESION_API_KEY` dans le `.env` du backend **et** dans l'environnement du script (voir l'en-tête du script pour `MAIL_USER`, `MAIL_PASS`, `API_URL`…). Test sans rien écrire : `python3 scripts/inscriptions_mail.py --dry-run`.

Cron à la fréquence maximale (toutes les minutes ; `flock` évite deux exécutions simultanées) :

```cron
* * * * * cd /home/ubuntu/armoire_commune/armoire_commune_backend && set -a && . ./.env.inscriptions && set +a && flock -n /tmp/inscriptions_mail.lock /usr/bin/python3 scripts/inscriptions_mail.py >> ../db_backups/inscriptions.log 2>&1
```

(`.env.inscriptions` contient `MAIL_USER`, `MAIL_PASS`, `ADHESION_API_KEY`, `API_URL=http://localhost`.) Pensez à **remplacer l'ancienne ligne de crontab** du serveur par celle-ci.

### Développement local

```bash
pip install -r requirements.txt
python seed.py          # initialise la BDD avec des données de test
uvicorn main:app --reload
```

L'API est accessible sur `http://127.0.0.1:8000`.  
La documentation interactive est disponible sur `/docs`.

---

## Cycle de réservation

- **Retrait** : jeudi ou vendredi au point relais
- **Retour** : lundi, mardi ou mercredi de la semaine suivante
- **Durée** : 1, 2 ou 3 semaines (le champ `nb_semaines` est obligatoire)
- **Clôture : on peut réserver un jeudi jusqu'au mercredi 16h (heure de Paris) qui le précède.** Après le mercredi 16h, le jeudi du lendemain n'est plus réservable (erreur 400) ; le premier jeudi disponible est celui de la semaine suivante. `GET /objets?available=true` suit la même règle quand `date_check` est omis.
- `date_debut` est automatiquement ajustée au **prochain jeudi**
- `date_fin` est automatiquement calculée : mercredi à 22h00 de la dernière semaine

```
Jeudi semaine N  ──────────────────────►  Mercredi semaine N+nb_semaines à 22h00
    Retrait                                            Retour
```

---

## Rôles

| Rôle | Capacités |
|---|---|
| **Utilisateur** | Consulter, réserver, favoris, historique |
| **Point Relais** | + Retrait et retour d'objets (périmètre de ses lieux) |
| **Admin** | Accès complet à toutes les routes |

---

## Tests

```bash
pytest -v
```

Les tests utilisent une base SQLite en mémoire (`conftest.py`). Chaque test repart d'un état vide.

Fichiers de tests :
- `test_app.py` — flux complet (auth, création, réservation, retour, recherche)
- `test_reservations.py` — cycle jeudi, multi-semaines, chevauchement, annulation, historique, filtres admin
- `test_late_returns.py` — gestion des retards (extension / alerte)
- `test_auth.py`, `test_favoris.py`, `test_historique.py`, `test_lieux.py`, `test_tags.py`, `test_point_relais.py`, `test_super_promote.py`
- `test_nouveautes.py` — clôture mercredi 16h, adhésions (création/recrédit), crédits admin, emprunteur + PDF, événements, parsing du mail Yapla
- `test_prix_co2.py` — prix neuf / CO2 des objets (`super-search`, `super-update`), bilan `/users/me/bilan`, stats trimestre / plage libre / économies
- `test_migrate.py` — migration additive (colonnes manquantes ajoutées + backfill du DEFAULT, idempotence)

---

## Référence API

> Les exemples utilisent `http://127.0.0.1:8000` (local). Remplacez par `http://localhost` en Docker.

### Authentification

```bash
# Inscription
curl -X POST "http://127.0.0.1:8000/auth/signup" \
  -H "Content-Type: application/json" \
  -d '{"nom":"Dupont","prenom":"Jean","email":"jean@exemple.com","password":"monPass"}'

# Connexion — retourne un JWT Bearer
curl -X POST "http://127.0.0.1:8000/auth/login" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "username=jean@exemple.com&password=monPass"
```

`POST /auth/signup` reste disponible (champs optionnels `telephone`, `type_adhesion`, `password_temporaire`), mais l'application n'y mène plus : l'inscription passe par l'adhésion Yapla (voir plus haut).

### Profil utilisateur

`GET /users/me` renvoie aussi `telephone`, `type_adhesion`, `created_at` (date de création du compte) et `has_default_password` (vrai tant que le mot de passe généré à l'inscription — ou l'ancien `123456` — n'a pas été changé).

```bash
curl "http://127.0.0.1:8000/users/me" -H "Authorization: Bearer TOKEN"

# Bilan : prix neuf et CO2 économisés grâce à mes emprunts terminés
curl "http://127.0.0.1:8000/users/me/bilan" -H "Authorization: Bearer TOKEN"

# Favoris
curl "http://127.0.0.1:8000/users/favoris" -H "Authorization: Bearer TOKEN"
curl -X POST "http://127.0.0.1:8000/users/favoris/1" -H "Authorization: Bearer TOKEN"
curl -X DELETE "http://127.0.0.1:8000/users/favoris/1" -H "Authorization: Bearer TOKEN"
```

### Objets

```bash
# Liste (sans filtre = tous les objets, y compris réservés)
curl "http://127.0.0.1:8000/objets"

# Uniquement disponibles la semaine prochaine
curl "http://127.0.0.1:8000/objets?available=true"

# Filtres cumulables : nom (recherche partielle), tag_id, available, date_check
curl "http://127.0.0.1:8000/objets?nom=perceuse&tag_id=2&available=true"

# Détail
curl "http://127.0.0.1:8000/objets/1"

# Créer (admin) — sans champ quantite
curl -X POST "http://127.0.0.1:8000/objets" \
  -H "Authorization: Bearer TOKEN_ADMIN" \
  -H "Content-Type: application/json" \
  -d '{"nom":"Perceuse","description":"Filaire","tag_id":1,"consommable_ids":[]}'

# Supprimer (admin) — refusé si réservation active ou en cours
curl -X DELETE "http://127.0.0.1:8000/admin/objets/1" -H "Authorization: Bearer TOKEN_ADMIN"

# Marquer indisponible (maintenance)
curl -X PUT "http://127.0.0.1:8000/admin/objets/1/available?available=false" \
  -H "Authorization: Bearer TOKEN_ADMIN"

# Effacer une alerte de retard
curl -X POST "http://127.0.0.1:8000/admin/objets/1/clear-alert" \
  -H "Authorization: Bearer TOKEN_ADMIN"

# Objets en alerte (admin)
curl "http://127.0.0.1:8000/admin/objets/alerts" -H "Authorization: Bearer TOKEN_ADMIN"
```

**Prix neuf et CO2** : chaque objet porte `prix_neuf` (€ TTC d'achat neuf), `co2_kg` (kg CO2e de fabrication évités en empruntant au lieu d'acheter neuf) et `estimation_source` (`estime` ou `manuel`). Ces trois champs sont renvoyés à tous par `GET /objets`, `GET /objets/{id}`, favoris et historique. Un admin peut renseigner `prix_neuf` et `co2_kg` (≥ 0, optionnels) à la création (`POST /objets`) et via `PUT /admin/objets/{id}` (`null` = effacer) ; la source passe alors à `manuel`.

**Renseigner en masse, sans token** (mot de passe `superUserPassword`, comme les `super-*` des membres ; `$SUPER` = ce mot de passe) :

```bash
# Lister (triés par nom) — "q" optionnel : filtre sur le nom, sans tenir compte de la casse ni des accents
curl -X POST "http://127.0.0.1:8000/admin/objets/super-search" -H "Content-Type: application/json" \
  -d "{\"password\":\"$SUPER\",\"q\":\"perceuse\"}"
# → [{"id":1,"nom":"Perceuse","prix_neuf":null,"co2_kg":null,"estimation_source":null}]

# Mettre à jour un objet identifié par id
curl -X POST "http://127.0.0.1:8000/admin/objets/super-update" -H "Content-Type: application/json" \
  -d "{\"password\":\"$SUPER\",\"id\":1,\"prix_neuf\":79.9,\"co2_kg\":12.5,\"estimation_source\":\"estime\"}"

# ... ou par nom exact (insensible à la casse)
curl -X POST "http://127.0.0.1:8000/admin/objets/super-update" -H "Content-Type: application/json" \
  -d "{\"password\":\"$SUPER\",\"nom\":\"Perceuse\",\"prix_neuf\":79.9,\"co2_kg\":12.5}"
```

`super-update` ne modifie que les champs fournis (non null) et répond par l'objet (même forme que `super-search`). Il est idempotent : on peut le rejouer en boucle (`jq -c '.[]' objets.json | while read -r o; do curl -s -X POST ... -d "$(echo "$o" | jq -c --arg p "$SUPER" '. + {password:$p}')"; echo; done`).

**Remplir tout le catalogue d'un coup** : `scripts/objets_estimations.json` contient une estimation (prix neuf, CO2 de fabrication, sources et niveau de confiance) pour les ~128 objets du catalogue. `scripts/appliquer_estimations.py` rapproche chaque objet du serveur d'une ligne du fichier par son nom, puis appelle `super-update`. Simulation par défaut (rien n'est écrit), `--apply` pour écrire, les valeurs saisies à la main (`manuel`) ne sont pas écrasées :

```bash
SUPER=... API_URL=http://127.0.0.1:8000 python scripts/appliquer_estimations.py          # simulation
SUPER=... API_URL=http://127.0.0.1:8000 python scripts/appliquer_estimations.py --apply  # écriture
```

Ces valeurs sont des **estimations** : le CO2 vient de l'API Impact CO2 de l'ADEME quand une catégorie correspond, sinon de poids × facteur d'émission (confiance indiquée dans le JSON). Elles se corrigent objet par objet avec `super-update`.

| Champ | Rôle |
|---|---|
| `id` ou `nom` | identifie l'objet : `id`, sinon `nom` exact (insensible à la casse). Avec `id`, `nom` renomme l'objet |
| `prix_neuf` | € TTC, ≥ 0 |
| `co2_kg` | kg CO2e, ≥ 0 |
| `estimation_source` | `estime` ou `manuel` ; si `prix_neuf` ou `co2_kg` est fourni sans source, elle passe à `manuel` |

Codes : 200, 400 (valeur négative, ni `id` ni `nom`, source vide), 401 (mauvais mot de passe), 404 (objet introuvable), 409 (le nom désigne plusieurs objets : utiliser `id`).

### Réservations

```bash
# Créer (date_debut est ajustée au prochain jeudi automatiquement)
curl -X POST "http://127.0.0.1:8000/reservations" \
  -H "Authorization: Bearer TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"objet_id":1,"lieu_id":1,"date_debut":"2025-01-06T10:00:00","nb_semaines":2}'

# Mes réservations actives / en cours (avec objet et lieu imbriqués)
curl "http://127.0.0.1:8000/reservations/me" -H "Authorization: Bearer TOKEN"

# Historique : réservations terminées (avec objet et lieu imbriqués)
curl "http://127.0.0.1:8000/reservations/historique" -H "Authorization: Bearer TOKEN"

# Annuler une réservation (statut active seulement)
curl -X POST "http://127.0.0.1:8000/reservations/1/cancel" -H "Authorization: Bearer TOKEN"

# Calendrier d'un objet (semaines réservées)
curl "http://127.0.0.1:8000/reservations/objet/1"

# Toutes les réservations — filtre optionnel par statut (admin)
curl "http://127.0.0.1:8000/admin/reservations?status=mis_a_disposition" -H "Authorization: Bearer TOKEN_ADMIN"
# statuts disponibles : en_preparation, mis_a_disposition, retire, restitue, en_verification, terminee, annulee

# Marquer comme retourné (admin)
curl -X POST "http://127.0.0.1:8000/admin/reservations/1/return" \
  -H "Authorization: Bearer TOKEN_ADMIN"

# Vérifier les retards (admin)
curl -X POST "http://127.0.0.1:8000/admin/reservations/check-late" \
  -H "Authorization: Bearer TOKEN_ADMIN"
```

### Métadonnées (tags, lieux, consommables)

```bash
# Tags
curl "http://127.0.0.1:8000/admin_meta/tags"
curl -X POST "http://127.0.0.1:8000/admin_meta/tags" \
  -H "Authorization: Bearer TOKEN_ADMIN" -d '{"nom":"Jardinage"}'
curl -X DELETE "http://127.0.0.1:8000/admin_meta/tags/1" -H "Authorization: Bearer TOKEN_ADMIN"

# Lieux (avec champ description pour les horaires)
curl "http://127.0.0.1:8000/admin_meta/lieux"
curl -X POST "http://127.0.0.1:8000/admin_meta/lieux" \
  -H "Authorization: Bearer TOKEN_ADMIN" \
  -H "Content-Type: application/json" \
  -d '{"nom":"LAC","lat":47.32,"long":5.04,"adresse":"1 rue LAC","description":"Lun-Ven 9h-18h"}'
curl -X DELETE "http://127.0.0.1:8000/admin_meta/lieux/1" -H "Authorization: Bearer TOKEN_ADMIN"

# Consommables
curl "http://127.0.0.1:8000/admin_meta/consommables"
curl -X POST "http://127.0.0.1:8000/admin_meta/consommables" \
  -H "Authorization: Bearer TOKEN_ADMIN" \
  -d '{"nom":"Piles AA","description":"Pack 4","quantite":10,"prix":3.50}'
```

### Gestion des utilisateurs (admin)

```bash
# Promouvoir admin
curl -X PUT "http://127.0.0.1:8000/admin/users/2/promote?is_admin=true" \
  -H "Authorization: Bearer TOKEN_ADMIN"

# Promouvoir point relais
curl -X PUT "http://127.0.0.1:8000/admin/users/2/promote-point-relais?is_point_relais=true" \
  -H "Authorization: Bearer TOKEN_ADMIN"

# Assigner un lieu à un point relais
curl -X POST "http://127.0.0.1:8000/admin/users/2/lieux/1" \
  -H "Authorization: Bearer TOKEN_ADMIN"

# Super-promote (bootstrap / urgence) — par email
curl -X POST "http://127.0.0.1:8000/admin/users/super-promote" \
  -H "Content-Type: application/json" \
  -d '{"email":"user@example.com","password":"SUPER_USER_PASSWORD","is_admin":true}'

# Lister les admins (bootstrap / urgence)
curl -X POST "http://127.0.0.1:8000/admin/users/super-list-admins" \
  -H "Content-Type: application/json" \
  -d '{"password":"SUPER_USER_PASSWORD"}'
```

### Crédits (admin)

Chaque adhérent démarre avec **60 crédits** (1 crédit = 1 semaine ; 0 pour « Ateliers / Soutien »). Au déploiement, une migration unique (`credits_60_v1`, voir `migrate.py`) remet tous les comptes existants à 60.

**Sans token admin, comme `super-promote`** (mot de passe `superUserPassword` dans le corps, membre identifié par e-mail) :

```bash
# Chercher un membre (nom, prénom ou email ; "q" optionnel)
curl -X POST "http://127.0.0.1:8000/admin/users/super-search" -H "Content-Type: application/json" \
  -d '{"password":"SUPER_USER_PASSWORD","q":"dupont"}'

# Ajouter / retirer / remettre à 60 (ou à `montant`) les crédits
curl -X POST "http://127.0.0.1:8000/admin/users/super-credits" -H "Content-Type: application/json" \
  -d '{"password":"SUPER_USER_PASSWORD","email":"membre@mail.fr","operation":"ajouter","montant":5}'
curl -X POST "http://127.0.0.1:8000/admin/users/super-credits" -H "Content-Type: application/json" \
  -d '{"password":"SUPER_USER_PASSWORD","email":"membre@mail.fr","operation":"retirer","montant":3}'
curl -X POST "http://127.0.0.1:8000/admin/users/super-credits" -H "Content-Type: application/json" \
  -d '{"password":"SUPER_USER_PASSWORD","email":"membre@mail.fr","operation":"reset"}'
```

**Supprimer un membre** (`super-delete`) : favoris, historique, notifications et inscriptions sont effacés ; ses réservations terminées/annulées restent, sans nom. Refusé (409) s'il a une réservation en cours, sauf `"force": true`.

```bash
curl -X POST "http://127.0.0.1:8000/admin/users/super-delete" -H "Content-Type: application/json"   -d '{"password":"SUPER_USER_PASSWORD","email":"membre@mail.fr"}'
```

**Mettre à jour (ou créer) la fiche d'un membre** (`super-update`) : seuls les champs fournis changent ; si l'e-mail n'existe pas et que `prenom` + `nom` sont fournis, le membre est **créé** (réponse 201, mot de passe temporaire `prénomJJMM` en minuscules sans accent ni tiret, type standard par défaut). Utile pour traiter un tableau de membres en boucle (ou le donner à un agent).

```bash
curl -X POST "http://127.0.0.1:8000/admin/users/super-update" -H "Content-Type: application/json" \
  -d '{"password":"SUPER_USER_PASSWORD","email":"membre@mail.fr","prenom":"Alice","nom":"Martin","telephone":"0612345678","type_adhesion":"2 - Standard","credits":60}'
```

| Champ | Rôle |
|---|---|
| `email` (obligatoire) | identifie le membre |
| `nouvel_email` | change son e-mail (409 s'il est déjà pris) |
| `prenom`, `nom` | non vides |
| `telephone` | chaîne vide = effacer |
| `type_adhesion` | `1 - Solidaire`, `2 - Standard`, `3 - Bienfaiteur`, `4 - Soutien` (ou `solidaire`, `standard`…) |
| `adhesion_fin` | date ISO |
| `credits` | valeur absolue, ≥ 0 |

Codes : 200 (fiche mise à jour), 201 (membre créé), 400 (valeur invalide), 401 (mauvais mot de passe), 404 (membre inconnu), 409 (e-mail déjà utilisé).

Exemple en boucle à partir d'un fichier `membres.json` (tableau d'objets avec au moins `email`) :

```bash
jq -c '.[]' membres.json | while read -r m; do
  curl -s -X POST "http://127.0.0.1:8000/admin/users/super-update" -H "Content-Type: application/json" \
    -d "$(echo "$m" | jq -c --arg p "$SUPER_USER_PASSWORD" '. + {password:$p}')"; echo
done
```

Variante avec token d'un compte admin :

```bash
# Chercher un membre (nom, prénom ou email)
curl "http://127.0.0.1:8000/admin/users?q=dupont" -H "Authorization: Bearer TOKEN_ADMIN"

# Ajouter / retirer / remettre à 60 (ou à `montant`) les crédits d'un membre
curl -X POST "http://127.0.0.1:8000/admin/users/2/credits" -H "Authorization: Bearer TOKEN_ADMIN"   -H "Content-Type: application/json" -d '{"operation":"ajouter","montant":5}'
curl -X POST "http://127.0.0.1:8000/admin/users/2/credits" -H "Authorization: Bearer TOKEN_ADMIN"   -H "Content-Type: application/json" -d '{"operation":"retirer","montant":3}'
curl -X POST "http://127.0.0.1:8000/admin/users/2/credits" -H "Authorization: Bearer TOKEN_ADMIN"   -H "Content-Type: application/json" -d '{"operation":"reset"}'
```

### Bilan d'un membre

`GET /users/me/bilan` (token utilisateur) : on prend les couples (membre, objet) distincts ayant au moins une réservation `terminee` pour ce membre. Un objet emprunté 5 fois par la même personne compte **une fois** ; deux personnes qui ont emprunté le même objet comptent chacune. L'adhésion annuelle (30 €, `ADHESION_EUR` dans `membership.py`) est déduite du prix économisé, sans descendre sous 0. Les objets sans `prix_neuf` ou sans `co2_kg` comptent 0 pour la donnée manquante et sont signalés dans `nb_objets_sans_estimation`. Montants arrondis à 2 décimales.

```bash
curl "http://127.0.0.1:8000/users/me/bilan" -H "Authorization: Bearer TOKEN"
# {"prix_economise_brut":170.5,"adhesion_eur":30.0,"prix_economise":140.5,
#  "co2_economise_kg":16.25,"nb_objets":2,"nb_objets_sans_estimation":0}
```

### Statistiques (admin)

`GET /admin/stats` (JSON) et `GET /admin/stats/pdf` (rapport joint à un e-mail par l'app) acceptent :

| Paramètre | Valeurs |
|---|---|
| `periode` | `semaine` (7 derniers jours), `mois` (30 j, défaut), `trimestre` (90 jours, courbe par jour), `annee` (12 derniers mois, courbe par mois), `custom` |
| `debut`, `fin` | dates ISO `AAAA-MM-JJ` (incluses), **obligatoires** si `periode=custom` |

Pour `custom` : courbe par jour si la plage dure 92 jours ou moins, sinon par mois ; libellé « Du JJ/MM/AAAA au JJ/MM/AAAA ». Réponse 400 si le format est invalide, si `fin` < `debut` ou si la plage dépasse 5 ans.

```bash
curl "http://127.0.0.1:8000/admin/stats?periode=trimestre" -H "Authorization: Bearer TOKEN_ADMIN"
curl "http://127.0.0.1:8000/admin/stats?periode=custom&debut=2030-01-01&fin=2030-03-31" -H "Authorization: Bearer TOKEN_ADMIN"
curl -o stats.pdf "http://127.0.0.1:8000/admin/stats/pdf?periode=custom&debut=2029-01-01&fin=2030-01-31" -H "Authorization: Bearer TOKEN_ADMIN"
```

Le bloc `activite` contient en plus `prix_economise_eur`, `co2_economise_kg` et `objets_sans_estimation` : somme sur les couples (membre, objet) distincts parmi les réservations dont `date_debut` est dans la période et dont le statut n'est pas `annulee` (en cours, terminées, archivées). L'adhésion n'est pas déduite. Ces chiffres figurent aussi dans le PDF.

### Retraits : emprunteurs et PDF (admin)

`GET /admin/reservations` renvoie pour chaque réservation l'emprunteur (`user` : prénom, nom, email, téléphone) pour pouvoir le contacter.

```bash
# PDF des réservations « en préparation » : une page par lieu de retrait, tableau
# (objet, emprunteur, email, téléphone, retour avant) avec colonne d'émargement vide
curl -o retraits.pdf "http://127.0.0.1:8000/admin/reservations/retraits.pdf" -H "Authorization: Bearer TOKEN_ADMIN"
```

### Événements

```bash
curl "http://127.0.0.1:8000/evenements"                      # à venir (champ `inscrit` si connecté)
curl -X POST ".../evenements/1/inscription" -H "Authorization: Bearer TOKEN"   # « Je suis inscrit » (déclaratif)
curl -X DELETE ".../evenements/1/inscription" -H "Authorization: Bearer TOKEN" # « Me désinscrire » → liste à vérifier

# Admin
curl -X POST ".../admin/evenements" -H "Authorization: Bearer TOKEN_ADMIN" -H "Content-Type: application/json"   -d '{"titre":"Atelier","adresse":"Dijon","date_debut":"2026-12-10T18:30:00","description":"…","url_yapla":"https://…"}'
curl -X POST ".../admin/evenements/1/image" -H "Authorization: Bearer TOKEN_ADMIN" -F "file=@photo.jpg"
curl ".../admin/evenements/desinscriptions" -H "Authorization: Bearer TOKEN_ADMIN"                 # désinscriptions à vérifier
curl -X POST ".../admin/evenements/desinscriptions/3/traiter" -H "Authorization: Bearer TOKEN_ADMIN" # remboursement fait
curl ".../admin/evenements/1/inscrits" -H "Authorization: Bearer TOKEN_ADMIN"                       # inscrits déclarés
```

Les inscriptions sont **déclaratives** (aucun lien avec Yapla) : une désinscription n'annule rien côté Yapla, elle place la personne dans la liste « désinscription à vérifier » pour que l'équipe rembourse manuellement puis marque la ligne comme traitée.

### Cycle de statut d'une réservation

```
en_preparation → mis_a_disposition → retire → restitue → en_verification → terminee
```
(`annulee` en cas d'annulation avant retrait)

### Scan QR (admin ou point relais)

Chaque objet a un QR code (`armoirecommune://objet/{id}`, affiché côté app à
tous les utilisateurs). Le scanner par un admin/point relais fait avancer
la réservation active au statut suivant :

```bash
curl -X POST "http://127.0.0.1:8000/objets/1/scan" \
  -H "Authorization: Bearer TOKEN_POINT_RELAIS"
# → {"objet_id":1,"objet_nom":"...","ancien_statut":"en_preparation","nouveau_statut":"mis_a_disposition","reservation_id":5,"verification_requise":false}
```

Quand `nouveau_statut` devient `en_verification`, `verification_requise` passe
à `true` : l'objet doit être validé manuellement par un admin avant de
redevenir disponible (voir ci-dessous).

### Vérification admin (objets retournés)

```bash
# Liste des objets en attente de vérification (statut en_verification)
curl "http://127.0.0.1:8000/admin/objets/verification" -H "Authorization: Bearer TOKEN_ADMIN"

# Valider — remet l'objet en stock disponible
curl -X POST "http://127.0.0.1:8000/admin/objets/1/valider" -H "Authorization: Bearer TOKEN_ADMIN"

# Mettre en maintenance — objet indisponible
curl -X POST "http://127.0.0.1:8000/admin/objets/1/mettre-en-maintenance" \
  -H "Authorization: Bearer TOKEN_ADMIN"
```

### Objets en maintenance

```bash
# Liste des objets marqués indisponibles (maintenance)
curl "http://127.0.0.1:8000/admin/objets/maintenance" -H "Authorization: Bearer TOKEN_ADMIN"
```

Pour remettre un objet en service : rescanner son QR (`POST /objets/{id}/scan`,
voir ci-dessus). Un objet sans réservation active et marqué indisponible
repasse directement disponible au scan (`ancien_statut: "maintenance"`,
`nouveau_statut: "disponible"`), sans passer par la vérification admin.

### Congés admin (fermetures)

Une semaine fermée (jeudi → mercredi 22h00, comme le cycle de réservation)
bloque tous les objets à la réservation. Les réservations en cours qui la
chevauchent sont prolongées gratuitement (sans coût en crédits) d'autant de
semaines nouvellement fermées.

```bash
# Semaines actuellement fermées (public)
curl "http://127.0.0.1:8000/fermetures"

# Remplace l'ensemble des semaines fermées par cette liste (admin) —
# les semaines absentes de la liste mais actuellement fermées sont réouvertes,
# sans effet rétroactif sur les réservations déjà prolongées
curl -X PUT "http://127.0.0.1:8000/admin/fermetures" \
  -H "Authorization: Bearer TOKEN_ADMIN" \
  -H "Content-Type: application/json" \
  -d '{"semaines":["2026-09-10T00:00:00","2026-09-17T00:00:00"]}'
```

### Retrait / retour legacy (pré-QR, toujours actifs mais dépréciés)

```bash
curl -X POST "http://127.0.0.1:8000/objets/1/retirer" \
  -H "Authorization: Bearer TOKEN_POINT_RELAIS"

curl -X POST "http://127.0.0.1:8000/objets/1/retourner?lieu_id=1" \
  -H "Authorization: Bearer TOKEN_POINT_RELAIS"
```

---

## Modèles de données

### Objet
| Champ | Type | Description |
|---|---|---|
| `nom` | str | Nom de l'objet |
| `description` | str | Description |
| `image` | str? | URL ou base64 |
| `disponibilite_globale` | bool | False = en maintenance/panne |
| `alert` | bool | True = retard avec conflit de réservation |
| `tag_id` | int? | Catégorie |
| `current_lieu_id` | int? | Localisation physique actuelle |
| `prix_neuf` | float? | Prix d'achat neuf, € TTC |
| `co2_kg` | float? | kg CO2e de fabrication évités en empruntant au lieu d'acheter neuf |
| `estimation_source` | str? | `estime` ou `manuel` |

### User (champs ajoutés)
| Champ | Type | Description |
|---|---|---|
| `telephone` | str? | Récupéré du mail d'adhésion |
| `type_adhesion` | str? | `solidaire` / `standard` / `bienfaiteur` / `soutien` |
| `adhesion_fin` | datetime? | Fin d'adhésion |
| `password_temporaire` | bool | Vrai jusqu'au premier changement de mot de passe |
| `credits` | int | 60 par défaut |
| `created_at` | datetime | Création du compte |

### Reservation
| Champ | Type | Description |
|---|---|---|
| `date_debut` | datetime | Jeudi de début (auto-ajusté) |
| `date_fin` | datetime | Mercredi à 22h00 de fin |
| `nb_semaines` | int | Durée : 1, 2 ou 3 |
| `status` | str | `active` / `en_cours` / `terminee` / `annulee` |
| `objet` | ObjetBrief | Objet imbriqué dans les réponses |
| `lieu` | LieuBrief | Lieu imbriqué dans les réponses |

### Lieu
| Champ | Type | Description |
|---|---|---|
| `nom` | str | Nom du point relais |
| `adresse` | str | Adresse postale |
| `lat` / `long` | float | Coordonnées GPS |
| `description` | str? | Horaires d'ouverture ou infos complémentaires |
