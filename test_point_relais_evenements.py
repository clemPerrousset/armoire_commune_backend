"""Événements d'un lieu, vus par le point relais de ce lieu."""
from datetime import datetime

from fastapi.testclient import TestClient

from auth import get_password_hash
from main import app
from models import Evenement, Lieu, User, UserLieuLink

client = TestClient(app)


def create_lieu(session, nom) -> Lieu:
    lieu = Lieu(nom=nom, lat=47.0, long=5.0, adresse="1 rue du Test")
    session.add(lieu)
    session.commit()
    session.refresh(lieu)
    return lieu


def create_user(session, email, is_point_relais=False, lieux=()) -> User:
    user = User(
        nom="Test", prenom="User", email=email,
        password_hash=get_password_hash("password"),
        is_point_relais=is_point_relais,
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


def make_event(session, titre, lieu=None, date=datetime(2030, 1, 10, 18, 0)) -> Evenement:
    ev = Evenement(titre=titre, date_debut=date, lieu_id=lieu.id if lieu else None)
    session.add(ev)
    session.commit()
    session.refresh(ev)
    return ev


def _titres(response):
    return [e["titre"] for e in response.json()]


def test_only_events_of_my_lieux(session):
    a, b = create_lieu(session, "A"), create_lieu(session, "B")
    create_user(session, "pr@x.fr", is_point_relais=True, lieux=[a])
    make_event(session, "chez A", a)
    make_event(session, "chez B", b)

    r = client.get("/point-relais/evenements", headers=auth("pr@x.fr"))

    assert r.status_code == 200
    assert _titres(r) == ["chez A"]


def test_event_without_lieu_not_listed(session):
    a = create_lieu(session, "A")
    create_user(session, "pr@x.fr", is_point_relais=True, lieux=[a])
    make_event(session, "ailleurs", None)

    r = client.get("/point-relais/evenements", headers=auth("pr@x.fr"))

    assert r.status_code == 200
    assert r.json() == []


def test_two_lieux_both_listed(session):
    a, b, c = create_lieu(session, "A"), create_lieu(session, "B"), create_lieu(session, "C")
    create_user(session, "pr@x.fr", is_point_relais=True, lieux=[a, b])
    make_event(session, "chez B", b, datetime(2030, 2, 1, 18, 0))
    make_event(session, "chez A", a, datetime(2030, 1, 1, 18, 0))
    make_event(session, "chez C", c)

    r = client.get("/point-relais/evenements", headers=auth("pr@x.fr"))

    assert _titres(r) == ["chez A", "chez B"]  # triés par date


def test_past_events_not_listed(session):
    a = create_lieu(session, "A")
    create_user(session, "pr@x.fr", is_point_relais=True, lieux=[a])
    make_event(session, "passé", a, datetime(2019, 6, 1, 18, 0))
    make_event(session, "futur", a)

    r = client.get("/point-relais/evenements", headers=auth("pr@x.fr"))

    assert _titres(r) == ["futur"]


def test_no_lieu_returns_empty_list(session):
    a = create_lieu(session, "A")
    create_user(session, "pr@x.fr", is_point_relais=True)
    make_event(session, "chez A", a)

    r = client.get("/point-relais/evenements", headers=auth("pr@x.fr"))

    assert r.status_code == 200
    assert r.json() == []


def test_normal_user_403(session):
    create_user(session, "m@x.fr")

    r = client.get("/point-relais/evenements", headers=auth("m@x.fr"))

    assert r.status_code == 403
