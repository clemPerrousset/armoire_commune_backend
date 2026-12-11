"""Tests des purges RGPD (scripts/purge_rgpd.py) sur une vraie base SQLite temporaire."""
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlmodel import Session, SQLModel, create_engine

sys.path.insert(0, str(Path(__file__).parent / "scripts"))
import purge_rgpd  # noqa: E402

from models import (  # noqa: E402
    Evenement, EvenementInscription, Notification, Objet, Reservation, User,
    UserObjetFavorisLink,
)

NOW = datetime(2026, 12, 11, 10, 0)
CUTOFF = purge_rgpd.years_ago(NOW, 3)
OLD = NOW - timedelta(days=3 * 365 + 30)
RECENT = NOW - timedelta(days=365)


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "t.db"
    engine = create_engine(f"sqlite:///{path}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        s.add(Objet(id=1, nom="Perceuse", description="d"))
        s.commit()
        yield s, path
    engine.dispose()


def _user(s, email, fin, admin=False):
    u = User(nom="N", prenom="P", email=email, password_hash="x", adhesion_fin=fin, is_admin=admin)
    s.add(u)
    s.commit()
    return u


def _res(s, user, fin, status="terminee"):
    r = Reservation(date_debut=fin - timedelta(days=7), date_fin=fin, status=status, user_id=user.id, objet_id=1)
    s.add(r)
    s.commit()
    return r


def _count(path, table):
    with sqlite3.connect(path) as c:
        return c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_purge_reservations_supprime_seulement_les_anciennes_terminees(db):
    s, path = db
    u = _user(s, "a@a.fr", RECENT)
    _res(s, u, OLD)                       # supprimée
    _res(s, u, OLD, status="annulee")     # supprimée
    _res(s, u, OLD, status="retire")      # ancienne mais en cours : conservée
    _res(s, u, RECENT)                    # récente : conservée
    conn = sqlite3.connect(path)
    assert purge_rgpd.purge_reservations(conn, CUTOFF, dry_run=False) == 2
    conn.close()
    assert _count(path, "reservation") == 2


def test_purge_reservations_dry_run_ne_supprime_rien(db):
    s, path = db
    _res(s, _user(s, "a@a.fr", RECENT), OLD)
    conn = sqlite3.connect(path)
    assert purge_rgpd.purge_reservations(conn, CUTOFF, dry_run=True) == 1
    conn.close()
    assert _count(path, "reservation") == 1


def test_purge_users_supprime_membre_et_donnees_liees(db):
    s, path = db
    ancien = _user(s, "vieux@a.fr", OLD)
    s.add(UserObjetFavorisLink(user_id=ancien.id, objet_id=1))
    s.add(Notification(user_id=ancien.id, message="m"))
    ev = Evenement(titre="e", date_debut=OLD)
    s.add(ev)
    s.commit()
    s.add(EvenementInscription(evenement_id=ev.id, user_id=ancien.id))
    r = _res(s, ancien, RECENT)  # réservation récente conservée, anonymisée
    s.commit()
    rid = r.id

    conn = sqlite3.connect(path)
    assert purge_rgpd.purge_users(conn, CUTOFF, dry_run=False) == 1
    conn.close()

    assert _count(path, "user") == 0
    for table in purge_rgpd.USER_TABLES:
        assert _count(path, table) == 0
    with sqlite3.connect(path) as c:
        assert c.execute("SELECT user_id FROM reservation WHERE id = ?", (rid,)).fetchone() == (None,)


def test_purge_users_epargne_admin_recent_sans_date_et_reservation_en_cours(db):
    s, path = db
    _user(s, "admin@a.fr", OLD, admin=True)
    _user(s, "recent@a.fr", RECENT)
    _user(s, "sansdate@a.fr", None)
    bloque = _user(s, "enlocation@a.fr", OLD)
    _res(s, bloque, NOW, status="retire")
    _user(s, "vieux@a.fr", OLD)

    conn = sqlite3.connect(path)
    assert purge_rgpd.purge_users(conn, CUTOFF, dry_run=False) == 1
    conn.close()

    with sqlite3.connect(path) as c:
        emails = {e for (e,) in c.execute("SELECT email FROM user")}
    assert emails == {"admin@a.fr", "recent@a.fr", "sansdate@a.fr", "enlocation@a.fr"}


def _prevenir(path, **kw):
    envoyes = []
    conn = sqlite3.connect(path)
    n = purge_rgpd.prevenir_users(conn, CUTOFF, 7, kw.pop("rattrapage", False), kw.pop("dry_run", False),
                                  send=envoyes.append, now=NOW)
    conn.close()
    return n, envoyes


def test_prevenir_ne_cible_que_la_fenetre_des_7_jours(db):
    s, path = db
    _user(s, "dansfenetre@a.fr", CUTOFF + timedelta(days=3))   # supprimé dans < 7 j : prévenu
    _user(s, "dejapasse@a.fr", CUTOFF - timedelta(days=3))     # déjà au-delà : pas de rattrapage
    _user(s, "plustard@a.fr", CUTOFF + timedelta(days=10))     # trop tôt
    _user(s, "admin@a.fr", CUTOFF + timedelta(days=3), admin=True)
    bloque = _user(s, "enlocation@a.fr", CUTOFF + timedelta(days=3))
    _res(s, bloque, NOW, status="retire")

    n, envoyes = _prevenir(path)
    assert n == 1
    assert [m["To"] for m in envoyes] == ["dansfenetre@a.fr"]
    corps = envoyes[0].get_content()
    assert "Bonjour P," in corps
    assert "18/12/2026" in corps  # NOW (11/12/2026) + 7 jours


def test_prevenir_rattrapage_inclut_les_membres_deja_au_dela(db):
    s, path = db
    _user(s, "dejapasse@a.fr", CUTOFF - timedelta(days=30))
    _user(s, "dansfenetre@a.fr", CUTOFF + timedelta(days=3))
    n, envoyes = _prevenir(path, rattrapage=True)
    assert n == 2
    assert {m["To"] for m in envoyes} == {"dejapasse@a.fr", "dansfenetre@a.fr"}


def test_prevenir_dry_run_n_envoie_rien(db):
    s, path = db
    _user(s, "dansfenetre@a.fr", CUTOFF + timedelta(days=3))
    n, envoyes = _prevenir(path, dry_run=True)
    assert n == 1 and envoyes == []


def test_prevenir_un_echec_d_envoi_ne_bloque_pas_les_autres(db):
    s, path = db
    _user(s, "a@a.fr", CUTOFF + timedelta(days=1))
    _user(s, "b@a.fr", CUTOFF + timedelta(days=2))
    recus = []

    def send(msg):
        if msg["To"] == "a@a.fr":
            raise OSError("smtp down")
        recus.append(msg["To"])

    conn = sqlite3.connect(path)
    assert purge_rgpd.prevenir_users(conn, CUTOFF, 7, False, False, send=send, now=NOW) == 1
    conn.close()
    assert recus == ["b@a.fr"]


def test_years_ago_29_fevrier():
    assert purge_rgpd.years_ago(datetime(2028, 2, 29), 3) == datetime(2025, 2, 28)
