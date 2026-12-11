#!/usr/bin/env python3
"""
Purges RGPD de la base SQLite (durée de conservation : 3 ans).

Trois tâches indépendantes, à lancer chacune par cron sur l'hôte (comme backup_db.py) :

  reservations : supprime les réservations terminées/annulées dont la date de fin
                 date de plus de 3 ans.
  prevenir     : envoie un mail aux membres qui seront supprimés par la prochaine purge
                 « users » (7 jours plus tard si les deux crons tournent chaque semaine).
                 Se réadhérer avant cette date suffit à garder son compte.
  users        : supprime les membres dont la fin d'adhésion (adhesion_fin) date de plus
                 de 3 ans. Sont épargnés : les admins, les comptes sans adhesion_fin et
                 les membres ayant une réservation en cours. Favoris, historique, lieux,
                 notifications et inscriptions aux événements sont supprimés ; les
                 réservations restantes sont conservées, détachées du membre (user_id NULL).

La date de coupure est calculée à minuit (UTC) : les fenêtres hebdomadaires de « prevenir »
et de « users » se suivent donc exactement, sans trou ni doublon.

Usage :
    python3 scripts/purge_rgpd.py {reservations|prevenir|users} [--db data/database.db]
                                  [--years 3] [--jours 7] [--rattrapage] [--dry-run]

« prevenir » envoie les mails avec les mêmes variables que inscriptions_mail.py
(MAIL_USER, MAIL_PASS d'application Google, MAIL_SMTP_HOST, MAIL_FROM_NAME).
--rattrapage : prévient aussi les membres DÉJÀ au-delà de 3 ans (à utiliser une seule fois,
puis décaler la première purge « users » d'une semaine).

Exemple de crontab (hôte, PAS dans le conteneur), tous les dimanches matin :
    0 3 * * 0 cd /home/ubuntu/armoire_commune/armoire_commune_backend && set -a && . /home/ubuntu/.inscriptions.env && set +a && /usr/bin/python3 scripts/purge_rgpd.py prevenir >> ../db_backups/purge.log 2>&1
    0 4 * * 0 cd /home/ubuntu/armoire_commune/armoire_commune_backend && /usr/bin/python3 scripts/purge_rgpd.py reservations >> ../db_backups/purge.log 2>&1
    5 4 * * 0 cd /home/ubuntu/armoire_commune/armoire_commune_backend && /usr/bin/python3 scripts/purge_rgpd.py users >> ../db_backups/purge.log 2>&1

Les sauvegardes (backup_db.py) conservent 7 jours : les données purgées y disparaissent ensuite.
"""
import argparse
import os
import smtplib
import sqlite3
from datetime import datetime, timedelta
from email.message import EmailMessage
from pathlib import Path

DEFAULT_DB_PATH = Path("data/database.db")
DEFAULT_YEARS = 3
DEFAULT_JOURS_PREAVIS = 7
STATUTS_TERMINES = ("terminee", "annulee")
# Tables liées à user.id, supprimées avec le membre
USER_TABLES = (
    "userobjetfavorislink",
    "userobjethistoriquelink",
    "userlieulink",
    "notification",
    "evenementinscription",
)


def years_ago(now: datetime, years: int) -> datetime:
    try:
        return now.replace(year=now.year - years)
    except ValueError:  # 29 février
        return now.replace(year=now.year - years, day=28)


def _log(msg: str) -> None:
    print(f"[purge {datetime.now():%Y-%m-%d %H:%M:%S}] {msg}")


def purge_reservations(conn: sqlite3.Connection, cutoff: datetime, dry_run: bool) -> int:
    placeholders = ",".join("?" * len(STATUTS_TERMINES))
    where = f"datetime(date_fin) < datetime(?) AND status IN ({placeholders})"
    params = (cutoff.isoformat(sep=" "), *STATUTS_TERMINES)
    n = conn.execute(f"SELECT COUNT(*) FROM reservation WHERE {where}", params).fetchone()[0]
    if n and not dry_run:
        with conn:
            conn.execute(f"DELETE FROM reservation WHERE {where}", params)
    _log(f"réservations {'à supprimer' if dry_run else 'supprimées'} (fin avant {cutoff:%Y-%m-%d}) : {n}")
    return n


def users_concernes(conn: sqlite3.Connection, borne_haute: datetime, borne_basse: datetime = None):
    """Membres supprimables dont adhesion_fin est < borne_haute (et >= borne_basse si donnée).
    Retourne (liste de (id, email, prenom, adhesion_fin), nombre ignorés car réservation en cours)."""
    sql = ("SELECT id, email, prenom, adhesion_fin FROM user WHERE adhesion_fin IS NOT NULL AND is_admin = 0 "
           "AND datetime(adhesion_fin) < datetime(?)")
    params = [borne_haute.isoformat(sep=" ")]
    if borne_basse is not None:
        sql += " AND datetime(adhesion_fin) >= datetime(?)"
        params.append(borne_basse.isoformat(sep=" "))
    placeholders = ",".join("?" * len(STATUTS_TERMINES))
    users, ignores = [], 0
    for row in conn.execute(sql, params).fetchall():
        en_cours = conn.execute(
            f"SELECT COUNT(*) FROM reservation WHERE user_id = ? AND status NOT IN ({placeholders})",
            (row[0], *STATUTS_TERMINES),
        ).fetchone()[0]
        if en_cours:
            ignores += 1
        else:
            users.append(row)
    return users, ignores


def purge_users(conn: sqlite3.Connection, cutoff: datetime, dry_run: bool) -> int:
    users, ignores = users_concernes(conn, cutoff)
    if users and not dry_run:
        with conn:
            for uid, *_ in users:
                conn.execute("UPDATE reservation SET user_id = NULL WHERE user_id = ?", (uid,))
                for table in USER_TABLES:
                    conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (uid,))
                conn.execute("DELETE FROM user WHERE id = ?", (uid,))
    _log(f"membres {'à supprimer' if dry_run else 'supprimés'} (adhésion terminée avant {cutoff:%Y-%m-%d}) : "
         f"{len(users)}" + (f" ; ignorés (réservation en cours) : {ignores}" if ignores else ""))
    return len(users)


def preavis_message(sender: str, sender_name: str, to: str, prenom: str,
                    adhesion_fin: datetime, date_suppression: datetime) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = "Votre compte L'Armoire Commune va être supprimé"
    msg["From"] = f"{sender_name} <{sender}>"
    msg["To"] = to
    msg.set_content("\n".join([
        f"Bonjour {prenom},",
        "",
        f"Votre adhésion à L'Armoire Commune a pris fin le {adhesion_fin:%d/%m/%Y}. "
        "Conformément à notre politique de protection des données, nous ne conservons pas "
        "vos données plus de 3 ans après la fin de votre adhésion.",
        "",
        f"Votre compte sur l'application, avec vos favoris, votre historique et vos "
        f"informations personnelles, sera donc supprimé à partir du {date_suppression:%d/%m/%Y}.",
        "",
        "Si vous souhaitez le garder, il vous suffit de renouveler votre adhésion avant cette date.",
        "Sinon, vous n'avez rien à faire.",
        "",
        "À bientôt,",
        "L'équipe de L'Armoire Commune",
    ]) + "\n")
    return msg


def send_mail(msg: EmailMessage) -> None:
    user, password = os.environ["MAIL_USER"], os.environ["MAIL_PASS"]
    host = os.environ.get("MAIL_SMTP_HOST", "smtp.gmail.com")
    with smtplib.SMTP_SSL(host, 465, timeout=30) as smtp:
        smtp.login(user, password)
        smtp.send_message(msg)


def prevenir_users(conn: sqlite3.Connection, cutoff: datetime, jours: int, rattrapage: bool,
                   dry_run: bool, send=send_mail, now: datetime = None) -> int:
    """Prévient les membres que la prochaine purge « users » (dans `jours` jours) supprimera."""
    now = now or datetime.utcnow()
    borne_basse = None if rattrapage else cutoff
    users, ignores = users_concernes(conn, cutoff + timedelta(days=jours), borne_basse)
    date_suppression = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=jours)
    sender = os.environ.get("MAIL_USER", "")
    sender_name = os.environ.get("MAIL_FROM_NAME", "L'Armoire Commune")
    envoyes = 0
    for _uid, email, prenom, fin in users:
        if dry_run:
            _log(f"[dry-run] préviendrait {email} (adhésion terminée le {fin[:10]})")
            continue
        try:
            send(preavis_message(sender, sender_name, email, prenom,
                                 datetime.fromisoformat(fin), date_suppression))
            envoyes += 1
            _log(f"préavis envoyé à {email}")
        except Exception as e:
            _log(f"[ALERTE] préavis NON envoyé à {email} : {e}")
    _log(f"membres {'à prévenir' if dry_run else 'prévenus'} (suppression prévue le {date_suppression:%Y-%m-%d}) : "
         f"{len(users) if dry_run else envoyes}" + (f" ; ignorés (réservation en cours) : {ignores}" if ignores else ""))
    return len(users) if dry_run else envoyes


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("tache", choices=["reservations", "prevenir", "users"])
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--years", type=int, default=DEFAULT_YEARS)
    parser.add_argument("--jours", type=int, default=DEFAULT_JOURS_PREAVIS, help="préavis de « prevenir » (jours)")
    parser.add_argument("--rattrapage", action="store_true", help="« prevenir » : inclut les membres déjà au-delà de 3 ans")
    parser.add_argument("--dry-run", action="store_true", help="compte sans rien supprimer ni envoyer")
    args = parser.parse_args()

    if not args.db.exists():
        _log(f"{args.db} introuvable, rien à faire.")
        return
    if args.tache == "prevenir" and not args.dry_run and not (os.environ.get("MAIL_USER") and os.environ.get("MAIL_PASS")):
        raise SystemExit("MAIL_USER et MAIL_PASS sont requis pour envoyer les préavis")
    now = datetime.utcnow()
    cutoff = years_ago(now.replace(hour=0, minute=0, second=0, microsecond=0), args.years)
    conn = sqlite3.connect(str(args.db), timeout=30)
    try:
        if args.tache == "reservations":
            purge_reservations(conn, cutoff, args.dry_run)
        elif args.tache == "prevenir":
            prevenir_users(conn, cutoff, args.jours, args.rattrapage, args.dry_run, now=now)
        else:
            purge_users(conn, cutoff, args.dry_run)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
