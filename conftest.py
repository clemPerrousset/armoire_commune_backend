"""
Configuration partagée pour tous les tests pytest.
Un seul engine SQLite en mémoire, recréé à chaque test pour l'isolation.
"""
import pytest
from datetime import datetime
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine
from sqlalchemy.pool import StaticPool

from main import app
from database import get_session

# Engine partagé entre tous les fichiers de test
engine = create_engine(
    "sqlite://",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)

def get_test_session():
    with Session(engine) as session:
        yield session

# Override global appliqué une seule fois
app.dependency_overrides[get_session] = get_test_session


@pytest.fixture(autouse=True)
def _reset_dependency_overrides():
    """Garantit l'isolation : un test qui échoue en cours de route ne doit pas laisser
    un `get_current_admin` surchargé actif pour tous les tests suivants."""
    yield
    for dep in list(app.dependency_overrides):
        if dep is not get_session:
            app.dependency_overrides.pop(dep, None)


@pytest.fixture(autouse=True)
def _frozen_now(monkeypatch):
    """Les tests utilisent des dates fixes (2023-2030) : on fige "maintenant" (mercredi 1er janvier
    2020, 9h) pour que la clôture du mercredi 16h reste déterministe. Les tests de clôture le surchargent."""
    import booking
    monkeypatch.setattr(booking, "now_paris", lambda: datetime(2020, 1, 1, 9, 0))


@pytest.fixture(name="session", autouse=False)
def session_fixture():
    """Recrée les tables avant chaque test et les supprime après."""
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    SQLModel.metadata.drop_all(engine)


@pytest.fixture(name="client")
def client_fixture(session):
    return TestClient(app)
