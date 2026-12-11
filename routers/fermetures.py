from fastapi import APIRouter, Depends
from sqlmodel import Session, select
from typing import List, Set
from datetime import datetime, timedelta
from pydantic import BaseModel

from database import get_session
from models import Fermeture, Reservation, User, Objet, Notification, STATUTS_EN_COURS
from auth import get_current_admin

router = APIRouter(tags=["Fermetures"])


class FermetureRead(BaseModel):
    id: int
    date_debut: datetime
    date_fin: datetime

    class Config:
        from_attributes = True


class FermetureUpdate(BaseModel):
    semaines: List[datetime]


def _next_thursday(reference: datetime) -> datetime:
    days_ahead = (3 - reference.weekday()) % 7
    return reference + timedelta(days=days_ahead)


def week_end(date_debut: datetime) -> datetime:
    return (date_debut + timedelta(days=6)).replace(hour=22, minute=0, second=0, microsecond=0)


MSG_CONGE_RETRAIT = "L'équipe de l'Armoire Commune est en congé : aucun retrait n'est possible cette semaine"


def est_en_conge(session: Session, moment: datetime) -> bool:
    """Vrai si `moment` tombe dans une semaine de congé (jeudi 00h → mercredi 22h).
    Sert à bloquer le jeudi de retrait d'une réservation et la validation d'un retrait."""
    m = moment.replace(tzinfo=None) if moment.tzinfo else moment
    for f in session.exec(select(Fermeture)).all():
        debut = f.date_debut.replace(tzinfo=None) if f.date_debut.tzinfo else f.date_debut
        if debut <= m <= week_end(debut):
            return True
    return False


def _normalize(date_debut: datetime) -> datetime:
    """Ramène une date au jeudi de sa semaine, à minuit — clé de dédoublonnage stable."""
    thursday = _next_thursday(date_debut)
    return thursday.replace(hour=0, minute=0, second=0, microsecond=0)


def _to_read(f: Fermeture) -> FermetureRead:
    return FermetureRead(id=f.id, date_debut=f.date_debut, date_fin=week_end(f.date_debut))


@router.get("/fermetures", response_model=List[FermetureRead])
def list_fermetures(session: Session = Depends(get_session)):
    """Semaines de fermeture administrative — bloquent tous les objets à la réservation."""
    fermetures = session.exec(select(Fermeture)).all()
    return [_to_read(f) for f in fermetures]


@router.put("/admin/fermetures", response_model=List[FermetureRead])
def set_fermetures(
    body: FermetureUpdate,
    session: Session = Depends(get_session),
    admin: User = Depends(get_current_admin)
):
    """
    Remplace l'ensemble des semaines fermées par la liste fournie (cases à
    cocher + un seul "Valider" : ajouts et suppressions traités en une fois).
    Les réservations en cours qui chevauchent une semaine NOUVELLEMENT fermée
    sont prolongées gratuitement (pas de crédit supplémentaire) d'autant de
    semaines fermées concernées.
    """
    # Les dates arrivent souvent en UTC ("…Z") : on les stocke en naïf comme le reste.
    requested: Set[datetime] = {_normalize(d.replace(tzinfo=None)) for d in body.semaines}

    existing = session.exec(select(Fermeture)).all()
    existing_dates = {f.date_debut for f in existing}

    for f in existing:
        if f.date_debut not in requested:
            session.delete(f)

    newly_closed = requested - existing_dates
    for d in newly_closed:
        session.add(Fermeture(date_debut=d))

    session.commit()

    if newly_closed:
        _shift_ongoing_reservations(session, newly_closed)
        session.commit()

    remaining = session.exec(select(Fermeture)).all()
    return [_to_read(f) for f in remaining]


def _shift_ongoing_reservations(session: Session, newly_closed_dates: Set[datetime]):
    reservations = session.exec(
        select(Reservation).where(Reservation.status.in_(STATUTS_EN_COURS))
    ).all()

    all_closed = {
        f.date_debut.replace(tzinfo=None) if f.date_debut.tzinfo else f.date_debut
        for f in session.exec(select(Fermeture)).all()
    }

    for res in reservations:
        # Semaines à ajouter : celles nouvellement fermées qui touchent le prêt ou sa semaine de
        # remise (jeudi suivant la fin), puis en cascade toute semaine fermée atteinte par la prolongation.
        date_debut = res.date_debut
        base_fin = res.date_fin
        counted: Set[datetime] = set()
        while True:
            fin = base_fin + timedelta(days=7 * len(counted))
            remise = fin + timedelta(hours=2)
            added = {
                d for d in all_closed - counted
                if d <= remise and week_end(d) > date_debut
                and (d in newly_closed_dates or d > base_fin + timedelta(hours=2))
            }
            if not added:
                break
            counted |= added
        overlapping = len(counted)
        if overlapping:
            res.date_fin = res.date_fin + timedelta(days=7 * overlapping)
            session.add(res)
            if res.user_id:
                obj = session.get(Objet, res.objet_id) if res.objet_id else None
                nom = f"« {obj.nom} »" if obj else "votre objet"
                session.add(Notification(
                    user_id=res.user_id,
                    message=(
                        f"L'équipe de l'Armoire Commune est en congé : votre réservation de {nom} "
                        f"a été prolongée de {overlapping} semaine(s), jusqu'au "
                        f"{res.date_fin.strftime('%d/%m/%Y')}, sans crédit supplémentaire."
                    ),
                ))
