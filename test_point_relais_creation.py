"""Création d'un compte point relais par un admin, et lieux exposés dans /users/me."""
from fastapi.testclient import TestClient
from sqlmodel import select

from auth import get_password_hash
from main import app
from models import Lieu, User, UserLieuLink

client = TestClient(app)


def create_lieu(session, nom="Lieu A") -> Lieu:
    lieu = Lieu(nom=nom, lat=47.0, long=5.0, adresse="1 rue du Test")
    session.add(lieu)
    session.commit()
    session.refresh(lieu)
    return lieu


def create_user(session, email, is_admin=False, is_point_relais=False) -> User:
    user = User(
        nom="Test", prenom="User", email=email,
        password_hash=get_password_hash("password"),
        is_admin=is_admin, is_point_relais=is_point_relais,
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


def auth(email, password="password") -> dict:
    token = client.post("/auth/login", data={"username": email, "password": password}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _create(headers, **body):
    return client.post("/admin/point-relais", json=body, headers=headers)


def test_admin_creates_point_relais(session):
    create_user(session, "admin@x.fr", is_admin=True)
    lieu = create_lieu(session)

    r = _create(auth("admin@x.fr"), email="pr@x.fr", password="secret1", lieu_id=lieu.id)

    assert r.status_code == 200
    data = r.json()
    assert data["is_point_relais"] is True
    assert data["is_admin"] is False
    assert data["lieux"] == [{"id": lieu.id, "nom": lieu.nom}]
    login = client.post("/auth/login", data={"username": "pr@x.fr", "password": "secret1"})
    assert login.status_code == 200


def test_email_is_trimmed(session):
    create_user(session, "admin@x.fr", is_admin=True)
    lieu = create_lieu(session)

    r = _create(auth("admin@x.fr"), email="  pr@x.fr ", password="secret1", lieu_id=lieu.id)

    assert r.status_code == 200
    assert session.exec(select(User).where(User.email == "pr@x.fr")).first() is not None


def test_blank_email_400(session):
    create_user(session, "admin@x.fr", is_admin=True)
    lieu = create_lieu(session)

    r = _create(auth("admin@x.fr"), email="   ", password="secret1", lieu_id=lieu.id)

    assert r.status_code == 400


def test_unknown_lieu_404(session):
    create_user(session, "admin@x.fr", is_admin=True)

    r = _create(auth("admin@x.fr"), email="pr@x.fr", password="secret1", lieu_id=9999)

    assert r.status_code == 404
    assert session.exec(select(User).where(User.email == "pr@x.fr")).first() is None


def test_duplicate_email_409(session):
    create_user(session, "admin@x.fr", is_admin=True)
    create_user(session, "pr@x.fr")
    lieu = create_lieu(session)

    r = _create(auth("admin@x.fr"), email="pr@x.fr", password="secret1", lieu_id=lieu.id)

    assert r.status_code == 409


def test_short_password_400(session):
    create_user(session, "admin@x.fr", is_admin=True)
    lieu = create_lieu(session)

    r = _create(auth("admin@x.fr"), email="pr@x.fr", password="12345", lieu_id=lieu.id)

    assert r.status_code == 400
    assert session.exec(select(User).where(User.email == "pr@x.fr")).first() is None


def test_non_admin_403(session):
    create_user(session, "user@x.fr")
    create_user(session, "pr0@x.fr", is_point_relais=True)
    lieu = create_lieu(session)

    for who in ("user@x.fr", "pr0@x.fr"):
        r = _create(auth(who), email="new@x.fr", password="secret1", lieu_id=lieu.id)
        assert r.status_code == 403


def test_users_me_exposes_lieux(session):
    user = create_user(session, "pr@x.fr", is_point_relais=True)
    lieu = create_lieu(session)
    session.add(UserLieuLink(user_id=user.id, lieu_id=lieu.id))
    session.commit()

    r = client.get("/users/me", headers=auth("pr@x.fr"))

    assert r.status_code == 200
    assert r.json()["lieux"] == [{"id": lieu.id, "nom": lieu.nom}]
