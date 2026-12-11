"""Réservations d'un lieu, vues par le point relais de ce lieu."""
from datetime import datetime

from fastapi.testclient import TestClient

from auth import get_password_hash
from main import app
from models import Lieu, Objet, Reservation, User, UserLieuLink

client = TestClient(app)


def create_lieu(session, nom) -> Lieu:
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


def make_reservation(session, borrower, lieu, status="en_preparation", archivee=False) -> Reservation:
    objet = Objet(nom="Perceuse", description="d")
    session.add(objet)
    session.commit()
    res = Reservation(
        date_debut=datetime(2030, 1, 3), date_fin=datetime(2030, 1, 10), status=status,
        user_id=borrower.id, objet_id=objet.id, lieu_id=lieu.id, archivee=archivee,
    )
    session.add(res)
    session.commit()
    session.refresh(res)
    return res


def _ids(response):
    return {r["id"] for r in response.json()}


def test_point_relais_sees_only_own_lieu(session):
    a, b = create_lieu(session, "A"), create_lieu(session, "B")
    borrower = create_user(session, "m@x.fr")
    create_user(session, "pr@x.fr", is_point_relais=True, lieux=[a])
    res_a = make_reservation(session, borrower, a)
    make_reservation(session, borrower, b)

    r = client.get("/point-relais/reservations", headers=auth("pr@x.fr"))

    assert r.status_code == 200
    assert _ids(r) == {res_a.id}
    assert r.json()[0]["user"]["email"] == "m@x.fr"


def test_point_relais_with_two_lieux_sees_both(session):
    a, b, c = create_lieu(session, "A"), create_lieu(session, "B"), create_lieu(session, "C")
    borrower = create_user(session, "m@x.fr")
    create_user(session, "pr@x.fr", is_point_relais=True, lieux=[a, b])
    res_a, res_b = make_reservation(session, borrower, a), make_reservation(session, borrower, b)
    make_reservation(session, borrower, c)

    r = client.get("/point-relais/reservations", headers=auth("pr@x.fr"))

    assert _ids(r) == {res_a.id, res_b.id}


def test_archived_reservation_hidden(session):
    a = create_lieu(session, "A")
    borrower = create_user(session, "m@x.fr")
    create_user(session, "pr@x.fr", is_point_relais=True, lieux=[a])
    make_reservation(session, borrower, a, status="terminee", archivee=True)

    r = client.get("/point-relais/reservations", headers=auth("pr@x.fr"))

    assert r.status_code == 200
    assert r.json() == []


def test_status_filter(session):
    a = create_lieu(session, "A")
    borrower = create_user(session, "m@x.fr")
    create_user(session, "pr@x.fr", is_point_relais=True, lieux=[a])
    make_reservation(session, borrower, a, status="en_preparation")
    retire = make_reservation(session, borrower, a, status="retire")

    r = client.get("/point-relais/reservations", params={"status": "retire"}, headers=auth("pr@x.fr"))

    assert _ids(r) == {retire.id}


def test_unknown_status_returns_empty(session):
    a = create_lieu(session, "A")
    borrower = create_user(session, "m@x.fr")
    create_user(session, "pr@x.fr", is_point_relais=True, lieux=[a])
    make_reservation(session, borrower, a)

    r = client.get("/point-relais/reservations", params={"status": "nimporte"}, headers=auth("pr@x.fr"))

    assert r.status_code == 200
    assert r.json() == []


def test_point_relais_without_lieu_gets_empty_list(session):
    a = create_lieu(session, "A")
    borrower = create_user(session, "m@x.fr")
    create_user(session, "pr@x.fr", is_point_relais=True)
    make_reservation(session, borrower, a)

    r = client.get("/point-relais/reservations", headers=auth("pr@x.fr"))

    assert r.status_code == 200
    assert r.json() == []


def test_admin_without_lieu_gets_empty_list(session):
    a = create_lieu(session, "A")
    borrower = create_user(session, "m@x.fr")
    create_user(session, "admin@x.fr", is_admin=True)
    make_reservation(session, borrower, a)

    r = client.get("/point-relais/reservations", headers=auth("admin@x.fr"))

    assert r.status_code == 200
    assert r.json() == []


def test_normal_user_403(session):
    create_user(session, "m@x.fr")

    r = client.get("/point-relais/reservations", headers=auth("m@x.fr"))

    assert r.status_code == 403
