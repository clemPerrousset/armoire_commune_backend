#!/usr/bin/env python3
"""
Purges RGPD de la base SQLite (durée de conservation : 3 ans).

Deux tâches indépendantes, à lancer chacune par cron sur l'hôte (comme backup_db.py) :

  reservations : supprime les réservations terminées/annulées dont la date de fin
                 date de plus de 3 ans.
  users        : supprime les membres dont la fin d'adhésion (adhesion_fin) date de plus
                 de 3 ans. Sont épargnés : les admins, les comptes sans adhesion_fin et
                 les membres ayant une réservation en cours. Favoris, historique, lieux,
                 notifications et inscriptions aux événements sont supprimés ; les
                 réservations restantes sont conservées, détachées du membre (user_id NULL).

Usage :
    python3 scripts/purge_rgpd.py {reservations|users} [--db data/database.db] [--years 3] [--dry-run]

Exemple de crontab (hôte, PAS dans le conteneur), tous les dimanches matin :
    0 4 * * 0 cd /home/ubuntu/armoire_commune/armoire_commune_backend && /usr/bin/python3 scripts/purge_rgpd.py reservations >> ../db_backups/purge.log 2>&1
    5 4 * * 0 cd /home/ubuntu/armoire_commune/armoire_commune_backend && /usr/bin/python3 scripts/purge_rgpd.py users >> ../db_backups/purge.log 2>&1

Les sauvegardes (backup_db.py) conservent 7 jours : les données purgées y disparaissent ensuite.
"""
import argparse
import sqlite3
from datetime import datetime
from pathlib import Path

DEFAULT_DB_PATH = Path("data/database.db")
DEFAULT_YEARS = 3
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


def purge_users(conn: sqlite3.Connection, cutoff: datetime, dry_run: bool) -> int:
    rows = conn.execute(
        "SELECT id FROM user WHERE adhesion_fin IS NOT NULL AND is_admin = 0 "
        "AND datetime(adhesion_fin) < datetime(?)",
        (cutoff.isoformat(sep=" "),),
    ).fetchall()
    placeholders = ",".join("?" * len(STATUTS_TERMINES))
    ids, ignores = [], 0
    for (uid,) in rows:
        en_cours = conn.execute(
            f"SELECT COUNT(*) FROM reservation WHERE user_id = ? AND status NOT IN ({placeholders})",
            (uid, *STATUTS_TERMINES),
        ).fetchone()[0]
        if en_cours:
            ignores += 1
        else:
            ids.append(uid)
    if ids and not dry_run:
        with conn:
            for uid in ids:
                conn.execute("UPDATE reservation SET user_id = NULL WHERE user_id = ?", (uid,))
                for table in USER_TABLES:
                    conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (uid,))
                conn.execute("DELETE FROM user WHERE id = ?", (uid,))
    _log(f"membres {'à supprimer' if dry_run else 'supprimés'} (adhésion terminée avant {cutoff:%Y-%m-%d}) : "
         f"{len(ids)}" + (f" ; ignorés (réservation en cours) : {ignores}" if ignores else ""))
    return len(ids)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("tache", choices=["reservations", "users"])
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--years", type=int, default=DEFAULT_YEARS)
    parser.add_argument("--dry-run", action="store_true", help="compte sans rien supprimer")
    args = parser.parse_args()

    if not args.db.exists():
        _log(f"{args.db} introuvable, rien à faire.")
        return
    cutoff = years_ago(datetime.utcnow(), args.years)
    conn = sqlite3.connect(str(args.db), timeout=30)
    try:
        if args.tache == "reservations":
            purge_reservations(conn, cutoff, args.dry_run)
        else:
            purge_users(conn, cutoff, args.dry_run)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
