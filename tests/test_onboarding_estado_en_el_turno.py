"""2026-11-27 · el estado del onboarding lo marca el turno del chat, no solo el botón.

Antes solo `POST /me/complete-onboarding` (el botón "Terminar" del chat) lo
marcaba como terminado. Quien llegaba al cierre y cerraba la pestaña quedaba
"sin empezar" aunque hubiera respondido todo, y el inicio le seguía pidiendo
"Termina de contarme quién eres". Y mientras conversaba, los paneles del
colegio lo contaban como "sin empezar".

Se monta la app real con su base en memoria; se simula solo la conversación
(`responder`, que llama al modelo) porque lo que se prueba es el endpoint.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.services import onboarding_conversacional as conv
from tests.test_bot_gratuito_b4 import app_db  # noqa: F401
from tests.test_planes_d1 import _usuario

pytestmark = pytest.mark.planes_reales

ONCE = {"life_stage": "high_school", "grade": "11", "birthdate": 2009}


def _turno(app, monkeypatch, email, actualizados, listo):
    monkeypatch.setattr(conv, "responder", lambda *a, **k: ("ok", actualizados, listo))
    with TestClient(app) as c:
        r = c.post("/api/v1/auth/login", json={"email": email, "password": "testpass123"})
        h = {"Authorization": f"Bearer {r.json()['access_token']}"}
        t = c.post("/api/v1/onboarding-chat/turno", json={"mensaje": "hola"}, headers=h)
        assert t.status_code == 200, t.text
        return c.get("/api/v1/auth/me", headers=h).json()["onboarding_status"]


def _nuevo(Sesion, email):
    s = Sesion()
    _usuario(s, email)
    s.commit()
    s.close()


def test_al_llegar_al_cierre_queda_terminado_sin_tocar_el_boton(app_db, monkeypatch):
    app, Sesion = app_db
    _nuevo(Sesion, "cierre@ob.dev")
    assert _turno(app, monkeypatch, "cierre@ob.dev", ONCE, listo=True) == "completed"


def test_mientras_conversa_queda_en_curso(app_db, monkeypatch):
    app, Sesion = app_db
    _nuevo(Sesion, "curso@ob.dev")
    assert _turno(app, monkeypatch, "curso@ob.dev", {"grade": "11"}, listo=False) == "in_progress"


def test_un_turno_sin_nada_guardado_no_cambia_el_estado(app_db, monkeypatch):
    app, Sesion = app_db
    _nuevo(Sesion, "nada@ob.dev")
    assert _turno(app, monkeypatch, "nada@ob.dev", {}, listo=False) == "not_started"
