"""Règles de calendrier de réservation (retrait le jeudi, clôture le mercredi 16h).

Une réservation commence toujours un jeudi. On peut réserver pour un jeudi
jusqu'au mercredi 16h (heure de Paris) qui le précède : passé ce délai, le
jeudi suivant n'est plus réservable et le premier jeudi disponible est celui
de la semaine d'après.
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")
CUTOFF_HOUR = 16  # mercredi 16h


def now_paris() -> datetime:
    """Heure courante de Paris, en naïf (les dates métier sont stockées naïves).
    À appeler via `booking.now_paris()` pour rester surchargeable dans les tests."""
    return datetime.now(PARIS).replace(tzinfo=None)


def next_thursday(reference: datetime) -> datetime:
    return reference + timedelta(days=(3 - reference.weekday()) % 7)


def cutoff_for(thursday: datetime) -> datetime:
    """Dernier instant pour réserver le jeudi donné : la veille (mercredi) à 16h."""
    return (thursday - timedelta(days=1)).replace(hour=CUTOFF_HOUR, minute=0, second=0, microsecond=0)


def first_bookable_thursday(now: datetime) -> datetime:
    """Premier jeudi (à minuit) encore réservable à l'instant `now`."""
    candidate = next_thursday(now).replace(hour=0, minute=0, second=0, microsecond=0)
    if now >= cutoff_for(candidate):
        candidate += timedelta(days=7)
    return candidate
