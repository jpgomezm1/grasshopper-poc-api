"""Un test vocacional no se guarda a medias · auditoría UI/UX 2026-11-29.

Antes se podía terminar un test con una sola respuesta: el puntaje contaba las
faltantes como 0 y el resultado salía casi todo en ceros, con cara de lectura
real. Ver `_preguntas_sin_responder` en `app/api/v1/vocational_tests.py`.
"""
from __future__ import annotations

import pytest

from app.api.v1 import vocational_tests as ruta
from app.data.vocational_tests import VOCATIONAL_TESTS, get_test_by_id
from app.services import vocational_bank_selector
from tests.test_bot_gratuito_b4 import app_db  # noqa: F401
from tests.test_s5_15_lectura_en_segundo_plano import (  # noqa: F401
    _cliente,
    _completas,
    _estudiante,
    entorno,
)

pytestmark = pytest.mark.planes_reales


@pytest.fixture
def cliente(entorno, monkeypatch):
    app, Sesion, _, _ = entorno
    monkeypatch.setattr(ruta, "_disclaimer_accepted", lambda u, t: True)
    _estudiante(Sesion, "medias@voc.dev", con_resultado=False)
    with _cliente(app, "medias@voc.dev") as c:
        yield c, Sesion


def _guardados(Sesion):
    from app.db.models import VocationalTestResult

    s = Sesion()
    try:
        return s.query(VocationalTestResult).count()
    finally:
        s.close()


def test_con_una_sola_respuesta_responde_422_y_dice_cuantas_faltan(cliente):
    c, Sesion = cliente
    preguntas = get_test_by_id("istrong")["questions"]
    r = c.post(
        "/api/v1/vocational-tests/istrong/submit",
        json={"answers": {preguntas[0]["id"]: 4}},
    )
    assert r.status_code == 422
    assert r.json()["detail"] == (
        f"Te faltan {len(preguntas) - 1} preguntas por responder. "
        "Respóndelas todas para ver tu resultado."
    )
    assert _guardados(Sesion) == 0  # no se guardó el resultado a medias


def test_si_falta_una_lo_dice_en_singular(cliente):
    c, _ = cliente
    respuestas = _completas("istrong")
    respuestas.pop(next(iter(respuestas)))
    r = c.post("/api/v1/vocational-tests/istrong/submit", json={"answers": respuestas})
    assert r.status_code == 422
    assert r.json()["detail"] == "Te falta 1 pregunta por responder. Respóndela para ver tu resultado."


def test_una_respuesta_vacia_cuenta_como_sin_responder(cliente):
    c, _ = cliente
    respuestas = _completas("istrong")
    primera, segunda = list(respuestas)[:2]
    respuestas[primera] = None
    respuestas[segunda] = ""
    r = c.post("/api/v1/vocational-tests/istrong/submit", json={"answers": respuestas})
    assert r.status_code == 422
    assert "Te faltan 2 preguntas" in r.json()["detail"]


def test_completo_se_guarda(cliente):
    c, Sesion = cliente
    r = c.post("/api/v1/vocational-tests/istrong/submit", json={"answers": _completas("istrong")})
    assert r.status_code == 200, r.text
    assert _guardados(Sesion) == 1


def test_los_gates_van_antes_que_la_cuenta_de_faltantes(entorno):
    """Quien no aceptó el aviso legal recibe el 403 del aviso, no un 422: eso es
    lo que tiene que resolver primero (y el front ya sabe manejarlo)."""
    app, Sesion, _, _ = entorno
    _estudiante(Sesion, "aviso@voc.dev", con_resultado=False)
    with _cliente(app, "aviso@voc.dev") as c:
        r = c.post("/api/v1/vocational-tests/istrong/submit", json={"answers": {}})
    assert r.status_code == 403


@pytest.mark.parametrize("test", VOCATIONAL_TESTS, ids=lambda t: t["id"])
def test_cuenta_contra_el_banco_que_le_toca_al_estudiante(test, monkeypatch):
    """Con TODAS las preguntas del banco del estudiante (juvenil o adulto) no
    falta nada, y con ninguna faltan todas · para cada test del catálogo."""
    for variante in ("junior", "adulto"):
        monkeypatch.setattr(vocational_bank_selector, "variante_para", lambda u, v=variante: v)
        banco = vocational_bank_selector.test_para_usuario(test["id"], object())
        ids = [q["id"] for q in banco["questions"]]
        completas = {i: 3 for i in ids}
        assert ruta._preguntas_sin_responder(test["id"], object(), completas) == []
        assert len(ruta._preguntas_sin_responder(test["id"], object(), {})) == len(ids)


def test_una_pregunta_opcional_no_se_exige(monkeypatch):
    banco = {"id": "x", "questions": [{"id": "a"}, {"id": "b", "optional": True}]}
    monkeypatch.setattr(vocational_bank_selector, "test_para_usuario", lambda t, u: banco)
    assert ruta._preguntas_sin_responder("x", object(), {"a": 2}) == []
