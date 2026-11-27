"""S5-11 · Sprint 5 (2026-11-27) · reenviar la autorización del acudiente.

A Sandra (menor de 16) la bloqueó la pantalla de consentimiento porque el
correo al acudiente no llegó (S5-09) y no había forma de reenviarlo: la
pantalla solo conoce el correo enmascarado (s***@…), así que para reenviar
había que adivinarlo. Hubo que aprobarla a mano en la base de datos.

Ahora `POST /me/parental-consent/request` sin correo reenvía al acudiente ya
registrado, con un enlace nuevo (el anterior deja de servir).
"""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from app.api.v1 import parental_consent as ruta
from app.db.models import UserRole
from app.services import parental_consent_service as pcs


@pytest.fixture
def enviados(monkeypatch):
    lista = []

    def falso_envio(*, to, subject, html_body, text_body=None):
        lista.append(to)
        return SimpleNamespace(provider="falso", delivered=True, message_id=None, reason=None)

    monkeypatch.setattr(pcs.email_service, "send_email", falso_envio)
    return lista


def _menor(**kw):
    base = dict(id="s1", name="Sandra", role=UserRole.STUDENT, consent_parental_at=None,
                parental_consent_token=None, parental_consent_token_expires=None,
                parental_consent_parent_email=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _pedir(usuario, correo=None):
    return ruta.request_consent(ruta.RequestConsentBody(parent_email=correo), MagicMock(), usuario, MagicMock())


def test_sin_correo_reenvia_al_acudiente_registrado(enviados):
    u = _menor(parental_consent_parent_email="sandra@gi.com.co", parental_consent_token="viejo")
    _pedir(u)
    assert enviados == ["sandra@gi.com.co"]
    # Enlace nuevo: el anterior deja de servir.
    assert u.parental_consent_token and u.parental_consent_token != "viejo"


def test_con_correo_nuevo_cambia_el_acudiente(enviados):
    u = _menor(parental_consent_parent_email="viejo@correo.com")
    _pedir(u, "Nuevo@Correo.com")
    assert enviados == ["nuevo@correo.com"]
    assert u.parental_consent_parent_email == "nuevo@correo.com"


def test_sin_correo_y_sin_acudiente_registrado_pide_el_correo(enviados):
    with pytest.raises(HTTPException) as e:
        _pedir(_menor())
    assert e.value.status_code == 400
    assert enviados == []


def test_si_ya_firmo_no_reenvia(enviados):
    u = _menor(parental_consent_parent_email="a@b.com", consent_parental_at=datetime.utcnow())
    with pytest.raises(HTTPException):
        _pedir(u)
    assert enviados == []
