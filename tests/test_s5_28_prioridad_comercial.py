"""S5-28 · la prioridad 1 / 2 / 3 que pone la agencia ordena la recomendación.

Verónica (26-11): *"que los uno sean los primeros que salgan"* y, del otro lado,
*"me está sacando Roehampton University, que yo casi ni trabajo con ellos"*.
Protege que:

  1. La traducción 1-10 ↔ nivel sea una sola y por rangos.
  2. Sin priorizar sea neutro: ni lo mejor ni lo peor.
  3. La prioridad 3 quede DEBAJO de lo no priorizado, en el puntaje, en el
     catálogo y en la mezcla (antes un 2 de 10 sumaba y subía).
  4. La mezcla ordene por prioridad dentro de cada grupo y después por afinidad.
  5. Una prioridad cambiada se vea en la recomendación guardada sin regenerar.
  6. El panel reciba el nivel calculado (`prioridad`), no tenga que repetir rangos.
"""
from __future__ import annotations

import pytest

from app.services import prioridad_comercial as pc


@pytest.mark.parametrize(
    "valor, esperado",
    [(10, 1), (8, 1), (7, 2), (6, 2), (4, 2), (3, 3), (2, 3), (1, 3),
     (None, None), (0, None), (11, None), (999, None), (True, None)],
)
def test_nivel_por_rangos(valor, esperado):
    assert pc.nivel(valor) == esperado


def test_lo_que_escribe_el_panel_cae_en_su_nivel():
    for n, valor in pc.VALOR_POR_NIVEL.items():
        assert pc.nivel(valor) == n


def test_orden_sin_priorizar_va_con_la_2():
    assert pc.orden(1) < pc.orden(2) == pc.orden(None) < pc.orden(3)


def test_el_puntaje_baja_la_prioridad_3():
    assert pc.ajuste_de_puntaje(10) == pytest.approx(0.9)
    assert pc.ajuste_de_puntaje(None) == 0
    assert pc.ajuste_de_puntaje(pc.VALOR_POR_NIVEL[3]) < 0
    assert pc.ajuste_de_puntaje(999) == 0


def test_en_el_catalogo_la_3_queda_debajo_de_lo_no_priorizado():
    from tests.test_a8_nivel_y_prioridad import _ids, _oferta, _profile, _user
    from app.services.recommendation_service import filter_catalog
    catalogo = [_oferta("ROEHAMPTON", "pregrado", priority=2), _oferta("SIN", "pregrado")]
    assert _ids(filter_catalog(_user(), _profile(), catalog=catalogo)) == ["SIN", "ROEHAMPTON"]


def _rec(pid, score, prioridad=None, tipo="pregrado"):
    from app.schemas.consolidated_profile import RecommendedProgram
    return RecommendedProgram(
        program_id=pid, program_name=f"Programa {pid}",
        why_match="Encaja con tus intereses y con lo que te gusta hacer en el colegio.",
        match_score=score, budget_fit="unknown", prioridad=prioridad, tipo=tipo,
    )


def test_la_mezcla_ordena_por_prioridad_y_despues_por_afinidad():
    from app.services.recommendation_service import armar_mezcla
    recs = [
        _rec("roehampton", 95, prioridad=3),
        _rec("normal_a", 90),
        _rec("promovida", 70, prioridad=1),
        _rec("normal_b", 85, prioridad=2),
        _rec("camp_promovido", 99, prioridad=1, tipo="campamento"),
        _rec("camp", 98, tipo="campamento"),
    ]
    ids = [r.program_id for r in armar_mezcla(recs)]
    assert ids == ["promovida", "normal_a", "normal_b", "roehampton", "camp_promovido", "camp"]


# ---------------------------------------------------------------------------
# Con base de datos
# ---------------------------------------------------------------------------

from tests.test_stale_recommendation_cache import _seed_program, db_session  # noqa: E402,F401


def test_la_prioridad_se_lee_al_servir_sin_regenerar(db_session):
    from app.services.recommendation_service import completar_y_ordenar_por_tipo
    a = _seed_program(db_session, program_id="P-A", slug="p-a")
    b = _seed_program(db_session, program_id="P-B", slug="p-b")
    recs = [_rec(str(a.id), 90), _rec(str(b.id), 80)]
    assert [r.program_id for r in completar_y_ordenar_por_tipo(db_session, recs)][0] == str(a.id)

    # La agencia promueve B desde el panel: la recomendación guardada se reordena.
    b.priority = pc.VALOR_POR_NIVEL[pc.PRIORIDAD_1]
    db_session.commit()
    recs = [_rec(str(a.id), 90), _rec(str(b.id), 80)]
    fuera = completar_y_ordenar_por_tipo(db_session, recs)
    assert fuera[0].program_id == str(b.id)
    assert fuera[0].prioridad == 1


def test_el_panel_recibe_el_nivel_calculado(db_session):
    from app.schemas.program import ProgramResponse
    p = _seed_program(db_session, program_id="P-C", slug="p-c")
    p.priority = 2
    db_session.commit()
    datos = ProgramResponse.model_validate(p).model_dump()
    assert datos["priority"] == 2 and datos["prioridad"] == 3
