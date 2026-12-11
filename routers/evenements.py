import io
import os
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from PIL import Image
from pydantic import BaseModel
from sqlmodel import Session, select

import booking
from auth import get_current_admin, get_current_point_relais, get_current_user, get_current_user_optional
from database import get_session
from models import (
    Evenement, EvenementInscription, Lieu, User,
    INSCRIPTION_INSCRIT, INSCRIPTION_A_VERIFIER, INSCRIPTION_TRAITEE,
)

IMAGE_DIR = "/data/images"

router = APIRouter(tags=["Evenements"])


class EvenementIn(BaseModel):
    titre: str
    description: Optional[str] = None
    adresse: Optional[str] = None
    date_debut: datetime
    date_fin: Optional[datetime] = None
    url_yapla: Optional[str] = None
    lieu_id: Optional[int] = None


class EvenementUpdate(BaseModel):
    titre: Optional[str] = None
    description: Optional[str] = None
    adresse: Optional[str] = None
    date_debut: Optional[datetime] = None
    date_fin: Optional[datetime] = None
    url_yapla: Optional[str] = None
    lieu_id: Optional[int] = None  # null explicite = retire le lieu ; absent = inchangé


class EvenementRead(BaseModel):
    id: int
    titre: str
    description: Optional[str] = None
    adresse: Optional[str] = None
    date_debut: datetime
    date_fin: Optional[datetime] = None
    image: Optional[str] = None
    url_yapla: Optional[str] = None
    lieu_id: Optional[int] = None
    inscrit: bool = False  # l'utilisateur connecté a déclaré son inscription


class InscritRead(BaseModel):
    inscription_id: int
    evenement_id: int
    evenement_titre: str
    evenement_date: datetime
    user_id: int
    prenom: str
    nom: str
    email: str
    telephone: Optional[str] = None
    statut: str
    updated_at: datetime


def _naive(dt: datetime) -> datetime:
    return dt.replace(tzinfo=None) if dt.tzinfo else dt


def _read(ev: Evenement, inscrit: bool = False) -> EvenementRead:
    return EvenementRead(
        id=ev.id, titre=ev.titre, description=ev.description, adresse=ev.adresse,
        date_debut=ev.date_debut, date_fin=ev.date_fin, image=ev.image, url_yapla=ev.url_yapla, inscrit=inscrit,
        lieu_id=ev.lieu_id,
    )


def _check_lieu(session: Session, lieu_id: Optional[int]) -> None:
    if lieu_id is not None and session.get(Lieu, lieu_id) is None:
        raise HTTPException(status_code=404, detail="Lieu introuvable")


def _inscrit_ids(session: Session, user: Optional[User]) -> set:
    if not user:
        return set()
    rows = session.exec(select(EvenementInscription).where(
        EvenementInscription.user_id == user.id, EvenementInscription.statut == INSCRIPTION_INSCRIT
    )).all()
    return {r.evenement_id for r in rows}


def _inscrit_read(ins: EvenementInscription, ev: Evenement, u: User) -> InscritRead:
    return InscritRead(
        inscription_id=ins.id, evenement_id=ev.id, evenement_titre=ev.titre, evenement_date=ev.date_debut,
        user_id=u.id, prenom=u.prenom, nom=u.nom, email=u.email, telephone=u.telephone,
        statut=ins.statut, updated_at=ins.updated_at,
    )


# --- Utilisateurs ---

@router.get("/evenements", response_model=List[EvenementRead])
def list_evenements(
    session: Session = Depends(get_session),
    current_user: Optional[User] = Depends(get_current_user_optional),
):
    """Événements à venir (ceux du jour restent visibles), du plus proche au plus lointain."""
    today = booking.now_paris().replace(hour=0, minute=0, second=0, microsecond=0)
    events = session.exec(
        select(Evenement).where(Evenement.date_debut >= today).order_by(Evenement.date_debut)
    ).all()
    mine = _inscrit_ids(session, current_user)
    return [_read(e, e.id in mine) for e in events]


@router.get("/point-relais/evenements", response_model=List[EvenementRead])
def list_evenements_point_relais(
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_point_relais),
):
    """Événements à venir rattachés aux lieux du compte. Liste vide sans lieu."""
    lieu_ids = {lieu.id for lieu in current_user.lieux}
    if not lieu_ids:
        return []
    today = booking.now_paris().replace(hour=0, minute=0, second=0, microsecond=0)
    events = session.exec(
        select(Evenement).where(Evenement.date_debut >= today, Evenement.lieu_id.in_(lieu_ids))
        .order_by(Evenement.date_debut)
    ).all()
    return [_read(e) for e in events]


@router.get("/evenements/{evenement_id}", response_model=EvenementRead)
def get_evenement(
    evenement_id: int,
    session: Session = Depends(get_session),
    current_user: Optional[User] = Depends(get_current_user_optional),
):
    ev = session.get(Evenement, evenement_id)
    if not ev:
        raise HTTPException(status_code=404, detail="Événement introuvable")
    return _read(ev, ev.id in _inscrit_ids(session, current_user))


@router.post("/evenements/{evenement_id}/inscription", response_model=EvenementRead)
def declarer_inscription(
    evenement_id: int,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_user),
):
    """« Je suis inscrit » : déclaratif, aucun lien avec Yapla."""
    ev = session.get(Evenement, evenement_id)
    if not ev:
        raise HTTPException(status_code=404, detail="Événement introuvable")
    ins = session.exec(select(EvenementInscription).where(
        EvenementInscription.evenement_id == evenement_id, EvenementInscription.user_id == current_user.id
    )).first()
    if ins is None:
        ins = EvenementInscription(evenement_id=evenement_id, user_id=current_user.id)
    ins.statut = INSCRIPTION_INSCRIT
    ins.updated_at = datetime.utcnow()
    session.add(ins)
    session.commit()
    return _read(ev, True)


@router.delete("/evenements/{evenement_id}/inscription", response_model=EvenementRead)
def annuler_inscription(
    evenement_id: int,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_user),
):
    """« Me désinscrire » : la personne passe dans la liste « désinscription à vérifier » (remboursement
    éventuel à gérer à la main côté Yapla)."""
    ev = session.get(Evenement, evenement_id)
    if not ev:
        raise HTTPException(status_code=404, detail="Événement introuvable")
    ins = session.exec(select(EvenementInscription).where(
        EvenementInscription.evenement_id == evenement_id, EvenementInscription.user_id == current_user.id,
        EvenementInscription.statut == INSCRIPTION_INSCRIT,
    )).first()
    if not ins:
        raise HTTPException(status_code=400, detail="Vous n'êtes pas inscrit à cet événement")
    ins.statut = INSCRIPTION_A_VERIFIER
    ins.updated_at = datetime.utcnow()
    session.add(ins)
    session.commit()
    return _read(ev, False)


# --- Admin ---

@router.get("/admin/evenements", response_model=List[EvenementRead])
def list_evenements_admin(
    session: Session = Depends(get_session), admin: User = Depends(get_current_admin)
):
    """Tous les événements, y compris passés."""
    events = session.exec(select(Evenement).order_by(Evenement.date_debut.desc())).all()
    return [_read(e) for e in events]


@router.post("/admin/evenements", response_model=EvenementRead)
def create_evenement(
    body: EvenementIn, session: Session = Depends(get_session), admin: User = Depends(get_current_admin)
):
    if not body.titre.strip():
        raise HTTPException(status_code=400, detail="Titre obligatoire")
    _check_lieu(session, body.lieu_id)
    ev = Evenement(
        titre=body.titre.strip(), description=body.description, adresse=body.adresse,
        date_debut=_naive(body.date_debut), url_yapla=body.url_yapla, lieu_id=body.lieu_id,
        date_fin=_naive(body.date_fin) if body.date_fin else None,
    )
    if ev.date_fin and ev.date_fin <= ev.date_debut:
        raise HTTPException(status_code=400, detail="La fin doit être après le début")
    session.add(ev)
    session.commit()
    session.refresh(ev)
    return _read(ev)


@router.put("/admin/evenements/{evenement_id}", response_model=EvenementRead)
def update_evenement(
    evenement_id: int, body: EvenementUpdate,
    session: Session = Depends(get_session), admin: User = Depends(get_current_admin),
):
    ev = session.get(Evenement, evenement_id)
    if not ev:
        raise HTTPException(status_code=404, detail="Événement introuvable")
    changes = body.model_dump(exclude_unset=True)
    _check_lieu(session, changes.get("lieu_id"))
    for key, value in changes.items():
        if key == "titre" and (value is None or not value.strip()):
            continue
        if key == "date_debut" and value is None:
            continue
        setattr(ev, key, _naive(value) if key in ("date_debut", "date_fin") and value else value)
    if ev.date_fin and ev.date_fin <= ev.date_debut:
        raise HTTPException(status_code=400, detail="La fin doit être après le début")
    session.add(ev)
    session.commit()
    session.refresh(ev)
    return _read(ev)


@router.delete("/admin/evenements/{evenement_id}")
def delete_evenement(
    evenement_id: int, session: Session = Depends(get_session), admin: User = Depends(get_current_admin)
):
    ev = session.get(Evenement, evenement_id)
    if not ev:
        raise HTTPException(status_code=404, detail="Événement introuvable")
    for ins in session.exec(select(EvenementInscription).where(EvenementInscription.evenement_id == evenement_id)).all():
        session.delete(ins)
    image_path = os.path.join(IMAGE_DIR, f"evenement_{evenement_id}.jpg")
    session.delete(ev)
    session.commit()
    if os.path.exists(image_path):
        os.remove(image_path)
    return {"ok": True}


@router.post("/admin/evenements/{evenement_id}/image")
async def upload_evenement_image(
    evenement_id: int, file: UploadFile = File(...),
    session: Session = Depends(get_session), admin: User = Depends(get_current_admin),
):
    ev = session.get(Evenement, evenement_id)
    if not ev:
        raise HTTPException(status_code=404, detail="Événement introuvable")
    if file.content_type not in ("image/jpeg", "image/png", "image/webp", "image/gif"):
        raise HTTPException(status_code=400, detail="Format non supporté")
    img = Image.open(io.BytesIO(await file.read())).convert("RGB")
    img.thumbnail((1200, 1200), Image.LANCZOS)
    os.makedirs(IMAGE_DIR, exist_ok=True)
    img.save(os.path.join(IMAGE_DIR, f"evenement_{evenement_id}.jpg"), format="JPEG", quality=75, optimize=True)
    ev.image = f"/images/evenement_{evenement_id}.jpg"
    session.add(ev)
    session.commit()
    return {"image_url": ev.image}


@router.get("/admin/evenements/desinscriptions", response_model=List[InscritRead])
def list_desinscriptions(
    session: Session = Depends(get_session), admin: User = Depends(get_current_admin)
):
    """Désinscriptions à vérifier (remboursement éventuel à gérer côté Yapla)."""
    rows = session.exec(
        select(EvenementInscription).where(EvenementInscription.statut == INSCRIPTION_A_VERIFIER)
        .order_by(EvenementInscription.updated_at)
    ).all()
    out = []
    for ins in rows:
        ev, u = session.get(Evenement, ins.evenement_id), session.get(User, ins.user_id)
        if ev and u:
            out.append(_inscrit_read(ins, ev, u))
    return out


@router.post("/admin/evenements/desinscriptions/{inscription_id}/traiter", response_model=InscritRead)
def traiter_desinscription(
    inscription_id: int, session: Session = Depends(get_session), admin: User = Depends(get_current_admin)
):
    ins = session.get(EvenementInscription, inscription_id)
    if not ins or ins.statut != INSCRIPTION_A_VERIFIER:
        raise HTTPException(status_code=404, detail="Désinscription à vérifier introuvable")
    ins.statut = INSCRIPTION_TRAITEE
    ins.updated_at = datetime.utcnow()
    session.add(ins)
    session.commit()
    return _inscrit_read(ins, session.get(Evenement, ins.evenement_id), session.get(User, ins.user_id))


@router.get("/admin/evenements/{evenement_id}/inscrits", response_model=List[InscritRead])
def list_inscrits(
    evenement_id: int, session: Session = Depends(get_session), admin: User = Depends(get_current_admin)
):
    ev = session.get(Evenement, evenement_id)
    if not ev:
        raise HTTPException(status_code=404, detail="Événement introuvable")
    rows = session.exec(select(EvenementInscription).where(
        EvenementInscription.evenement_id == evenement_id, EvenementInscription.statut == INSCRIPTION_INSCRIT
    )).all()
    users = {i.user_id: session.get(User, i.user_id) for i in rows}
    return [_inscrit_read(i, ev, users[i.user_id]) for i in rows if users[i.user_id]]
