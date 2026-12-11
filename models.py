from typing import Optional, List
from sqlmodel import Field, SQLModel, Relationship
from datetime import datetime

class ObjetConsommableLink(SQLModel, table=True):
    objet_id: Optional[int] = Field(default=None, foreign_key="objet.id", primary_key=True)
    consommable_id: Optional[int] = Field(default=None, foreign_key="consommable.id", primary_key=True)

class ObjetTagLink(SQLModel, table=True):
    """Catégories multiples par objet (Objet.tag_id reste la catégorie principale, pour compatibilité)."""
    objet_id: Optional[int] = Field(default=None, foreign_key="objet.id", primary_key=True)
    tag_id: Optional[int] = Field(default=None, foreign_key="tag.id", primary_key=True)

class UserObjetFavorisLink(SQLModel, table=True):
    user_id: Optional[int] = Field(default=None, foreign_key="user.id", primary_key=True)
    objet_id: Optional[int] = Field(default=None, foreign_key="objet.id", primary_key=True)

class UserObjetHistoriqueLink(SQLModel, table=True):
    user_id: Optional[int] = Field(default=None, foreign_key="user.id", primary_key=True)
    objet_id: Optional[int] = Field(default=None, foreign_key="objet.id", primary_key=True)
    date_consultation: datetime = Field(default_factory=datetime.utcnow)

class UserLieuLink(SQLModel, table=True):
    user_id: Optional[int] = Field(default=None, foreign_key="user.id", primary_key=True)
    lieu_id: Optional[int] = Field(default=None, foreign_key="lieu.id", primary_key=True)

class Association(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    nom: str
    lat: float
    long: float
    description: str

    users: List["User"] = Relationship(back_populates="association")
    objets: List["Objet"] = Relationship(back_populates="association")

class User(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    nom: str
    prenom: str
    email: str = Field(index=True, unique=True)
    password_hash: str
    is_admin: bool = Field(default=False)
    is_point_relais: bool = Field(default=False)
    # Date d'inscription (statistiques). Vide pour les comptes créés avant l'ajout de ce champ.
    created_at: Optional[datetime] = Field(default_factory=datetime.utcnow)

    telephone: Optional[str] = Field(default=None)
    # Type d'adhésion Yapla : solidaire / standard / bienfaiteur / soutien (voir membership.py)
    type_adhesion: Optional[str] = Field(default=None)
    adhesion_fin: Optional[datetime] = Field(default=None)
    # Vrai tant que la personne n'a pas remplacé le mot de passe généré à l'inscription.
    password_temporaire: bool = Field(default=False)

    # Crédits : 60 par adhésion, 1 déduit par semaine réservée
    credits: int = Field(default=60)
    credits_reset_date: Optional[datetime] = Field(default=None)

    association_id: Optional[int] = Field(default=None, foreign_key="association.id")
    association: Optional[Association] = Relationship(back_populates="users")

    favoris: List["Objet"] = Relationship(back_populates="favoris_par", link_model=UserObjetFavorisLink)
    historique: List["Objet"] = Relationship(back_populates="consulte_par", link_model=UserObjetHistoriqueLink)
    lieux: List["Lieu"] = Relationship(back_populates="users", link_model=UserLieuLink)

class Lieu(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    nom: str
    lat: float
    long: float
    adresse: str
    description: Optional[str] = Field(default=None)

    users: List["User"] = Relationship(back_populates="lieux", link_model=UserLieuLink)

class Tag(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    nom: str
    objets: List["Objet"] = Relationship(back_populates="tag")

class Consommable(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    nom: str
    description: Optional[str] = None
    quantite: int = 0
    prix: float
    image: Optional[str] = None
    url: Optional[str] = None  # lien d'achat (Yapla pour l'instant, Stripe plus tard)
    objets: List["Objet"] = Relationship(back_populates="consommables", link_model=ObjetConsommableLink)

class Objet(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    nom: str
    description: str
    image: Optional[str] = None
    disponibilite_globale: bool = Field(default=True)
    alert: bool = Field(default=False)
    stockage: Optional[str] = Field(default=None)  # code d'emplacement (A1, B2…), visible admin uniquement
    # TODO(temporaire) : « objet lourd » = ne se retire qu'à la Maison Maladière (voir LIEU_OBJETS_LOURDS_ID).
    # Sera remplacé par un niveau d'abstraction (lieux autorisés par objet) : à retirer à ce moment-là.
    objet_lourd: bool = Field(default=False)
    # Bilan écologique / économique : prix d'achat neuf (€ TTC) et CO2e de fabrication évité (kg)
    # quand on emprunte l'objet au lieu de l'acheter neuf. estimation_source : « estime » ou « manuel ».
    prix_neuf: Optional[float] = Field(default=None)
    co2_kg: Optional[float] = Field(default=None)
    estimation_source: Optional[str] = Field(default=None)

    current_lieu_id: Optional[int] = Field(default=None, foreign_key="lieu.id", ondelete="SET NULL")
    current_lieu: Optional[Lieu] = Relationship()

    tag_id: Optional[int] = Field(default=None, foreign_key="tag.id", ondelete="SET NULL")
    tag: Optional[Tag] = Relationship(back_populates="objets")
    tags: List[Tag] = Relationship(link_model=ObjetTagLink)

    association_id: Optional[int] = Field(default=None, foreign_key="association.id")
    association: Optional[Association] = Relationship(back_populates="objets")

    consommables: List[Consommable] = Relationship(back_populates="objets", link_model=ObjetConsommableLink)
    reservations: List["Reservation"] = Relationship(back_populates="objet")

    favoris_par: List[User] = Relationship(back_populates="favoris", link_model=UserObjetFavorisLink)
    consulte_par: List[User] = Relationship(back_populates="historique", link_model=UserObjetHistoriqueLink)

# Statuts de réservation (flux complet) :
# en_preparation → mis_a_disposition → retire → restitue → en_verification → terminee
# annulee : annulation avant retrait
STATUTS_BLOQUANTS = ["en_preparation", "mis_a_disposition", "retire", "restitue", "en_verification"]
STATUTS_EN_COURS = ["en_preparation", "mis_a_disposition", "retire", "restitue", "en_verification"]

STATUT_SUIVANT = {
    "en_preparation": "mis_a_disposition",
    "mis_a_disposition": "retire",
    "retire": "restitue",
    "restitue": "en_verification",
}

class Reservation(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    date_debut: datetime
    date_fin: datetime
    status: str = "en_preparation"
    nb_semaines: int = Field(default=1)
    # Archivée par un admin (réservation terminée) : masquée de la gestion, conservée en base
    archivee: bool = Field(default=False)

    user_id: Optional[int] = Field(default=None, foreign_key="user.id")
    user: Optional[User] = Relationship()

    objet_id: Optional[int] = Field(default=None, foreign_key="objet.id")
    objet: Optional[Objet] = Relationship(back_populates="reservations")

    lieu_id: Optional[int] = Field(default=None, foreign_key="lieu.id")
    lieu: Optional[Lieu] = Relationship()


class Notification(SQLModel, table=True):
    """Message à afficher à l'utilisateur (ex. prolongation due à un congé de l'équipe)."""
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    message: str
    created_at: datetime = Field(default_factory=datetime.utcnow)
    lu: bool = Field(default=False)


class Fermeture(SQLModel, table=True):
    """Semaine de congé admin : bloque tous les objets à la réservation sur cette semaine."""
    id: Optional[int] = Field(default=None, primary_key=True)
    date_debut: datetime  # Jeudi de début de la semaine fermée


class Evenement(SQLModel, table=True):
    """Événement de l'association ; l'inscription réelle se fait sur Yapla (url_yapla)."""
    id: Optional[int] = Field(default=None, primary_key=True)
    titre: str
    description: Optional[str] = None
    adresse: Optional[str] = None
    date_debut: datetime
    date_fin: Optional[datetime] = None  # heure de fin (même jour en général), optionnelle
    image: Optional[str] = None
    url_yapla: Optional[str] = None
    # Lieu (point relais) où se tient l'événement ; vide quand il a lieu à une autre adresse.
    lieu_id: Optional[int] = Field(default=None, foreign_key="lieu.id", ondelete="SET NULL")
    created_at: datetime = Field(default_factory=datetime.utcnow)


# Statuts d'une inscription déclarée dans l'app (aucun lien direct avec Yapla)
INSCRIPTION_INSCRIT = "inscrit"
INSCRIPTION_A_VERIFIER = "desinscription_a_verifier"  # à rembourser / vérifier côté Yapla
INSCRIPTION_TRAITEE = "desinscription_traitee"


class EvenementInscription(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    evenement_id: int = Field(foreign_key="evenement.id", index=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    statut: str = Field(default=INSCRIPTION_INSCRIT)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class MigrationFlag(SQLModel, table=True):
    """Migrations de données exécutées une seule fois (voir migrate.py)."""
    name: str = Field(primary_key=True)
    done_at: datetime = Field(default_factory=datetime.utcnow)
