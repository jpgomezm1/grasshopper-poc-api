"""S5-09 · Sprint 5 (2026-11-27) · los correos de la plataforma no llegaban.

Dos causas, las dos verificadas:
 1. El remitente por defecto era `hola@grasshopper.co`, un dominio que no está
    verificado en Resend. Producción tenía `RESEND_FROM_EMAIL` con un dominio
    verificado, pero el código solo leía `EMAIL_FROM`. Resend rechazaba todo:
    "The grasshopper.co domain is not verified" (logs del 27-11).
 2. `/auth/forgot-password` ni siquiera intentaba mandar el correo ("simulates
    sending"). Sandra lo pidió tres veces.

Se reemplaza el backend de correo (la frontera), no las funciones probadas.
"""
from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.services import email_service
from app.services.email_service import EmailSendResult


class _BackendFalso:
    name = "falso"

    def __init__(self):
        self.enviados = []

    def send_html(self, *, to, subject, html, text=None):
        self.enviados.append({"to": to, "subject": subject, "html": html, "text": text})
        return EmailSendResult(provider="falso", delivered=True)


@pytest.fixture
def backend(monkeypatch):
    b = _BackendFalso()
    monkeypatch.setattr(email_service, "_backend", b)
    yield b
    email_service.reset_backend_for_tests()


def _pedir_recuperacion(usuario):
    from app.api.v1 import auth

    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = usuario
    req = MagicMock()
    req.headers.get.return_value = None
    cuerpo = SimpleNamespace(email=(usuario.email if usuario else "nadie@x.com"), method="email")
    return auth.forgot_password(cuerpo, req, db)


# --- 2 · la recuperación sí manda el correo ---------------------------------


def test_recuperar_contrasena_manda_el_correo_con_el_enlace(backend):
    u = SimpleNamespace(id=uuid.uuid4(), email="sandra@ejemplo.com", name="Sandra Mariscal", phone=None,
                        password_reset_token=None, password_reset_expires=None)
    _pedir_recuperacion(u)
    assert len(backend.enviados) == 1
    correo = backend.enviados[0]
    assert correo["to"] == "sandra@ejemplo.com"
    assert f"/reset-password/{u.password_reset_token}" in correo["html"]
    assert f"/reset-password/{u.password_reset_token}" in correo["text"]
    assert "Hola, Sandra." in correo["html"]


def test_correo_que_no_existe_no_manda_nada_y_responde_igual(backend):
    r = _pedir_recuperacion(None)
    assert backend.enviados == []
    assert "Si el correo está registrado" in r.message


def test_si_el_proveedor_falla_la_respuesta_no_cambia(monkeypatch):
    class _Roto:
        name = "roto"

        def send_html(self, **kw):
            raise RuntimeError("caído")

    monkeypatch.setattr(email_service, "_backend", _Roto())
    u = SimpleNamespace(id=uuid.uuid4(), email="a@b.com", name=None, phone=None,
                        password_reset_token=None, password_reset_expires=None)
    try:
        r = _pedir_recuperacion(u)
    finally:
        email_service.reset_backend_for_tests()
    assert "Si el correo está registrado" in r.message


# --- 1 · el remitente ------------------------------------------------------


def test_remitente_usa_email_from_primero():
    s = SimpleNamespace(email_from="Mentoring <a@verificado.com>", resend_from_email="X <x@y.com>")
    assert email_service.remitente(s) == "Mentoring <a@verificado.com>"


def test_remitente_cae_a_resend_from_email():
    # Producción tenía solo esta variable y el código no la leía.
    s = SimpleNamespace(email_from="", resend_from_email="GrassHopper <notifications@updates.stayirrelevant.com>")
    assert "updates.stayirrelevant.com" in email_service.remitente(s)


def test_sin_configuracion_el_remitente_es_el_verificado_nunca_grasshopper_co():
    s = SimpleNamespace(email_from="", resend_from_email="")
    r = email_service.remitente(s)
    assert r == email_service.REMITENTE_VERIFICADO
    assert "grasshopper.co" not in r


def test_el_default_de_config_ya_no_es_el_dominio_sin_verificar():
    from app.config import Settings

    assert "grasshopper.co" not in (Settings.model_fields["email_from"].default or "")
