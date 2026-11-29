"""S5-11 · Sprint 5 (2026-11-28) · el equipo ve y reenvía los consentimientos pendientes.

Con Sandra (menor de 16) el correo al acudiente no llegó y la única salida fue
aprobarla a mano en la base de datos. El estudiante ya puede reenviar él mismo;
faltaba que el equipo de Mentoring (super_admin) viera desde su panel quién
sigue bloqueado y pudiera reenviar el enlace.

  - GET  /api/v1/admin/parental-consent/pending
  - POST /api/v1/admin/parental-consent/{student_id}/resend

Se mockea la FRONTERA del correo (el backend de envío que devuelve
`email_service.get_backend()`), no `request_consent`: así el test recorre el
camino real del token y del correo.

SQLite + TestClient, mismo patrón que `test_programs_list_nullable_b042.py`.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


@pytest.fixture()
def app_with_db(monkeypatch):
    sqlite_url = "sqlite:///:memory:"
    engine = create_engine(
        sqlite_url,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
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


@pytest.fixture()
def buzon(monkeypatch):
    """Proveedor de correo falso: guarda lo que se habría enviado."""
    from app.services import email_service
    from app.services.email_service import EmailSendResult

    enviados = []

    class _Proveedor:
        def send_html(self, *, to, subject, html, text=None):
            enviados.append({"to": to, "subject": subject, "html": html})
            return EmailSendResult(provider="falso", delivered=True, message_id="m-1")

    monkeypatch.setattr(email_service, "get_backend", lambda: _Proveedor())
    return enviados


def _hace_anios(n: int) -> date:
    hoy = date.today()
    return hoy.replace(year=hoy.year - n, day=min(hoy.day, 28))


def _user(SessionLocal, email, role, **campos):
    from app.db.models import User, OnboardingStatus
    from app.api.v1.auth import get_password_hash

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


def _login(client, email, password="testpass123"):
    r = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _sembrar(SessionLocal):
    from app.db.models import UserRole

    ahora = datetime.utcnow()
    ids = {}
    ids["admin"] = _user(SessionLocal, "admin@mentoring.dev", UserRole.SUPER_ADMIN)
    # Pendiente con enlace vigente.
    ids["vigente"] = _user(
        SessionLocal, "sandra@colegio.dev", UserRole.STUDENT, name="Sandra",
        birthdate=_hace_anios(14),
        parental_consent_parent_email="acudiente@correo.dev",
        parental_consent_token="tok-vigente",
        parental_consent_token_expires=ahora + timedelta(hours=10),
    )
    # Pendiente con enlace vencido.
    ids["vencido"] = _user(
        SessionLocal, "lucas@colegio.dev", UserRole.STUDENT, name="Lucas",
        birthdate=_hace_anios(15),
        parental_consent_parent_email="papa@correo.dev",
        parental_consent_token="tok-vencido",
        parental_consent_token_expires=ahora - timedelta(hours=5),
    )
    # NO deben salir: ya firmó / nunca pidió / es mayor / no es estudiante.
    _user(
        SessionLocal, "firmo@colegio.dev", UserRole.STUDENT, birthdate=_hace_anios(14),
        parental_consent_parent_email="x@correo.dev", consent_parental_at=ahora,
    )
    _user(SessionLocal, "nopidio@colegio.dev", UserRole.STUDENT, birthdate=_hace_anios(14))
    _user(
        SessionLocal, "mayor@colegio.dev", UserRole.STUDENT, birthdate=_hace_anios(17),
        parental_consent_parent_email="y@correo.dev",
    )
    return ids


def test_lista_solo_los_pendientes_con_lo_necesario(app_with_db):
    app, SessionLocal = app_with_db
    ids = _sembrar(SessionLocal)
    client = TestClient(app)

    r = client.get("/api/v1/admin/parental-consent/pending", headers=_login(client, "admin@mentoring.dev"))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["total"] == 2
    por_id = {i["student_id"]: i for i in data["items"]}
    assert set(por_id) == {ids["vigente"], ids["vencido"]}

    # El vencido va primero: lleva más tiempo bloqueado.
    assert data["items"][0]["student_id"] == ids["vencido"]
    assert por_id[ids["vencido"]]["expired"] is True
    v = por_id[ids["vigente"]]
    assert v["expired"] is False
    assert v["parent_email"] == "acudiente@correo.dev"
    assert v["team_resend_count"] == 0
    # Pedida = vence - 72 h.
    pedida = datetime.fromisoformat(v["requested_at"])
    vence = datetime.fromisoformat(v["expires_at"])
    assert vence - pedida == timedelta(hours=72)
    # Datos de menores: nada más que lo necesario para dar soporte.
    assert set(v) == {
        "student_id", "student_name", "student_email", "parent_email",
        "requested_at", "expires_at", "expired", "team_resend_count",
    }


def test_reenviar_manda_enlace_nuevo_al_acudiente_y_queda_en_auditoria(app_with_db, buzon):
    from app.db.models import AuditLog, User

    app, SessionLocal = app_with_db
    ids = _sembrar(SessionLocal)
    client = TestClient(app)
    h = _login(client, "admin@mentoring.dev")

    r = client.post(f"/api/v1/admin/parental-consent/{ids['vencido']}/resend", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["sent"] is True

    # Salió por el proveedor, al acudiente registrado, con un enlace nuevo.
    assert [m["to"] for m in buzon] == ["papa@correo.dev"]
    db = SessionLocal()
    try:
        s = db.query(User).filter(User.email == "lucas@colegio.dev").one()
        assert s.parental_consent_token != "tok-vencido"
        assert s.parental_consent_token in buzon[0]["html"]
        assert s.parental_consent_token_expires > datetime.utcnow()
        log = db.query(AuditLog).filter(AuditLog.action == "parental_consent.admin_resend").one()
        assert log.resource_id == ids["vencido"]
        # Sin correos en el audit log.
        assert "correo.dev" not in str(log.payload)
    finally:
        db.close()

    # El listado ya lo cuenta y lo muestra vigente.
    data = client.get("/api/v1/admin/parental-consent/pending", headers=h).json()
    item = next(i for i in data["items"] if i["student_id"] == ids["vencido"])
    assert item["team_resend_count"] == 1
    assert item["expired"] is False


def test_no_reenvia_si_ya_firmo_o_no_hay_acudiente(app_with_db, buzon):
    from app.db.models import UserRole

    app, SessionLocal = app_with_db
    _sembrar(SessionLocal)
    firmo = _user(
        SessionLocal, "firmo2@colegio.dev", UserRole.STUDENT, birthdate=_hace_anios(14),
        parental_consent_parent_email="z@correo.dev", consent_parental_at=datetime.utcnow(),
    )
    sin_acudiente = _user(SessionLocal, "sin@colegio.dev", UserRole.STUDENT, birthdate=_hace_anios(14))
    client = TestClient(app)
    h = _login(client, "admin@mentoring.dev")

    assert client.post(f"/api/v1/admin/parental-consent/{firmo}/resend", headers=h).status_code == 409
    assert client.post(f"/api/v1/admin/parental-consent/{sin_acudiente}/resend", headers=h).status_code == 400
    assert buzon == []


@pytest.mark.parametrize("rol", ["STUDENT", "GH_ADVISOR", "GH_COMMERCIAL", "SCHOOL_ADMIN"])
def test_solo_super_admin(app_with_db, buzon, rol):
    from app.db.models import UserRole

    app, SessionLocal = app_with_db
    ids = _sembrar(SessionLocal)
    _user(SessionLocal, "otro@mentoring.dev", getattr(UserRole, rol))
    client = TestClient(app)
    h = _login(client, "otro@mentoring.dev")

    assert client.get("/api/v1/admin/parental-consent/pending", headers=h).status_code == 403
    assert client.post(f"/api/v1/admin/parental-consent/{ids['vigente']}/resend", headers=h).status_code == 403
    assert buzon == []
