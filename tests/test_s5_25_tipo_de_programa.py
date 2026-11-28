"""S5-25 · cada programa recomendado lleva su tipo visible, y un campamento no se
hace pasar por carrera.

En la reunión del 26-11, *Summer Discovery* (un campamento) salió entre los
pregrados con el rótulo "Cursos de idiomas" [56:21, 56:58]. Estas pruebas protegen:

  1. La regla del tipo con casos REALES de producción. `programs.type` miente:
     hay universidades marcadas como `curso_corto` o `vacacional`, y los
     campamentos comparten `vacacional` con las academias de inglés.
  2. Que la ficha (/v1/ofertas) exponga la etiqueta y no solo la categoría vieja.
  3. Que el tipo de la recomendación salga del catálogo y no de la IA.
  4. Que las recomendaciones guardadas antes se completen sin regenerar (sin
     llamar al modelo) y que los campamentos queden después de las carreras.
  5. Que el prompt reciba el tipo en palabras.
"""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.services.tipo_de_programa import (
    CAMPAMENTO, COLEGIO, COLLEGE, CURSO_CORTO, IDIOMAS, POSGRADO, PREGRADO, TECNICO,
    UNIVERSIDAD, VACACIONES, etiqueta, tipo_de_ficha,
)


@pytest.mark.parametrize(
    "tipo, raw_category, subject, esperado, pais",
    [
        # El caso de la reunión, tal como está en producción.
        ("vacacional", "Summer School", None, CAMPAMENTO, None),
        ("vacacional", "Camps", "Campamentos", CAMPAMENTO, None),          # IMG Academy
        ("vacacional", None, "Summer programs", CAMPAMENTO, None),         # Exsportise sin clase
        ("vacacional", "Instituto Idiomas", "Idiomas", IDIOMAS, None),     # Browns English
        ("curso_corto", "English Institute", None, IDIOMAS, None),
        ("vacacional", "Universidad", "Idiomas", IDIOMAS, None),           # Excelsia
        ("vacacional", "Universidad", "Pregrado & Postgrado", VACACIONES, None),  # Curtin
        ("intercambio", "High School", "High School", COLEGIO, None),
        ("maestria", "Universidad", None, POSGRADO, None),
        ("pregrado", "Universidad", None, PREGRADO, None),
        ("bachelor", None, None, PREGRADO, None),
        ("curso_corto", "College", None, TECNICO, "Canada"),              # Canadore College
        ("curso_corto", "College", None, COLLEGE, "USA"),                 # LIM College
        ("curso_corto", "College Privado", None, COLLEGE, "France"),      # Neoma BS
        ("curso_corto", None, "Vocacionales (Cert, Dip, Adv Dip)", TECNICO, None),
        ("curso_corto", "TAFE", None, TECNICO, None),
        # 501 universidades enteras marcadas como curso corto: no se les inventa nivel.
        ("curso_corto", "University", None, UNIVERSIDAD, None),
        ("diplomado", None, None, CURSO_CORTO, None),
        (None, None, None, None, None),
    ],
)
def test_tipo_de_ficha_con_casos_de_produccion(tipo, raw_category, subject, esperado, pais):
    raw = {"category": raw_category} if raw_category else {}
    assert tipo_de_ficha(tipo, raw, subject, pais) == esperado


def test_la_etiqueta_es_la_que_pidio_sandra():
    assert etiqueta(CAMPAMENTO) == "Campamento de verano"
    assert etiqueta(PREGRADO) == "Pregrado"
    assert etiqueta(None) is None


# ---------------------------------------------------------------------------
# Con base de datos
# ---------------------------------------------------------------------------


@pytest.fixture()
def db(monkeypatch):
    url = "sqlite:///:memory:"
    engine = create_engine(url, connect_args={"check_same_thread": False}, poolclass=StaticPool)
    monkeypatch.setenv("DATABASE_URL", url)
    from app.db.models import Base
    Base.metadata.create_all(bind=engine)
    from app.services.catalog_service import invalidate_catalog_cache
    invalidate_catalog_cache()
    s = sessionmaker(bind=engine)()
    try:
        yield s
    finally:
        s.close()
        invalidate_catalog_cache()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _programa(db, nombre, tipo, categoria=None, subject=None):
    from app.db.models import Program
    p = Program(
        program_id=f"P-{nombre}", name=nombre, slug=nombre.lower().replace(" ", "-"),
        country="USA", institution=nombre, type=tipo, subject=subject,
        raw={"category": categoria} if categoria else {}, active=True,
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return p


def test_la_ficha_dice_campamento_y_no_cursos_de_idiomas(db):
    from app.api.v1.ofertas import _program_to_oferta
    p = _programa(db, "Summer Discovery", "vacacional", "Summer School")
    o = _program_to_oferta(p)
    assert o["tipo"] == CAMPAMENTO
    assert o["tipoLabel"] == "Campamento de verano"


def _rec(pid, score, **extra):
    from app.schemas.consolidated_profile import RecommendedProgram
    return RecommendedProgram(
        program_id=str(pid), program_name=f"Programa {pid}",
        why_match="Encaja con tus intereses y con lo que te gusta hacer en el colegio.",
        match_score=score, budget_fit="unknown", **extra,
    )


def test_recomendaciones_guardadas_se_completan_y_el_campamento_va_despues(db):
    """Las guardadas antes de S5-25 no traen tipo: se lee de `programs`, sin IA."""
    from app.services.recommendation_service import completar_y_ordenar_por_tipo
    campamento = _programa(db, "Summer Discovery", "vacacional", "Summer School")
    pregrado = _programa(db, "Colorado State", "pregrado", "Universidad")
    otro = _programa(db, "Uni Toronto", "pregrado", "Universidad")

    # El campamento tenía la afinidad más alta: iba en el puesto 1.
    recs = [_rec(campamento.id, 92), _rec(pregrado.id, 88), _rec(otro.id, 80)]
    fuera = completar_y_ordenar_por_tipo(db, recs)

    assert [r.program_id for r in fuera] == [str(pregrado.id), str(otro.id), str(campamento.id)]
    assert fuera[-1].tipo_label == "Campamento de verano"
    assert fuera[0].tipo_label == "Pregrado"


def test_ids_del_catalogo_demo_no_rompen(db):
    from app.services.recommendation_service import completar_y_ordenar_por_tipo
    fuera = completar_y_ordenar_por_tipo(db, [_rec("oferta-demo-1", 70)])
    assert fuera[0].tipo is None


def test_el_tipo_sale_del_catalogo_no_de_la_ia():
    from app.services.recommendation_service import validate_against_catalog
    catalogo = [{"program_id": "x1", "program_name": "Summer Discovery", "tipo": CAMPAMENTO}]
    # El modelo intenta rotularlo como pregrado: se ignora.
    crudo = [{
        "program_id": "x1", "match_score": 90, "budget_fit": "unknown",
        "why_match": "Una experiencia para explorar ingeniería antes de elegir carrera.",
        "tipo": PREGRADO, "tipo_label": "Pregrado",
    }]
    validas, descartadas = validate_against_catalog(crudo, catalogo)
    assert not descartadas
    assert validas[0].tipo == CAMPAMENTO
    assert validas[0].tipo_label == "Campamento de verano"


def test_el_prompt_recibe_el_tipo_en_palabras():
    from app.services.recommendation_service import _format_catalog_block
    bloque = _format_catalog_block([{
        "program_id": "x1", "program_name": "Summer Discovery",
        "program_type": "vacacional", "tipo": CAMPAMENTO,
    }])
    assert "tipo=Campamento de verano" in bloque
