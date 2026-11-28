"""S5-27 · el ranking es un dato y la mezcla la arma el código, no la IA.

Verónica (26-11): por área, 1-2 de ranking alto y el resto "normales", más hasta
3 campamentos. JP y Agustín: el ranking no puede quedar a criterio de la IA.
Protege que:

  1. El cruce con THE 2027 / ARWU 2025 sea exacto o por sede, NUNCA por parecido.
     Casos reales del 2026-11-28: la coincidencia aproximada unía Edinburgh
     College con la University of Edinburgh (29) y "Oxford International" con
     Oxford (1).
  2. Lo que vive a nombre de una universidad (Kaplan, INTO, academias de
     inglés) no herede su ranking, ni una sede que es otra universidad.
  3. La mezcla meta 1-2 de ranking alto aunque tengan menos afinidad, deje las
     experiencias al final y respete los topes.
  4. La lista que ve la IA tenga cupo para el ranking alto y las experiencias.
  5. El prompt reciba el ranking, y "sin ranking" cuando no hay.
  6. Se le pidan a la IA siempre CANDIDATOS_IA, y se corte DESPUÉS de mezclar.
"""
from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from app.services import rankings as rk


# ---------------------------------------------------------------------------
# 1-2 · El cruce, con los archivos reales de data/rankings/
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def indices():
    from scripts.cargar_rankings import cargar_indices
    return cargar_indices()


def _ranking(nombre, pais, indices):
    from scripts.cargar_rankings import ranking_de_ficha
    return ranking_de_ficha(nombre, pais, indices)


def test_coincidencia_exacta(indices):
    r = _ranking("The University of Edinburgh", "UK", indices)
    assert r["fuentes"]["the"]["posicion"] == "29"
    assert r["fuentes"]["the"]["coincidencia"] == "exacta"
    assert rk.nivel(r) == rk.TOP_100


def test_una_sede_hereda_el_ranking_de_su_universidad(indices):
    r = _ranking("Arizona State University - Tempe", "USA", indices)
    assert r is not None
    assert r["fuentes"]["the"]["coincidencia"] == "sede"


@pytest.mark.parametrize(
    "nombre, pais",
    [
        ("Edinburgh College - Granton", "UK"),            # no es la University of Edinburgh
        ("Oxford International", "UK"),                   # academia de inglés
        ("British Columbia Institute of Technology - Burnaby (BCIT)", "Canada"),
        ("University of Liverpool - Kaplan", "UK"),        # pathway a nombre de la universidad
        ("The University of Utah - English Language Institute", "USA"),
        ("Texas A&M University - Corpus Christi", "USA"),  # otra universidad
        ("Colorado State University - Pueblo", "USA"),
        ("The University of Alabama - Birmingham", "USA"),
        ("York University - School of Continuing Studies", "Canada"),
    ],
)
def test_no_hereda_ranking_lo_que_no_es_la_universidad(nombre, pais, indices):
    assert _ranking(nombre, pais, indices) is None


def test_mismo_nombre_en_otro_pais_no_cruza(indices):
    assert _ranking("University of Edinburgh", "Australia", indices) is None


def test_equivalencia_revisada_a_mano(indices):
    assert _ranking("Swinburne University", "Australia", indices) is not None


def test_nivel_y_resumen():
    r = {"fuentes": {"the": {"posicion": "29"}, "arwu": {"posicion": "101-150"}}}
    assert rk.mejor_posicion(r) == 29
    assert rk.nivel(r) == rk.TOP_100
    assert rk.resumen(r) == "THE 2027: 29 · ARWU 2025: 101-150"
    assert rk.nivel({"fuentes": {"arwu": {"posicion": "151-200"}}}) == rk.TOP_200
    assert rk.nivel({"fuentes": {"the": {"posicion": "1201-1500"}}}) == rk.RANKEADA
    assert rk.nivel(None) is None and rk.resumen(None) is None


def test_calcular_es_por_ficha(indices):
    from scripts.cargar_rankings import calcular
    filas = [
        NS(id="a", name="University of Glasgow", country="UK"),
        NS(id="b", name="Kiwi English Academy", country="New Zealand"),
    ]
    out = calcular(filas, indices)
    assert out["a"] is not None and out["b"] is None


# ---------------------------------------------------------------------------
# 3 · La mezcla
# ---------------------------------------------------------------------------


def _rec(pid, score, tipo="pregrado", nivel=None):
    from app.schemas.consolidated_profile import RecommendedProgram
    return RecommendedProgram(
        program_id=pid, program_name=f"Programa {pid}",
        why_match="Encaja con tus intereses y con lo que te gusta hacer en el colegio.",
        match_score=score, budget_fit="unknown", tipo=tipo, ranking_nivel=nivel,
    )


def test_la_mezcla_mete_el_ranking_alto_aunque_tenga_menos_afinidad():
    from app.services.recommendation_service import ESTUDIOS_MAX, armar_mezcla
    normales = [_rec(f"n{i}", 95 - i) for i in range(10)]
    top = _rec("top", 60, nivel=rk.TOP_100)            # la de menor afinidad
    fuera = armar_mezcla(normales + [top])
    ids = [r.program_id for r in fuera]
    assert "top" in ids
    assert len(fuera) == ESTUDIOS_MAX
    # Entra, pero no salta al primer puesto: va por afinidad.
    assert ids[-1] == "top"


def test_no_mas_de_dos_de_ranking_alto_forzadas():
    from app.services.recommendation_service import armar_mezcla
    normales = [_rec(f"n{i}", 95 - i) for i in range(8)]
    tops = [_rec(f"t{i}", 50 - i, nivel=rk.TOP_200) for i in range(4)]
    ids = [r.program_id for r in armar_mezcla(normales + tops)]
    assert sum(1 for i in ids if i.startswith("t")) == 2


def test_un_top_500_no_cuenta_como_ranking_alto():
    from app.services.recommendation_service import armar_mezcla
    normales = [_rec(f"n{i}", 95 - i) for i in range(10)]
    t500 = _rec("t500", 40, nivel=rk.TOP_500)
    assert "t500" not in [r.program_id for r in armar_mezcla(normales + [t500])]


def test_experiencias_al_final_y_hasta_tres():
    from app.services.recommendation_service import armar_mezcla
    estudios = [_rec(f"e{i}", 70 - i) for i in range(3)]
    camps = [_rec(f"c{i}", 99 - i, tipo="campamento") for i in range(5)]
    ids = [r.program_id for r in armar_mezcla(estudios + camps)]
    assert ids == ["e0", "e1", "e2", "c0", "c1", "c2"]


def test_sin_ranking_alto_disponible_no_se_inventa():
    from app.services.recommendation_service import armar_mezcla
    recs = [_rec(f"n{i}", 90 - i) for i in range(4)]
    assert [r.program_id for r in armar_mezcla(recs)] == ["n0", "n1", "n2", "n3"]


# ---------------------------------------------------------------------------
# 4 · Cupos en la lista que ve la IA
# ---------------------------------------------------------------------------


def test_la_ia_ve_las_de_ranking_alto_y_las_experiencias_aunque_puntuen_poco():
    from app.services.recommendation_service import (
        CUPO_EXPERIENCIAS, CUPO_RANKING_ALTO, _recortar_con_cupos,
    )
    top = {"fuentes": {"the": {"posicion": "50"}}}
    filtrados = (
        [(9.0 - i * 0.01, {"id": f"n{i}"}, "match") for i in range(40)]
        + [(0.1, {"id": f"t{i}", "ranking": top}, "match") for i in range(8)]
        + [(0.1, {"id": f"c{i}", "tipo": "campamento"}, "match") for i in range(6)]
    )
    ids = [t[1]["id"] for t in _recortar_con_cupos(filtrados, 25)]
    assert len(ids) == 25
    assert sum(1 for i in ids if i.startswith("t")) == CUPO_RANKING_ALTO
    assert sum(1 for i in ids if i.startswith("c")) == CUPO_EXPERIENCIAS


# ---------------------------------------------------------------------------
# 5-6 · Prompt y cantidad
# ---------------------------------------------------------------------------


def test_el_prompt_recibe_el_ranking_o_sin_ranking():
    from app.services.recommendation_service import _format_catalog_block
    bloque = _format_catalog_block([
        {"program_id": "x1", "program_name": "Edinburgh",
         "ranking": {"fuentes": {"the": {"posicion": "29"}}}},
        {"program_id": "x2", "program_name": "Kiwi English"},
    ])
    assert "ranking=THE 2027: 29" in bloque
    assert "ranking=sin ranking" in bloque


def test_se_corta_despues_de_mezclar(monkeypatch):
    """Quien pide 3 ve las 3 primeras de la mezcla completa."""
    from app.services import recommendation_service as rs
    recs = [_rec(f"n{i}", 95 - i) for i in range(8)] + [_rec("top", 10, nivel=rk.TOP_100)]
    mezcla = rs.armar_mezcla(recs)
    assert [r.program_id for r in mezcla[:3]] == ["n0", "n1", "n2"]
    assert "top" in [r.program_id for r in mezcla]


# Fixture y ayudas del pipeline completo · mismas que usa el test del cache.
from tests.test_stale_recommendation_cache import (  # noqa: E402
    _seed_program, _setup, db_session,  # noqa: F401
)


def test_la_ia_recibe_candidatos_ia_aunque_la_pantalla_pida_3(db_session, monkeypatch):
    """Lo que se genera se guarda y lo leen todas las pantallas: generar con el
    `limit` de quien llegó primero (la tarjeta de inicio pide 3) dejaba la
    lectura completa con 3 opciones."""
    from app.services import recommendation_service as rs
    viejo = _seed_program(db_session, active=False, program_id="P-OLD", slug="p-old")
    nuevo = _seed_program(db_session, program_id="P-NEW", slug="p-new")
    rs_, user, _ = _setup(db_session, monkeypatch, [str(viejo.id)], fresh_program_uuid=nuevo.id)

    visto = {}
    original = rs_._call_claude_for_recommendations

    def espia(prompt, user_id, **kw):
        visto["prompt"], visto["kw"] = prompt, kw
        return original(prompt, user_id, **kw)

    monkeypatch.setattr(rs_, "_call_claude_for_recommendations", espia)
    rs_.generate_recommendations(db_session, user, limit=3)

    assert f"TOP {rs.CANDIDATOS_IA} programas" in visto["prompt"]
    assert visto["kw"]["max_tokens"] == rs.MAX_TOKENS_RECOMENDACION
