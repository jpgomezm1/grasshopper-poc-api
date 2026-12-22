import pytest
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


# QA 2026-12-22 · las duraciones que el segundo QA vio con inglés mezclado.
@pytest.mark.parametrize("crudo, visto", [
    ("3 or 4 years", "3 o 4 años"),
    ("Full time 3 or 4 years", "Tiempo completo 3 o 4 años"),
    ("2 weeks, 37 hours", "2 semanas, 37 horas"),
    ("120 credits", "120 créditos"),
    ("24 weeks study + up to 10 weeks scheduled breaks",
     "24 semanas de estudio + hasta 10 semanas de descansos programados"),
    ("16 months or 24 months (70 or 104 weeks)", "16 meses o 24 meses (70 o 104 semanas)"),
    ("5 week blocks (1-2 Units per block)", "Bloques de 5 semanas (1 a 2 unidades por bloque)"),
])
def test_la_duracion_no_mezcla_ingles(crudo, visto):
    from app.services.texto_visible import duracion_visible
    assert duracion_visible(crudo) == visto
