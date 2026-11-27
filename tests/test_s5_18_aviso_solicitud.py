"""S5-18 · Sprint 5 (2026-11-27) · avisarle al equipo cuando alguien pide consultor.

Sandra (26-11): "¿cómo mentoring se va a dar cuenta de eso?". La solicitud solo
quedaba en el panel. Protege que:
 1. Al pedirla, salga un correo a `AVISO_SOLICITUDES_EMAIL` con lo necesario
    para escribirle, y una notificación en la campana de cada comercial.
 2. Volver a tocar el botón con una solicitud pendiente NO mande otro correo.
 3. Sin la variable, el correo vaya a los comerciales activos (misma regla que
    los avisos de prospectos).
Se monta la app real con su base en memoria; se simula solo el envío del correo.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db.models import Notification, UserRole
from app.services import email_service
from tests.test_gh_team_roles import _login, _make_school, _make_user, app_with_db  # noqa: F401


@pytest.fixture
def correos(monkeypatch):
    enviados = []

    def enviar(*, to, subject, html_body, text_body=None):
        enviados.append({"to": to, "subject": subject, "texto": text_body})
        return email_service.EmailSendResult(provider="stub", delivered=True)

    monkeypatch.setattr(email_service, "send_email", enviar)
    return enviados


def _armar(SessionLocal):
    escuela = _make_school(SessionLocal)
    _make_user(SessionLocal, email="ana@colegio.co", role=UserRole.STUDENT, school_id=escuela)
    _make_user(SessionLocal, email="comercial@mentoring.co", role=UserRole.GH_COMMERCIAL)


def _pedir(client, token, mensaje="Quiero revisar mis resultados"):
    r = client.post(
        "/api/v1/students/me/request-gh-contact",
        json={"message": mensaje},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200, r.text


def test_avisa_por_correo_y_en_la_campana_una_sola_vez(app_with_db, correos, monkeypatch):
    app, SessionLocal = app_with_db
    monkeypatch.setattr(get_settings(), "aviso_solicitudes_email", "jp@equipo.co")
    _armar(SessionLocal)
    with TestClient(app) as c:
        token = _login(c, "ana@colegio.co")
        _pedir(c, token)
        _pedir(c, token, "Otra vez")  # ya pendiente: no se avisa de nuevo

    assert [e["to"] for e in correos] == ["jp@equipo.co"]
    assert correos[0]["subject"].startswith("Pide un consultor:")
    assert "ana@colegio.co" in correos[0]["texto"]
    assert "Quiero revisar mis resultados" in correos[0]["texto"]
    assert "/gh/contact-requests" in correos[0]["texto"]

    s = SessionLocal()
    avisos = s.query(Notification).filter(Notification.type == "solicitud.consultor").all()
    assert len(avisos) == 1
    assert avisos[0].data["navigate_to"] == "/gh/contact-requests"
    s.close()


def test_sin_la_variable_va_a_los_comerciales(app_with_db, correos, monkeypatch):
    app, SessionLocal = app_with_db
    monkeypatch.setattr(get_settings(), "aviso_solicitudes_email", "")
    _armar(SessionLocal)
    with TestClient(app) as c:
        _pedir(c, _login(c, "ana@colegio.co"))
    assert [e["to"] for e in correos] == ["comercial@mentoring.co"]
