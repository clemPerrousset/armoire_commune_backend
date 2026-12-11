"""Congé de l'équipe : le jeudi de retrait ne peut pas tomber dans une semaine fermée,
aucun retrait ne peut être validé pendant le congé, et la prolongation ne coûte aucun crédit."""
from datetime import datetime

import booking
from test_reservations import _create_base_data, _login, client

THURSDAY = "2030-01-03T10:00:00"
NEXT_THURSDAY = "2030-01-10T10:00:00"


def _body(objet, lieu, date=THURSDAY, n=1):
    return {"objet_id": objet.id, "lieu_id": lieu.id, "date_debut": date, "nb_semaines": n}


def _credits(headers):
    return client.get("/users/me", headers=headers).json()["credits"]


def _freeze(monkeypatch, when):
    monkeypatch.setattr(booking, "now_paris", lambda: when)


def test_reservation_refusee_si_jeudi_de_retrait_en_conge(session):
    _, _, lieu, objet = _create_base_data(session)
    uh, ah = _login("user@test.com", "user"), _login("admin@test.com", "admin")
    client.put("/admin/fermetures", json={"semaines": ["2030-01-03T00:00:00"]}, headers=ah)
    avant = _credits(uh)

    r = client.post("/reservations", json=_body(objet, lieu), headers=uh)
    assert r.status_code == 400 and "congé" in r.json()["detail"]
    assert _credits(uh) == avant  # rien n'est débité

    # Le jeudi suivant (hors congé) reste réservable
    assert client.post("/reservations", json=_body(objet, lieu, NEXT_THURSDAY), headers=uh).status_code == 200


def test_reservation_refusee_meme_un_autre_jour_de_la_semaine_fermee(session):
    """Une date saisie le mardi est ramenée au jeudi suivant : si ce jeudi est fermé, refus."""
    _, _, lieu, objet = _create_base_data(session)
    uh, ah = _login("user@test.com", "user"), _login("admin@test.com", "admin")
    client.put("/admin/fermetures", json={"semaines": ["2030-01-03T00:00:00"]}, headers=ah)
    r = client.post("/reservations", json=_body(objet, lieu, "2030-01-01T10:00:00"), headers=uh)
    assert r.status_code == 400


def test_prolongation_pendant_le_pret_ne_debite_aucun_credit(session):
    _, _, lieu, objet = _create_base_data(session)
    uh, ah = _login("user@test.com", "user"), _login("admin@test.com", "admin")
    avant = _credits(uh)

    # Réservation de 2 semaines, puis congé la 2e semaine : prolongée d'une semaine, gratuitement
    r = client.post("/reservations", json=_body(objet, lieu, n=2), headers=uh)
    assert r.status_code == 200
    assert _credits(uh) == avant - 2
    client.put("/admin/fermetures", json={"semaines": ["2030-01-10T00:00:00"]}, headers=ah)
    mine = client.get("/reservations/me", headers=uh).json()[0]
    assert mine["date_fin"] == "2030-01-23T22:00:00"  # 16/01 + 7 jours
    assert _credits(uh) == avant - 2  # aucun crédit supplémentaire

    # Congé déjà posé à la réservation : la semaine offerte ne coûte rien non plus
    client.put("/admin/fermetures", json={"semaines": ["2030-02-14T00:00:00"]}, headers=ah)
    r = client.post("/reservations", json=_body(objet, lieu, "2030-02-07T10:00:00", n=2), headers=uh)
    assert r.status_code == 200
    assert r.json()["date_fin"] == "2030-02-27T22:00:00"  # 2 sem. + 1 sem. de congé
    assert _credits(uh) == avant - 4


def test_remise_en_conge_repousse_en_cascade_sans_credit(session):
    """Fin du prêt le mercredi, mais la remise se fait le jeudi suivant : si cette semaine est
    fermée, le prêt est repoussé d'une semaine, et ainsi de suite, gratuitement."""
    _, _, lieu, objet = _create_base_data(session)
    uh, ah = _login("user@test.com", "user"), _login("admin@test.com", "admin")
    avant = _credits(uh)
    client.put("/admin/fermetures", json={"semaines": ["2030-01-10T00:00:00", "2030-01-17T00:00:00"]}, headers=ah)

    r = client.post("/reservations", json=_body(objet, lieu), headers=uh)  # retrait 03/01, retour prévu 09/01
    assert r.status_code == 200
    assert r.json()["date_fin"] == "2030-01-23T22:00:00"  # +2 semaines (10/01 et 17/01)
    assert _credits(uh) == avant - 1


def test_conge_ajoute_apres_reservation_repousse_aussi_la_remise(session):
    _, _, lieu, objet = _create_base_data(session)
    uh, ah = _login("user@test.com", "user"), _login("admin@test.com", "admin")
    avant = _credits(uh)
    client.post("/reservations", json=_body(objet, lieu), headers=uh)  # fin 09/01
    client.put("/admin/fermetures", json={"semaines": ["2030-01-10T00:00:00", "2030-01-17T00:00:00"]}, headers=ah)
    assert client.get("/reservations/me", headers=uh).json()[0]["date_fin"] == "2030-01-23T22:00:00"
    assert _credits(uh) == avant - 1


def test_retrait_bloque_pendant_le_conge(session, monkeypatch):
    _, _, lieu, objet = _create_base_data(session)
    uh, ah = _login("user@test.com", "user"), _login("admin@test.com", "admin")
    res = client.post("/reservations", json=_body(objet, lieu), headers=uh).json()
    # Mise à disposition (étape précédant le retrait) : hors congé, autorisée
    assert client.post(f"/objets/{objet.id}/scan", headers=ah).json()["nouveau_statut"] == "mis_a_disposition"

    client.put("/admin/fermetures", json={"semaines": ["2030-01-03T00:00:00"]}, headers=ah)
    _freeze(monkeypatch, datetime(2030, 1, 3, 10, 0))

    for r in (
        client.post(f"/objets/{objet.id}/scan", headers=ah),
        client.post(f"/objets/{objet.id}/retirer", headers=ah),
        client.post(f"/admin/reservations/{res['id']}/avancer", headers=ah),
    ):
        assert r.status_code == 400 and "congé" in r.json()["detail"]
    assert client.get("/reservations/me", headers=uh).json()[0]["status"] == "mis_a_disposition"

    # Une fois le congé terminé, le retrait est de nouveau possible
    _freeze(monkeypatch, datetime(2030, 1, 10, 10, 0))
    r = client.post(f"/objets/{objet.id}/scan", headers=ah)
    assert r.status_code == 200 and r.json()["nouveau_statut"] == "retire"


def test_conge_ne_bloque_pas_la_restitution(session, monkeypatch):
    """Seul le retrait est bloqué : rendre l'objet reste possible pendant un congé."""
    _, _, lieu, objet = _create_base_data(session)
    uh, ah = _login("user@test.com", "user"), _login("admin@test.com", "admin")
    client.post("/reservations", json=_body(objet, lieu), headers=uh)
    for _ in range(2):  # → mis_a_disposition → retire
        assert client.post(f"/objets/{objet.id}/scan", headers=ah).status_code == 200

    client.put("/admin/fermetures", json={"semaines": ["2030-01-10T00:00:00"]}, headers=ah)
    _freeze(monkeypatch, datetime(2030, 1, 10, 10, 0))
    r = client.post(f"/objets/{objet.id}/scan", headers=ah)
    assert r.status_code == 200 and r.json()["nouveau_statut"] == "restitue"


def test_objets_disponibles_vide_si_jeudi_en_conge(session):
    _, _, lieu, objet = _create_base_data(session)
    ah = _login("admin@test.com", "admin")
    client.put("/admin/fermetures", json={"semaines": ["2030-01-03T00:00:00"]}, headers=ah)
    assert client.get("/objets?available=true&date_check=2030-01-03T10:00:00").json() == []
    assert len(client.get("/objets?available=true&date_check=2030-01-10T10:00:00").json()) == 1
