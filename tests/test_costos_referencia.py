"""SB-05 · presupuesto en pesos y costo total estimado (matrícula + vida + visa).

Sebastián (23-11): *"Presupuesto en pesos y costo total (matrícula + vida +
visa), no solo en USD. Una familia colombiana piensa en pesos y cuotas."*
"""
from __future__ import annotations

import uuid

import pytest

from app.data import costos_referencia as cr
from app.data.onboarding_hechos import get_hecho as hecho_onboarding
from app.data.perfilador_typeform import get_hecho as hecho_perfilador
from app.services.fact_extractor import normalizar_opcion, rango_de_presupuesto


# --- La tabla ---------------------------------------------------------------

def test_la_tabla_tiene_fecha_y_todas_sus_monedas_tienen_tasa():
    assert cr.ACTUALIZADO
    for iso, ref in cr.COSTOS_POR_PAIS.items():
        assert ref.moneda in cr.TASAS_REFERENCIA, iso
        assert ref.vida_anual > 0 and ref.visa > 0, iso


def test_los_paises_grandes_del_catalogo_estan_en_la_tabla():
    """Canadá, Australia, EE. UU. y Reino Unido son el 92% del catálogo real
    (consultado el 28-11-2026). Escritos como los guarda `programs`."""
    for pais in ("Canada", "Australia", "USA", "UK", "Spain", "Germany", "Ireland"):
        assert cr.costo_pais(pais) is not None, pais


def test_redondeo_no_aparenta_precision():
    assert cr.redondear_cop(45_237_811) == 45_200_000
    assert cr.a_cop(10_000, "USD") == 33_000_000
    assert cr.a_cop(100, "XYZ") is None


# --- Costo estimado ---------------------------------------------------------

def test_sin_matricula_da_vida_y_visa_pero_no_total():
    """Sumar sólo lo conocido daría una cifra que parece completa y no lo es."""
    est = cr.costo_estimado(pais="Canada", matricula=None, moneda="USD", duracion_meses=48)
    assert est["total"] is None
    assert est["vida"]["moneda"] == "CAD" and est["vida"]["cop"] > 0
    assert est["visa"]["detalle"]
    assert est["periodo"] == "anio"


def test_con_matricula_prorratea_al_anio_y_suma_en_dos_monedas():
    est = cr.costo_estimado(pais="Canada", matricula=120_000, moneda="USD", duracion_meses=48)
    assert est["matricula"]["monto"] == 30_000
    total_cop = est["total"]["cop"]
    suma = est["matricula"]["cop"] + est["vida"]["cop"] + est["visa"]["cop"]
    # Cada parte va redondeada, así que el total cuadra a ±1%.
    assert abs(total_cop - suma) <= suma * 0.01
    assert est["total"]["moneda"] == "USD"
    assert est["total"]["monto"] > 30_000


def test_un_curso_corto_no_se_multiplica_a_un_anio_de_vida():
    est = cr.costo_estimado(pais="Australia", matricula=5_000, moneda="AUD", duracion_meses=3)
    assert est["periodo"] == "programa" and est["meses"] == 3
    assert est["vida"]["monto"] == pytest.approx(29_710 / 4, rel=0.02)
    assert est["matricula"]["monto"] == 5_000


def test_sin_duracion_no_adivina_si_el_precio_es_del_anio_o_de_la_carrera():
    est = cr.costo_estimado(pais="USA", matricula=200_000, moneda="USD", duracion_meses=None)
    assert est["matricula"] is None and est["total"] is None
    assert est["vida"] is not None


def test_un_pais_sin_fuente_no_muestra_nada():
    assert cr.costo_estimado(pais="Italy", matricula=10_000, moneda="EUR", duracion_meses=12) is None
    assert cr.costo_estimado(pais="International", matricula=None, moneda="USD", duracion_meses=None) is None


def test_la_cifra_de_la_ciudad_le_gana_a_la_del_pais():
    est = cr.costo_estimado(
        pais="UK", matricula=None, moneda="GBP", duracion_meses=12, vida_ciudad_usd_anual=30_000
    )
    assert est["vida"]["moneda"] == "USD" and est["vida"]["monto"] == 30_000


# --- El contrato del catálogo ----------------------------------------------

def _programa(**kw):
    from app.db.models import Program

    base = dict(
        id=uuid.uuid4(), program_id="p1", name="Ingeniería", slug="ing", country="Canada",
        city="Toronto", institution="U", type="pregrado", currency="USD", active=True,
    )
    base.update(kw)
    return Program(**base)


def test_la_oferta_trae_pesos_y_costo_estimado():
    from app.api.v1.ofertas import _program_to_oferta

    o = _program_to_oferta(_programa(cost_total=40_000, duration_months=12))
    assert o["cost"]["cop"]["min"] == 132_000_000
    assert o["cost"]["cop"]["actualizado"] == cr.ACTUALIZADO
    assert o["costoEstimado"]["total"]["cop"] > o["cost"]["cop"]["min"]


def test_sin_precio_la_oferta_trae_vida_y_visa_sin_total():
    """Es el caso de hoy: 0 de 2.508 programas tienen `cost_total`."""
    from app.api.v1.ofertas import _program_to_oferta

    o = _program_to_oferta(_programa(cost_total=None, duration_months=None))
    assert o["cost"]["cop"] is None
    assert o["costoEstimado"]["total"] is None
    assert o["costoEstimado"]["vida"]["cop"] > 0


# --- El presupuesto que dice el estudiante ---------------------------------

@pytest.mark.parametrize(
    "texto,esperado",
    [
        ("80 millones de pesos", "15k_30k"),
        ("unos 20 mil dólares", "15k_30k"),
        ("entre 50 y 70 millones", "15k_30k"),
        ("2,5 millones", "under_5k"),
        ("COP 120.000.000", "over_30k"),
        ("15000 dolares", "5k_15k"),
        ("10k usd", "5k_15k"),
        ("tengo 1 millón de dólares", "over_30k"),
        # Sin moneda y por debajo del millón puede ser cualquier cosa.
        ("$5.000", None),
        ("5000", None),
        ("unos 12 meses", None),
    ],
)
def test_un_monto_se_ubica_en_su_rango(texto, esperado):
    assert rango_de_presupuesto(texto) == esperado


def test_millones_sin_moneda_son_pesos_y_no_dolares():
    """El error que esto evita: leer "40 millones" como 40 mil dólares o más."""
    assert rango_de_presupuesto("40 millones") == "5k_15k"


def test_las_dos_preguntas_de_presupuesto_aceptan_un_monto():
    for hecho in (hecho_onboarding("budget"), hecho_perfilador("inversion")):
        assert normalizar_opcion(hecho, "unos 80 millones de pesos") == "15k_30k"
        # Lo de siempre sigue igual.
        assert normalizar_opcion(hecho, "under_5k") == "under_5k"


def test_un_hecho_que_no_es_de_presupuesto_no_interpreta_montos():
    assert normalizar_opcion(hecho_onboarding("passport"), "80 millones") is None
