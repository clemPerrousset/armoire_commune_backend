from datetime import date
from typing import Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlmodel import Session

from auth import get_current_admin
from database import get_session
from models import User
from pdf_report import build_pdf
from stats_service import PERIODE_CUSTOM, PERIODES, compute_stats

router = APIRouter(prefix="/admin/stats", tags=["Statistiques"])

PERIODE_QUERY = Query("mois", description="semaine | mois | trimestre | annee | custom")
DEBUT_QUERY = Query(None, description="custom : premier jour inclus (AAAA-MM-JJ)")
FIN_QUERY = Query(None, description="custom : dernier jour inclus (AAAA-MM-JJ)")


def _parse_date(nom: str, valeur: Optional[str]) -> date:
    if not valeur:
        raise HTTPException(status_code=400, detail=f"{nom} obligatoire pour la période custom (AAAA-MM-JJ)")
    try:
        return date.fromisoformat(valeur.strip())
    except ValueError:
        raise HTTPException(status_code=400, detail=f"{nom} invalide (format AAAA-MM-JJ attendu)")


def _check(periode: str, debut: Optional[str], fin: Optional[str]) -> Tuple[str, Optional[date], Optional[date]]:
    if periode == PERIODE_CUSTOM:
        return periode, _parse_date("debut", debut), _parse_date("fin", fin)
    if periode not in PERIODES:
        raise HTTPException(status_code=400, detail="Période invalide (semaine, mois, trimestre, annee ou custom)")
    return periode, None, None


def _compute(session: Session, periode: str, debut: Optional[str], fin: Optional[str]):
    periode, d, f = _check(periode, debut, fin)
    try:
        return compute_stats(session, periode, debut=d, fin=f)
    except ValueError as e:  # fin < debut, plage > 5 ans
        raise HTTPException(status_code=400, detail=str(e))


@router.get("")
def get_stats(
    periode: str = PERIODE_QUERY,
    debut: Optional[str] = DEBUT_QUERY,
    fin: Optional[str] = FIN_QUERY,
    session: Session = Depends(get_session),
    admin: User = Depends(get_current_admin),
):
    return _compute(session, periode, debut, fin)


@router.get("/pdf")
def get_stats_pdf(
    periode: str = PERIODE_QUERY,
    debut: Optional[str] = DEBUT_QUERY,
    fin: Optional[str] = FIN_QUERY,
    session: Session = Depends(get_session),
    admin: User = Depends(get_current_admin),
):
    """Rapport PDF de la période. L'app le joint ensuite à un e-mail depuis le téléphone de l'admin."""
    stats = _compute(session, periode, debut, fin)
    return Response(
        content=build_pdf(stats),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="statistiques-{periode}.pdf"'},
    )
