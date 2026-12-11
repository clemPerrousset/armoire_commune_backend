from fastapi import APIRouter, Depends, HTTPException, Query
from sqlmodel import Session, select
from typing import List, Optional
from datetime import datetime, timedelta
from pydantic import BaseModel

from database import get_session
from models import Reservation, Objet, User, Lieu, Fermeture, STATUTS_BLOQUANTS, STATUTS_EN_COURS, STATUT_SUIVANT
from auth import get_current_user, get_current_admin, get_current_point_relais
from routers.fermetures import week_end, est_en_conge, MSG_CONGE_RETRAIT
import booking

# TODO(temporaire) : Maison Maladière, 25 rue Balzac 21000 Dijon
LIEU_OBJETS_LOURDS_ID = 2

router = APIRouter(tags=["Reservations"])


# --- Response models ---

class ObjetBrief(BaseModel):
    id: int
    nom: str
    image: Optional[str] = None

    class Config:
        from_attributes = True

class LieuBrief(BaseModel):
    id: int
    nom: str
    adresse: str
    description: Optional[str] = None

    class Config:
        from_attributes = True

class UserBrief(BaseModel):
    id: int
    prenom: str
    nom: str
    email: str
    telephone: Optional[str] = None

    class Config:
        from_attributes = True

class ReservationRead(BaseModel):
    id: int
    date_debut: datetime
    date_fin: datetime
    status: str
    nb_semaines: int
    objet_id: Optional[int] = None
    lieu_id: Optional[int] = None
    user_id: Optional[int] = None
    objet: Optional[ObjetBrief] = None
    lieu: Optional[LieuBrief] = None

    class Config:
        from_attributes = True


class AdminReservationRead(ReservationRead):
    """Réservation vue par l'admin : avec l'emprunteur, pour pouvoir le contacter."""
    user: Optional[UserBrief] = None
    archivee: bool = False


# --- Helpers ---

def next_thursday(reference: datetime) -> datetime:
    days_ahead = (3 - reference.weekday()) % 7
    return reference + timedelta(days=days_ahead)


def compute_date_fin(date_debut: datetime, nb_semaines: int) -> datetime:
    date_fin = date_debut + timedelta(days=6 + 7 * (nb_semaines - 1))
    return date_fin.replace(hour=22, minute=0, second=0, microsecond=0)


def _naive(dt: datetime) -> datetime:
    """Retire le fuseau : toutes les dates métier sont stockées/comparées en naïf.
    Comparer une date aware (ex. "…Z") et une naïve lève un TypeError (500)."""
    return dt.replace(tzinfo=None) if dt.tzinfo else dt


def _has_overlap(reservations, date_debut: datetime, date_fin: datetime) -> bool:
    for res in reservations:
        if res.status in STATUTS_BLOQUANTS:
            if _naive(res.date_debut) < date_fin and _naive(res.date_fin) > date_debut:
                return True
    return False


def _overlaps_fermeture(session: Session, date_debut: datetime, date_fin: datetime) -> bool:
    fermetures = session.exec(select(Fermeture)).all()
    for f in fermetures:
        f_debut = _naive(f.date_debut)
        if f_debut < date_fin and week_end(f_debut) > date_debut:
            return True
    return False


def _extend_for_fermetures(session: Session, date_debut: datetime, date_fin: datetime) -> datetime:
    """Prolonge date_fin d'une semaine par semaine de congé chevauchée, y compris la semaine de
    remise (le jeudi qui suit date_fin : l'objet ne peut pas être rendu pendant un congé).
    Recalculé jusqu'à stabilité, car la prolongation peut atteindre une nouvelle semaine fermée."""
    fermetures = [_naive(f.date_debut) for f in session.exec(select(Fermeture)).all()]
    base_fin = date_fin
    n = 0
    while True:
        fin = base_fin + timedelta(days=7 * n)
        remise = fin + timedelta(hours=2)  # mercredi 22h → jeudi 00h
        new_n = sum(1 for d in fermetures if d <= remise and week_end(d) > date_debut)
        if new_n == n:
            return fin
        n = new_n


# --- Endpoints ---

class ReservationCreate(BaseModel):
    objet_id: int
    lieu_id: int
    date_debut: datetime
    nb_semaines: int = 1


@router.post("/reservations", response_model=ReservationRead)
def create_reservation(
    res_in: ReservationCreate,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_user)
):
    if res_in.nb_semaines not in (1, 2, 3):
        raise HTTPException(status_code=400, detail="nb_semaines doit être 1, 2 ou 3")

    obj = session.get(Objet, res_in.objet_id)
    if not obj:
        raise HTTPException(status_code=404, detail="Objet not found")
    if not obj.disponibilite_globale:
        raise HTTPException(status_code=400, detail="Objet indisponible (maintenance/panne)")

    lieu = session.get(Lieu, res_in.lieu_id)
    if not lieu:
        raise HTTPException(status_code=404, detail="Lieu not found")
    # TODO(temporaire) : règle codée en dur, à remplacer par des lieux autorisés par objet
    if obj.objet_lourd and res_in.lieu_id != LIEU_OBJETS_LOURDS_ID:
        raise HTTPException(status_code=400, detail="Cet objet lourd ne peut être retiré qu'à la Maison Maladière")

    # Vérifie crédits suffisants
    if current_user.type_adhesion == "soutien" and current_user.credits < res_in.nb_semaines:
        raise HTTPException(
            status_code=400,
            detail="Votre adhésion « Ateliers / Soutien » ne comprend pas de crédits d'emprunt"
        )
    if current_user.credits < res_in.nb_semaines:
        raise HTTPException(
            status_code=400,
            detail=f"Crédits insuffisants : vous avez {current_user.credits} crédit(s), {res_in.nb_semaines} requis"
        )

    # Ajustement au prochain jeudi
    date_debut = next_thursday(_naive(res_in.date_debut))
    premier = booking.first_bookable_thursday(booking.now_paris())
    if date_debut < premier:
        raise HTTPException(
            status_code=400,
            detail=(
                "Les réservations sont closes pour ce jeudi (possible jusqu'au mercredi 16h). "
                f"Premier retrait possible : jeudi {premier:%d/%m/%Y}"
            ),
        )
    # Congé de l'équipe : pas de retrait possible le jeudi demandé.
    if est_en_conge(session, date_debut):
        raise HTTPException(
            status_code=400,
            detail=(
                f"L'équipe est en congé la semaine du jeudi {date_debut:%d/%m/%Y} : "
                "réservation impossible pour cette date de retrait"
            ),
        )
    date_fin = compute_date_fin(date_debut, res_in.nb_semaines)

    # Congé de l'équipe pendant la durée du prêt (retrait un autre jeudi) : la réservation
    # est prolongée gratuitement d'autant de semaines fermées qu'elle en chevauche.
    date_fin = _extend_for_fermetures(session, date_debut, date_fin)

    if _has_overlap(obj.reservations, date_debut, date_fin):
        raise HTTPException(status_code=400, detail="Objet non disponible sur cette période")

    # Déduction des crédits
    current_user.credits -= res_in.nb_semaines
    session.add(current_user)

    db_res = Reservation(
        objet_id=res_in.objet_id,
        user_id=current_user.id,
        lieu_id=res_in.lieu_id,
        date_debut=date_debut,
        date_fin=date_fin,
        status="en_preparation",
        nb_semaines=res_in.nb_semaines,
    )
    session.add(db_res)
    session.commit()
    session.refresh(db_res)
    return db_res


@router.get("/reservations/me", response_model=List[ReservationRead])
def list_my_reservations(
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_user)
):
    reservations = session.exec(
        select(Reservation).where(
            Reservation.user_id == current_user.id,
            Reservation.status.in_(STATUTS_EN_COURS)
        )
    ).all()
    return reservations


@router.get("/reservations/historique", response_model=List[ReservationRead])
def list_reservation_historique(
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_user)
):
    reservations = session.exec(
        select(Reservation).where(
            Reservation.user_id == current_user.id,
            Reservation.status == "terminee"
        ).order_by(Reservation.date_fin.desc())
    ).all()
    return reservations


@router.post("/reservations/{reservation_id}/cancel")
def cancel_reservation(
    reservation_id: int,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_user)
):
    res = session.get(Reservation, reservation_id)
    if not res:
        raise HTTPException(status_code=404, detail="Réservation introuvable")
    if res.user_id != current_user.id and not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Action non autorisée")
    if res.status != "en_preparation":
        raise HTTPException(
            status_code=400,
            detail=f"Impossible d'annuler une réservation au statut '{res.status}' (retrait déjà effectué)"
        )

    # Remboursement des crédits
    user = session.get(User, res.user_id)
    if user:
        user.credits += res.nb_semaines
        session.add(user)

    res.status = "annulee"
    session.add(res)
    session.commit()
    return {"message": "Réservation annulée", "reservation_id": reservation_id, "credits_remboursés": res.nb_semaines}


@router.get("/reservations/objet/{objet_id}", response_model=List[ReservationRead])
def list_reservations_for_objet(
    objet_id: int,
    session: Session = Depends(get_session)
):
    """Réservations actives pour un objet — pour griser le calendrier."""
    reservations = session.exec(
        select(Reservation).where(
            Reservation.objet_id == objet_id,
            Reservation.status.in_(STATUTS_BLOQUANTS)
        )
    ).all()
    return reservations


@router.get("/admin/reservations", response_model=List[AdminReservationRead])
def list_all_reservations(
    status: Optional[str] = Query(None, description=(
        "Filtrer par statut : en_preparation, mis_a_disposition, retire, "
        "restitue, en_verification, terminee, annulee"
    )),
    session: Session = Depends(get_session),
    admin: User = Depends(get_current_admin)
):
    # Les réservations archivées n'apparaissent plus dans la gestion (voir /admin/reservations/archivees)
    query = select(Reservation).where(Reservation.archivee == False)  # noqa: E712
    if status:
        query = query.where(Reservation.status == status)
    return session.exec(query).all()


@router.get("/point-relais/reservations", response_model=List[AdminReservationRead])
def list_reservations_for_point_relais(
    status: Optional[str] = Query(None, description="Filtrer par statut (mêmes valeurs que /admin/reservations)"),
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_point_relais),
):
    """Réservations (non archivées) à retirer ou rendre dans les lieux du compte. Liste vide sans lieu."""
    lieu_ids = {lieu.id for lieu in current_user.lieux}
    if not lieu_ids:
        return []
    query = select(Reservation).where(Reservation.archivee == False, Reservation.lieu_id.in_(lieu_ids))  # noqa: E712
    if status:
        query = query.where(Reservation.status == status)
    return session.exec(query).all()


@router.get("/admin/reservations/archivees", response_model=List[AdminReservationRead])
def list_archived_reservations(
    session: Session = Depends(get_session),
    admin: User = Depends(get_current_admin)
):
    """Réservations archivées (conservées en base), les plus récentes d'abord."""
    return session.exec(
        select(Reservation).where(Reservation.archivee == True)  # noqa: E712
        .order_by(Reservation.date_fin.desc())
    ).all()


@router.post("/admin/reservations/{reservation_id}/archiver", response_model=AdminReservationRead)
def archiver_reservation(
    reservation_id: int,
    session: Session = Depends(get_session),
    admin: User = Depends(get_current_admin)
):
    """Archive une réservation terminée : elle disparaît de la gestion mais reste en base."""
    res = session.get(Reservation, reservation_id)
    if not res:
        raise HTTPException(status_code=404, detail="Réservation introuvable")
    if res.status != "terminee":
        raise HTTPException(status_code=400, detail="Seules les réservations terminées peuvent être archivées")
    res.archivee = True
    session.add(res)
    session.commit()
    session.refresh(res)
    return res


@router.post("/admin/reservations/{reservation_id}/desarchiver", response_model=AdminReservationRead)
def desarchiver_reservation(
    reservation_id: int,
    session: Session = Depends(get_session),
    admin: User = Depends(get_current_admin)
):
    """Remet une réservation archivée dans la gestion."""
    res = session.get(Reservation, reservation_id)
    if not res:
        raise HTTPException(status_code=404, detail="Réservation introuvable")
    res.archivee = False
    session.add(res)
    session.commit()
    session.refresh(res)
    return res


@router.get("/admin/reservations/retraits.pdf")
def retraits_pdf(
    session: Session = Depends(get_session),
    admin: User = Depends(get_current_admin)
):
    """PDF récapitulatif des réservations « en préparation », une page par lieu de retrait,
    en tableau avec une colonne d'émargement vide (à remettre aux lieux de retrait)."""
    from fastapi.responses import Response
    from pdf_report import build_retraits_pdf

    reservations = session.exec(
        select(Reservation).where(Reservation.status == "en_preparation").order_by(Reservation.date_debut)
    ).all()
    lieux = {}
    for r in reservations:
        nom = r.lieu.nom if r.lieu else "Lieu non renseigné"
        adresse = r.lieu.adresse if r.lieu else ""
        u = r.user
        lieux.setdefault((nom, adresse), []).append({
            "objet": r.objet.nom if r.objet else "?",
            "prenom": u.prenom if u else "", "nom": u.nom if u else "",
            "email": u.email if u else "", "telephone": (u.telephone or "") if u else "",
            "date_debut": r.date_debut, "date_fin": r.date_fin,
        })
    groups = [
        {"lieu": nom, "adresse": adresse, "lignes": sorted(lignes, key=lambda l: (l["nom"].lower(), l["objet"].lower()))}
        for (nom, adresse), lignes in sorted(lieux.items(), key=lambda kv: kv[0][0].lower())
    ]
    pdf = build_retraits_pdf(groups, booking.now_paris())
    return Response(
        content=pdf, media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="retraits.pdf"'},
    )


def _avancer(session: Session, res: Reservation) -> Reservation:
    """Fait passer la réservation à l'étape suivante et met à jour la localisation de l'objet."""
    if res.status not in STATUT_SUIVANT:
        raise HTTPException(status_code=400, detail=f"Statut '{res.status}' ne peut pas être avancé")

    if res.status == "mis_a_disposition" and est_en_conge(session, booking.now_paris()):
        raise HTTPException(status_code=400, detail=MSG_CONGE_RETRAIT)

    nouveau = STATUT_SUIVANT[res.status]
    res.status = nouveau
    session.add(res)

    obj = session.get(Objet, res.objet_id) if res.objet_id else None
    if obj:
        if nouveau in ("mis_a_disposition", "restitue"):
            obj.current_lieu_id = res.lieu_id
        elif nouveau == "retire":
            obj.current_lieu_id = None
        session.add(obj)

    session.commit()
    session.refresh(res)
    return res


@router.post("/admin/reservations/{reservation_id}/avancer", response_model=ReservationRead)
def avancer_reservation(
    reservation_id: int,
    session: Session = Depends(get_session),
    admin: User = Depends(get_current_admin)
):
    """Fait passer la réservation à l'étape suivante (équivalent d'un scan QR, sans QR)."""
    res = session.get(Reservation, reservation_id)
    if not res:
        raise HTTPException(status_code=404, detail="Réservation introuvable")
    return _avancer(session, res)


@router.post("/point-relais/reservations/{reservation_id}/avancer", response_model=ReservationRead)
def avancer_reservation_point_relais(
    reservation_id: int,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_point_relais),
):
    """Équivalent du scan QR depuis la liste : un point relais ne peut faire avancer que le retrait
    (mis_a_disposition → retire) et la restitution (retire → restitue), pour les réservations de ses lieux."""
    res = session.get(Reservation, reservation_id)
    if not res:
        raise HTTPException(status_code=404, detail="Réservation introuvable")
    if not current_user.is_admin:
        if res.status not in ("mis_a_disposition", "retire"):
            raise HTTPException(status_code=403, detail="Cette étape doit être effectuée par un administrateur")
        if res.lieu_id not in {lieu.id for lieu in current_user.lieux}:
            raise HTTPException(status_code=403, detail="Ce lieu n'est pas assigné à ce point relais")
    return _avancer(session, res)


@router.post("/admin/reservations/check-late")
def check_late_reservations(
    session: Session = Depends(get_session),
    admin: User = Depends(get_current_admin)
):
    now = datetime.now()
    late_reservations = session.exec(
        select(Reservation).where(
            Reservation.status.in_(["en_preparation", "mis_a_disposition", "retire"]),
            Reservation.date_fin < now
        )
    ).all()

    alerted_count = 0
    extended_count = 0

    for late_res in late_reservations:
        obj = session.get(Objet, late_res.objet_id)
        if not obj:
            continue

        future_exists = any(
            r.id != late_res.id
            and r.status == "en_preparation"
            and r.date_debut >= late_res.date_fin
            for r in obj.reservations
        )

        if future_exists:
            obj.alert = True
            session.add(obj)
            alerted_count += 1
        else:
            late_res.date_fin += timedelta(days=7)
            session.add(late_res)
            extended_count += 1

    session.commit()
    return {
        "message": "Vérification des retards effectuée",
        "alerts_triggered": alerted_count,
        "extended": extended_count,
    }
