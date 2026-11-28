"""S5-26 · a un estudiante de 12° no se le recomiendan campamentos.

Verónica (26-11 [01:01:58]): el campamento le interesa al estudiante "hasta
once, o sea un año antes de graduarse"; en 12°, "solo las opciones de
universidades". Protege que:

  1. El filtro del catálogo los saque ANTES del prompt (y que el fallback, que
     relaja presupuesto e idioma, no los vuelva a meter).
  2. Las recomendaciones guardadas cuando estaba en 11° tampoco se los muestren.
  3. Los cursos de idiomas sí sigan (prepararse el inglés es parte del camino).
  4. En 11°, o sin grado conocido, no se descarte nada.
  5. El grado se lea del onboarding de verdad, no de un dato inventado.
"""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.services.tipo_de_programa import (
    CAMPAMENTO, IDIOMAS, PREGRADO, VACACIONES, no_es_para_su_grado,
)

DOCE = {"life_stage": "high_school", "grade": "12"}
ONCE = {"life_stage": "high_school", "grade": "11"}


def _user(respuestas):
    from app.db.models import User
    return User(
        budget_band=None, budget_max_usd=None, preferred_countries=[],
        english_cefr_level=None, onboarding_answers=respuestas,
    )


def _profile():
    from app.schemas.consolidated_profile import ConsolidatedProfile
    return ConsolidatedProfile(
        summary_narrative="Perfil de prueba para S5-26. " * 10,
        strengths=["Análisis", "Curiosidad", "Persistencia"],
        interests=["Zetaxia", "Yumbral", "Wolframio"],
    )


def _oferta(oid, tipo):
    return {
        "id": oid, "slug": oid, "name": f"Opción {oid}", "shortDescription": "",
        "category": "carrera_completa", "tags": [], "programType": None, "tipo": tipo,
        "countries": ["USA"], "duration": {"min": 1, "max": 2, "type": "meses"},
        "cost": {"min": 1000, "max": 1000, "currency": "USD"}, "budgetTier": "medio",
        "eligibility": {"languageRequirement": "ninguno"},
        "scholarshipsForLatam": None, "active": True,
    }


CATALOGO = [
    _oferta("summer", CAMPAMENTO),
    _oferta("verano-uni", VACACIONES),
    _oferta("ingles", IDIOMAS),
    _oferta("csu", PREGRADO),
]


def test_la_regla():
    assert no_es_para_su_grado(CAMPAMENTO, "grado_12")
    assert no_es_para_su_grado(VACACIONES, "grado_12")
    assert not no_es_para_su_grado(IDIOMAS, "grado_12")
    assert not no_es_para_su_grado(CAMPAMENTO, "grado_11")
    assert not no_es_para_su_grado(CAMPAMENTO, None)


def test_el_grado_sale_del_onboarding():
    from app.services.recommendation_service import tramo_del_estudiante
    assert tramo_del_estudiante(_user(DOCE)) == "grado_12"
    assert tramo_del_estudiante(_user(ONCE)) == "grado_11"
    assert tramo_del_estudiante(_user({})) is None


def test_en_12_el_catalogo_no_lleva_campamentos():
    from app.services.recommendation_service import filter_catalog
    slim = filter_catalog(_user(DOCE), _profile(), catalog=CATALOGO, tramo="grado_12")
    ids = {s["program_id"] for s in slim}
    assert ids == {"ingles", "csu"}


def test_el_fallback_no_los_vuelve_a_meter():
    """Si nada pasa el filtro de presupuesto, el fallback relaja y devuelve lo
    viable · un campamento no es viable en 12°."""
    from app.services.recommendation_service import filter_catalog
    caros = [dict(o, cost={"min": 90000, "max": 90000, "currency": "USD"}) for o in CATALOGO]
    user = _user(DOCE)
    user.budget_max_usd = 1000
    slim = filter_catalog(user, _profile(), catalog=caros, tramo="grado_12")
    assert "summer" not in {s["program_id"] for s in slim}


def test_en_11_si_salen():
    from app.services.recommendation_service import filter_catalog
    slim = filter_catalog(_user(ONCE), _profile(), catalog=CATALOGO, tramo="grado_11")
    assert "summer" in {s["program_id"] for s in slim}


@pytest.fixture()
def db(monkeypatch):
    url = "sqlite:///:memory:"
    engine = create_engine(url, connect_args={"check_same_thread": False}, poolclass=StaticPool)
    monkeypatch.setenv("DATABASE_URL", url)
    from app.db.models import Base
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(bind=engine)()
    try:
        yield s
    finally:
        s.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _rec(pid, score, tipo):
    from app.schemas.consolidated_profile import RecommendedProgram
    return RecommendedProgram(
        program_id=pid, program_name=f"Programa {pid}",
        why_match="Encaja con tus intereses y con lo que te gusta hacer en el colegio.",
        match_score=score, budget_fit="unknown", tipo=tipo,
    )


def test_las_guardadas_en_11_no_le_muestran_campamentos_en_12(db):
    from app.services.recommendation_service import completar_y_ordenar_por_tipo
    recs = [_rec("a", 95, CAMPAMENTO), _rec("b", 90, PREGRADO), _rec("c", 80, IDIOMAS)]
    fuera = completar_y_ordenar_por_tipo(db, recs, "grado_12")
    assert [r.program_id for r in fuera] == ["b", "c"]
    # La misma lista en 11° conserva el campamento (al final).
    fuera_11 = completar_y_ordenar_por_tipo(db, recs, "grado_11")
    assert [r.program_id for r in fuera_11] == ["b", "a", "c"]
