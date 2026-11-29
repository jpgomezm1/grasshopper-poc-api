"""La autorización del acudiente solo la firma el acudiente.

Hallazgo del 28-11: POST /me/consents aceptaba `parental: true` del propio
estudiante, y un menor de 16 se saltaba a su acudiente.
"""
from __future__ import annotations

import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.models import User


def _hace_anios(n: int) -> date:
    hoy = date.today()
    return hoy.replace(year=hoy.year - n, day=min(hoy.day, 28))


@pytest.fixture()
def app_with_db(monkeypatch):
    sqlite_url = "sqlite:///:memory:"
    engine = create_engine(
        sqlite_url, connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setenv("DATABASE_URL", sqlite_url)
    monkeypatch.setenv("BITRIX_WEBHOOK_URL", "")
    from app.db import database as dbmod

    monkeypatch.setattr(dbmod, "engine", engine)
    monkeypatch.setattr(dbmod, "SessionLocal", TestingSessionLocal)

    def _override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    from app.db.models import Base

    Base.metadata.create_all(bind=engine)
    from app.main import app

    app.dependency_overrides[dbmod.get_db] = _override_get_db
    from app.core.rate_limiter import limiter as gh_limiter

    gh_limiter.reset()
    yield app, TestingSessionLocal
    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def _user(SessionLocal, email, role, **campos):
    from app.api.v1.auth import get_password_hash
    from app.db.models import OnboardingStatus

    db = SessionLocal()
    try:
        u = User(
            email=email,
            hashed_password=get_password_hash("testpass123"),
            name=campos.pop("name", "U"),
            role=role,
            onboarding_status=OnboardingStatus.NOT_STARTED,
            **campos,
        )
        db.add(u)
        db.commit()
        return str(u.id)
    finally:
        db.close()


def _login(client, email):
    r = client.post("/api/v1/auth/login", json={"email": email, "password": "testpass123"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_el_estudiante_no_se_marca_solo_la_autorizacion_del_acudiente(app_with_db):
    """Hallazgo de SB-02: POST /me/consents aceptaba `parental: true` del propio estudiante."""
    from app.db.models import User, UserRole

    app, SL = app_with_db
    uid = _user(SL, "nino@x.dev", UserRole.STUDENT, birthdate=_hace_anios(14))
    with TestClient(app) as c:
        h = _login(c, "nino@x.dev")
        r = c.post("/api/v1/me/consents", json={"parental": True}, headers=h)
        assert r.status_code == 403
    db = SL()
    try:
        assert db.get(User, uuid.UUID(uid)).consent_parental_at is None
    finally:
        db.close()
