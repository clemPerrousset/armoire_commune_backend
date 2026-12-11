"""PDF du catalogue : un objet n'apparaît qu'une fois, même avec plusieurs catégories."""
import pytest
from sqlmodel import Session
from test_reservations import _create_base_data, _login, client
from models import Tag
from routers.objets import build_catalogue_groups
from database import get_session


def _post(ah, nom, **kw):
    r = client.post("/objets", headers=ah, json={"nom": nom, "description": "d", "consommable_ids": [], **kw})
    assert r.status_code == 200, r.text
    return r.json()


def test_catalogue_pdf_admin_only_et_sans_doublon(session):
    _create_base_data(session)
    t1, t2 = Tag(nom="Bricolage"), Tag(nom="Jardinage")
    session.add(t1); session.add(t2); session.commit()
    session.refresh(t1); session.refresh(t2)
    ah = _login("admin@test.com", "admin")

    _post(ah, "Rallonge", tag_ids=[t1.id, t2.id], stockage="A1")   # 2 catégories : 1 seule apparition
    _post(ah, "Tondeuse", tag_ids=[t2.id], stockage="B2")
    _post(ah, "Mystère")                                            # sans catégorie

    groups = build_catalogue_groups(session)
    assert [g["nom"] for g in groups] == ["Bricolage", "Jardinage", "Sans catégorie"]
    noms = [o["nom"] for g in groups for o in g["objets"]]
    assert sorted(noms) == ["Mystère", "Perceuse", "Rallonge", "Tondeuse"]  # pas de doublon
    assert groups[0]["objets"][0]["autres_categories"] == ["Jardinage"]

    r = client.get("/admin/objets/catalogue.pdf", headers=ah)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.content[:4] == b"%PDF"

    uh = _login("user@test.com", "user")
    assert client.get("/admin/objets/catalogue.pdf", headers=uh).status_code in (401, 403)
    assert client.get("/admin/objets/catalogue.pdf").status_code in (401, 403)


def test_catalogue_pdf_vide(session):
    _create_base_data(session)
    ah = _login("admin@test.com", "admin")
    r = client.get("/admin/objets/catalogue.pdf", headers=ah)
    assert r.status_code == 200 and r.content[:4] == b"%PDF"


def test_catalogue_pdf_contient_un_qr_par_objet(session):
    from pdf_report import build_catalogue_pdf
    pymupdf = pytest.importorskip("pymupdf")
    objets = [{"id": i, "nom": f"Objet {i}", "image_path": None} for i in (1, 2, 3)]
    pdf = build_catalogue_pdf([{"nom": "Test", "objets": objets}])
    nb = lambda data: len(pymupdf.open(stream=data, filetype="pdf")[0].get_images())
    assert nb(pdf) - nb(build_catalogue_pdf([])) == 3  # 3 QR, hors logo d'en-tête
