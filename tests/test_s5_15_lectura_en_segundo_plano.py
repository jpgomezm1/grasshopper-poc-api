"""S5-15 · Sprint 5 (2026-11-27) · la lectura de cada test, sin el corte de Heroku.

Sandra (26-11) terminó el iStrong y no vio "ningún resumen de su personalidad".
En producción su lectura SÍ se generó, pero 33 s después de guardar el test; las
lecturas tardan 27–33 s y Heroku corta a los 30. Su pantalla recibió el corte.

Ahora la consulta no genera dentro de la petición: responde `generando` y deja la
generación en segundo plano (y el envío del test ya la lanza). Protege:
 1. La consulta responde `generando` al instante y, al terminar, la lectura queda.
 2. Si el modelo falla, la siguiente consulta NO lo vuelve a llamar (sería un
    bucle de llamadas pagas: la pantalla consulta cada pocos segundos).
 3. Enviar el test lanza la lectura si su plan la incluye, y no si no.

Se monta la app real con su base en memoria; la tarea en segundo plano usa esa
misma base (`SessionLocal` redirigido) y se simula solo la llamada al modelo.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.api.v1 import vocational_tests as ruta
from app.db import database
from app.services import test_interpretation_service as tis
from tests.test_bot_gratuito_b4 import app_db  # noqa: F401
from tests.test_planes_d1 import _plan, _usuario
from app.data.vocational_tests import get_test_by_id


def _completas(test_id: str) -> dict:
    """Todas las respuestas del test · el envío ya no acepta un test a medias."""
    return {q["id"]: 3 for q in get_test_by_id(test_id)["questions"]}

pytestmark = pytest.mark.planes_reales

LECTURA = {"headline": "Te mueven las ideas y la gente", "summary": "Resumen de prueba."}


@pytest.fixture
def entorno(app_db, monkeypatch):
    app, Sesion = app_db
    monkeypatch.setattr(database, "SessionLocal", Sesion)
    tis._EN_CURSO.clear()
    tis._FALLO.clear()
    llamadas = []

    def modelo(prompt, **kw):
        llamadas.append(kw.get("feature"))
        if modelo.falla:
            raise RuntimeError("el modelo no respondió")
        return json.dumps(LECTURA), {"model": "x"}

    modelo.falla = False
    monkeypatch.setattr(tis, "call_claude_with_meta", modelo)
    return app, Sesion, modelo, llamadas


def _estudiante(Sesion, email, plan="pago", con_resultado=True):
    from app.db.models import VocationalTestResult

    s = Sesion()
    u = _usuario(s, email)
    u.onboarding_answers = {"life_stage": "high_school", "grade": "11"}
    s.commit()
    if plan:
        _plan(s, u, plan, datetime.utcnow() - timedelta(days=1))
    if con_resultado:
        s.add(VocationalTestResult(user_id=u.id, test_id="istrong", scores={"R": 80, "E": 60}, answers={}))
    s.commit()
    s.close()


def _cliente(app, email):
    c = TestClient(app)
    r = c.post("/api/v1/auth/login", json={"email": email, "password": "testpass123"})
    c.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
    return c


def test_responde_generando_y_al_terminar_la_lectura_queda(entorno):
    app, Sesion, _, llamadas = entorno
    _estudiante(Sesion, "lec@s515.dev")
    with _cliente(app, "lec@s515.dev") as c:
        # 2026-11-29 · abrir la página no la genera: el GET dice que falta…
        assert c.get("/api/v1/vocational-tests/istrong/interpretation").json() == {
            "available": False, "interpretation": None, "falta": True,
        }
        assert llamadas == []
        # …y el botón "Preparar mi lectura" (POST) la encola.
        primera = c.post("/api/v1/vocational-tests/istrong/interpretation").json()
        assert primera == {"available": False, "interpretation": None, "generando": True}
        # TestClient corre la tarea en segundo plano al cerrar la respuesta.
        segunda = c.get("/api/v1/vocational-tests/istrong/interpretation").json()
    assert segunda["available"] is True
    assert segunda["interpretation"]["summary"] == "Resumen de prueba."
    assert llamadas == ["test_interpretation"]  # una sola llamada al modelo


def test_si_el_modelo_falla_no_se_reintenta_en_cada_consulta(entorno):
    app, Sesion, modelo, llamadas = entorno
    modelo.falla = True
    _estudiante(Sesion, "falla@s515.dev")
    with _cliente(app, "falla@s515.dev") as c:
        assert c.post("/api/v1/vocational-tests/istrong/interpretation").json()["generando"] is True
        for _ in range(3):
            r = c.get("/api/v1/vocational-tests/istrong/interpretation").json()
            assert r == {"available": False, "interpretation": None, "falta": True}
    assert len(llamadas) == 1


def test_enviar_el_test_lanza_la_lectura_si_su_plan_la_incluye(entorno, monkeypatch):
    app, Sesion, _, llamadas = entorno
    monkeypatch.setattr(ruta, "_disclaimer_accepted", lambda u, t: True)
    _estudiante(Sesion, "envio@s515.dev", con_resultado=False)
    with _cliente(app, "envio@s515.dev") as c:
        r = c.post("/api/v1/vocational-tests/istrong/submit", json={"answers": _completas("istrong")})
        assert r.status_code == 200, r.text
    # Guardada SIN haberla pedido: la lanzó el envío (se mira la base, no la
    # consulta, que también podría generarla).
    from app.db.models import VocationalTestResult
    s = Sesion()
    res = s.query(VocationalTestResult).filter(VocationalTestResult.test_id == "istrong").one()
    assert res.interpretation and res.interpretation["summary"] == "Resumen de prueba."
    s.close()
    assert llamadas == ["test_interpretation"]


def test_sin_lectura_en_su_plan_enviar_no_gasta_ia(entorno, monkeypatch):
    app, Sesion, _, llamadas = entorno
    monkeypatch.setattr(ruta, "_disclaimer_accepted", lambda u, t: True)
    # Gratis de 11°: iStrong es su test gratis, MBTI no · su lectura no está en su plan.
    _estudiante(Sesion, "gratis@s515.dev", plan=None, con_resultado=False)
    monkeypatch.setattr(
        ruta.permisos_service, "puede_test",
        lambda db, u, t: ruta.permisos_service.Acceso(True),
    )
    with _cliente(app, "gratis@s515.dev") as c:
        r = c.post("/api/v1/vocational-tests/mbti/submit", json={"answers": _completas("mbti")})
        assert r.status_code == 200, r.text
    assert llamadas == []
