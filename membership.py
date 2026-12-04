"""Types d'adhésion Yapla et droits associés."""
import re
import secrets
import unicodedata
from datetime import datetime
from typing import Optional

CREDITS_INITIAUX = 60
# Prix de l'adhésion annuelle (€), déduit du « prix économisé » dans le bilan d'un membre
ADHESION_EUR = 30.0

# Segmentation Yapla : 1 - Solidaire, 2 - Standard, 3 - Bienfaiteur·ice / Structure, 4 - Ateliers / Soutien
TYPES_ADHESION = {
    "1": "solidaire",
    "2": "standard",
    "3": "bienfaiteur",
    "4": "soutien",
}
# Solidaire, standard et bienfaiteur ont tous les droits et 60 crédits ;
# Ateliers / Soutien ont l'application mais aucun crédit d'emprunt.
CREDITS_PAR_TYPE = {"solidaire": 60, "standard": 60, "bienfaiteur": 60, "soutien": 0}


def parse_type_adhesion(value: Optional[str]) -> Optional[str]:
    """Accepte "2 - Standard", "2", "standard", "Bienfaiteur·ice / Structure"… → clé normalisée."""
    if not value:
        return None
    v = value.strip().lower()
    m = re.match(r"^([1-4])\b", v)
    if m:
        return TYPES_ADHESION[m.group(1)]
    for key in CREDITS_PAR_TYPE:
        if key in v:
            return key
    if "atelier" in v:
        return "soutien"
    return None


def credits_for(type_adhesion: Optional[str]) -> int:
    return CREDITS_PAR_TYPE.get(type_adhesion or "standard", CREDITS_INITIAUX)


def generate_temp_password(prenom: str, when: datetime) -> str:
    """"prénomJourMois" en minuscules, sans accent ni tiret, ex. clement0412."""
    letters = "".join(
        c for c in unicodedata.normalize("NFKD", prenom) if c.isalpha() and ord(c) < 128
    )
    return f"{letters.lower() or 'membre'}{when:%d%m}"


# Sans 0/O/o, 1/l/I (confusions à la lecture)
_PASSWORD_ALPHABET = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def generate_random_password(length: int = 8) -> str:
    """Mot de passe temporaire aléatoire et lisible (cryptographiquement sûr)."""
    return "".join(secrets.choice(_PASSWORD_ALPHABET) for _ in range(length))
