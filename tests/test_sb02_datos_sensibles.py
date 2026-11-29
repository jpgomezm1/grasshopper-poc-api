"""SB-02 · autorización expresa para datos sensibles (ficha clínica, bienestar).

Sebastián (23-11): *"Consentimiento expreso para datos sensibles… es lo primero
que pregunta un rector o un comité de datos."* Ley 1581 art. 6 y Decreto 1377:
explícita, separada de la general, facultativa; para un menor, la da su
representante.

Lo que protegen estos tests, en orden de importancia:

 1. **Sin autorización, la ficha no se llena ni sale hacia la IA.** El candado
    está en el router clínico y corre ANTES de `clinical_analysis_service`, que
    no se toca (regla del backend/CLAUDE.md).
 2. **Un menor de 16 no se la puede dar a sí mismo**; la del acudiente sí vale.
 3. Que quede la prueba: fecha, versión del texto y quién la dio.
 4. Que retirarla sea un clic y que el resto del producto siga igual.

SQLite + TestClient, mismo patrón que `test_s5_11_admin_consentimiento.py`.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.data.sensitive_data_consent import SENSITIVE_CONSENT_VERSION
from app.db.models import User
from app.services import consent_service as cs


def _hace_anios(n: int) -> date:
    hoy = date.today()
    return hoy.replace(year=hoy.year - n, day=min(hoy.day, 28))


# ---------------------------------------------------------------------------
# El candado, sin base
# ---------------------------------------------------------------------------


def _u(**kw) -> User:
    u = User()
    u.birthdate = kw.get("nacimiento")
    u.consent_sensitive_data_at = kw.get("at")
    u.consent_sensitive_data_by = kw.get("by")
    u.consent_sensitive_data_version = kw.get("version")
    u.consent_sensitive_data_declined_at = None
    return u


def test_sin_autorizacion_no_hay_ficha():
    assert cs.has_sensitive_data_consent(_u(nacimiento=_hace_anios(20))) == (
        False,
        "no_sensitive_data_consent",
    )


def test_un_adulto_la_da_por_si_mismo():
    ok, _ = cs.has_sensitive_data_consent(
        _u(nacimiento=_hace_anios(20), at=datetime.utcnow(), by="titular")
    )
    assert ok is True


def test_un_menor_de_16_no_se_la_da_a_si_mismo():
    ok, motivo = cs.has_sensitive_data_consent(
        _u(nacimiento=_hace_anios(14), at=datetime.utcnow(), by="titular")
    )
    assert ok is False and motivo == "needs_representative"


def test_la_del_acudiente_si_vale_para_el_menor():
    ok, _ = cs.has_sensitive_data_consent(
        _u(nacimiento=_hace_anios(14), at=datetime.utcnow(), by="representante")
    )
    assert ok is True


def test_aceptar_una_version_vieja_sigue_valiendo_pero_se_avisa():
    estado = cs.sensitive_consent_state(
        _u(nacimiento=_hace_anios(20), at=datetime.utcnow(), by="titular", version="v0")
    )
    assert estado["granted"] is True
    assert estado["needs_re_acceptance"] is True


def test_el_texto_dice_que_es_facultativo_quien_lo_ve_y_que_va_a_la_ia():
    from app.data.sensitive_data_consent import as_payload

    texto = " ".join(as_payload()["points"]).lower()
    assert "voluntario" in texto
    assert "quién los ve" in texto
    assert "inteligencia artificial" in texto
    assert "retirarlo" in texto


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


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


@pytest.fixture()
def buzon(monkeypatch):
    from app.services import email_service
    from app.services.email_service import EmailSendResult

    enviados = []

    class _Proveedor:
        def send_html(self, *, to, subject, html, text=None):
            enviados.append({"to": to, "subject": subject, "html": html})
            return EmailSendResult(provider="falso", delivered=True, message_id="m-1")

    monkeypatch.setattr(email_service, "get_backend", lambda: _Proveedor())
    return enviados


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


def _auditoria(SessionLocal, uid):
    from app.db.models import ConsentAuditLog

    db = SessionLocal()
    try:
        return [
            (r.event, r.granted_by, r.policy_version)
            for r in db.query(ConsentAuditLog)
            .filter(ConsentAuditLog.user_id == uuid.UUID(uid))
            .order_by(ConsentAuditLog.created_at.asc())
            .all()
        ]
    finally:
        db.close()


def test_adulto_autoriza_y_queda_la_prueba(app_with_db):
    from app.db.models import UserRole

    app, SL = app_with_db
    uid = _user(SL, "ana@x.dev", UserRole.STUDENT, birthdate=_hace_anios(19))
    with TestClient(app) as c:
        h = _login(c, "ana@x.dev")
        r = c.get("/api/v1/me/consents/sensitive", headers=h)
        assert r.status_code == 200
        assert r.json()["state"]["granted"] is False
        assert r.json()["text"]["version"] == SENSITIVE_CONSENT_VERSION

        r = c.post("/api/v1/me/consents/sensitive", json={"acepta": True}, headers=h)
        assert r.status_code == 200, r.text
        st = r.json()["state"]
        assert st["granted"] is True and st["granted_by"] == "titular"
        assert st["version_accepted"] == SENSITIVE_CONSENT_VERSION

        # También aparece en el estado general que pinta Preferencias.
        assert c.get("/api/v1/me/consents", headers=h).json()["sensitive_data"]["granted"]

        r = c.post("/api/v1/me/consents/sensitive", json={"acepta": False}, headers=h)
        assert r.json()["state"]["granted"] is False
    assert _auditoria(SL, uid) == [
        ("sensitive_data.granted", "titular", SENSITIVE_CONSENT_VERSION),
        ("sensitive_data.revoked", "titular", SENSITIVE_CONSENT_VERSION),
    ]


def test_decir_que_no_sin_haber_dicho_que_si_queda_como_rechazo(app_with_db):
    from app.db.models import UserRole

    app, SL = app_with_db
    uid = _user(SL, "bea@x.dev", UserRole.STUDENT, birthdate=_hace_anios(19))
    with TestClient(app) as c:
        h = _login(c, "bea@x.dev")
        r = c.post("/api/v1/me/consents/sensitive", json={"acepta": False}, headers=h)
        assert r.json()["state"]["declined_at"] is not None
    assert [e for e, _, _ in _auditoria(SL, uid)] == ["sensitive_data.declined"]


def test_sin_un_si_o_un_no_explicito_no_se_registra_nada(app_with_db):
    from app.db.models import UserRole

    app, SL = app_with_db
    _user(SL, "cami@x.dev", UserRole.STUDENT, birthdate=_hace_anios(19))
    with TestClient(app) as c:
        h = _login(c, "cami@x.dev")
        assert c.post("/api/v1/me/consents/sensitive", json={}, headers=h).status_code == 422


def test_un_menor_de_16_no_puede_autorizar_pero_si_retirar(app_with_db):
    from app.db.models import UserRole

    app, SL = app_with_db
    _user(
        SL, "teo@x.dev", UserRole.STUDENT, birthdate=_hace_anios(14),
        consent_parental_at=datetime.utcnow(),
        consent_sensitive_data_at=datetime.utcnow(),
        consent_sensitive_data_by="representante",
    )
    with TestClient(app) as c:
        h = _login(c, "teo@x.dev")
        r = c.post("/api/v1/me/consents/sensitive", json={"acepta": True}, headers=h)
        assert r.status_code == 409
        assert "acudiente" in r.json()["detail"]
        r = c.post("/api/v1/me/consents/sensitive", json={"acepta": False}, headers=h)
        assert r.status_code == 200 and r.json()["state"]["granted"] is False
        assert r.json()["state"]["needs_representative"] is True


def test_sin_autorizacion_la_ficha_no_se_llena(app_with_db):
    from app.db.models import UserRole

    app, SL = app_with_db
    _user(SL, "psico@x.dev", UserRole.SUPER_ADMIN)
    sid = _user(SL, "dani@x.dev", UserRole.STUDENT, birthdate=_hace_anios(18))
    nota = {"section": "family", "content": "Vive con la abuela."}
    with TestClient(app) as c:
        hp = _login(c, "psico@x.dev")
        r = c.get(f"/api/v1/gh/students/{sid}/dossier", headers=hp)
        assert r.status_code == 200
        assert r.json()["sensitive_consent"]["granted"] is False

        r = c.post(f"/api/v1/gh/students/{sid}/dossier/notes", json=nota, headers=hp)
        assert r.status_code == 409
        assert "no ha autorizado" in r.json()["detail"]

        hs = _login(c, "dani@x.dev")
        c.post("/api/v1/me/consents/sensitive", json={"acepta": True}, headers=hs)
        r = c.post(f"/api/v1/gh/students/{sid}/dossier/notes", json=nota, headers=hp)
        assert r.status_code == 201, r.text


def test_sin_autorizacion_nada_sale_hacia_la_ia(app_with_db, monkeypatch):
    """El análisis clínico es el único sitio que manda la ficha a Anthropic.

    Se mockea la FRONTERA (el cliente del SDK que usa el servicio): si el
    candado no estuviera, el test vería la llamada. No se toca el servicio.
    """
    from app.db.models import UserRole
    from app.services import clinical_analysis_service

    llamadas = []

    def _cliente_espia():
        llamadas.append(1)
        raise AssertionError("se intentó llamar al modelo")

    monkeypatch.setattr(clinical_analysis_service, "get_client", _cliente_espia)
    app, SL = app_with_db
    _user(SL, "psico2@x.dev", UserRole.SUPER_ADMIN)
    sid = _user(SL, "eli@x.dev", UserRole.STUDENT, birthdate=_hace_anios(18))
    with TestClient(app) as c:
        hp = _login(c, "psico2@x.dev")
        r = c.post(f"/api/v1/gh/students/{sid}/clinical-analysis", headers=hp)
        assert r.status_code == 409
        r = c.post(f"/api/v1/gh/students/{sid}/clinical-pdf", json={}, headers=hp)
        assert r.status_code in (409, 503)  # 503 si el deploy no tiene GTK
    assert llamadas == []


def test_el_acudiente_autoriza_en_una_casilla_aparte(app_with_db, buzon):
    from app.db.models import UserRole

    app, SL = app_with_db
    uid = _user(
        SL, "lia@x.dev", UserRole.STUDENT, name="Lía", birthdate=_hace_anios(14),
        parental_consent_parent_email="mama@x.dev",
        parental_consent_token="tok-1",
        parental_consent_token_expires=datetime.utcnow() + timedelta(hours=5),
    )
    with TestClient(app) as c:
        r = c.get("/api/v1/parental-consent/tok-1")
        assert r.json()["sensitive_consent"]["version"] == SENSITIVE_CONSENT_VERSION
        assert r.json()["sensitive_already_granted"] is False
        # Firmar el uso de la plataforma SIN la casilla no otorga datos sensibles.
        r = c.post("/api/v1/parental-consent/tok-1/sign")
        assert r.status_code == 200 and r.json()["sensitive_granted"] is False

        # El estudiante reenvía el enlace sólo para la autorización que falta.
        h = _login(c, "lia@x.dev")
        st = c.get("/api/v1/me/consents/sensitive", headers=h).json()["state"]
        assert st["needs_representative"] is True
        r = c.post("/api/v1/me/parental-consent/request", json={}, headers=h)
        assert r.status_code == 200, r.text
        assert "datos sensibles" in buzon[-1]["html"]

    db = SL()
    tok = db.query(User).filter(User.id == uuid.UUID(uid)).first().parental_consent_token
    db.close()
    with TestClient(app) as c:
        r = c.post(f"/api/v1/parental-consent/{tok}/sign", json={"acepta_datos_sensibles": True})
        assert r.status_code == 200 and r.json()["sensitive_granted"] is True
    eventos = [(e, by) for e, by, _ in _auditoria(SL, uid)]
    # El parental se firmó UNA vez; la de datos sensibles la dio el representante.
    assert eventos == [
        ("parental.granted", None),
        ("sensitive_data.granted", "representante"),
    ]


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
