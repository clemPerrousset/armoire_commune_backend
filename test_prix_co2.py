"""Prix neuf / CO2 des objets : endpoints super-*, bilan utilisateur, stats admin (trimestre, plage libre, économies)."""
from datetime import datetime, timedelta

import pytest

import pdf_report
from auth import get_password_hash
from membership import ADHESION_EUR
from models import Objet, Reservation, User
from stats_service import compute_stats
from test_reservations import _create_base_data, _login, client

NOW = datetime(2030, 1, 15, 12, 0)
SUPER = "secret123"
SEARCH = "/admin/objets/super-search"
UPDATE = "/admin/objets/super-update"


@pytest.fixture(autouse=True)
def _super_password(monkeypatch):
    monkeypatch.setenv("superUserPassword", SUPER)


def _objet(session, nom, prix=None, co2=None, source=None):
    o = Objet(nom=nom, description="x", prix_neuf=prix, co2_kg=co2, estimation_source=source)
    session.add(o)
    session.commit()
    session.refresh(o)
    return o


def _user(session, email, nom="Autre"):
    u = User(nom=nom, prenom="Bob", email=email, password_hash=get_password_hash("pw"))
    session.add(u)
    session.commit()
    session.refresh(u)
    return u


def _res(session, objet, user, debut, status="terminee", archivee=False, semaines=1):
    session.add(Reservation(
        date_debut=debut, date_fin=debut + timedelta(days=6), status=status, nb_semaines=semaines,
        archivee=archivee, user_id=user.id, objet_id=objet.id,
    ))
    session.commit()


# ---------------------------------------------------------------- super-search

def test_super_search_trie_par_nom_et_filtre(session):
    _objet(session, "Perceuse", 80, 12, "estime")
    _objet(session, "échelle")
    _objet(session, "Agrafeuse", 10, 1.5, "manuel")

    r = client.post(SEARCH, json={"password": SUPER})
    assert r.status_code == 200
    assert [o["nom"] for o in r.json()] == ["Agrafeuse", "échelle", "Perceuse"]
    assert set(r.json()[0]) == {"id", "nom", "prix_neuf", "co2_kg", "estimation_source"}
    assert r.json()[2]["prix_neuf"] == 80 and r.json()[1]["prix_neuf"] is None

    # filtre insensible à la casse et aux accents
    assert [o["nom"] for o in client.post(SEARCH, json={"password": SUPER, "q": "ECHEL"}).json()] == ["échelle"]
    assert [o["nom"] for o in client.post(SEARCH, json={"password": SUPER, "q": "eu"}).json()] == ["Agrafeuse", "Perceuse"]
    assert client.post(SEARCH, json={"password": SUPER, "q": "zzz"}).json() == []


def test_super_search_mot_de_passe(session, monkeypatch):
    _objet(session, "Perceuse")
    assert client.post(SEARCH, json={"password": "mauvais"}).status_code == 401
    monkeypatch.delenv("superUserPassword")
    assert client.post(SEARCH, json={"password": SUPER}).status_code == 401
    assert client.post(SEARCH, json={"password": ""}).status_code == 401


# ---------------------------------------------------------------- super-update

def test_super_update_par_id_source_manuel_par_defaut(session):
    o = _objet(session, "Perceuse")
    r = client.post(UPDATE, json={"password": SUPER, "id": o.id, "prix_neuf": 79.9, "co2_kg": 12.5})
    assert r.status_code == 200
    assert r.json() == {"id": o.id, "nom": "Perceuse", "prix_neuf": 79.9, "co2_kg": 12.5, "estimation_source": "manuel"}
    session.refresh(o)
    assert (o.prix_neuf, o.co2_kg, o.estimation_source) == (79.9, 12.5, "manuel")


def test_super_update_source_explicite_et_champs_partiels(session):
    o = _objet(session, "Perceuse", 50, 5, "manuel")
    # source fournie : respectée ; seuls les champs fournis changent
    r = client.post(UPDATE, json={"password": SUPER, "id": o.id, "prix_neuf": 80, "estimation_source": "estime"})
    assert r.json() == {"id": o.id, "nom": "Perceuse", "prix_neuf": 80, "co2_kg": 5, "estimation_source": "estime"}
    # rien d'autre que id : aucun changement (la source ne repasse pas à « manuel »)
    r = client.post(UPDATE, json={"password": SUPER, "id": o.id})
    assert r.status_code == 200 and r.json()["estimation_source"] == "estime" and r.json()["prix_neuf"] == 80
    # zéro est une valeur valide (≠ non fourni)
    r = client.post(UPDATE, json={"password": SUPER, "id": o.id, "co2_kg": 0})
    assert r.json()["co2_kg"] == 0 and r.json()["estimation_source"] == "manuel"


def test_super_update_par_nom_insensible_a_la_casse_et_idempotent(session):
    o = _objet(session, "Perceuse")
    body = {"password": SUPER, "nom": "  PERCEUSE ", "prix_neuf": 60, "co2_kg": 9, "estimation_source": "estime"}
    first = client.post(UPDATE, json=body)
    again = client.post(UPDATE, json=body)
    assert first.status_code == again.status_code == 200
    assert first.json() == again.json() == {
        "id": o.id, "nom": "Perceuse", "prix_neuf": 60, "co2_kg": 9, "estimation_source": "estime",
    }
    assert len(client.post(SEARCH, json={"password": SUPER}).json()) == 1


def test_super_update_id_et_nom_renomme(session):
    o = _objet(session, "Perceuse")
    r = client.post(UPDATE, json={"password": SUPER, "id": o.id, "nom": "Perceuse sans fil"})
    assert r.status_code == 200 and r.json()["nom"] == "Perceuse sans fil"
    assert client.post(UPDATE, json={"password": SUPER, "id": o.id, "nom": "  "}).status_code == 400


def test_super_update_erreurs(session):
    o = _objet(session, "Perceuse")
    _objet(session, "Scie")
    _objet(session, "scie")  # même nom à la casse près : ambigu
    ok = {"password": SUPER, "prix_neuf": 10}

    assert client.post(UPDATE, json={**ok, "id": 9999}).status_code == 404
    assert client.post(UPDATE, json={**ok, "nom": "Inconnu"}).status_code == 404
    r = client.post(UPDATE, json={**ok, "nom": "SCIE"})
    assert r.status_code == 409 and "ambigu" in r.json()["detail"].lower()
    # ni id ni nom
    assert client.post(UPDATE, json=ok).status_code == 400
    # mauvais mot de passe : 401, rien n'est modifié
    assert client.post(UPDATE, json={**ok, "id": o.id, "password": "mauvais"}).status_code == 401
    session.refresh(o)
    assert o.prix_neuf is None
    # source vide
    assert client.post(UPDATE, json={**ok, "id": o.id, "estimation_source": " "}).status_code == 400


def test_super_update_valeurs_negatives(session):
    o = _objet(session, "Perceuse", 50, 5, "estime")
    for champ in ("prix_neuf", "co2_kg"):
        r = client.post(UPDATE, json={"password": SUPER, "id": o.id, champ: -1})
        assert r.status_code == 400, champ
    session.refresh(o)
    assert (o.prix_neuf, o.co2_kg, o.estimation_source) == (50, 5, "estime")  # inchangé


# ---------------------------------------------------------------- ObjetRead / création / modification admin

def test_objet_expose_prix_co2_a_tous_et_admin_peut_les_modifier(session):
    admin, user, lieu, objet = _create_base_data(session)
    ah = _login("admin@test.com", "admin")

    # visible sans token, vide par défaut
    r = client.get(f"/objets/{objet.id}")
    assert (r.json()["prix_neuf"], r.json()["co2_kg"], r.json()["estimation_source"]) == (None, None, None)

    r = client.put(f"/admin/objets/{objet.id}", json={"prix_neuf": 89, "co2_kg": 14.2}, headers=ah)
    assert r.status_code == 200 and r.json()["prix_neuf"] == 89 and r.json()["estimation_source"] == "manuel"
    assert client.put(f"/admin/objets/{objet.id}", json={"prix_neuf": -5}, headers=ah).status_code == 400

    r = client.get("/objets")
    assert r.json()[0]["co2_kg"] == 14.2

    r = client.post("/objets", json={"nom": "Scie", "description": "x", "prix_neuf": 30, "co2_kg": 4}, headers=ah)
    assert r.status_code == 200 and (r.json()["prix_neuf"], r.json()["co2_kg"]) == (30, 4)
    assert client.post("/objets", json={"nom": "Y", "description": "x", "co2_kg": -1}, headers=ah).status_code == 400


# ---------------------------------------------------------------- bilan utilisateur

def test_bilan_exige_un_token(session):
    assert client.get("/users/me/bilan").status_code == 401


def test_bilan_vide(session):
    _create_base_data(session)
    r = client.get("/users/me/bilan", headers=_login("user@test.com", "user"))
    assert r.status_code == 200
    assert r.json() == {
        "prix_economise_brut": 0.0, "adhesion_eur": 30.0, "prix_economise": 0.0,
        "co2_economise_kg": 0.0, "nb_objets": 0, "nb_objets_sans_estimation": 0,
    }
    assert ADHESION_EUR == 30.0


def test_bilan_un_objet_compte_une_fois_par_utilisateur(session):
    _, user, _, perceuse = _create_base_data(session)
    scie = _objet(session, "Scie", 70.5, 6.25, "estime")
    perceuse.prix_neuf, perceuse.co2_kg = 100.0, 10.0
    session.add(perceuse)
    session.commit()
    for i in range(5):  # la perceuse empruntée 5 fois par la même personne : une seule fois
        _res(session, perceuse, user, datetime(2030, 1, 3) + timedelta(days=7 * i))
    _res(session, scie, user, datetime(2030, 3, 7))

    r = client.get("/users/me/bilan", headers=_login("user@test.com", "user")).json()
    assert r == {
        "prix_economise_brut": 170.5, "adhesion_eur": 30.0, "prix_economise": 140.5,
        "co2_economise_kg": 16.25, "nb_objets": 2, "nb_objets_sans_estimation": 0,
    }


def test_bilan_deux_utilisateurs_comptent_chacun(session):
    _, user, _, perceuse = _create_base_data(session)
    perceuse.prix_neuf, perceuse.co2_kg = 100.0, 10.0
    session.add(perceuse)
    session.commit()
    autre = _user(session, "autre@test.com")
    _res(session, perceuse, user, datetime(2030, 1, 3))
    _res(session, perceuse, autre, datetime(2030, 1, 10))

    mine = client.get("/users/me/bilan", headers=_login("user@test.com", "user")).json()
    theirs = client.get("/users/me/bilan", headers=_login("autre@test.com", "pw")).json()
    for b in (mine, theirs):  # chacun voit uniquement ses propres emprunts
        assert (b["prix_economise_brut"], b["co2_economise_kg"], b["nb_objets"]) == (100.0, 10.0, 1)


def test_bilan_adhesion_deduite_et_plafonnee_a_zero(session):
    _, user, _, perceuse = _create_base_data(session)
    perceuse.prix_neuf, perceuse.co2_kg = 20.0, 3.0  # moins que l'adhésion
    session.add(perceuse)
    session.commit()
    _res(session, perceuse, user, datetime(2030, 1, 3))
    b = client.get("/users/me/bilan", headers=_login("user@test.com", "user")).json()
    assert (b["prix_economise_brut"], b["adhesion_eur"], b["prix_economise"]) == (20.0, 30.0, 0.0)
    assert b["co2_economise_kg"] == 3.0

    perceuse.prix_neuf = 30.0  # égalité : 0, pas négatif
    session.add(perceuse)
    session.commit()
    assert client.get("/users/me/bilan", headers=_login("user@test.com", "user")).json()["prix_economise"] == 0.0


def test_bilan_objets_sans_estimation(session):
    _, user, _, perceuse = _create_base_data(session)   # perceuse sans prix ni co2
    scie = _objet(session, "Scie", 50.0, 5.0)
    partiel = _objet(session, "Marteau", 40.0, None)    # prix connu, co2 manquant : signalé, prix compté
    for o in (perceuse, scie, partiel):
        _res(session, o, user, datetime(2030, 1, 3))
    b = client.get("/users/me/bilan", headers=_login("user@test.com", "user")).json()
    assert b["nb_objets"] == 3 and b["nb_objets_sans_estimation"] == 2
    assert b["prix_economise_brut"] == 90.0 and b["co2_economise_kg"] == 5.0
    assert b["prix_economise"] == 60.0


def test_bilan_ignore_les_reservations_non_terminees(session):
    _, user, _, perceuse = _create_base_data(session)
    perceuse.prix_neuf, perceuse.co2_kg = 100.0, 10.0
    session.add(perceuse)
    session.commit()
    for i, statut in enumerate(("en_preparation", "mis_a_disposition", "retire", "restitue", "en_verification", "annulee")):
        _res(session, perceuse, user, datetime(2030, 1, 3) + timedelta(days=7 * i), status=statut)
    b = client.get("/users/me/bilan", headers=_login("user@test.com", "user")).json()
    assert (b["prix_economise_brut"], b["nb_objets"]) == (0.0, 0)

    # une réservation terminée suffit (même archivée), les autres statuts restent ignorés
    _res(session, perceuse, user, datetime(2030, 6, 6), archivee=True)
    b = client.get("/users/me/bilan", headers=_login("user@test.com", "user")).json()
    assert (b["prix_economise_brut"], b["nb_objets"]) == (100.0, 1)


def test_bilan_arrondi_deux_decimales(session):
    _, user, _, perceuse = _create_base_data(session)
    scie = _objet(session, "Scie", 0.1, 0.105)
    perceuse.prix_neuf, perceuse.co2_kg = 0.2, 0.205
    session.add(perceuse)
    session.commit()
    _res(session, perceuse, user, datetime(2030, 1, 3))
    _res(session, scie, user, datetime(2030, 1, 3))
    b = client.get("/users/me/bilan", headers=_login("user@test.com", "user")).json()
    assert b["prix_economise_brut"] == 0.3 and b["co2_economise_kg"] == pytest.approx(0.31, abs=0.005)


# ---------------------------------------------------------------- stats : économies

@pytest.fixture
def eco(session):
    """A (100 € / 10 kg), B (50 € / 5 kg), C sans estimation ; deux emprunteurs autour de NOW."""
    _, u1, _, a = _create_base_data(session)
    u2 = _user(session, "u2@test.com")
    a.prix_neuf, a.co2_kg = 100.0, 10.0
    session.add(a)
    session.commit()
    b = _objet(session, "Scie", 50.0, 5.0)
    c = _objet(session, "Marteau")
    d = datetime
    _res(session, a, u1, d(2030, 1, 14), "retire")
    _res(session, a, u1, d(2030, 1, 10), "terminee")                  # même couple (u1, A) : une fois
    _res(session, a, u1, d(2030, 1, 9), "terminee", archivee=True)    # archivée : comptée, mais même couple
    _res(session, a, u2, d(2030, 1, 12), "en_preparation")            # autre personne : compte aussi
    _res(session, b, u1, d(2030, 1, 11), "terminee")
    _res(session, b, u2, d(2030, 1, 13), "annulee")                   # annulée : exclue
    _res(session, c, u1, d(2030, 1, 12), "mis_a_disposition")         # sans estimation
    _res(session, c, u2, d(2029, 12, 1), "terminee")                  # hors période semaine
    return a, b, c


def test_stats_economies_semaine(session, eco):
    act = compute_stats(session, "semaine", NOW)["activite"]
    # couples (u1,A) + (u2,A) + (u1,B) + (u1,C)
    assert act["prix_economise_eur"] == 250.0
    assert act["co2_economise_kg"] == 25.0
    assert act["objets_sans_estimation"] == 1


def test_stats_economies_annulee_exclue_et_periode(session, eco):
    # (u2, B) n'existe que via une annulée : B ne compte que pour u1 -> 50, pas 100
    act = compute_stats(session, "mois", NOW)["activite"]
    assert act["prix_economise_eur"] == 250.0
    # le 01/12/2029 (u2, C) tombe dans le trimestre : un 2e emprunt sans estimation
    act = compute_stats(session, "trimestre", NOW)["activite"]
    assert act["prix_economise_eur"] == 250.0 and act["objets_sans_estimation"] == 2


def test_stats_economies_aucune_reservation(session):
    act = compute_stats(session, "mois", NOW)["activite"]
    assert (act["prix_economise_eur"], act["co2_economise_kg"], act["objets_sans_estimation"]) == (0.0, 0.0, 0)


def test_stats_economies_sans_deduction_adhesion(session):
    _, u1, _, a = _create_base_data(session)
    a.prix_neuf, a.co2_kg = 20.0, 2.0
    session.add(a)
    session.commit()
    _res(session, a, u1, datetime(2030, 1, 14), "retire")
    assert compute_stats(session, "semaine", NOW)["activite"]["prix_economise_eur"] == 20.0  # pas de -30 €


# ---------------------------------------------------------------- stats : trimestre

def test_stats_trimestre(session):
    _, u1, _, a = _create_base_data(session)
    premier = NOW.date() - timedelta(days=89)
    _res(session, a, u1, datetime.combine(premier, datetime.min.time()), "terminee")
    _res(session, a, u1, datetime.combine(premier, datetime.min.time()) - timedelta(days=1), "terminee")  # J-90 : hors période

    stats = compute_stats(session, "trimestre", NOW)
    assert stats["periode"] == "trimestre" and stats["periode_label"] == "90 derniers jours"
    assert (stats["debut"], stats["fin"]) == (premier.isoformat(), "2030-01-15")
    assert len(stats["series"]["labels"]) == 90
    assert stats["series"]["labels"][0] == premier.strftime("%d/%m") and stats["series"]["labels"][-1] == "15/01"
    assert stats["series"]["reservations"][0] == 1 and sum(stats["series"]["reservations"]) == 1
    assert stats["activite"]["reservations"] == 1


# ---------------------------------------------------------------- stats : plage libre

def test_stats_custom_par_jour(session):
    _, u1, _, a = _create_base_data(session)
    _res(session, a, u1, datetime(2030, 1, 5), "terminee")
    _res(session, a, u1, datetime(2030, 1, 31, 23, 0), "retire")   # dernier jour inclus
    _res(session, a, u1, datetime(2030, 2, 1), "retire")           # hors plage
    stats = compute_stats(session, "custom", NOW, debut=datetime(2030, 1, 1).date(), fin=datetime(2030, 1, 31).date())
    assert stats["periode"] == "custom"
    assert stats["periode_label"] == "Du 01/01/2030 au 31/01/2030"
    assert (stats["debut"], stats["fin"]) == ("2030-01-01", "2030-01-31")
    assert len(stats["series"]["labels"]) == 31 and stats["series"]["labels"][4] == "05/01"
    assert stats["activite"]["reservations"] == 2
    assert stats["series"]["reservations"][4] == 1 and stats["series"]["reservations"][30] == 1


def test_stats_custom_seuil_jour_mois(session):
    _, u1, _, a = _create_base_data(session)
    _res(session, a, u1, datetime(2030, 2, 10), "terminee")
    d1 = datetime(2030, 1, 1).date()
    # 92 jours (1er janv. -> 2 avr.) : encore par jour
    s92 = compute_stats(session, "custom", NOW, debut=d1, fin=datetime(2030, 4, 2).date())
    assert len(s92["series"]["labels"]) == 92
    # 93 jours : par mois
    s93 = compute_stats(session, "custom", NOW, debut=d1, fin=datetime(2030, 4, 3).date())
    assert s93["series"]["labels"] == ["janv 30", "févr 30", "mars 30", "avr 30"]
    assert s93["series"]["reservations"] == [0, 1, 0, 0]
    assert len(s93["series"]["retours"]) == 4
    # plusieurs années, à cheval sur deux années civiles
    s = compute_stats(session, "custom", NOW, debut=datetime(2029, 11, 15).date(), fin=datetime(2030, 2, 15).date())
    assert s["series"]["labels"] == ["nov 29", "déc 29", "janv 30", "févr 30"]


def test_stats_custom_un_seul_jour(session):
    d = datetime(2030, 1, 10).date()
    stats = compute_stats(session, "custom", NOW, debut=d, fin=d)
    assert stats["series"]["labels"] == ["10/01"] and stats["periode_label"] == "Du 10/01/2030 au 10/01/2030"


def test_stats_custom_invalide(session):
    d = datetime(2030, 1, 10).date()
    with pytest.raises(ValueError):
        compute_stats(session, "custom", NOW)                                       # dates manquantes
    with pytest.raises(ValueError):
        compute_stats(session, "custom", NOW, debut=d)
    with pytest.raises(ValueError):
        compute_stats(session, "custom", NOW, debut=d, fin=d - timedelta(days=1))   # fin < debut
    with pytest.raises(ValueError):
        compute_stats(session, "custom", NOW, debut=datetime(2025, 1, 1).date(), fin=datetime(2030, 1, 2).date())  # > 5 ans
    # exactement 5 ans : accepté
    ok = compute_stats(session, "custom", NOW, debut=datetime(2025, 1, 1).date(), fin=datetime(2030, 1, 1).date())
    assert len(ok["series"]["labels"]) == 61


def test_stats_periodes_existantes_inchangees(session):
    # les nouveaux paramètres sont optionnels : appel historique compute_stats(session, periode, now)
    assert compute_stats(session, "semaine", NOW)["periode_label"] == "7 derniers jours"
    assert compute_stats(session, "annee", NOW)["periode_label"] == "12 derniers mois"
    # debut/fin sont ignorés hors période custom
    d = datetime(2000, 1, 1).date()
    assert compute_stats(session, "mois", NOW, debut=d, fin=d)["debut"] == "2029-12-17"


# ---------------------------------------------------------------- routes

def test_route_stats_trimestre_et_economies(session, eco):
    ah = _login("admin@test.com", "admin")
    r = client.get("/admin/stats?periode=trimestre", headers=ah)
    assert r.status_code == 200
    body = r.json()
    assert body["periode"] == "trimestre" and body["periode_label"] == "90 derniers jours"
    assert len(body["series"]["labels"]) == 90
    assert {"prix_economise_eur", "co2_economise_kg", "objets_sans_estimation"} <= set(body["activite"])


def test_route_stats_custom(session, eco):
    ah = _login("admin@test.com", "admin")
    r = client.get("/admin/stats?periode=custom&debut=2030-01-01&fin=2030-01-31", headers=ah)
    assert r.status_code == 200
    body = r.json()
    assert body["periode_label"] == "Du 01/01/2030 au 31/01/2030" and len(body["series"]["labels"]) == 31
    assert body["activite"]["prix_economise_eur"] == 250.0
    r = client.get("/admin/stats?periode=custom&debut=2029-01-01&fin=2030-06-30", headers=ah)
    assert r.status_code == 200 and len(r.json()["series"]["labels"]) == 18  # par mois


@pytest.mark.parametrize("query", [
    "periode=custom",                                          # dates obligatoires
    "periode=custom&debut=2030-01-01",
    "periode=custom&fin=2030-01-01",
    "periode=custom&debut=01/01/2030&fin=2030-01-31",          # format invalide
    "periode=custom&debut=2030-13-01&fin=2030-14-01",
    "periode=custom&debut=2030-02-01&fin=2030-01-01",          # fin < debut
    "periode=custom&debut=2020-01-01&fin=2030-01-01",          # > 5 ans
])
def test_route_stats_custom_invalide(session, query):
    _create_base_data(session)
    ah = _login("admin@test.com", "admin")
    assert client.get(f"/admin/stats?{query}", headers=ah).status_code == 400
    assert client.get(f"/admin/stats/pdf?{query}", headers=ah).status_code == 400


def test_route_stats_custom_droits(session):
    _create_base_data(session)
    uh = _login("user@test.com", "user")
    url = "/admin/stats?periode=custom&debut=2030-01-01&fin=2030-01-31"
    assert client.get(url).status_code == 401
    assert client.get(url, headers=uh).status_code == 403


def test_route_pdf_trimestre_et_custom(session, eco):
    ah = _login("admin@test.com", "admin")
    r = client.get("/admin/stats/pdf?periode=trimestre", headers=ah)
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    assert 'filename="statistiques-trimestre.pdf"' in r.headers["content-disposition"]
    r = client.get("/admin/stats/pdf?periode=custom&debut=2029-01-01&fin=2030-01-31", headers=ah)
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    assert 'statistiques-custom.pdf' in r.headers["content-disposition"]


def test_pdf_affiche_les_economies(session, eco, monkeypatch):
    # le contenu du PDF est compressé : on capture les lignes passées à la mise en page
    lignes = []
    vrai_rows = pdf_report._rows
    monkeypatch.setattr(pdf_report, "_rows", lambda pdf, rows: (lignes.extend(rows), vrai_rows(pdf, rows)))
    pdf = pdf_report.build_pdf(compute_stats(session, "semaine", NOW))
    assert pdf.startswith(b"%PDF")
    valeurs = dict(lignes)
    assert valeurs["Prix d'achat neuf économisé"] == "250.00 EUR"
    assert valeurs["CO2 de fabrication évité"] == "25.00 kg CO2e"
    assert valeurs["Emprunts sans estimation (comptés 0)"] == 1
