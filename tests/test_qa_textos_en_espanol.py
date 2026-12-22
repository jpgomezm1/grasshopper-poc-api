"""QA 2026-12-21 #46 · la duración y el país del catálogo se dicen en español."""
from app.services.texto_visible import duracion_visible, pais_visible


def test_duracion_en_espanol():
    assert duracion_visible("1/2-2 years") == "½ a 2 años"
    assert duracion_visible("3 years") == "3 años"
    assert duracion_visible("1 year") == "1 año"
    assert duracion_visible("2-4 semesters") == "2 a 4 semestres"
    assert duracion_visible("12 meses") == "12 meses"
    assert duracion_visible(None) is None


def test_international_no_es_un_pais():
    assert pais_visible("International") == "Varios destinos"
