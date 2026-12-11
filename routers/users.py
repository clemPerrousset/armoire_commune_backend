from fastapi import APIRouter, Depends, Header, HTTPException, status, Response
from fastapi.security import OAuth2PasswordRequestForm
from sqlmodel import Session, select
from typing import List, Optional
from datetime import timedelta
from pydantic import BaseModel
import os

from database import get_session
import hmac
from models import Reservation, EvenementInscription, User, Objet, UserObjetFavorisLink, UserObjetHistoriqueLink, Lieu, UserLieuLink, Notification
from routers.objets import ObjetRead, objet_to_read
from stats_service import economies
from datetime import datetime
from membership import credits_for, parse_type_adhesion, generate_temp_password, CREDITS_INITIAUX, ADHESION_EUR
from auth import check_super_password, get_password_hash, create_access_token, verify_password, get_current_admin, get_current_user, ACCESS_TOKEN_EXPIRE_MINUTES

router = APIRouter()

class UserCreate(BaseModel):
    nom: str
    prenom: str
    email: str
    password: str
    association_id: Optional[int] = None
    telephone: Optional[str] = None
    type_adhesion: Optional[str] = None
    # Vrai quand le mot de passe est généré (script d'inscription) : l'app invite à le changer.
    password_temporaire: bool = False

class LieuRef(BaseModel):
    id: int
    nom: str

    class Config:
        from_attributes = True

class PointRelaisCreate(BaseModel):
    email: str
    password: str
    lieu_id: int

class UserRead(BaseModel):
    id: int
    nom: str
    prenom: str
    email: str
    is_admin: bool
    is_point_relais: bool
    association_id: Optional[int] = None
    credits: int = CREDITS_INITIAUX
    telephone: Optional[str] = None
    type_adhesion: Optional[str] = None
    created_at: Optional[datetime] = None
    # Vrai tant que le compte utilise un mot de passe initial (rappel sur l'accueil).
    has_default_password: bool = False
    # Lieux rattachés au compte (point relais) ; vide pour un adhérent ou un admin ordinaire.
    lieux: List[LieuRef] = []

    class Config:
        from_attributes = True

def _user_read(user) -> "UserRead":
    """UserRead avec has_default_password calculé (rappel de mot de passe initial), comme /users/me."""
    data = UserRead.model_validate(user)
    data.has_default_password = bool(user.password_temporaire) or verify_password(DEFAULT_PASSWORD, user.password_hash)
    return data


class PasswordChange(BaseModel):
    current_password: str
    new_password: str

class NotificationRead(BaseModel):
    id: int
    message: str
    created_at: datetime

    class Config:
        from_attributes = True

class Token(BaseModel):
    access_token: str
    token_type: str

class SuperPromoteRequest(BaseModel):
    email: str
    password: str
    is_admin: bool

class SuperPasswordRequest(BaseModel):
    password: str

@router.post("/auth/signup", response_model=UserRead)
def create_user(user: UserCreate, session: Session = Depends(get_session)):
    # Check if user exists
    existing_user = session.exec(select(User).where(User.email == user.email)).first()
    if existing_user:
        raise HTTPException(status_code=400, detail="Email already registered")

    hashed_password = get_password_hash(user.password)
    db_user = User(
        nom=user.nom,
        prenom=user.prenom,
        email=user.email,
        password_hash=hashed_password,
        is_admin=False,
        association_id=user.association_id,
        telephone=user.telephone,
        type_adhesion=parse_type_adhesion(user.type_adhesion),
        password_temporaire=user.password_temporaire,
    )
    db_user.credits = credits_for(db_user.type_adhesion)
    session.add(db_user)
    session.commit()
    session.refresh(db_user)
    return db_user

@router.post("/auth/login", response_model=Token)
def login_for_access_token(form_data: OAuth2PasswordRequestForm = Depends(), session: Session = Depends(get_session)):
    # OAuth2PasswordRequestForm expects username and password
    user = session.exec(select(User).where(User.email == form_data.username)).first()
    if not user or not verify_password(form_data.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    access_token_expires = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    access_token = create_access_token(
        data={"sub": user.email}, expires_delta=access_token_expires
    )
    return {"access_token": access_token, "token_type": "bearer"}

DEFAULT_PASSWORD = "123456"
MIN_PASSWORD_LENGTH = 6

@router.get("/users/me", response_model=UserRead)
def read_users_me(current_user: User = Depends(get_current_user)):
    data = UserRead.model_validate(current_user)
    data.has_default_password = current_user.password_temporaire or verify_password(DEFAULT_PASSWORD, current_user.password_hash)
    return data

class BilanRead(BaseModel):
    prix_economise_brut: float
    adhesion_eur: float = ADHESION_EUR
    prix_economise: float            # brut - adhésion, jamais négatif
    co2_economise_kg: float
    nb_objets: int                   # objets distincts empruntés (et rendus) par ce membre
    nb_objets_sans_estimation: int   # comptés 0 faute de prix_neuf ou co2_kg


@router.get("/users/me/bilan", response_model=BilanRead)
def read_my_bilan(session: Session = Depends(get_session), current_user: User = Depends(get_current_user)):
    """Bilan du membre : prix neuf et CO2 évités grâce à ses emprunts terminés. Un objet compte une seule
    fois, même emprunté plusieurs fois par ce membre ; l'adhésion (30 €) est déduite du prix, plancher 0."""
    objet_ids = {
        oid for oid in session.exec(
            select(Reservation.objet_id).where(
                Reservation.user_id == current_user.id, Reservation.status == "terminee",
            )
        ).all() if oid is not None
    }
    objets = session.exec(select(Objet).where(Objet.id.in_(objet_ids))).all() if objet_ids else []
    eco = economies(objets)
    return BilanRead(
        prix_economise_brut=eco["prix"],
        adhesion_eur=ADHESION_EUR,
        prix_economise=round(max(0.0, eco["prix"] - ADHESION_EUR), 2),
        co2_economise_kg=eco["co2"],
        nb_objets=len(objets),
        nb_objets_sans_estimation=eco["sans_estimation"],
    )


@router.put("/users/me/password")
def change_password(
    payload: PasswordChange,
    session: Session = Depends(get_session),
    current_user: User = Depends(get_current_user),
):
    if not verify_password(payload.current_password, current_user.password_hash):
        raise HTTPException(status_code=400, detail="Mot de passe actuel incorrect")
    if len(payload.new_password) < MIN_PASSWORD_LENGTH:
        raise HTTPException(status_code=400, detail=f"Le mot de passe doit contenir au moins {MIN_PASSWORD_LENGTH} caractères")
    if payload.new_password == DEFAULT_PASSWORD:
        raise HTTPException(status_code=400, detail="Choisissez un mot de passe différent du mot de passe initial")
    if payload.new_password == payload.current_password:
        raise HTTPException(status_code=400, detail="Choisissez un mot de passe différent de l'actuel")
    current_user.password_hash = get_password_hash(payload.new_password)
    current_user.password_temporaire = False
    session.add(current_user)
    session.commit()
    return {"ok": True}

@router.post("/users/favoris/{objet_id}")
def add_favori(objet_id: int, session: Session = Depends(get_session), current_user: User = Depends(get_current_user)):
    objet = session.get(Objet, objet_id)
    if not objet:
        raise HTTPException(status_code=404, detail="Objet not found")

    link = session.exec(select(UserObjetFavorisLink).where(
        UserObjetFavorisLink.user_id == current_user.id,
        UserObjetFavorisLink.objet_id == objet_id
    )).first()

    if link:
        return {"message": "Objet already in favorites"}

    new_link = UserObjetFavorisLink(user_id=current_user.id, objet_id=objet_id)
    session.add(new_link)
    session.commit()
    return {"message": "Objet added to favorites"}

@router.delete("/users/favoris/{objet_id}")
def remove_favori(objet_id: int, session: Session = Depends(get_session), current_user: User = Depends(get_current_user)):
    link = session.exec(select(UserObjetFavorisLink).where(
        UserObjetFavorisLink.user_id == current_user.id,
        UserObjetFavorisLink.objet_id == objet_id
    )).first()

    if not link:
        raise HTTPException(status_code=404, detail="Objet not found in favorites")

    session.delete(link)
    session.commit()
    return {"message": "Objet removed from favorites"}

@router.get("/users/favoris", response_model=List[ObjetRead])
def list_favoris(session: Session = Depends(get_session), current_user: User = Depends(get_current_user)):
    statement = select(Objet).join(UserObjetFavorisLink).where(UserObjetFavorisLink.user_id == current_user.id)
    favoris = session.exec(statement).all()
    return [objet_to_read(o, current_user.is_admin) for o in favoris]

@router.get("/users/notifications", response_model=List[NotificationRead])
def list_notifications(session: Session = Depends(get_session), current_user: User = Depends(get_current_user)):
    """Notifications non lues de l'utilisateur (ex. réservation prolongée pour cause de congé)."""
    return session.exec(
        select(Notification)
        .where(Notification.user_id == current_user.id, Notification.lu == False)  # noqa: E712
        .order_by(Notification.created_at)
    ).all()

@router.post("/users/notifications/{notification_id}/lu")
def mark_notification_read(notification_id: int, session: Session = Depends(get_session), current_user: User = Depends(get_current_user)):
    notif = session.get(Notification, notification_id)
    if not notif or notif.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Notification not found")
    notif.lu = True
    session.add(notif)
    session.commit()
    return {"ok": True}

@router.get("/users/historique", response_model=List[ObjetRead])
def list_historique(session: Session = Depends(get_session), current_user: User = Depends(get_current_user)):
    statement = (
        select(Objet)
        .join(UserObjetHistoriqueLink)
        .where(UserObjetHistoriqueLink.user_id == current_user.id)
        .order_by(UserObjetHistoriqueLink.date_consultation.desc())
    )
    historique = session.exec(statement).all()
    return [objet_to_read(o, current_user.is_admin) for o in historique]

@router.put("/admin/users/{user_id}/promote")
def promote_user(user_id: int, is_admin: bool, current_admin: User = Depends(get_current_admin), session: Session = Depends(get_session)):
    user = session.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    user.is_admin = is_admin
    session.add(user)
    session.commit()
    return {"message": f"User {user.email} admin status set to {is_admin}"}

@router.put("/admin/users/{user_id}/promote-point-relais")
def promote_user_point_relais(user_id: int, is_point_relais: bool, current_admin: User = Depends(get_current_admin), session: Session = Depends(get_session)):
    user = session.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    user.is_point_relais = is_point_relais
    session.add(user)
    session.commit()
    return {"message": f"User {user.email} point relais status set to {is_point_relais}"}

@router.post("/admin/point-relais", response_model=UserRead)
def create_point_relais(body: PointRelaisCreate, current_admin: User = Depends(get_current_admin), session: Session = Depends(get_session)):
    """Crée un compte point relais lié à un lieu (réservé aux admins)."""
    email = body.email.strip()
    if not email:
        raise HTTPException(status_code=400, detail="Email obligatoire")
    if len(body.password) < MIN_PASSWORD_LENGTH:
        raise HTTPException(status_code=400, detail=f"Le mot de passe doit faire au moins {MIN_PASSWORD_LENGTH} caractères")
    lieu = session.get(Lieu, body.lieu_id)
    if not lieu:
        raise HTTPException(status_code=404, detail="Lieu not found")
    if session.exec(select(User).where(User.email == email)).first():
        raise HTTPException(status_code=409, detail="Email already registered")
    user = User(
        nom=lieu.nom, prenom="Point relais", email=email,
        password_hash=get_password_hash(body.password),
        is_admin=False, is_point_relais=True,
    )
    user.lieux = [lieu]
    session.add(user)
    session.commit()
    session.refresh(user)
    return _user_read(user)

@router.post("/admin/users/super-promote")
def promote_user_super(
    request: SuperPromoteRequest,
    session: Session = Depends(get_session)
):
    super_password = os.getenv("superUserPassword")
    if not super_password or request.password != super_password:
         raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials"
        )

    user = session.exec(select(User).where(User.email == request.email)).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    user.is_admin = request.is_admin
    session.add(user)
    session.commit()
    return {"message": f"User {user.email} admin status set to {request.is_admin}"}

@router.post("/admin/users/super-list-admins", response_model=List[UserRead])
def list_admins_super(
    request: SuperPasswordRequest,
    session: Session = Depends(get_session)
):
    super_password = os.getenv("superUserPassword")
    if not super_password or request.password != super_password:
         raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials"
        )

    admins = session.exec(select(User).where(User.is_admin == True)).all()
    return [_user_read(u) for u in admins]


@router.post("/admin/users/{user_id}/lieux/{lieu_id}")
def assign_lieu_to_user(user_id: int, lieu_id: int, current_admin: User = Depends(get_current_admin), session: Session = Depends(get_session)):
    user = session.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    lieu = session.get(Lieu, lieu_id)
    if not lieu:
        raise HTTPException(status_code=404, detail="Lieu not found")

    link = session.exec(select(UserLieuLink).where(
        UserLieuLink.user_id == user_id,
        UserLieuLink.lieu_id == lieu_id
    )).first()

    if link:
        return {"message": "Lieu already assigned to user"}

    new_link = UserLieuLink(user_id=user_id, lieu_id=lieu_id)
    session.add(new_link)
    session.commit()
    return {"message": f"Lieu {lieu.nom} assigned to User {user.email}"}

@router.delete("/admin/users/{user_id}/lieux/{lieu_id}")
def remove_lieu_from_user(user_id: int, lieu_id: int, current_admin: User = Depends(get_current_admin), session: Session = Depends(get_session)):
    link = session.exec(select(UserLieuLink).where(
        UserLieuLink.user_id == user_id,
        UserLieuLink.lieu_id == lieu_id
    )).first()

    if not link:
        raise HTTPException(status_code=404, detail="Lieu not assigned to this user")

    session.delete(link)
    session.commit()
    return {"message": "Lieu removed from user"}


# --- Adhésions Yapla (appelé par scripts/inscriptions_mail.py) ---

class AdhesionIn(BaseModel):
    email: str
    prenom: str
    nom: str
    telephone: Optional[str] = None
    type_adhesion: Optional[str] = None   # "2 - Standard", "standard"…
    adhesion_fin: Optional[datetime] = None
    password: str                          # mot de passe temporaire, utilisé seulement à la création


class AdhesionResult(BaseModel):
    status: str  # "created" | "recredited"
    email: str
    credits: int
    type_adhesion: Optional[str] = None


@router.post("/integrations/adhesion", response_model=AdhesionResult)
def register_adhesion(
    body: AdhesionIn,
    x_adhesion_key: Optional[str] = Header(default=None),
    session: Session = Depends(get_session),
):
    """Nouvelle adhésion : crée le compte, ou, s'il existe déjà (réadhésion), remet ses crédits
    au niveau de son type d'adhésion sans toucher à son mot de passe.
    Protégé par la clé partagée ADHESION_API_KEY (en-tête X-Adhesion-Key)."""
    expected = os.getenv("ADHESION_API_KEY")
    if not expected or not x_adhesion_key or not hmac.compare_digest(x_adhesion_key, expected):
        raise HTTPException(status_code=401, detail="Clé d'adhésion invalide")
    if not body.nom.strip() or not body.prenom.strip():
        raise HTTPException(status_code=422, detail="Nom et prénom obligatoires")

    email = body.email.strip().lower()
    type_adhesion = parse_type_adhesion(body.type_adhesion) or "standard"
    user = session.exec(select(User).where(User.email == email)).first()

    if user:
        status_ = "recredited"
        user.credits = credits_for(type_adhesion)
        user.credits_reset_date = datetime.utcnow()
        user.type_adhesion = type_adhesion
        if body.telephone:
            user.telephone = body.telephone
        # Comptes anciens sans identité : on complète depuis le mail (sans écraser un nom déjà saisi)
        if not (user.prenom or "").strip():
            user.prenom = body.prenom.strip()
        if not (user.nom or "").strip():
            user.nom = body.nom.strip()
    else:
        status_ = "created"
        user = User(
            nom=body.nom.strip(), prenom=body.prenom.strip(), email=email,
            password_hash=get_password_hash(body.password),
            telephone=body.telephone, type_adhesion=type_adhesion,
            password_temporaire=True, credits=credits_for(type_adhesion),
            credits_reset_date=datetime.utcnow(),
        )
    user.adhesion_fin = body.adhesion_fin
    session.add(user)
    session.commit()
    session.refresh(user)
    return AdhesionResult(status=status_, email=user.email, credits=user.credits, type_adhesion=user.type_adhesion)


# --- Admin : liste des membres et crédits ---

class CreditsUpdate(BaseModel):
    operation: str            # "ajouter" | "retirer" | "reset"
    montant: Optional[int] = None  # requis pour ajouter/retirer ; pour reset : défaut 60


@router.get("/admin/users", response_model=List[UserRead])
def list_users_admin(
    q: Optional[str] = None,
    session: Session = Depends(get_session),
    admin: User = Depends(get_current_admin),
):
    """Liste des membres (filtre optionnel sur nom, prénom ou email)."""
    users = session.exec(select(User).order_by(User.nom, User.prenom)).all()
    if q:
        needle = q.strip().lower()
        users = [u for u in users if needle in f"{u.prenom} {u.nom} {u.email}".lower()]
    return [_user_read(u) for u in users]


class SuperSearchRequest(BaseModel):
    password: str
    q: Optional[str] = None


class SuperCreditsRequest(BaseModel):
    password: str
    email: str
    operation: str                 # "ajouter" | "retirer" | "reset"
    montant: Optional[int] = None


# Défini dans auth.py (partagé avec les endpoints super-* des objets, sans import circulaire)
_check_super_password = check_super_password


def _apply_credits(user: User, operation: str, montant: Optional[int]) -> None:
    op = operation.lower()
    if op in ("ajouter", "retirer"):
        if montant is None or montant <= 0:
            raise HTTPException(status_code=400, detail="montant (> 0) requis")
        user.credits = user.credits + montant if op == "ajouter" else max(0, user.credits - montant)
    elif op == "reset":
        valeur = CREDITS_INITIAUX if montant is None else montant
        if valeur < 0:
            raise HTTPException(status_code=400, detail="montant invalide")
        user.credits = valeur
        user.credits_reset_date = datetime.utcnow()
    else:
        raise HTTPException(status_code=400, detail="operation doit être ajouter, retirer ou reset")


@router.post("/admin/users/super-search", response_model=List[UserRead])
def search_users_super(request: SuperSearchRequest, session: Session = Depends(get_session)):
    """Recherche de membres (nom, prénom ou e-mail), protégée par le mot de passe super-utilisateur."""
    _check_super_password(request.password)
    users = session.exec(select(User).order_by(User.nom, User.prenom)).all()
    if request.q:
        needle = request.q.strip().lower()
        users = [u for u in users if needle in f"{u.prenom} {u.nom} {u.email}".lower()]
    return [_user_read(u) for u in users]


@router.post("/admin/users/super-credits", response_model=UserRead)
def update_credits_super(request: SuperCreditsRequest, session: Session = Depends(get_session)):
    """Ajoute, retire ou remet à 60 les crédits d'un membre (identifié par e-mail), sans token admin."""
    _check_super_password(request.password)
    user = session.exec(select(User).where(User.email == request.email)).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    _apply_credits(user, request.operation, request.montant)
    session.add(user)
    session.commit()
    session.refresh(user)
    return _user_read(user)


class SuperUpdateRequest(BaseModel):
    password: str
    email: str                              # identifie le membre à modifier
    # Champs optionnels : seuls ceux envoyés (non null) sont modifiés
    nouvel_email: Optional[str] = None
    prenom: Optional[str] = None
    nom: Optional[str] = None
    telephone: Optional[str] = None
    type_adhesion: Optional[str] = None     # "1 - Solidaire", "standard", "soutien"...
    adhesion_fin: Optional[datetime] = None
    credits: Optional[int] = None           # valeur absolue (>= 0)


@router.post("/admin/users/super-update", response_model=UserRead)
def update_user_super(request: SuperUpdateRequest, response: Response, session: Session = Depends(get_session)):
    """Met à jour la fiche d'un membre (identifié par e-mail), sans token admin ; la crée s'il n'existe pas.
    Pensé pour être appelé en boucle sur un tableau de membres : seuls les champs fournis changent.
    Création (réponse 201) : prenom et nom obligatoires, mot de passe temporaire "prénomJJMM"
    (minuscules, sans accent ni tiret, date du jour), type par défaut standard et crédits associés."""
    _check_super_password(request.password)
    email = request.email.strip().lower()
    user = session.exec(select(User).where(User.email == email)).first()
    if not user:
        if "@" not in email:
            raise HTTPException(status_code=400, detail="email invalide")
        if not (request.prenom or "").strip() or not (request.nom or "").strip():
            raise HTTPException(status_code=404, detail="User not found (prenom et nom requis pour le créer)")
        type_ = parse_type_adhesion(request.type_adhesion) if request.type_adhesion else "standard"
        if not type_:
            raise HTTPException(status_code=400, detail="type_adhesion inconnu (1 - Solidaire, 2 - Standard, 3 - Bienfaiteur, 4 - Soutien)")
        now = datetime.utcnow()
        user = User(
            nom=request.nom.strip(), prenom=request.prenom.strip(), email=email,
            password_hash=get_password_hash(generate_temp_password(request.prenom, now)),
            password_temporaire=True, type_adhesion=type_, credits=credits_for(type_),
            credits_reset_date=now,
        )
        session.add(user)
        session.flush()
        response.status_code = 201

    if request.nouvel_email is not None:
        nouveau = request.nouvel_email.strip().lower()
        if not nouveau or "@" not in nouveau:
            raise HTTPException(status_code=400, detail="nouvel_email invalide")
        if nouveau != user.email and session.exec(select(User).where(User.email == nouveau)).first():
            raise HTTPException(status_code=409, detail="Cet e-mail est déjà utilisé")
        user.email = nouveau
    for champ in ("prenom", "nom"):
        valeur = getattr(request, champ)
        if valeur is not None:
            if not valeur.strip():
                raise HTTPException(status_code=400, detail=f"{champ} ne peut pas être vide")
            setattr(user, champ, valeur.strip())
    if request.telephone is not None:
        user.telephone = request.telephone.strip() or None
    if request.type_adhesion is not None:
        type_ = parse_type_adhesion(request.type_adhesion)
        if not type_:
            raise HTTPException(status_code=400, detail="type_adhesion inconnu (1 - Solidaire, 2 - Standard, 3 - Bienfaiteur, 4 - Soutien)")
        user.type_adhesion = type_
    if request.adhesion_fin is not None:
        user.adhesion_fin = request.adhesion_fin
    if request.credits is not None:
        if request.credits < 0:
            raise HTTPException(status_code=400, detail="credits doit être >= 0")
        user.credits = request.credits
    session.add(user)
    session.commit()
    session.refresh(user)
    return _user_read(user)


class SuperDeleteRequest(BaseModel):
    password: str
    email: str
    force: bool = False   # supprime même s'il a une réservation en cours


@router.post("/admin/users/super-delete")
def delete_user_super(request: SuperDeleteRequest, session: Session = Depends(get_session)):
    """Supprime un membre (identifié par e-mail), protégé par le mot de passe super-utilisateur.
    Ses favoris, historique, lieux, notifications et inscriptions sont supprimés ; ses réservations
    terminées/annulées sont conservées sans nom. Refusé (409) s'il a une réservation en cours, sauf force=true."""
    _check_super_password(request.password)
    user = session.exec(select(User).where(User.email == request.email.strip().lower())).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    reservations = session.exec(select(Reservation).where(Reservation.user_id == user.id)).all()
    en_cours = [r for r in reservations if r.status not in ("terminee", "annulee")]
    if en_cours and not request.force:
        raise HTTPException(status_code=409, detail=f"{len(en_cours)} réservation(s) en cours (force=true pour supprimer quand même)")
    for r in reservations:
        r.user_id = None
        session.add(r)
    for model in (UserObjetFavorisLink, UserObjetHistoriqueLink, UserLieuLink, Notification, EvenementInscription):
        for row in session.exec(select(model).where(model.user_id == user.id)).all():
            session.delete(row)
    session.delete(user)
    session.commit()
    return {"status": "deleted", "email": request.email.strip().lower()}


@router.post("/admin/users/{user_id}/credits", response_model=UserRead)
def update_user_credits(
    user_id: int,
    body: CreditsUpdate,
    session: Session = Depends(get_session),
    admin: User = Depends(get_current_admin),
):
    """Ajoute, retire ou remet à zéro (60 par défaut) les crédits d'un membre."""
    user = session.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    op = body.operation.lower()
    if op in ("ajouter", "retirer"):
        if body.montant is None or body.montant <= 0:
            raise HTTPException(status_code=400, detail="montant (> 0) requis")
        user.credits = user.credits + body.montant if op == "ajouter" else max(0, user.credits - body.montant)
    elif op == "reset":
        valeur = CREDITS_INITIAUX if body.montant is None else body.montant
        if valeur < 0:
            raise HTTPException(status_code=400, detail="montant invalide")
        user.credits = valeur
        user.credits_reset_date = datetime.utcnow()
    else:
        raise HTTPException(status_code=400, detail="operation doit être ajouter, retirer ou reset")
    session.add(user)
    session.commit()
    session.refresh(user)
    return _user_read(user)
