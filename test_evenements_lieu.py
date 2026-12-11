"""Lieu optionnel sur les événements (profil point relais)."""
import sqlite3

from fastapi.testclient import TestClient
from sqlalchemy import create_engine as sa_create_engine
from sqlmodel import select

import database
import migrate as migrate_module
from auth import get_password_hash
from main import app
from models import Evenement, Lieu, User, UserLieuLink

client = TestClient(app)


def create_lieu(session, nom="Lieu A") -> Lieu:
    lieu = Lieu(nom=nom, lat=47.0, long=5.0, adresse="1 rue du Test")
    session.add(lieu)
    session.commit()
    session.refresh(lieu)
    return lieu


def create_user(session, email, is_admin=False, is_point_relais=False, lieux=()) -> User:
    user = User(
        nom="Test", prenom="User", email=email,
        password_hash=get_password_hash("password"),
        is_admin=is_admin, is_point_relais=is_point_relais,
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    for lieu in lieux:
        session.add(UserLieuLink(user_id=user.id, lieu_id=lieu.id))
    session.commit()
    return user


def auth(email) -> dict:
    token = client.post("/auth/login", data={"username": email, "password": "password"}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _event_body(**extra):
    return {"titre": "Atelier", "date_debut": "2030-01-10T18:00:00", **extra}


def test_admin_creates_event_with_lieu(session):
    create_user(session, "admin@x.fr", is_admin=True)
    lieu = create_lieu(session)

    r = client.post("/admin/evenements", json=_event_body(lieu_id=lieu.id), headers=auth("admin@x.fr"))

    assert r.status_code == 200
    assert r.json()["lieu_id"] == lieu.id


def test_create_event_unknown_lieu_404(session):
    create_user(session, "admin@x.fr", is_admin=True)

    r = client.post("/admin/evenements", json=_event_body(lieu_id=9999), headers=auth("admin@x.fr"))

    assert r.status_code == 404
    assert session.exec(select(Evenement)).all() == []


def test_update_event_can_clear_lieu(session):
    create_user(session, "admin@x.fr", is_admin=True)
    lieu = create_lieu(session)
    h = auth("admin@x.fr")
    ev_id = client.post("/admin/evenements", json=_event_body(lieu_id=lieu.id), headers=h).json()["id"]

    # champ absent : inchangé
    r = client.put(f"/admin/evenements/{ev_id}", json={"titre": "x"}, headers=h)
    assert r.status_code == 200
    assert r.json()["lieu_id"] == lieu.id

    # null explicite : le lieu est retiré
    r = client.put(f"/admin/evenements/{ev_id}", json={"lieu_id": None}, headers=h)
    assert r.status_code == 200
    assert r.json()["lieu_id"] is None


def test_update_event_unknown_lieu_404(session):
    create_user(session, "admin@x.fr", is_admin=True)
    h = auth("admin@x.fr")
    ev_id = client.post("/admin/evenements", json=_event_body(), headers=h).json()["id"]

    r = client.put(f"/admin/evenements/{ev_id}", json={"lieu_id": 9999}, headers=h)

    assert r.status_code == 404


def test_delete_lieu_nulls_event_lieu_id(session):
    create_user(session, "admin@x.fr", is_admin=True)
    lieu = create_lieu(session)
    h = auth("admin@x.fr")
    ev_id = client.post("/admin/evenements", json=_event_body(lieu_id=lieu.id), headers=h).json()["id"]

    r = client.delete(f"/admin_meta/lieux/{lieu.id}", headers=h)

    assert r.status_code == 200
    session.expire_all()
    ev = session.get(Evenement, ev_id)
    assert ev is not None
    assert ev.lieu_id is None


def test_migrate_adds_lieu_id_to_existing_evenement_table(monkeypatch, tmp_path):
    db_file = tmp_path / "old_evenement.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute(
        "CREATE TABLE evenement (id INTEGER PRIMARY KEY, titre VARCHAR NOT NULL, description VARCHAR, "
        "adresse VARCHAR, date_debut DATETIME NOT NULL, date_fin DATETIME, image VARCHAR, "
        "url_yapla VARCHAR, created_at DATETIME NOT NULL)"
    )
    conn.execute(
        "INSERT INTO evenement (titre, date_debut, created_at) VALUES ('Ancien', '2030-01-01 10:00:00', '2020-01-01 00:00:00')"
    )
    conn.commit()
    conn.close()
    test_engine = sa_create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    monkeypatch.setattr(database, "engine", test_engine)
    monkeypatch.setattr(migrate_module, "engine", test_engine)

    migrate_module.migrate()

    with test_engine.connect() as c:
        cols = {row[1] for row in c.exec_driver_sql("PRAGMA table_info(evenement)")}
        assert "lieu_id" in cols
        assert c.exec_driver_sql("SELECT lieu_id FROM evenement WHERE titre='Ancien'").first()[0] is None
