"""Clôture du mercredi 16h, adhésions Yapla, crédits admin, réservations avec emprunteur, PDF de retraits, événements."""
from datetime import datetime

from fastapi.testclient import TestClient
from sqlmodel import select

import booking
from auth import get_password_hash
from main import app
from membership import generate_temp_password, parse_type_adhesion
from models import Lieu, Objet, User

client = TestClient(app)


def _base(session):
    admin = User(nom="Admin", prenom="A", email="admin@test.com", password_hash=get_password_hash("admin"), is_admin=True)
    user = User(nom="Durand", prenom="Alice", email="alice@test.com", password_hash=get_password_hash("user"),
                telephone="0612345678")
    lieu = Lieu(nom="LAC", lat=0.0, long=0.0, adresse="1 rue Test")
    objet = Objet(nom="Perceuse", description="x")
    for o in (admin, user, lieu, objet):
        session.add(o)
    session.commit()
    for o in (admin, user, lieu, objet):
        session.refresh(o)
    return admin, user, lieu, objet


def _login(email, password):
    res = client.post("/auth/login", data={"username": email, "password": password})
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _freeze(monkeypatch, when):
    monkeypatch.setattr(booking, "now_paris", lambda: when)


# --- clôture mercredi 16h ---

def test_premier_jeudi_reservable():
    # mercredi 15h59 -> jeudi demain ; mercredi 16h00 -> jeudi suivant ; jeudi -> jeudi suivant
    assert booking.first_bookable_thursday(datetime(2030, 1, 2, 15, 59)) == datetime(2030, 1, 3)
    assert booking.first_bookable_thursday(datetime(2030, 1, 2, 16, 0)) == datetime(2030, 1, 10)
    assert booking.first_bookable_thursday(datetime(2030, 1, 3, 9, 0)) == datetime(2030, 1, 10)
    assert booking.first_bookable_thursday(datetime(2030, 1, 4, 9, 0)) == datetime(2030, 1, 10)


def test_reservation_refusee_apres_mercredi_16h(session, monkeypatch):
    _, _, lieu, objet = _base(session)
    h = _login("alice@test.com", "user")
    body = {"objet_id": objet.id, "lieu_id": lieu.id, "date_debut": "2030-01-03T10:00:00", "nb_semaines": 1}

    _freeze(monkeypatch, datetime(2030, 1, 2, 16, 0))
    r = client.post("/reservations", json=body, headers=h)
    assert r.status_code == 400 and "mercredi 16h" in r.json()["detail"]
    assert client.get("/users/me", headers=h).json()["credits"] == 60  # rien débité

    _freeze(monkeypatch, datetime(2030, 1, 2, 15, 59))
    assert client.post("/reservations", json=body, headers=h).status_code == 200


def test_semaine_suivante_reste_reservable_apres_la_cloture(session, monkeypatch):
    _, _, lieu, objet = _base(session)
    h = _login("alice@test.com", "user")
    _freeze(monkeypatch, datetime(2030, 1, 2, 17, 0))
    body = {"objet_id": objet.id, "lieu_id": lieu.id, "date_debut": "2030-01-10T10:00:00", "nb_semaines": 1}
    assert client.post("/reservations", json=body, headers=h).status_code == 200


# --- adhésions ---

def test_parse_type_et_mot_de_passe():
    assert parse_type_adhesion("2 - Standard") == "standard"
    assert parse_type_adhesion("1 - Solidaire") == "solidaire"
    assert parse_type_adhesion("3 - Bienfaiteur·ice / Structure") == "bienfaiteur"
    assert parse_type_adhesion("4 - Ateliers / Soutien") == "soutien"
    assert parse_type_adhesion(None) is None
    assert generate_temp_password("Clément", datetime(2026, 12, 4)) == "clement0412"
    assert generate_temp_password("Jean-Marc", datetime(2026, 12, 4)) == "jeanmarc0412"


ADHESION = {"email": "Quentin.Lepere@sfr.fr", "prenom": "Quentin", "nom": "LEPERE", "telephone": "0624240896",
            "type_adhesion": "2 - Standard", "password": "Quentin0412"}


def test_adhesion_exige_la_cle(session, monkeypatch):
    monkeypatch.setenv("ADHESION_API_KEY", "secret")
    assert client.post("/integrations/adhesion", json=ADHESION).status_code == 401
    assert client.post("/integrations/adhesion", json=ADHESION, headers={"X-Adhesion-Key": "nope"}).status_code == 401
    monkeypatch.delenv("ADHESION_API_KEY")
    assert client.post("/integrations/adhesion", json=ADHESION, headers={"X-Adhesion-Key": "secret"}).status_code == 401


def test_adhesion_cree_puis_recredite(session, monkeypatch):
    monkeypatch.setenv("ADHESION_API_KEY", "secret")
    key = {"X-Adhesion-Key": "secret"}
    r = client.post("/integrations/adhesion", json=ADHESION, headers=key)
    assert r.status_code == 200 and r.json()["status"] == "created" and r.json()["credits"] == 60

    h = _login("quentin.lepere@sfr.fr", "Quentin0412")
    me = client.get("/users/me", headers=h).json()
    assert me["telephone"] == "0624240896" and me["type_adhesion"] == "standard"
    assert me["created_at"] and me["has_default_password"] is True

    # changement de mot de passe : l'avertissement disparaît
    assert client.put("/users/me/password", json={"current_password": "Quentin0412", "new_password": "NouveauPass1"},
                      headers=h).status_code == 200
    h = _login("quentin.lepere@sfr.fr", "NouveauPass1")
    assert client.get("/users/me", headers=h).json()["has_default_password"] is False

    # il consomme des crédits, puis réadhère : crédits remis à 60, mot de passe inchangé
    user = session.exec(select(User).where(User.email == "quentin.lepere@sfr.fr")).first()
    user.credits = 7
    session.add(user)
    session.commit()
    r = client.post("/integrations/adhesion", json={**ADHESION, "password": "Autre0101"}, headers=key)
    assert r.json()["status"] == "recredited" and r.json()["credits"] == 60
    _login("quentin.lepere@sfr.fr", "NouveauPass1")  # ancien mot de passe toujours valide


def test_adhesion_complete_le_nom_d_un_compte_existant_sans_ecraser(session, monkeypatch):
    monkeypatch.setenv("ADHESION_API_KEY", "k")
    vide = User(nom="", prenom="", email="vide@test.com", password_hash=get_password_hash("x"))
    plein = User(nom="Dupond", prenom="Zoe", email="plein@test.com", password_hash=get_password_hash("x"))
    session.add(vide); session.add(plein); session.commit()
    h = {"X-Adhesion-Key": "k"}
    for mail in ("vide@test.com", "plein@test.com"):
        r = client.post("/integrations/adhesion", headers=h, json={
            "email": mail, "prenom": "Alice", "nom": "Martin", "password": "x", "type_adhesion": "2 - Standard"})
        assert r.status_code == 200 and r.json()["status"] == "recredited"
    session.expire_all()
    v = session.exec(select(User).where(User.email == "vide@test.com")).one()
    p = session.exec(select(User).where(User.email == "plein@test.com")).one()
    assert (v.prenom, v.nom) == ("Alice", "Martin")
    assert (p.prenom, p.nom) == ("Zoe", "Dupond")


def test_adhesion_soutien_zero_credit_mais_compte_actif(session, monkeypatch):
    monkeypatch.setenv("ADHESION_API_KEY", "secret")
    _, _, lieu, objet = _base(session)
    r = client.post("/integrations/adhesion", headers={"X-Adhesion-Key": "secret"},
                    json={**ADHESION, "type_adhesion": "4 - Ateliers / Soutien"})
    assert r.json()["credits"] == 0
    h = _login("quentin.lepere@sfr.fr", "Quentin0412")
    res = client.post("/reservations", headers=h, json={
        "objet_id": objet.id, "lieu_id": lieu.id, "date_debut": "2030-01-03T10:00:00", "nb_semaines": 1})
    assert res.status_code == 400 and "Soutien" in res.json()["detail"]


# --- crédits admin ---

def test_credits_admin(session):
    _, user, _, _ = _base(session)
    ah, uh = _login("admin@test.com", "admin"), _login("alice@test.com", "user")
    url = f"/admin/users/{user.id}/credits"
    assert client.post(url, json={"operation": "ajouter", "montant": 5}, headers=ah).json()["credits"] == 65
    assert client.post(url, json={"operation": "retirer", "montant": 100}, headers=ah).json()["credits"] == 0
    assert client.post(url, json={"operation": "reset"}, headers=ah).json()["credits"] == 60
    assert client.post(url, json={"operation": "retirer"}, headers=ah).status_code == 400
    assert client.post(url, json={"operation": "x"}, headers=ah).status_code == 400
    assert client.post(url, json={"operation": "reset"}, headers=uh).status_code == 403
    assert [u["email"] for u in client.get("/admin/users?q=durand", headers=ah).json()] == ["alice@test.com"]


def test_recherche_super_indique_le_mot_de_passe_temporaire(session, monkeypatch):
    monkeypatch.setenv("superUserPassword", "secret123")
    monkeypatch.setenv("ADHESION_API_KEY", "k")
    _base(session)
    client.post("/integrations/adhesion", headers={"X-Adhesion-Key": "k"}, json={
        "email": "new@test.com", "prenom": "Jean", "nom": "Dupuis", "password": "Jean0412", "type_adhesion": "2 - Standard"})
    found = {u["email"]: u for u in client.post(
        "/admin/users/super-search", json={"password": "secret123"}).json()}
    assert found["new@test.com"]["has_default_password"] is True      # mot de passe temporaire jamais changé
    assert found["alice@test.com"]["has_default_password"] is False   # mot de passe choisi par l'utilisateur


def test_super_update_modifie_uniquement_les_champs_fournis(session, monkeypatch):
    monkeypatch.setenv("superUserPassword", "secret123")
    _base(session)
    url = "/admin/users/super-update"
    base = {"password": "secret123", "email": "alice@test.com"}

    r = client.post(url, json={**base, "telephone": "0700000000", "type_adhesion": "1 - Solidaire", "credits": 42})
    u = r.json()
    assert r.status_code == 200 and u["telephone"] == "0700000000" and u["type_adhesion"] == "solidaire" and u["credits"] == 42
    assert (u["prenom"], u["nom"]) == ("Alice", "Durand")          # non fournis : inchangés

    u = client.post(url, json={**base, "prenom": "Alicia", "nouvel_email": "Alicia@Test.com"}).json()
    assert u["prenom"] == "Alicia" and u["email"] == "alicia@test.com" and u["credits"] == 42

    # Erreurs : e-mail déjà pris, type inconnu, nom vide, crédits négatifs, inconnu, mauvais mot de passe
    other = {"password": "secret123", "email": "alicia@test.com"}
    assert client.post(url, json={**other, "nouvel_email": "admin@test.com"}).status_code == 409
    assert client.post(url, json={**other, "type_adhesion": "9 - Zzz"}).status_code == 400
    assert client.post(url, json={**other, "nom": "  "}).status_code == 400
    assert client.post(url, json={**other, "credits": -1}).status_code == 400
    assert client.post(url, json={**other, "email": "nobody@test.com", "credits": 1}).status_code == 404
    assert client.post(url, json={**other, "password": "mauvais", "credits": 1}).status_code == 401

    # Création si inconnu (prénom + nom fournis) : mot de passe "prénomJJMM" sans accent/tiret/majuscule
    r = client.post(url, json={**other, "email": "Jean@Test.com", "prenom": "Élise-Marie", "nom": "Dupont", "type_adhesion": "4 - Soutien"})
    assert r.status_code == 201
    u = r.json()
    assert u["email"] == "jean@test.com" and u["credits"] == 0 and u["has_default_password"] is True
    pw = "elisemarie" + datetime.utcnow().strftime("%d%m")
    assert "Authorization" in _login("jean@test.com", pw)
    # Rappel : mise à jour (200), pas de doublon
    assert client.post(url, json={**other, "email": "jean@test.com", "prenom": "Élise-Marie", "nom": "Dupont", "credits": 5}).status_code == 200


def test_credits_et_recherche_super_password(session, monkeypatch):
    monkeypatch.setenv("superUserPassword", "secret123")
    _, user, _, _ = _base(session)
    ok = {"password": "secret123", "email": "alice@test.com"}
    url = "/admin/users/super-credits"
    assert client.post(url, json={**ok, "operation": "ajouter", "montant": 5}).json()["credits"] == 65
    assert client.post(url, json={**ok, "operation": "retirer", "montant": 100}).json()["credits"] == 0
    assert client.post(url, json={**ok, "operation": "reset"}).json()["credits"] == 60
    assert client.post(url, json={**ok, "operation": "retirer"}).status_code == 400
    assert client.post(url, json={**ok, "operation": "x"}).status_code == 400
    assert client.post(url, json={**ok, "email": "inconnu@test.com", "operation": "reset"}).status_code == 404
    assert client.post(url, json={**ok, "password": "mauvais", "operation": "reset"}).status_code == 401

    found = client.post("/admin/users/super-search", json={"password": "secret123", "q": "durand"}).json()
    assert [u["email"] for u in found] == ["alice@test.com"]
    assert client.post("/admin/users/super-search", json={"password": "mauvais"}).status_code == 401
    monkeypatch.delenv("superUserPassword")
    assert client.post("/admin/users/super-search", json={"password": ""}).status_code == 401


# --- réservations : emprunteur visible, PDF ---

def test_admin_voit_l_emprunteur_et_le_pdf_par_lieu(session):
    _, _, lieu, objet = _base(session)
    ah, uh = _login("admin@test.com", "admin"), _login("alice@test.com", "user")
    assert client.post("/reservations", headers=uh, json={
        "objet_id": objet.id, "lieu_id": lieu.id, "date_debut": "2030-01-03T10:00:00", "nb_semaines": 1}).status_code == 200

    res = client.get("/admin/reservations", headers=ah).json()[0]
    assert res["user"]["email"] == "alice@test.com" and res["user"]["telephone"] == "0612345678"
    assert "user" not in client.get("/reservations/me", headers=uh).json()[0]

    pdf = client.get("/admin/reservations/retraits.pdf", headers=ah)
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf" and pdf.content[:4] == b"%PDF"
    assert client.get("/admin/reservations/retraits.pdf", headers=uh).status_code == 403


def test_pdf_retraits_vide(session):
    _base(session)
    ah = _login("admin@test.com", "admin")
    assert client.get("/admin/reservations/retraits.pdf", headers=ah).content[:4] == b"%PDF"


# --- événements ---

def test_evenements_inscription_et_desinscription(session):
    _base(session)
    ah, uh = _login("admin@test.com", "admin"), _login("alice@test.com", "user")
    ev = client.post("/admin/evenements", headers=ah, json={
        "titre": "Atelier réparation", "adresse": "Dijon", "date_debut": "2099-05-01T18:00:00",
        "description": "Venez", "url_yapla": "https://exemple.yapla.com/e/1"}).json()
    assert client.post("/admin/evenements", headers=uh, json={"titre": "x", "date_debut": "2099-05-01T18:00:00"}).status_code == 403

    assert client.get("/evenements", headers=uh).json()[0]["inscrit"] is False
    assert client.post(f"/evenements/{ev['id']}/inscription", headers=uh).json()["inscrit"] is True
    assert client.get("/evenements", headers=uh).json()[0]["inscrit"] is True
    assert [i["email"] for i in client.get(f"/admin/evenements/{ev['id']}/inscrits", headers=ah).json()] == ["alice@test.com"]

    assert client.delete(f"/evenements/{ev['id']}/inscription", headers=uh).json()["inscrit"] is False
    assert client.delete(f"/evenements/{ev['id']}/inscription", headers=uh).status_code == 400

    a_verifier = client.get("/admin/evenements/desinscriptions", headers=ah).json()
    assert len(a_verifier) == 1 and a_verifier[0]["evenement_titre"] == "Atelier réparation"
    assert client.post(f"/admin/evenements/desinscriptions/{a_verifier[0]['inscription_id']}/traiter", headers=ah).status_code == 200
    assert client.get("/admin/evenements/desinscriptions", headers=ah).json() == []

    # réinscription possible, puis suppression de l'événement
    assert client.post(f"/evenements/{ev['id']}/inscription", headers=uh).json()["inscrit"] is True
    assert client.delete(f"/admin/evenements/{ev['id']}", headers=ah).status_code == 200
    assert client.get("/evenements").json() == []


def test_evenements_passes_masques_aux_utilisateurs(session):
    _base(session)
    ah = _login("admin@test.com", "admin")
    client.post("/admin/evenements", headers=ah, json={"titre": "Vieux", "date_debut": "2001-01-01T10:00:00"})
    assert client.get("/evenements").json() == []
    assert len(client.get("/admin/evenements", headers=ah).json()) == 1


# --- script d'inscription par mail ---

def _script():
    import importlib.util
    spec = importlib.util.spec_from_file_location("inscriptions_mail", "scripts/inscriptions_mail.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


MAIL = """Nouvelle adhésion validée :

"Quentin

LEPERE

quentin.lepere@sfr.fr

0624240896

18-04-2027

2 - Standard

04-12-2026

Mot de passe temporaire :

Quentin19-04-2026"
""".splitlines()


def test_script_parse_nouveau_format():
    info, err = _script().parse_lines(MAIL)
    assert err is None
    assert (info["prenom"], info["nom"], info["email"]) == ("Quentin", "LEPERE", "quentin.lepere@sfr.fr")
    assert info["telephone"] == "0624240896" and info["type_adhesion"] == "2 - Standard"
    assert info["date_debut"] == datetime(2026, 12, 4) and info["date_fin"] == datetime(2027, 4, 18)


def test_script_exige_nom_et_prenom():
    mod = _script()
    assert mod.parse_lines(["Nouvelle adhésion validée :", "a@b.fr"])[0] is None
    info, err = mod.parse_lines(["Nouvelle adhésion validée :", "a@b.fr", "0612345678"])
    assert info is None and err


def test_archivage_reservation_terminee(session):
    from models import Reservation
    _, _, lieu, objet = _base(session)
    ah, uh = _login("admin@test.com", "admin"), _login("alice@test.com", "user")
    rid = client.post("/reservations", headers=uh, json={
        "objet_id": objet.id, "lieu_id": lieu.id, "date_debut": "2030-01-03T10:00:00", "nb_semaines": 1}).json()["id"]

    # Pas terminée : refus
    assert client.post(f"/admin/reservations/{rid}/archiver", headers=ah).status_code == 400
    # Réservé aux admins, 404 si inconnue
    assert client.post(f"/admin/reservations/{rid}/archiver", headers=uh).status_code == 403
    assert client.post("/admin/reservations/9999/archiver", headers=ah).status_code == 404

    res = session.get(Reservation, rid)
    res.status = "terminee"
    session.add(res)
    session.commit()

    assert client.post(f"/admin/reservations/{rid}/archiver", headers=ah).json()["archivee"] is True
    # Masquée de la gestion, visible dans les archives, conservée en base et côté adhérent
    assert client.get("/admin/reservations", headers=ah).json() == []
    arch = client.get("/admin/reservations/archivees", headers=ah).json()
    assert [a["id"] for a in arch] == [rid] and arch[0]["user"]["email"] == "alice@test.com"
    assert client.get("/admin/reservations/archivees", headers=uh).status_code == 403
    assert session.get(Reservation, rid) is not None
    assert [r["id"] for r in client.get("/reservations/historique", headers=uh).json()] == [rid]

    # Désarchivage
    assert client.post(f"/admin/reservations/{rid}/desarchiver", headers=ah).json()["archivee"] is False
    assert len(client.get("/admin/reservations", headers=ah).json()) == 1
    assert client.get("/admin/reservations/archivees", headers=ah).json() == []


def test_mot_de_passe_aleatoire_et_mail_de_bienvenue():
    from membership import generate_random_password
    pw = generate_random_password()
    assert len(pw) == 8 and not set(pw) & set("0O1lIo")
    assert generate_random_password() != generate_random_password()
    info, _ = _script().parse_lines(MAIL)
    msg = _script().welcome_message("contact@larmoirecommune.fr", "L'Armoire Commune", info, "Abc23xyz")
    body = msg.get_content()
    assert msg["To"] == "quentin.lepere@sfr.fr" and "Abc23xyz" in body and "quentin.lepere@sfr.fr" in body
    assert "retrouvez l'application ici ! https://www.larmoirecommune.fr/fr/app" in body


def test_super_delete(session, monkeypatch):
    monkeypatch.setenv("superUserPassword", "secret123")
    _base(session)
    url = "/admin/users/super-delete"
    ok = {"password": "secret123", "email": "alice@test.com"}
    assert client.post(url, json={**ok, "password": "x"}).status_code == 401
    assert client.post(url, json={**ok, "email": "nobody@test.com"}).status_code == 404
    assert client.post(url, json=ok).json() == {"status": "deleted", "email": "alice@test.com"}
    assert session.exec(select(User).where(User.email == "alice@test.com")).first() is None
    assert client.post(url, json=ok).status_code == 404


def test_objet_lourd_uniquement_a_la_maladiere(session):
    """TODO(temporaire) : règle codée en dur (lieu id 2) en attendant des lieux par objet."""
    admin, _, lieu1, objet = _base(session)
    maladiere = Lieu(nom="Maison Maladière", lat=47.34091, long=5.04, adresse="25 rue Balzac 21000 Dijon")
    session.add(maladiere)
    session.commit()
    session.refresh(maladiere)
    assert maladiere.id == 2

    ah = _login("admin@test.com", "admin")
    assert client.get(f"/objets/{objet.id}", headers=ah).json()["objet_lourd"] is False
    r = client.put(f"/admin/objets/{objet.id}", json={"objet_lourd": True}, headers=ah)
    assert r.status_code == 200 and r.json()["objet_lourd"] is True
    cree = client.post("/objets", json={"nom": "Établi", "description": "x", "objet_lourd": True}, headers=ah).json()
    assert cree["objet_lourd"] is True

    uh = _login("alice@test.com", "user")
    corps = {"objet_id": objet.id, "date_debut": datetime(2025, 1, 6, 10, 0).isoformat(), "nb_semaines": 1}
    refuse = client.post("/reservations", json={**corps, "lieu_id": lieu1.id}, headers=uh)
    assert refuse.status_code == 400 and "Maladière" in refuse.json()["detail"]
    assert client.post("/reservations", json={**corps, "lieu_id": 2}, headers=uh).status_code == 200


def test_evenement_heure_de_fin(session):
    _base(session)
    ah = _login("admin@test.com", "admin")
    debut = "2030-12-18T16:00:00"
    r = client.post("/admin/evenements", json={"titre": "Atelier", "date_debut": debut, "date_fin": "2030-12-18T18:00:00"}, headers=ah)
    assert r.status_code == 200 and r.json()["date_fin"] == "2030-12-18T18:00:00"
    # fin avant le début : refusé
    assert client.post("/admin/evenements", json={"titre": "X", "date_debut": debut, "date_fin": "2030-12-18T15:00:00"}, headers=ah).status_code == 400
    # sans heure de fin : accepté, champ vide
    sans = client.post("/admin/evenements", json={"titre": "Sans fin", "date_debut": debut}, headers=ah).json()
    assert sans["date_fin"] is None
    # modification de la fin, visible dans la liste publique
    assert client.put(f"/admin/evenements/{sans['id']}", json={"date_fin": "2030-12-18T17:30:00"}, headers=ah).json()["date_fin"] == "2030-12-18T17:30:00"
    publics = {e["titre"]: e for e in client.get("/evenements").json()}
    assert publics["Sans fin"]["date_fin"] == "2030-12-18T17:30:00"
