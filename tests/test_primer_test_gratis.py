"""2026-11-27 · el plan gratis incluye el primer test de su grado, con su lectura.

Propuesta para abrir la conversación con Verónica
(`RECORRIDO_USUARIO_NUEVO_2026-11-27.md`): el gratis vive el producto de verdad
antes del muro de pago. La regla vive en `TESTS_GRATIS_POR_TRAMO`.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.api.v1 import llave_plan
from app.data import permisos as matriz
from app.services import permisos_service as svc
from app.services.permisos_service import Acceso, Permisos


def _p(plan, tramo, gratis):
    p = Permisos(plan=plan, origen="x", tramo=tramo, tests_gratis=(gratis,) if gratis else ())
    p.funciones["lectura_tests"] = Acceso(plan != "gratis", None if plan != "gratis" else "plan", "pago")
    return p


@pytest.mark.parametrize("tramo", list(matriz.TESTS_GRATIS_POR_TRAMO))
def test_cada_test_gratis_es_de_su_grado(tramo):
    # Si alguien mueve la malla y el test gratis deja de ser de ese grado, se cae aquí.
    gratis = matriz.TESTS_GRATIS_POR_TRAMO[tramo]
    assert gratis == matriz.TESTS_POR_TRAMO[tramo][: len(gratis)]


def test_la_lectura_de_su_test_gratis_se_abre(monkeypatch):
    monkeypatch.setattr(svc, "permisos", lambda db, u: _p("gratis", "grado_11", "istrong"))
    assert svc.puede_lectura(None, None, "istrong").permitido
    otra = svc.puede_lectura(None, None, "mbti")
    assert not otra.permitido and otra.motivo == "plan"
    assert not svc.puede_lectura(None, None, None).permitido


def test_la_ruta_de_la_lectura_usa_el_test_del_path(monkeypatch):
    monkeypatch.setattr(svc, "permisos", lambda db, u: _p("gratis", "grado_11", "istrong"))
    llave_plan.requiere_lectura_nueva(test_id="istrong", db=None, current_user=SimpleNamespace())
    with pytest.raises(Exception) as e:
        llave_plan.requiere_lectura_nueva(test_id="mbti", db=None, current_user=SimpleNamespace())
    assert getattr(e.value, "status_code", None) == 402


def test_el_pago_no_tiene_test_gratis(monkeypatch):
    monkeypatch.setattr(svc, "permisos", lambda db, u: _p("pago", "grado_11", None))
    assert svc.puede_lectura(None, None, "mbti").permitido


@pytest.mark.parametrize("tramo", list(matriz.TESTS_POR_TRAMO))
def test_el_primer_test_de_cada_grado_es_corto(tramo):
    # 2026-12-15 · "un test corto": si alguien vuelve a poner uno de 60 preguntas de
    # primero, se cae aquí.
    from app.data.vocational_tests import get_test_by_id

    primero = get_test_by_id(matriz.TESTS_POR_TRAMO[tramo][0])
    assert len(primero["questions"]) < 10
    assert primero["estimatedMinutes"] <= 5


@pytest.mark.parametrize("tramo, antes", [
    ("grado_9", "vark"), ("grado_10", "bigfive"), ("grado_11", "istrong"),
    ("grado_12", "recheck"), ("profesional", "mbti"),
])
def test_lo_que_ya_era_gratis_lo_sigue_siendo(tramo, antes):
    assert antes in matriz.TESTS_GRATIS_POR_TRAMO[tramo]
