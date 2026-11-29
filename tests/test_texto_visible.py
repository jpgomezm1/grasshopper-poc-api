"""Textos del catálogo y de las rutas tal como los ve el estudiante · auditoría UI/UX 2026-11-29.

El catálogo trae la marca vieja ("catálogo oficial de Grasshopper"), "advisor",
el país en inglés y el tipo de programa en inglés; las rutas armadas desde las
recomendaciones decían "Categoría: — · Países: USA" y un slug entre paréntesis.
"""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

from app.api.v1.routes import _routes_from_cached_recommendations
from app.schemas.consolidated_profile import RecommendedProgram
from app.services.texto_visible import (
    descripcion_de_programa,
    nombre_de_programa,
    pais_visible,
    paises_visibles,
)

GENERADA = (
    "Neuro Business School es una institución del catálogo oficial de Grasshopper en "
    "Barcelona, Spain. Programas disponibles: Pregrado & Postgrado, Todos los programas. "
    "El precio y la duración exactos se confirman con tu advisor según el programa y la "
    "fecha de inicio."
)


def test_descripcion_generada_sin_marca_vieja_ni_ingles():
    d = descripcion_de_programa(GENERADA)
    assert "Grasshopper" not in d and "advisor" not in d and "Spain" not in d
    assert "catálogo de Mentoring en Barcelona, España." in d
    assert "los confirma tu asesor" in d


def test_descripcion_con_punto_en_la_ciudad_y_vinetas():
    d = descripcion_de_programa(
        "X es una institución del catálogo oficial de Grasshopper en St. John's, Canada. "
        "Programas disponibles: Pasantías\n- Ciclo Formativo\n- Formación. El precio y la "
        "duración exactos se confirman con tu advisor según el programa y la fecha de inicio."
    )
    assert "St. John's, Canadá." in d
    assert "Pasantías, Ciclo Formativo, Formación." in d
    assert "\n" not in d


def test_descripcion_escrita_a_mano_solo_cambia_lo_seguro():
    assert descripcion_de_programa("Un texto propio.") == "Un texto propio."
    assert descripcion_de_programa(None) is None


def test_paises_en_espanol():
    assert pais_visible("USA") == "Estados Unidos"
    assert pais_visible("UK") == "Reino Unido"
    assert pais_visible("New Zealand") == "Nueva Zelanda"
    assert pais_visible("International") == "Varios destinos"
    assert paises_visibles(["USA", "Estados Unidos", "Spain"]) == ["Estados Unidos", "España"]


def test_nombre_de_programa():
    assert nombre_de_programa("Undergraduate · Wilson College") == "Pregrado · Wilson College"
    assert nombre_de_programa("High School · Y") == "Bachillerato · Y"
    assert nombre_de_programa("Todos los programas · Monash") == "Monash"
    # Los nombres propios de un programa se dejan como los vende la agencia.
    assert nombre_de_programa("Foundation Certificate · Glasgow") == "Foundation Certificate · Glasgow"


def _rec(**extra):
    base = dict(
        program_id="p1",
        program_slug="wilson-college",
        program_name="Undergraduate · Wilson College",
        why_match="x" * 50,
        match_score=87,
        budget_fit="unknown",
        countries=["USA"],
    )
    base.update(extra)
    return base


def test_recomendacion_guardada_se_lee_en_espanol():
    r = RecommendedProgram(**_rec())
    assert r.program_name == "Pregrado · Wilson College"
    assert r.countries == ["Estados Unidos"]


def test_lectura_guardada_sin_siglas_de_pais():
    r = RecommendedProgram(
        **_rec(
            why_match="Es una entrada sólida al pregrado en UK para explorar psicología y más.",
            matching_dimensions=["Pregrado en USA", "UK como destino"],
        )
    )
    assert "en el Reino Unido" in r.why_match and "UK" not in r.why_match
    assert r.matching_dimensions == ["Pregrado en Estados Unidos", "Reino Unido como destino"]


def test_rutas_sin_slug_ni_guion():
    cache = SimpleNamespace(
        recommendations_data=[_rec(), _rec(program_id="p2", countries=[], budget_tier=None)],
        generated_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
    )
    rutas = _routes_from_cached_recommendations(cache, uuid4())
    assert rutas[0].name == "Pregrado · Wilson College"
    assert rutas[0].what_it_looks_like == "Estudias en Estados Unidos."
    assert "wilson-college" not in rutas[0].next_step
    assert "Wilson College" in rutas[0].next_step
    assert "—" not in rutas[1].what_it_looks_like
    assert "Categoría" not in rutas[1].what_it_looks_like
