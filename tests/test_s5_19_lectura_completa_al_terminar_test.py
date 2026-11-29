"""S5-19 · Sprint 5 (2026-11-27) · la lectura completa se prepara al guardar un test.

Medido en producción: "Ver mi lectura completa" son dos llamadas a la IA seguidas
(~65 s cruzando tests + ~21 s eligiendo programas) y la persona las esperaba
enteras. JP eligió prepararla apenas termina cada test (~US$0,11 por test).
Protege que:
 1. Con plan pago, guardar un test deja la lectura completa lista sin pedirla.
 2. Sin la lectura en su plan, guardar el test no gasta IA en ella.
 3. Si ya hay una en curso, no lanza otra encima.
"""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from app.api.v1 import recommendations as rec
from app.api.v1 import vocational_tests as ruta
from app.db import database
from tests.test_bot_gratuito_b4 import app_db  # noqa: F401
from tests.test_s5_15_lectura_en_segundo_plano import _cliente, _completas, _estudiante

pytestmark = pytest.mark.planes_reales


@pytest.fixture
def entorno(app_db, monkeypatch):
    app, Sesion = app_db
    monkeypatch.setattr(database, "SessionLocal", Sesion)
    monkeypatch.setattr(rec, "SessionLocal", Sesion)
    monkeypatch.setattr(ruta, "_disclaimer_accepted", lambda u, t: True)
    # La lectura de cada test no es de esta prueba (S5-15 la cubre).
    monkeypatch.setattr(ruta.test_interpretation_service, "generar_en_segundo_plano", lambda *a, **k: None)
    rec._GENERATING.clear()
    rec._FAILURES.clear()
    generadas = []

    def generar(db, user, limit=5, force_refresh=False):
        generadas.append(str(user.id))

    monkeypatch.setattr(rec, "generate_recommendations", generar)
    yield app, Sesion, generadas
    rec._GENERATING.clear()


def test_con_plan_pago_guardar_el_test_prepara_la_lectura_completa(entorno):
    app, Sesion, generadas = entorno
    _estudiante(Sesion, "pago@s519.dev", con_resultado=False)
    with _cliente(app, "pago@s519.dev") as c:
        assert c.post("/api/v1/vocational-tests/istrong/submit", json={"answers": _completas("istrong")}).status_code == 200
    assert len(generadas) == 1
    assert rec._GENERATING == {}  # el candado se suelta al terminar


def test_sin_la_lectura_en_su_plan_no_gasta_ia(entorno, monkeypatch):
    app, Sesion, generadas = entorno
    _estudiante(Sesion, "gratis@s519.dev", plan=None, con_resultado=False)
    with _cliente(app, "gratis@s519.dev") as c:
        # iStrong es su test gratis de 11°: puede hacerlo, pero la lectura completa no es suya.
        assert c.post("/api/v1/vocational-tests/istrong/submit", json={"answers": _completas("istrong")}).status_code == 200
    assert generadas == []


def test_si_ya_hay_una_en_curso_no_lanza_otra(entorno):
    app, Sesion, generadas = entorno
    _estudiante(Sesion, "doble@s519.dev", con_resultado=False)
    s = Sesion()
    from app.db.models import User
    uid = str(s.query(User).filter(User.email == "doble@s519.dev").one().id)
    s.close()
    rec._GENERATING[uid] = time.time()
    with _cliente(app, "doble@s519.dev") as c:
        assert c.post("/api/v1/vocational-tests/istrong/submit", json={"answers": _completas("istrong")}).status_code == 200
    assert generadas == []


def _carga_lista(Sesion, email):
    """Un PDF ya leído por el parser, listo para que el estudiante lo confirme."""
    from app.db.models import ExternalTestUpload, User
    s = Sesion()
    u = s.query(User).filter(User.email == email).one()
    carga = ExternalTestUpload(
        user_id=u.id, test_type="riasec", file_path="s519/r.pdf",
        content_type="application/pdf", parsing_status="done",
        parsed_data={"payload": {"holland_code": "ECR"}},
    )
    s.add(carga)
    s.commit()
    cid = str(carga.id)
    s.close()
    return cid


def test_confirmar_un_test_externo_tambien_prepara_la_lectura(entorno):
    """Un test subido en PDF es un test nuevo para la lectura: mismo trato que
    uno hecho en la plataforma, para que no espere ~90 s al abrir su perfil."""
    app, Sesion, generadas = entorno
    _estudiante(Sesion, "pdf@s519.dev", con_resultado=False)
    cid = _carga_lista(Sesion, "pdf@s519.dev")
    with _cliente(app, "pdf@s519.dev") as c:
        r = c.post(f"/api/v1/external-test-uploads/{cid}/confirm", json={})
        assert r.status_code == 200, r.text
    assert len(generadas) == 1


def test_confirmar_un_test_externo_sin_plan_no_gasta_ia(entorno):
    app, Sesion, generadas = entorno
    _estudiante(Sesion, "pdfgratis@s519.dev", plan=None, con_resultado=False)
    cid = _carga_lista(Sesion, "pdfgratis@s519.dev")
    with _cliente(app, "pdfgratis@s519.dev") as c:
        r = c.post(f"/api/v1/external-test-uploads/{cid}/confirm", json={})
        # Que la confirmación SÍ pase: si no, la prueba no probaría nada.
        assert r.status_code == 200, r.text
    assert generadas == []
